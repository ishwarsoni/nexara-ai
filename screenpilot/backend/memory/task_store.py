"""In-memory task store for Nexara state persistence.

Replaces the Firestore backend with a plain Python dictionary so the
project runs fully locally with no external dependencies.

The public API is intentionally minimal and synchronous — the calling
code (controller.py) wraps it where needed.  Swapping this module for
a database-backed implementation in the future only requires matching
the four public functions below.
"""

from __future__ import annotations

from typing import Any

# Central store: task_id → state dict
_tasks: dict[str, dict[str, Any]] = {}


def create_task(task_id: str, goal: str, url: str) -> dict[str, Any]:
    """Initialise a new task entry and return it.

    Parameters
    ----------
    task_id:
        Unique task identifier.
    goal:
        The automation goal supplied by the user.
    url:
        The starting URL for the task.
    """
    state: dict[str, Any] = {
        "task_id": task_id,
        "goal": goal,
        "url": url,
        "step": 0,
        "done": False,
        "status": "created",
        "summary": "",
        "records_collected": 0,
        "step_history": [],
        "executed_actions": [],
        "successful_actions": [],
        "failed_actions": [],
        "last_timeline": None,
        "replay_actions": None,
    }
    _tasks[task_id] = state
    return state


def get_task(task_id: str) -> dict[str, Any] | None:
    """Return the state dict for *task_id*, or ``None`` if not found."""
    return _tasks.get(task_id)


def update_task(task_id: str, state: dict[str, Any]) -> None:
    """Merge *state* into the existing task entry.

    Creates the entry if it does not exist yet.
    """
    if task_id in _tasks:
        _tasks[task_id].update(state)
    else:
        _tasks[task_id] = state


def append_step(task_id: str, step_data: dict[str, Any]) -> None:
    """Append *step_data* to the ``step_history`` list of an existing task.

    No-op if the task does not exist.
    """
    task = _tasks.get(task_id)
    if task is not None:
        task.setdefault("step_history", []).append(step_data)
