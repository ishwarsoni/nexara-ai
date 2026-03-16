"""DOM cleaner — extracts a simplified, numbered DOM tree for the agent.

Injects JavaScript to strip noise, label interactive elements with
sequential ``data-agent-id`` attributes, and return a compact text
representation suitable for LLM consumption.

A Python-side filtering stage prioritises elements relevant to the
current goal and recent actions, keeping the prompt under ~60 elements
to reduce Gemini token usage.
"""

from __future__ import annotations

import re
from typing import Any

from playwright.async_api import Page

from ..logger import get_logger

logger = get_logger("browser.dom")

# Maximum interactive elements to extract from the page (pre-filter).
MAX_ELEMENTS: int = 200

# Hard cap after priority filtering.
MAX_FILTERED: int = 60

# Priority keywords — elements whose label matches any of these get priority.
PRIORITY_KEYWORDS: list[str] = [
    "search", "submit", "next", "previous", "filter", "page",
    "download", "export", "table", "result", "open", "details",
    "view", "apply", "login", "sign", "register",
]

# Core element types — always kept regardless of keyword filtering.
_CORE_TYPES: set[str] = {"BUTTON", "INPUT", "TEXTAREA", "SELECT", "LINK"}

# Pagination patterns.
_PAGINATION_RE = re.compile(
    r"\b(next|prev|previous|page|first|last|\d+\s*of\s*\d+|›|‹|»|«|>>|<<)\b",
    re.IGNORECASE,
)

# ---------------------------------------------------------------------------
# JavaScript — extracts raw element metadata as JSON
# ---------------------------------------------------------------------------

_JS_EXTRACT_RAW: str = """
(MAX_ELEMENTS) => {
    // Remove noise
    document.querySelectorAll('script, style, noscript, svg, link[rel=stylesheet]')
        .forEach(el => el.remove());

    const INTERACTIVE = [
        'a', 'button', 'input', 'textarea', 'select',
        '[role=button]', '[role=link]', '[role=tab]', '[role=menuitem]',
        '[onclick]', '[tabindex]',
    ];

    const selector = INTERACTIVE.join(', ');
    const elements = document.querySelectorAll(selector);

    let id = 1;
    const results = [];

    for (const el of elements) {
        if (id > MAX_ELEMENTS) break;

        const style = window.getComputedStyle(el);
        if (style.display === 'none' || style.visibility === 'hidden') continue;
        if (el.offsetWidth === 0 && el.offsetHeight === 0) continue;

        el.setAttribute('data-agent-id', String(id));

        const tag = el.tagName.toUpperCase();
        let label = '';

        if (tag === 'INPUT' || tag === 'TEXTAREA') {
            label = el.placeholder || el.getAttribute('aria-label') || el.name || '';
        } else if (tag === 'SELECT') {
            label = el.getAttribute('aria-label') || el.name || '';
        } else {
            label = (el.innerText || el.getAttribute('aria-label') || '').trim();
        }

        if (label.length > 80) label = label.substring(0, 77) + '...';

        const type = el.getAttribute('type') || '';

        let descriptor = tag;
        if (tag === 'A') descriptor = 'LINK';
        if (tag === 'INPUT') descriptor = type ? 'INPUT[' + type + ']' : 'INPUT';
        if (tag === 'BUTTON' || el.getAttribute('role') === 'button') descriptor = 'BUTTON';
        if (tag === 'SELECT') descriptor = 'SELECT';
        if (tag === 'TEXTAREA') descriptor = 'TEXTAREA';

        // Check if inside a table
        const inTable = !!el.closest('table');

        results.push({
            rawId: id,
            descriptor: descriptor,
            tag: tag,
            label: label,
            inTable: inTable,
        });
        id++;
    }

    // Also detect tables
    for (const table of document.querySelectorAll('table')) {
        if (id > MAX_ELEMENTS) break;
        if (table.hasAttribute('data-agent-id')) continue;

        table.setAttribute('data-agent-id', String(id));
        const caption = table.querySelector('caption');
        const lbl = caption ? caption.innerText.trim() : '(data table)';

        results.push({
            rawId: id,
            descriptor: 'TABLE',
            tag: 'TABLE',
            label: lbl.length > 80 ? lbl.substring(0, 77) + '...' : lbl,
            inTable: true,
        });
        id++;
    }

    return JSON.stringify(results);
}
"""

# JavaScript to re-map data-agent-id attributes after filtering.
_JS_REMAP_IDS: str = """
(mapping) => {
    // mapping = { "oldId": newId, ... }  — elements not in mapping get stripped.
    document.querySelectorAll('[data-agent-id]').forEach(el => {
        const old = el.getAttribute('data-agent-id');
        if (mapping.hasOwnProperty(old)) {
            el.setAttribute('data-agent-id', String(mapping[old]));
        } else {
            el.removeAttribute('data-agent-id');
        }
    });
}
"""


# ---------------------------------------------------------------------------
# Priority-based filtering
# ---------------------------------------------------------------------------

def _score_element(
    elem: dict[str, Any],
    *,
    goal_keywords: set[str],
    last_id: int | None,
    neighbour_ids: set[int],
) -> int:
    """Return a priority score for *elem* (higher = keep first)."""
    score = 0
    label_lower = elem["label"].lower()
    descriptor = elem["descriptor"]
    base_type = descriptor.split("[")[0]

    # 1. Priority keyword match in label
    if any(kw in label_lower for kw in PRIORITY_KEYWORDS):
        score += 50

    # 2. Goal keyword overlap
    if goal_keywords:
        label_words = set(re.findall(r"[a-z]{3,}", label_lower))
        if label_words & goal_keywords:
            score += 40

    # 3. Core interactive types
    if base_type in _CORE_TYPES:
        score += 30

    # 4. Inside a table container
    if elem.get("inTable"):
        score += 25

    # 5. Pagination-related
    if _PAGINATION_RE.search(label_lower):
        score += 35

    # 6. Near the previously clicked element
    if last_id is not None:
        raw_id = elem["rawId"]
        if raw_id == last_id:
            score += 60  # the element itself
        elif raw_id in neighbour_ids:
            score += 20  # sibling / nearby

    # 7. Form input
    if base_type in ("INPUT", "TEXTAREA", "SELECT"):
        score += 30

    return score


def _filter_elements(
    raw: list[dict[str, Any]],
    *,
    goal: str | None = None,
    last_element_id: int | None = None,
) -> list[dict[str, Any]]:
    """Keep the most relevant elements up to *MAX_FILTERED*."""
    goal_keywords: set[str] = set()
    if goal:
        goal_keywords = {
            w.lower() for w in re.findall(r"[A-Za-z]+", goal) if len(w) >= 3
        }

    # Build neighbour set around last_element_id (±5 raw positions)
    neighbour_ids: set[int] = set()
    if last_element_id is not None:
        for elem in raw:
            if abs(elem["rawId"] - last_element_id) <= 5 and elem["rawId"] != last_element_id:
                neighbour_ids.add(elem["rawId"])

    scored: list[tuple[int, dict[str, Any]]] = [
        (
            _score_element(
                e,
                goal_keywords=goal_keywords,
                last_id=last_element_id,
                neighbour_ids=neighbour_ids,
            ),
            e,
        )
        for e in raw
    ]

    # Sort by score descending, then by original position ascending (stable)
    scored.sort(key=lambda t: (-t[0], t[1]["rawId"]))

    kept = [e for _, e in scored[:MAX_FILTERED]]

    # Restore original DOM order for the numbered tree
    kept.sort(key=lambda e: e["rawId"])
    return kept


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

async def get_clean_dom(
    page: Page,
    *,
    goal: str | None = None,
    last_element_id: int | None = None,
) -> str:
    """Inject JS, label interactive elements, and return a numbered DOM tree.

    Parameters
    ----------
    page:
        The Playwright page to observe.
    goal:
        Natural-language task description — used for keyword prioritisation.
    last_element_id:
        The ``data-agent-id`` of the last interacted element — used to
        preserve nearby context.

    Returns
    -------
    str
        Multi-line text where each line is ``[id] DESCRIPTOR "label"``.
    """
    import json

    raw_json: str = await page.evaluate(_JS_EXTRACT_RAW, MAX_ELEMENTS)
    raw: list[dict[str, Any]] = json.loads(raw_json)
    total_detected = len(raw)

    # Filter to relevant elements
    kept = _filter_elements(raw, goal=goal, last_element_id=last_element_id)

    # Build id remapping: old rawId → new sequential id
    id_map: dict[str, int] = {}
    lines: list[str] = []
    for new_id, elem in enumerate(kept, start=1):
        id_map[str(elem["rawId"])] = new_id
        label_escaped = elem["label"].replace('"', '\\"')
        lines.append(f'[{new_id}] {elem["descriptor"]} "{label_escaped}"')

    # Re-assign data-agent-id on the page to match the new numbering
    await page.evaluate(_JS_REMAP_IDS, id_map)

    dom_text = "\n".join(lines)
    sent = len(kept)
    logger.info(
        "DOM elements detected: %d | sent to planner: %d (%.0f%% reduction)",
        total_detected, sent,
        (1 - sent / total_detected) * 100 if total_detected else 0,
    )
    return dom_text


async def remove_agent_ids(page: Page) -> None:
    """Remove all ``data-agent-id`` attributes — cleanup before re-labelling."""
    await page.evaluate("""
        () => {
            document.querySelectorAll('[data-agent-id]').forEach(el => {
                el.removeAttribute('data-agent-id');
            });
        }
    """)
