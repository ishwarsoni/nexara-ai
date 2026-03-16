"""Agent explanation layer.

Builds concise, deterministic explanations for why an action is chosen.
This runs after reflection/validation so the user sees only approved actions.
"""

from __future__ import annotations

from ..schemas import AgentAction


def explain_action(goal: str, action: AgentAction, element_label: str) -> str:
    """Return a user-facing explanation for a validated action."""
    clean_goal = goal.strip() or "the task"
    label = element_label.strip() or f"element {action.element_id}"

    if action.action == "CLICK":
        return (
            f"To accomplish '{clean_goal}', the agent clicks {label} because it is the "
            "next interactive control likely to advance the page state toward the goal."
        )
    if action.action == "TYPE":
        typed = (action.text or "").strip()
        payload = f" with '{typed}'" if typed else ""
        return (
            f"To accomplish '{clean_goal}', the agent types into {label}{payload} so the "
            "page can use that input for filtering, searching, or form submission."
        )
    if action.action == "SCROLL":
        direction = (action.text or "down").strip()
        return (
            f"To accomplish '{clean_goal}', the agent scrolls {direction} to reveal more "
            f"relevant content around {label} that may be required for the next step."
        )
    if action.action == "EXTRACT":
        return (
            f"To accomplish '{clean_goal}', the agent extracts data from {label} because "
            "this element appears to contain the records requested by the user."
        )
    if action.action == "DONE":
        return (
            f"The agent marks the task complete because '{clean_goal}' appears satisfied "
            f"and no additional action on {label} is necessary."
        )

    return (
        f"To accomplish '{clean_goal}', the agent targets {label} as the most relevant "
        "next step based on the current page state."
    )
