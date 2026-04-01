"""Nexara — FastAPI backend entry-point.

Provides the REST API that drives the AI agent loop and serves the
frontend control panel."""

from __future__ import annotations

import pathlib
import uuid
from contextlib import asynccontextmanager
from typing import Any, AsyncIterator

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse, Response
from fastapi.staticfiles import StaticFiles

from .agent.controller import AgentController
from .ai.gemini_client import MODEL_NAME, optimize_goal_text
from .browser import playwright_controller as browser
from .extraction.data_pipeline import rows_to_csv, rows_to_json, rows_to_pdf
from .logger import get_logger, setup_logging
from .schemas import ResultsResponse, StartTaskRequest, StartTaskResponse, StepResponse

# ---------------------------------------------------------------------------
# Logging — initialised once at import time
# ---------------------------------------------------------------------------
setup_logging()
logger = get_logger("api")

# ---------------------------------------------------------------------------
# Application state
# ---------------------------------------------------------------------------
_agents: dict[str, AgentController] = {}


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    """Startup / shutdown hooks."""
    logger.info("Gemini API key authentication enabled")
    logger.info("Gemini model configured: %s", MODEL_NAME)
    logger.info("Nexara backend ready")
    yield
    await browser.close()
    logger.info("Shutdown complete")


# ---------------------------------------------------------------------------
# FastAPI app
# ---------------------------------------------------------------------------
app = FastAPI(
    title="Nexara",
    description="Autonomous AI web intelligence agent powered by Gemini",
    version="0.6.0",
    lifespan=lifespan,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

# Serve the frontend SPA
_FRONTEND_DIR = pathlib.Path(__file__).resolve().parent.parent / "frontend"
if _FRONTEND_DIR.is_dir():
    app.mount("/ui", StaticFiles(directory=str(_FRONTEND_DIR), html=True), name="ui")


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@app.get("/")
async def root() -> dict[str, Any]:
    """Root endpoint describing service status and available routes."""
    return {
        "service": "Nexara Agent",
        "status": "running",
        "endpoints": [
            "/health",
            "/start_task",
            "/next_step",
            "/run_all",
            "/results",
        ],
    }

@app.post("/start_task", response_model=StartTaskResponse)
async def start_task(req: StartTaskRequest) -> StartTaskResponse:
    """Create a new automation task.

    The agent does **not** execute any step here — call ``/next_step``
    or ``/run_all`` to begin execution.
    """
    task_id = uuid.uuid4().hex[:12]
    optimized_goal = optimize_goal_text(req.goal, req.url)
    controller = AgentController(
        task_id=task_id,
        goal=optimized_goal,
        url=req.url,
    )
    _agents[task_id] = controller
    logger.info("Task %s created: %s → raw=%s | optimized=%s", task_id, req.url, req.goal, optimized_goal)
    return StartTaskResponse(task_id=task_id, status="created")


@app.post("/next_step", response_model=StepResponse)
async def next_step(task_id: str = Query(...)) -> StepResponse:
    """Execute one step of the agent loop."""
    controller = _agents.get(task_id)
    if not controller:
        raise HTTPException(status_code=404, detail="Task not found")
    result = await controller.run_step()
    return StepResponse(**result)


@app.post("/run_all", response_model=StepResponse)
async def run_all(task_id: str = Query(...)) -> StepResponse:
    """Run the full agent loop until DONE, ABORTED, or max steps."""
    controller = _agents.get(task_id)
    if not controller:
        raise HTTPException(status_code=404, detail="Task not found")
    result = await controller.run_all()
    return StepResponse(**result)


@app.post("/replay_task", response_model=StepResponse)
async def replay_task(task_id: str = Query(...)) -> StepResponse:
    """Replay a previously successful task deterministically."""
    controller = _agents.get(task_id)
    if not controller:
        raise HTTPException(status_code=404, detail="Task not found")

    if not controller.enable_replay_mode():
        raise HTTPException(status_code=400, detail="No replay actions found for task")

    result = await controller.replay_all()
    return StepResponse(**result)


@app.get("/results")
async def get_results(
    task_id: str = Query(...),
    fmt: str = Query("json", pattern="^(json|csv|pdf)$"),
) -> Any:
    """Return extracted data as JSON or CSV.

    Query parameters
    ----------------
    task_id : str
    fmt : ``"json"`` (default), ``"csv"``, or ``"pdf"``
    """
    controller = _agents.get(task_id)
    if not controller:
        raise HTTPException(status_code=404, detail="Task not found")

    rows = controller.result_rows()
    if not rows:
        if fmt == "csv":
            return PlainTextResponse("", media_type="text/csv")

        if fmt == "pdf":
            pdf_bytes = rows_to_pdf([])
            return Response(
                content=pdf_bytes,
                media_type="application/pdf",
                headers={"Content-Disposition": f"attachment; filename={task_id}.pdf"},
            )

        return JSONResponse(
            ResultsResponse(task_id=task_id, records=[], count=0).model_dump()
        )

    if fmt == "csv":
        csv_text = rows_to_csv(rows)
        return PlainTextResponse(csv_text, media_type="text/csv")

    if fmt == "pdf":
        pdf_bytes = rows_to_pdf(rows)
        return Response(
            content=pdf_bytes,
            media_type="application/pdf",
            headers={"Content-Disposition": f"attachment; filename={task_id}.pdf"},
        )

    records = rows_to_json(rows)
    return JSONResponse(
        ResultsResponse(task_id=task_id, records=records, count=len(records)).model_dump()
    )


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness probe for the backend service."""
    return {"status": "ok"}
