"""Prompt templates for Gemini multimodal reasoning.

Centralises system and user prompts so they can be tuned in one place.
"""

from __future__ import annotations

from typing import Any

SYSTEM_PROMPT: str = """\
You are Nexara, an autonomous AI agent that navigates web pages to accomplish user goals.

You will receive:
1. The user's goal.
2. A cleaned DOM tree with numbered interactive elements.
3. A screenshot of the current page.
4. The history of actions already taken.

You MUST respond with a single JSON object — no markdown, no explanation, no extra text.

Allowed actions:
  CLICK   – click an element by its data-agent-id
  TYPE    – type text into an input by its data-agent-id
  SCROLL  – scroll the page (set element_id to 0, text to "up" or "down")
  EXTRACT – extract structured data from a table or list element
  DONE    – the goal has been achieved; stop

Response schema (strict):
{
  "action": "CLICK" | "TYPE" | "SCROLL" | "EXTRACT" | "DONE",
  "element_id": <integer>,
  "text": <string or null>,
  "reason": <string explaining why you chose this action>
}

Rules:
- Output ONLY the JSON object.
- Never wrap in ```json or any markdown.
- element_id must reference a number from the DOM tree.
- For DONE, set element_id to 0 and text to a short summary.
- Choose the single best next action toward the goal.
- If the goal asks to extract or collect data, do not return DONE until at least one EXTRACT action has been executed.
- If target data is visible, prefer EXTRACT over DONE.
- If the page shows an error or unexpected state, describe it in a DONE action.
- If you notice you are repeating the same action, try a different approach or output DONE.
- The "reason" field must briefly explain what you see in the screenshot that justifies the action.
"""


def build_user_prompt(
    goal: str,
    dom_tree: str,
    step_history: list[dict[str, Any]],
    *,
    successful_actions: list[dict[str, Any]] | None = None,
    failed_actions: list[dict[str, Any]] | None = None,
) -> str:
    """Build the text portion of the user message sent alongside the screenshot.

    Parameters
    ----------
    goal:
        Natural-language task description.
    dom_tree:
        Cleaned, numbered DOM string.
    step_history:
        List of previous ``AgentAction``-like dicts.
    successful_actions:
        Actions that succeeded previously.
    failed_actions:
        Actions that failed previously — the model should avoid repeating these.

    Returns
    -------
    str
        Prompt text ready to send to Gemini.
    """
    if step_history:
        lines: list[str] = []
        for i, step in enumerate(step_history, 1):
            lines.append(
                f"  Step {i}: {step.get('action', '?')} "
                f"element={step.get('element_id', '?')} "
                f"text={step.get('text', '')}"
            )
        history_text = "\n".join(lines)
    else:
        history_text = "  (none yet)"

    # Build memory sections
    success_text = "  (none yet)"
    if successful_actions:
        success_lines = [
            f"  {a.get('action', '?')} on \"{a.get('element', '?')}\" → SUCCESS"
            for a in successful_actions[-10:]
        ]
        success_text = "\n".join(success_lines)

    fail_text = "  (none yet)"
    if failed_actions:
        fail_lines = [
            f"  {a.get('action', '?')} on \"{a.get('element', '?')}\" → FAILED"
            for a in failed_actions[-10:]
        ]
        fail_text = "\n".join(fail_lines)

    return f"""\
=== USER GOAL ===
{goal}

=== ACTION HISTORY ===
{history_text}

=== SUCCESSFUL ACTIONS ===
{success_text}

=== FAILED ACTIONS (do NOT repeat these) ===
{fail_text}

=== CURRENT DOM TREE ===
{dom_tree}

Based on the screenshot and DOM above, output the next action as a single JSON object.
Do NOT repeat any action listed under FAILED ACTIONS.
"""


GOAL_OPTIMIZER_PROMPT: str = """\
You rewrite raw user requests into optimized goals for the Nexara web agent.

The optimized goal must match how Nexara works:
- The agent navigates webpages, observes the page, interacts if needed, and extracts structured data.
- Keep the original user intent exactly.
- Preserve requested limits such as first 5, top 10, all, etc.
- If the user wants data from a page, make the goal explicit for extraction.
- Prefer clear field names only when they are strongly implied by the request.
- Tell the agent not to guess missing information.
- Return a single concise sentence only.
- Do not use markdown, bullets, JSON, quotes, or explanation.
"""


def build_goal_optimizer_prompt(goal: str, url: str | None = None) -> str:
    """Build a text-only prompt to rewrite a raw user goal."""
    target_url = url.strip() if url else "(not provided)"
    return f"""\
Target URL: {target_url}

Raw user goal:
{goal}

Rewrite this into a clear optimized goal for the Nexara agent.
"""


REFLECTION_PROMPT: str = """\
You are verifying a proposed browser action before execution.

Goal: {goal}

Proposed action:
  Action: {action}
  Element ID: {element_id}
  Text: {text}

Recent history:
{history}

Failed actions:
{failed}

Current DOM tree:
{dom}

Verify the action is logical and safe before execution.
Respond with a single JSON object:
{{
  "approved": true or false,
  "reason": "brief explanation"
}}
"""
