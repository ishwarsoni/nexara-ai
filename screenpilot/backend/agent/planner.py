"""Planner — wraps the Gemini client to produce a validated next action.

Acts as the *Plan* phase of the Observe → Plan → Act → Verify loop.
"""

from __future__ import annotations

from typing import Any

from ..ai.gemini_client import plan_next_action
from ..logger import get_logger
from ..schemas import AgentAction

logger = get_logger("agent.planner")


async def plan(
    goal: str,
    dom_tree: str,
    screenshot_png: bytes,
    step_history: list[dict[str, Any]],
    *,
    successful_actions: list[dict[str, Any]] | None = None,
    failed_actions: list[dict[str, Any]] | None = None,
) -> AgentAction:
    """Ask Gemini for the next action and return a validated ``AgentAction``.

    Parameters
    ----------
    goal:
        Natural-language task description.
    dom_tree:
        Numbered DOM text from the observation layer.
    screenshot_png:
        Raw PNG screenshot bytes.
    step_history:
        Previous actions taken in this task.
    successful_actions:
        Actions that previously succeeded.
    failed_actions:
        Actions that previously failed.

    Returns
    -------
    AgentAction
        Pydantic-validated action model.
    """
    action = plan_next_action(
        goal=goal,
        dom_tree=dom_tree,
        screenshot_png=screenshot_png,
        step_history=step_history,
        successful_actions=successful_actions,
        failed_actions=failed_actions,
    )
    logger.info(
        "Planned: %s element=%d text=%r reason=%r",
        action.action,
        action.element_id,
        action.text,
        action.reason,
    )
    return action
