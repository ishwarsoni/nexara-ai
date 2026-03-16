"""Verifier — checks whether a browser action produced the expected effect.

Acts as the *Verify* phase of the Observe → Plan → Act → Verify loop.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ..browser import playwright_controller as browser
from ..logger import get_logger
from ..schemas import AgentAction, Observation

logger = get_logger("agent.verifier")

# Maximum retries when the page does not change after an action.
MAX_RETRIES: int = 3


@dataclass
class VerifyResult:
    """Outcome of a post-action verification check."""

    changed: bool
    url_changed: bool
    dom_changed: bool
    observation: Observation


async def verify(
    action: AgentAction,
    previous_dom: str,
    previous_url: str,
) -> VerifyResult:
    """Re-observe the page and compare against the pre-action state.

    Parameters
    ----------
    action:
        The action that was just executed.
    previous_dom:
        DOM text *before* the action.
    previous_url:
        Page URL *before* the action.

    Returns
    -------
    VerifyResult
        Contains change flags and the new ``Observation``.
    """
    obs: Observation = await browser.observe()

    url_changed = obs.url != previous_url
    dom_changed = obs.dom != previous_dom
    changed = url_changed or dom_changed

    if not changed and action.action not in ("EXTRACT", "DONE"):
        logger.warning(
            "Page unchanged after %s on element %d",
            action.action,
            action.element_id,
        )

    if changed:
        logger.info(
            "Verified: url_changed=%s dom_changed=%s",
            url_changed,
            dom_changed,
        )

    return VerifyResult(
        changed=changed,
        url_changed=url_changed,
        dom_changed=dom_changed,
        observation=obs,
    )
