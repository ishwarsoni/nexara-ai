"""Gemini REST API client for multimodal reasoning.

Uses direct Generative Language REST calls with an API key from
``GEMINI_API_KEY`` to return a validated ``AgentAction``.
"""

from __future__ import annotations

import json
import os
import re
import urllib.error
import urllib.request
from base64 import b64encode
from typing import Any

from pydantic import ValidationError

from ..logger import StepTimer, get_logger
from ..schemas import AgentAction
from .prompts import GOAL_OPTIMIZER_PROMPT, SYSTEM_PROMPT, build_goal_optimizer_prompt, build_user_prompt

logger = get_logger("ai.gemini")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
class GeminiConfigError(RuntimeError):
    """Raised when Gemini API key configuration is invalid."""


MODEL_NAME = "gemini-3.1-pro-preview"
API_KEY = os.getenv("GEMINI_API_KEY")
_MODEL_FALLBACKS: list[str] = [
    "gemini-2.0-flash",
    "gemini-flash-latest",
]
_active_model_name = MODEL_NAME

if not API_KEY:
    raise GeminiConfigError("Missing Gemini configuration. Set GEMINI_API_KEY.")

# Regex to strip markdown code fences from Gemini output
_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?", re.MULTILINE)
_FENCE_END_RE = re.compile(r"\n?```\s*$", re.MULTILINE)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

logger.info("Gemini API key authentication enabled")
logger.info("Gemini model configured: %s", MODEL_NAME)


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _build_request_payload(prompt_text: str, screenshot_png: bytes) -> dict[str, Any]:
    """Build the REST payload for multimodal Gemini generation."""
    image_b64 = b64encode(screenshot_png).decode("ascii")
    return {
        "system_instruction": {
            "parts": [
                {"text": SYSTEM_PROMPT},
            ]
        },
        "contents": [
            {
                "parts": [
                    {
                        "inline_data": {
                            "mime_type": "image/jpeg",
                            "data": image_b64,
                        }
                    },
                    {"text": prompt_text},
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.0,
            "maxOutputTokens": 1024,
            "response_mime_type": "application/json",
        },
    }


def _build_text_request_payload(system_text: str, prompt_text: str) -> dict[str, Any]:
    """Build a text-only Gemini request payload."""
    return {
        "system_instruction": {
            "parts": [
                {"text": system_text},
            ]
        },
        "contents": [
            {
                "parts": [
                    {"text": prompt_text},
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "maxOutputTokens": 256,
            "response_mime_type": "text/plain",
        },
    }


def _generate_content_url(model_name: str) -> str:
    return (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model_name}:generateContent"
    )


def _extract_text_output(resp_data: dict[str, Any]) -> str:
    """Extract generated text from Gemini/Vertex response payload."""
    candidates = resp_data.get("candidates") or []
    if not candidates:
        raise ValueError(f"Gemini returned no candidates: {resp_data!r}")

    parts = candidates[0].get("content", {}).get("parts", [])
    text_chunks = [part.get("text", "") for part in parts if part.get("text")]
    raw = "\n".join(text_chunks).strip()
    if not raw:
        raise ValueError(f"Gemini returned empty text output: {resp_data!r}")
    return raw


def _call_generative_language(model_name: str, body: bytes) -> str:
    """Call the Gemini Generative Language endpoint (API key auth)."""
    if not API_KEY:
        raise ValueError("GEMINI_API_KEY is not configured")
    url = f"{_generate_content_url(model_name)}?key={API_KEY}"
    req = urllib.request.Request(
        url=url,
        data=body,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        resp_data = json.loads(resp.read().decode("utf-8"))
    return _extract_text_output(resp_data)


def _model_candidates() -> list[str]:
    candidates = [_active_model_name, MODEL_NAME, *_MODEL_FALLBACKS]
    deduped: list[str] = []
    for name in candidates:
        if name not in deduped:
            deduped.append(name)
    return deduped


def _request_gemini(prompt_text: str, screenshot_png: bytes) -> str:
    """Execute one REST call and return generated text."""
    payload = _build_request_payload(prompt_text, screenshot_png)
    body = json.dumps(payload).encode("utf-8")
    last_error: str | None = None
    global _active_model_name

    for model_name in _model_candidates():
        try:
            raw = _call_generative_language(model_name, body)
        except urllib.error.HTTPError as exc:
            details = exc.read().decode("utf-8", errors="replace")
            last_error = f"Gemini request failed HTTP {exc.code}: {details}"
            if exc.code == 404:
                logger.warning("Gemini model unavailable: %s; trying fallback", model_name)
                continue
            raise ValueError(last_error) from exc
        except urllib.error.URLError as exc:
            last_error = f"Gemini request failed: {exc.reason}"
            raise ValueError(last_error) from exc
        except Exception as exc:
            last_error = f"Gemini request failed: {exc}"
            raise

        if _active_model_name != model_name:
            _active_model_name = model_name
            logger.info("Gemini model in use: %s", _active_model_name)
        return raw

    raise ValueError(last_error or "No compatible Gemini model available")


def _request_text_completion(system_text: str, prompt_text: str) -> str:
    """Execute a text-only Gemini request and return plain text."""
    body = json.dumps(_build_text_request_payload(system_text, prompt_text)).encode("utf-8")
    last_error: str | None = None
    global _active_model_name

    for model_name in _model_candidates():
        try:
            raw = _call_generative_language(model_name, body)
        except urllib.error.HTTPError as exc:
            details = exc.read().decode("utf-8", errors="replace")
            last_error = f"Gemini request failed HTTP {exc.code}: {details}"
            if exc.code == 404:
                logger.warning("Gemini model unavailable: %s; trying fallback", model_name)
                continue
            raise ValueError(last_error) from exc
        except urllib.error.URLError as exc:
            last_error = f"Gemini request failed: {exc.reason}"
            raise ValueError(last_error) from exc
        except Exception as exc:
            last_error = f"Gemini request failed: {exc}"
            raise

        if _active_model_name != model_name:
            _active_model_name = model_name
            logger.info("Gemini model in use: %s", _active_model_name)
        return _strip_fences(raw)

    raise ValueError(last_error or "No compatible Gemini model available")


def _strip_fences(text: str) -> str:
    """Remove markdown code fences that Gemini sometimes adds despite instructions."""
    text = _FENCE_RE.sub("", text)
    text = _FENCE_END_RE.sub("", text)
    return text.strip()


def _parse_response(raw: str) -> AgentAction:
    """Parse raw Gemini text into a validated ``AgentAction``."""
    cleaned = _strip_fences(raw)
    try:
        data = json.loads(cleaned)
    except json.JSONDecodeError as exc:
        # Fallback for occasionally truncated JSON responses.
        action_match = re.search(r'"action"\s*:\s*"([A-Za-z_]+)"', cleaned)
        element_match = re.search(r'"element_id"\s*:\s*(-?\d+)', cleaned)
        if action_match:
            data = {
                "action": action_match.group(1).upper(),
                "element_id": int(element_match.group(1)) if element_match else 0,
                "text": None,
                "reason": "Recovered from partial Gemini JSON output",
            }
        else:
            raise ValueError(f"Gemini returned non-JSON output: {cleaned!r}") from exc

    # Normalise action to uppercase
    if isinstance(data.get("action"), str):
        data["action"] = data["action"].upper()

    return AgentAction.model_validate(data)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def plan_next_action(
    goal: str,
    dom_tree: str,
    screenshot_png: bytes,
    step_history: list[dict[str, Any]],
    *,
    successful_actions: list[dict[str, Any]] | None = None,
    failed_actions: list[dict[str, Any]] | None = None,
    _retry: bool = True,
) -> AgentAction:
    """Ask Gemini for the next action given the current page state.

    Parameters
    ----------
    goal:
        Natural-language description of the task.
    dom_tree:
        Cleaned DOM string with numbered interactive elements.
    screenshot_png:
        Raw PNG bytes of the current viewport.
    step_history:
        List of previous action dicts for context.
    _retry:
        Internal flag — if ``True``, one automatic retry is attempted
        when the response cannot be parsed.

    Returns
    -------
    AgentAction
        Validated action model.

    Raises
    ------
    ValueError
        If the response is invalid after retries.
    """
    user_text = build_user_prompt(
        goal, dom_tree, step_history,
        successful_actions=successful_actions,
        failed_actions=failed_actions,
    )

    with StepTimer() as timer:
        raw = _request_gemini(user_text, screenshot_png)

    logger.info("Gemini responded in %.0f ms (%d chars)", timer.elapsed_ms, len(raw))
    logger.debug("Gemini raw: %s", raw)

    try:
        return _parse_response(raw)
    except (ValueError, ValidationError) as exc:
        if _retry:
            logger.warning("First Gemini parse failed (%s), retrying once…", exc)
            return plan_next_action(
                goal, dom_tree, screenshot_png, step_history,
                successful_actions=successful_actions,
                failed_actions=failed_actions,
                _retry=False,
            )
        logger.error("Gemini response invalid after retry: %s", raw)
        raise ValueError(f"Invalid Gemini output after retry: {raw!r}") from exc


def _heuristic_optimize_goal(goal: str) -> str:
    """Fallback goal rewrite when model-based optimization is unavailable."""
    cleaned = re.sub(r"\s+", " ", goal).strip().rstrip(".")
    if not cleaned:
        return "Extract the requested information from this page as structured data and do not guess missing details."
    if re.search(r"\b(extract|scrape|collect|find|get|list)\b", cleaned, re.IGNORECASE):
        return cleaned + ". Return structured results only and do not guess missing information."
    return (
        f"Extract the information needed to satisfy this request: {cleaned}. "
        "Return structured results only and do not guess missing information."
    )


def optimize_goal_text(goal: str, url: str | None = None) -> str:
    """Rewrite a raw goal into a clearer instruction for the Nexara agent."""
    prompt_text = build_goal_optimizer_prompt(goal, url)
    try:
        with StepTimer() as timer:
            optimized = _request_text_completion(GOAL_OPTIMIZER_PROMPT, prompt_text).strip()
        logger.info("Goal optimized in %.0f ms", timer.elapsed_ms)
        return optimized or _heuristic_optimize_goal(goal)
    except Exception as exc:
        logger.warning("Goal optimization failed, using heuristic fallback: %s", exc)
        return _heuristic_optimize_goal(goal)
