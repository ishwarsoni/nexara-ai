"""Action validator — pre-execution sanity checks on Gemini actions.

Validates that an ``AgentAction`` is safe to execute given the current
DOM state.  Invalid actions trigger a replanning step rather than a
runtime crash.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..logger import get_logger
from ..schemas import AgentAction

logger = get_logger("agent.validator")

# Pattern matching a single DOM line: [id] DESCRIPTOR "label"
_DOM_LINE_RE = re.compile(r"^\[(\d+)\]\s+(\S+)", re.MULTILINE)

# Element types that accept text input
_TYPEABLE = {"INPUT", "INPUT[text]", "INPUT[search]", "INPUT[email]",
             "INPUT[password]", "INPUT[url]", "INPUT[tel]", "INPUT[number]",
             "TEXTAREA"}

# Actions that require a valid element_id > 0
_NEEDS_ELEMENT = {"CLICK", "TYPE"}


@dataclass
class ValidationResult:
    """Outcome of an action validation check."""

    valid: bool
    reason: str = ""


def validate_action(action: AgentAction, dom_text: str) -> ValidationResult:
    """Validate *action* against the current DOM.

    Parameters
    ----------
    action:
        The ``AgentAction`` returned by the planner.
    dom_text:
        The numbered DOM text produced by ``dom_cleaner``.

    Returns
    -------
    ValidationResult
        ``.valid`` is ``True`` when the action is safe to execute.
    """
    act = action.action

    # DONE and SCROLL don't reference specific elements
    if act == "DONE":
        return ValidationResult(valid=True)
    if act == "SCROLL":
        return ValidationResult(valid=True)
    if act == "EXTRACT" and action.element_id == 0:
        return ValidationResult(valid=True)

    # Build element map from DOM text: {id: descriptor}
    elements: dict[int, str] = {}
    for match in _DOM_LINE_RE.finditer(dom_text):
        eid = int(match.group(1))
        descriptor = match.group(2).upper()
        elements[eid] = descriptor

    max_id = max(elements.keys()) if elements else 0

    # --- Check: element_id must be > 0 for actions that need an element ---
    if act in _NEEDS_ELEMENT and action.element_id <= 0:
        return ValidationResult(
            valid=False,
            reason=f"{act} requires element_id > 0, got {action.element_id}",
        )

    # --- Check: element must exist in DOM ---
    if action.element_id not in elements:
        return ValidationResult(
            valid=False,
            reason=f"element_id {action.element_id} not found in DOM (max={max_id})",
        )

    descriptor = elements[action.element_id]

    # --- Check: TYPE requires a typeable element ---
    if act == "TYPE":
        if not action.text:
            return ValidationResult(
                valid=False,
                reason="TYPE action requires non-empty text",
            )
        if descriptor not in _TYPEABLE:
            return ValidationResult(
                valid=False,
                reason=f"TYPE not allowed on {descriptor} (element {action.element_id})",
            )

    # EXTRACT supports TABLE and non-table container extraction.
    if act == "EXTRACT" and descriptor in {"BUTTON", "INPUT", "TEXTAREA", "SELECT"}:
        return ValidationResult(
            valid=False,
            reason=(
                f"EXTRACT not suitable for {descriptor} (element {action.element_id}); "
                "choose a container element or use element_id 0"
            ),
        )

    logger.debug("Action valid: %s on [%d] %s", act, action.element_id, descriptor)
    return ValidationResult(valid=True)
