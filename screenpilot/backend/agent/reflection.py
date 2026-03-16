"""Self-reflection layer — reviews proposed actions before execution.

Sits between the Plan and Validate phases of the agent loop.
Performs lightweight, rule-based checks that catch planning mistakes
the structural validator cannot (e.g. repeating a previously failed
element, useless scroll loops, goal-misaligned actions).

If the proposed action is problematic the reflector returns a
``corrected_action`` suggestion or flags the plan for replanning.
"""

from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel

from ..logger import get_logger
from ..schemas import AgentAction

logger = get_logger("agent.reflection")

# Pattern matching a DOM line: [id] DESCRIPTOR "label"
_DOM_LINE_RE = re.compile(r"^\[(\d+)\]\s+(\S+)\s*\"?([^\"]*)\"?", re.MULTILINE)

# Non-interactive descriptors that should not be clicked
_NON_INTERACTIVE = {"TABLE"}

# How many recent scroll actions in the same direction trigger rejection
_SCROLL_LOOP_THRESHOLD = 3

# Actions that are always considered goal-aligned (navigation primitives)
_GOAL_EXEMPT_ACTIONS = {"SCROLL", "DONE", "EXTRACT"}

# Minimum keyword length to consider for goal alignment matching
_MIN_KEYWORD_LEN = 3


class ReflectionResult(BaseModel):
    """Outcome of the self-reflection check on a proposed action."""

    approved: bool
    corrected_action: AgentAction | None = None
    reason: str = ""
    confidence: Literal["high", "medium", "low"] = "high"


def reflect_on_plan(
    proposed_action: AgentAction,
    goal: str,
    dom_tree: str,
    step_history: list[dict],
    successful_actions: list[dict],
    failed_actions: list[dict],
) -> ReflectionResult:
    """Reflect on a proposed action and decide whether to approve it.

    Parameters
    ----------
    proposed_action:
        The ``AgentAction`` the planner wants to execute.
    goal:
        Natural-language task description.
    dom_tree:
        Numbered DOM text from the observation layer.
    step_history:
        Previous action dicts for this task.
    successful_actions:
        Actions that previously succeeded.
    failed_actions:
        Actions that previously failed.

    Returns
    -------
    ReflectionResult
        ``.approved`` is True when the action passes all reflection checks.
    """
    act = proposed_action.action
    eid = proposed_action.element_id
    text = proposed_action.text or ""

    # DONE is always approved — the agent wants to stop
    if act == "DONE":
        return ReflectionResult(approved=True, reason="DONE action — approved.")

    # --- 1. Check: same action repeated 3+ times in recent history ---
    if len(step_history) >= _SCROLL_LOOP_THRESHOLD:
        candidate = proposed_action.model_dump()
        recent = step_history[-_SCROLL_LOOP_THRESHOLD:]
        if all(
            h.get("action") == candidate["action"]
            and h.get("element_id") == candidate["element_id"]
            and h.get("text") == candidate["text"]
            for h in recent
        ):
            return ReflectionResult(
                approved=False,
                reason=(
                    f"Action {act} on element {eid} repeated "
                    f"{_SCROLL_LOOP_THRESHOLD} times — likely a loop."
                ),
            )

    # --- 2. Check: element previously failed ---
    for fa in failed_actions:
        # Match on action type + element_id embedded in the label
        if fa.get("action") == act and f"[{eid}]" in fa.get("element", ""):
            return ReflectionResult(
                approved=False,
                reason=f"{act} on element {eid} previously failed — avoid repeating.",
            )

    # Build element map from DOM text (id → descriptor, id → label)
    elements: dict[int, str] = {}
    element_labels: dict[int, str] = {}
    for match in _DOM_LINE_RE.finditer(dom_tree):
        elements[int(match.group(1))] = match.group(2).upper()
        element_labels[int(match.group(1))] = match.group(3).strip().lower()

    # --- 3. Check: action incompatible with element type ---
    if act == "CLICK" and eid in elements:
        descriptor = elements[eid]
        if descriptor in _NON_INTERACTIVE:
            return ReflectionResult(
                approved=False,
                reason=f"CLICK on non-interactive {descriptor} (element {eid}).",
            )

    if act == "TYPE" and eid in elements:
        descriptor = elements[eid]
        typeable = {"INPUT", "TEXTAREA"} | {
            f"INPUT[{t}]"
            for t in ("text", "search", "email", "password", "url", "tel", "number")
        }
        if descriptor not in typeable:
            return ReflectionResult(
                approved=False,
                reason=f"TYPE into non-input {descriptor} (element {eid}).",
            )

    # --- 4. Check: element missing from DOM ---
    if act in ("CLICK", "TYPE", "EXTRACT") and eid not in elements:
        return ReflectionResult(
            approved=False,
            reason=f"Element {eid} not found in current DOM.",
        )

    # --- 5. Check: useless scroll loop ---
    if act == "SCROLL":
        recent_scrolls = [
            h for h in step_history[-5:]
            if h.get("action") == "SCROLL" and h.get("text") == text
        ]
        if len(recent_scrolls) >= _SCROLL_LOOP_THRESHOLD:
            return ReflectionResult(
                approved=False,
                confidence="high",
                reason=f"SCROLL {text} repeated {len(recent_scrolls)} times — useless loop.",
                corrected_action=AgentAction(
                    action="DONE",
                    element_id=0,
                    text="Scrolling loop detected, stopping.",
                    reason="Reflection: scroll loop corrected to DONE.",
                ),
            )

    # --- 6. Check: goal alignment ---
    if act not in _GOAL_EXEMPT_ACTIONS:
        goal_keywords = {
            w.lower()
            for w in re.findall(r"[A-Za-z]+", goal)
            if len(w) >= _MIN_KEYWORD_LEN
        }
        # Gather element text for comparison
        label = element_labels.get(eid, "")
        action_text_lower = text.lower() if text else ""
        element_words = set(re.findall(r"[a-z]+", label + " " + action_text_lower))

        # Check for overlap between goal keywords and element context
        overlap = goal_keywords & element_words
        if not overlap:
            # Allow search/navigation patterns (common enablers)
            nav_patterns = {"search", "next", "submit", "go", "login", "sign", "filter", "page", "load", "more", "show", "accept", "close", "ok", "continue"}
            if not (element_words & nav_patterns):
                return ReflectionResult(
                    approved=False,
                    confidence="high",
                    reason="Action not aligned with user goal.",
                )

    # --- Confidence scoring ---
    confidence = _compute_confidence(
        act=act,
        eid=eid,
        text=text,
        goal=goal,
        element_labels=element_labels,
        step_history=step_history,
        failed_actions=failed_actions,
    )

    # All checks passed
    logger.debug(
        "Reflection approved: %s element=%d confidence=%s", act, eid, confidence,
    )
    return ReflectionResult(
        approved=True,
        confidence=confidence,
        reason=f"Action {act} on element {eid} approved.",
    )


def _compute_confidence(
    *,
    act: str,
    eid: int,
    text: str,
    goal: str,
    element_labels: dict[int, str],
    step_history: list[dict],
    failed_actions: list[dict],
) -> Literal["high", "medium", "low"]:
    """Compute a confidence level for an approved action.

    Returns ``"high"`` when the action clearly matches the goal,
    ``"medium"`` when it is acceptable but slightly uncertain,
    ``"low"`` when it is questionable but still allowed.
    """
    score = 3  # start at high

    # Penalty: element label has no overlap with the goal
    goal_keywords = {
        w.lower()
        for w in re.findall(r"[A-Za-z]+", goal)
        if len(w) >= _MIN_KEYWORD_LEN
    }
    label = element_labels.get(eid, "")
    action_text_lower = text.lower() if text else ""
    element_words = set(re.findall(r"[a-z]+", label + " " + action_text_lower))
    if not (goal_keywords & element_words) and act not in _GOAL_EXEMPT_ACTIONS:
        score -= 1  # no keyword overlap → less certain

    # Penalty: action type has appeared in failed_actions recently
    recent_failed_types = {fa.get("action") for fa in failed_actions[-5:]}
    if act in recent_failed_types:
        score -= 1

    # Penalty: many steps already taken (agent may be drifting)
    if len(step_history) > 20:
        score -= 1

    if score >= 3:
        return "high"
    if score >= 2:
        return "medium"
    return "low"
