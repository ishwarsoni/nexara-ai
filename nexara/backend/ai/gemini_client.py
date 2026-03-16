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

try:
    import google.auth
    from google.auth.transport.requests import Request as GoogleAuthRequest
    _HAS_GOOGLE_AUTH = True
except Exception:  # pragma: no cover - optional dependency fallback
    google = None  # type: ignore[assignment]
    GoogleAuthRequest = None  # type: ignore[assignment]
    _HAS_GOOGLE_AUTH = False

from pydantic import ValidationError

from ..logger import StepTimer, get_logger
from ..schemas import AgentAction
from .prompts import SYSTEM_PROMPT, build_user_prompt

logger = get_logger("ai.gemini")

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
class GeminiConfigError(RuntimeError):
    """Raised when Gemini API key configuration is invalid."""


MODEL_NAME = "gemini-1.5-flash"
API_KEY = os.getenv("GEMINI_API_KEY")
USE_VERTEX_AI = os.getenv("USE_VERTEX_AI", "true").strip().lower() in {"1", "true", "yes", "on"}
VERTEX_PROJECT = (
    os.getenv("VERTEX_AI_PROJECT")
    or os.getenv("GOOGLE_CLOUD_PROJECT")
    or os.getenv("GCP_PROJECT_ID")
)
VERTEX_LOCATION = os.getenv("VERTEX_AI_LOCATION", "us-central1")
_MODEL_FALLBACKS: list[str] = [
    "gemini-2.0-flash",
    "gemini-flash-latest",
]
_active_model_name = MODEL_NAME
_vertex_credentials = None

if not API_KEY and not (USE_VERTEX_AI and _HAS_GOOGLE_AUTH):
    raise GeminiConfigError(
        "Missing Gemini configuration. Set GEMINI_API_KEY or enable Vertex AI with google-auth and project settings."
    )

# Regex to strip markdown code fences from Gemini output
_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?", re.MULTILINE)
_FENCE_END_RE = re.compile(r"\n?```\s*$", re.MULTILINE)


# ---------------------------------------------------------------------------
# Exceptions
# ---------------------------------------------------------------------------

logger.info("Gemini API key authentication enabled")
logger.info("Gemini model configured: %s", MODEL_NAME)
if USE_VERTEX_AI and _HAS_GOOGLE_AUTH:
    logger.info("Vertex AI mode enabled (project=%s, location=%s)", VERTEX_PROJECT or "auto", VERTEX_LOCATION)
elif USE_VERTEX_AI and not _HAS_GOOGLE_AUTH:
    logger.warning("USE_VERTEX_AI is enabled but google-auth is unavailable; falling back to API key mode")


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


def _generate_content_url(model_name: str) -> str:
    return (
        "https://generativelanguage.googleapis.com/v1beta/models/"
        f"{model_name}:generateContent"
    )


def _generate_vertex_url(model_name: str, project: str) -> str:
    return (
        f"https://{VERTEX_LOCATION}-aiplatform.googleapis.com/v1/"
        f"projects/{project}/locations/{VERTEX_LOCATION}/"
        f"publishers/google/models/{model_name}:generateContent"
    )


def _get_vertex_access_token() -> tuple[str, str]:
    """Return (access_token, project_id) for Vertex API calls via ADC."""
    global _vertex_credentials, VERTEX_PROJECT

    if not _HAS_GOOGLE_AUTH:
        raise ValueError("google-auth is not installed; cannot use Vertex AI auth")

    if _vertex_credentials is None:
        scopes = ["https://www.googleapis.com/auth/cloud-platform"]
        credentials, default_project = google.auth.default(scopes=scopes)
        _vertex_credentials = credentials
        if not VERTEX_PROJECT:
            VERTEX_PROJECT = default_project

    if not VERTEX_PROJECT:
        raise ValueError("Missing Vertex project id (set VERTEX_AI_PROJECT or GOOGLE_CLOUD_PROJECT)")

    if not _vertex_credentials.valid or _vertex_credentials.expired:
        _vertex_credentials.refresh(GoogleAuthRequest())

    token = _vertex_credentials.token
    if not token:
        raise ValueError("Failed to acquire Vertex AI access token")
    return token, VERTEX_PROJECT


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


def _call_vertex_ai(model_name: str, body: bytes) -> str:
    """Call the Vertex AI Gemini endpoint (ADC bearer token auth)."""
    token, project = _get_vertex_access_token()
    url = _generate_vertex_url(model_name, project)
    req = urllib.request.Request(
        url=url,
        data=body,
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {token}",
        },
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

    providers: list[str] = []
    if USE_VERTEX_AI and _HAS_GOOGLE_AUTH:
        providers.append("vertex")
    if API_KEY:
        providers.append("api_key")

    if not providers:
        raise ValueError("No Gemini provider available: configure Vertex AI auth or GEMINI_API_KEY")

    for provider in providers:
        for model_name in _model_candidates():
            try:
                raw = (
                    _call_vertex_ai(model_name, body)
                    if provider == "vertex"
                    else _call_generative_language(model_name, body)
                )
            except urllib.error.HTTPError as exc:
                details = exc.read().decode("utf-8", errors="replace")
                last_error = f"Gemini request failed [{provider}] HTTP {exc.code}: {details}"
                if exc.code == 404:
                    logger.warning("Gemini model unavailable on %s: %s; trying fallback", provider, model_name)
                    continue
                if exc.code in (401, 403) and provider == "vertex" and API_KEY:
                    logger.warning("Vertex auth failed; falling back to API key provider")
                    break
                raise ValueError(last_error) from exc
            except urllib.error.URLError as exc:
                last_error = f"Gemini request failed [{provider}]: {exc.reason}"
                if provider == "vertex" and API_KEY:
                    logger.warning("Vertex network/auth issue; falling back to API key provider")
                    break
                raise ValueError(last_error) from exc
            except Exception as exc:
                last_error = f"Gemini request failed [{provider}]: {exc}"
                if provider == "vertex" and API_KEY:
                    logger.warning("Vertex provider unavailable; falling back to API key provider")
                    break
                raise

            if _active_model_name != model_name:
                _active_model_name = model_name
                logger.info("Gemini model in use: %s (provider=%s)", _active_model_name, provider)
            return raw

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
