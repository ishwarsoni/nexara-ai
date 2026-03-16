"""Shared Pydantic models used across the Nexara backend."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


# ---------------------------------------------------------------------------
# Agent action — strict schema for Gemini responses
# ---------------------------------------------------------------------------

class AgentAction(BaseModel):
    """A single action produced by the Gemini planner.

    Validated with Pydantic so that malformed model output is rejected
    before it reaches the executor.
    """

    action: Literal["CLICK", "TYPE", "SCROLL", "EXTRACT", "DONE"] = Field(
        ..., description="The action type to perform."
    )
    element_id: int = Field(
        default=0,
        ge=0,
        description="The data-agent-id of the target element (0 for SCROLL/DONE).",
    )
    text: str | None = Field(
        default=None,
        description="Text payload — value for TYPE, direction for SCROLL, summary for DONE.",
    )
    reason: str = Field(
        default="",
        description="Visual grounding explanation from Gemini (logging only).",
    )


# ---------------------------------------------------------------------------
# Action memory record
# ---------------------------------------------------------------------------

class ActionRecord(BaseModel):
    """A single entry in the successful/failed action memory lists."""

    action: str
    element: str
    result: Literal["SUCCESS", "FAILED"]


# ---------------------------------------------------------------------------
# Step execution timeline
# ---------------------------------------------------------------------------

class StepTimeline(BaseModel):
    """Wall-clock timings for each phase of a single agent step."""

    observe_ms: float = 0.0
    plan_ms: float = 0.0
    reflect_ms: float = 0.0
    act_ms: float = 0.0
    verify_ms: float = 0.0
    total_ms: float = 0.0


# ---------------------------------------------------------------------------
# Observation snapshot
# ---------------------------------------------------------------------------

class Observation(BaseModel):
    """Snapshot of the current page state returned by the browser layer."""

    screenshot: bytes
    dom: str
    url: str

    model_config = {"arbitrary_types_allowed": True}


# ---------------------------------------------------------------------------
# API request / response schemas
# ---------------------------------------------------------------------------

class StartTaskRequest(BaseModel):
    """Request body for ``POST /start_task``."""

    url: str = Field(..., min_length=1, description="Target page URL.")
    goal: str = Field(..., min_length=1, description="Natural-language goal for the agent.")


class StartTaskResponse(BaseModel):
    """Response for ``POST /start_task``."""

    task_id: str
    status: str


class StepResponse(BaseModel):
    """Response for ``POST /next_step`` and ``POST /run_all``."""

    task_id: str
    status: str
    step: int
    done: bool
    summary: str
    records_collected: int
    action: dict[str, Any] | None = None
    changed: bool | None = None
    detail: str | None = None
    timeline: dict[str, float] | None = None
    reflection: str | None = None
    reflection_confidence: str | None = None
    explanation: str | None = None
    screenshot_base64: str | None = None


class TaskState(BaseModel):
    """Persistent task state stored by the task store."""

    task_id: str
    goal: str
    url: str
    step: int
    done: bool
    status: str
    summary: str
    records_collected: int
    step_history: list[dict[str, Any]] = Field(default_factory=list)
    executed_actions: list[AgentAction] = Field(default_factory=list)
    successful_actions: list[dict[str, Any]] = Field(default_factory=list)
    failed_actions: list[dict[str, Any]] = Field(default_factory=list)
    last_timeline: dict[str, float] | None = None
    replay_actions: list[AgentAction] | None = None


class ResultsResponse(BaseModel):
    """Response for ``GET /results`` (JSON mode)."""

    task_id: str
    records: list[dict[str, Any]]
    count: int
