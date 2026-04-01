"""Agent controller — orchestrates the Observe → Plan → Reflect → Validate → Act → Verify loop.

Implements the core agent safety constraints:

* Maximum 50 steps
* Maximum 3 retries per action
* Abort on empty / unknown URL
* Abort if DOM observation fails twice consecutively
* Detect infinite loops (same action repeated 3 times in a row)
* Pre-execution action validation with replanning
* Per-step execution timeline tracking
* Successful/failed action memory fed back to the planner
"""

from __future__ import annotations

import base64
import hashlib
import re
from typing import Any

from ..ai.gemini_client import GeminiConfigError
from ..browser import playwright_controller as browser
from ..extraction.data_pipeline import rows_to_json
from ..logger import StepTimer, get_logger
from ..memory import task_store
from ..schemas import AgentAction, Observation, StepTimeline
from .action_validator import validate_action
from .explanation import explain_action
from .planner import plan
from .reflection import reflect_on_plan
from .verifier import MAX_RETRIES, VerifyResult, verify

logger = get_logger("agent.controller")

# ---------------------------------------------------------------------------
# Safety limits
# ---------------------------------------------------------------------------
MAX_STEPS: int = 20
MAX_OBSERVE_FAILURES: int = 2
LOOP_DETECTION_WINDOW: int = 3
MAX_REPLAN_ATTEMPTS: int = 2
MAX_SCROLL_ATTEMPTS: int = 3
NO_RELEVANT_DATA_MSG = "No relevant data found on this page for the given goal."
REQUESTED_INFO_NOT_FOUND_MSG = "Requested information does not exist on this website."


class AgentController:
    """Stateful controller for a single automation task.

    Each controller instance tracks one task from creation to DONE / ABORTED.
    """

    def __init__(
        self,
        task_id: str,
        goal: str,
        url: str,
    ) -> None:
        self.task_id: str = task_id
        self.goal: str = goal
        self.start_url: str = url
        task_store.create_task(task_id, goal, url)

        self.step: int = 0
        self.step_history: list[dict[str, Any]] = []
        self.extracted_data: list[list[str]] = []
        self.done: bool = False
        self.summary: str = ""
        self._consecutive_observe_failures: int = 0
        self._scroll_attempts: int = 0

        # v0.3 — action memory
        self.successful_actions: list[dict[str, Any]] = []
        self.failed_actions: list[dict[str, Any]] = []

        # v0.3 — per-step timeline
        self.last_timeline: StepTimeline | None = None

        # Replay-mode state
        self.executed_actions: list[dict[str, Any]] = []
        self.replay_actions: list[AgentAction] | None = None
        self.replay_index: int = 0
        self.deterministic_mode: bool = False

        # Latest screenshot for UI live view
        self._last_screenshot_b64: str | None = None

        # DOM plan cache — skip Gemini call when page hasn't changed between steps
        self._last_plan_dom_hash: str | None = None
        self._last_plan_action: AgentAction | None = None
        self._stale_recovery_step: int | None = None
        self._stale_recovery_attempts: int = 0

    # ------------------------------------------------------------------
    # Single-step execution (``POST /next_step``)
    # ------------------------------------------------------------------

    async def run_step(self) -> dict[str, Any]:
        """Execute one iteration of the agent loop.

        Returns
        -------
        dict
            Status dict suitable for the API ``StepResponse``.
        """
        if self.deterministic_mode:
            return await self.run_replay_step()

        if self.done:
            return self._status("done")

        if self.step >= MAX_STEPS:
            if self._goal_requires_extraction() and self.extracted_data:
                self.done = True
                self.summary = f"Extraction completed with {self.result_count()} rows."
                await self._persist()
                return self._status("done")
            if self._goal_requires_extraction() and not self.extracted_data:
                return await self._finalize_extraction_or_no_data("Reached step limit; running final extraction attempt.")
            return self._abort("Reached maximum step limit.")

        timeline = StepTimeline()

        if self._stale_recovery_step != self.step:
            self._stale_recovery_step = self.step
            self._stale_recovery_attempts = 0

        # 1. OBSERVE ---------------------------------------------------
        url = self.start_url if self.step == 0 else None
        last_eid = self.step_history[-1].get("element_id") if self.step_history else None
        logger.info("OBSERVE start step=%d", self.step)
        with StepTimer() as obs_timer:
            try:
                obs: Observation = await browser.observe(
                    url=url, goal=self.goal, last_element_id=last_eid,
                )
                self._consecutive_observe_failures = 0
            except Exception as exc:
                self._consecutive_observe_failures += 1
                logger.error("Observation failed (%d/%d): %s",
                             self._consecutive_observe_failures,
                             MAX_OBSERVE_FAILURES, exc)
                if self._consecutive_observe_failures >= MAX_OBSERVE_FAILURES:
                    return self._abort(f"Observation failed {MAX_OBSERVE_FAILURES} times consecutively.")
                return self._status("error", detail=f"Observation error: {exc}")
        timeline.observe_ms = obs_timer.elapsed_ms
        logger.info("OBSERVE end step=%d elapsed=%.0fms", self.step, timeline.observe_ms)

        # Safety: abort on empty URL
        if not obs.url or obs.url == "about:blank":
            return self._abort(f"Page URL is empty or about:blank: {obs.url!r}")

        dom = obs.dom
        screenshot = obs.screenshot
        current_url = obs.url

        # Encode screenshot for the Live Agent View
        self._last_screenshot_b64 = base64.b64encode(screenshot).decode("ascii")

        # Truncated DOM for AI calls — caps token count and reduces latency
        dom_for_ai = dom[:2000]

        if self._should_stop_scrolling(dom):
            no_data_msg = (
                REQUESTED_INFO_NOT_FOUND_MSG
                if self._goal_requests_recruiter_names()
                else NO_RELEVANT_DATA_MSG
            )
            logger.info(no_data_msg)
            self.done = True
            self.summary = no_data_msg
            done_action = AgentAction(
                action="DONE",
                element_id=0,
                text=no_data_msg,
                reason="Scroll attempts exceeded with no relevant DOM matches",
            )
            self.step_history.append(done_action.model_dump())
            self.executed_actions.append(done_action.model_dump())
            timeline.total_ms = round(timeline.observe_ms, 1)
            self.last_timeline = timeline
            await self._persist()
            return self._status(
                "done",
                action=done_action.model_dump(),
                changed=False,
                timeline=timeline.model_dump(),
                reflection="No relevant data stop condition triggered",
                reflection_confidence="high",
                explanation=no_data_msg,
                screenshot_base64=self._last_screenshot_b64,
            )

        # 2. PLAN (with validation + replan) ---------------------------
        action: AgentAction | None = None
        _dom_hash = hashlib.md5(dom_for_ai.encode()).hexdigest()
        logger.info("PLAN start step=%d dom_hash=%s", self.step, _dom_hash)
        with StepTimer() as plan_timer:
            for replan_attempt in range(MAX_REPLAN_ATTEMPTS + 1):
                # Cache hit — reuse previous plan when DOM is identical
                if replan_attempt == 0 and _dom_hash == self._last_plan_dom_hash and self._last_plan_action is not None:
                    logger.info("PLAN step=%d DOM unchanged; reusing cached action=%s", self.step, self._last_plan_action.action)
                    action = self._last_plan_action
                    break
                try:
                    action = await plan(
                        goal=self.goal,
                        dom_tree=dom_for_ai,
                        screenshot_png=screenshot,
                        step_history=self.step_history,
                        successful_actions=self.successful_actions,
                        failed_actions=self.failed_actions,
                    )
                except GeminiConfigError as exc:
                    logger.error("Fatal model config error: %s", exc)
                    return self._abort(str(exc))
                except Exception as exc:
                    logger.exception("Planning failed at step %d", self.step)
                    return self._status("error", detail=str(exc))

                # Validate before execution
                if action.action == "DONE":
                    if self._goal_requires_extraction() and not self.extracted_data:
                        logger.warning(
                            "Planner returned DONE before extraction; forcing replan"
                        )
                        self._record_action(action, dom, success=False)
                        if replan_attempt == MAX_REPLAN_ATTEMPTS:
                            return self._status(
                                "error",
                                detail=(
                                    "Planner returned DONE before any extraction "
                                    "for an extraction goal."
                                ),
                            )
                        continue
                    break  # DONE is always valid
                vr = validate_action(action, dom)
                if vr.valid:
                    break
                logger.warning(
                    "Action invalid (attempt %d/%d): %s — replanning",
                    replan_attempt + 1, MAX_REPLAN_ATTEMPTS, vr.reason,
                )
                # Record as failed so the planner avoids it
                self._record_action(action, dom, success=False)
                if replan_attempt == MAX_REPLAN_ATTEMPTS:
                    return self._status("error", detail=f"Replanning exhausted: {vr.reason}")
            # Update plan cache after a fresh Gemini call
            if action is not None and _dom_hash != self._last_plan_dom_hash:
                self._last_plan_dom_hash = _dom_hash
                self._last_plan_action = action
        timeline.plan_ms = plan_timer.elapsed_ms
        logger.info("PLAN end step=%d elapsed=%.0fms", self.step, timeline.plan_ms)

        assert action is not None  # guaranteed by loop above

        # 3. REFLECT ---------------------------------------------------
        reflection_reason = ""
        reflection_confidence = "high"
        with StepTimer() as reflect_timer:
            reflection = reflect_on_plan(
                proposed_action=action,
                goal=self.goal,
                dom_tree=dom_for_ai,
                step_history=self.step_history,
                successful_actions=self.successful_actions,
                failed_actions=self.failed_actions,
            )
            reflection_reason = reflection.reason
            reflection_confidence = reflection.confidence

            if not reflection.approved:
                logger.warning(
                    "Reflection rejected: %s element=%d confidence=%s — %s",
                    action.action, action.element_id, reflection.confidence, reflection.reason,
                )
                if reflection.corrected_action is not None:
                    action = reflection.corrected_action
                    logger.info(
                        "Reflection corrected to: %s element=%d",
                        action.action, action.element_id,
                    )
                else:
                    # Record as failed and replan once
                    self._record_action(action, dom, success=False)
                    try:
                        action = await plan(
                            goal=self.goal,
                            dom_tree=dom_for_ai,
                            screenshot_png=screenshot,
                            step_history=self.step_history,
                            successful_actions=self.successful_actions,
                            failed_actions=self.failed_actions,
                        )
                        reflection_reason += " (replanned)"
                    except GeminiConfigError as exc:
                        logger.error("Fatal model config error during replan: %s", exc)
                        return self._abort(str(exc))
                    except Exception as exc:
                        logger.exception("Replan after reflection failed")
                        return self._status("error", detail=str(exc))
            else:
                logger.info(
                    "Reflection approved: %s element=%d confidence=%s",
                    action.action, action.element_id, reflection.confidence,
                )
        timeline.reflect_ms = reflect_timer.elapsed_ms

        # Validate final post-reflection action before explaining/executing.
        if action.action != "DONE":
            final_validation = validate_action(action, dom)
            if not final_validation.valid:
                return self._status("error", detail=f"Invalid action after reflection: {final_validation.reason}")

        element_label = self._extract_element_label(action.element_id, dom)
        explanation = explain_action(self.goal, action, element_label)

        if action.action == "DONE" and self._goal_requires_extraction() and not self.extracted_data:
            logger.warning(
                "Overriding premature DONE to EXTRACT for extraction goal"
            )
            action = AgentAction(
                action="EXTRACT",
                element_id=0,
                text=None,
                reason="Forced extraction before completion",
            )
            element_label = self._extract_element_label(action.element_id, dom)
            explanation = explain_action(self.goal, action, element_label)

        # Check for DONE
        if action.action == "DONE":
            if not self.extracted_data:
                try:
                    fallback_rows = await browser.extract_table(0)
                    if fallback_rows:
                        self.extracted_data.extend(fallback_rows)
                        logger.info(
                            "Auto-extracted %d rows before DONE (total %d)",
                            len(fallback_rows),
                            len(self.extracted_data),
                        )
                except Exception as exc:
                    logger.warning("Auto extraction before DONE failed: %s", exc)

            if self._goal_requires_extraction() and self.extracted_data:
                if not self._extraction_matches_goal():
                    self.extracted_data = []
                    self.summary = REQUESTED_INFO_NOT_FOUND_MSG
                    self.done = True
                    self.step_history.append(action.model_dump())
                    self.executed_actions.append(action.model_dump())
                    self.last_timeline = timeline
                    await self._persist()
                    return self._status(
                        "done",
                        action=action.model_dump(),
                        changed=False,
                        timeline=timeline.model_dump(),
                        reflection=reflection_reason,
                        reflection_confidence=reflection_confidence,
                        explanation=REQUESTED_INFO_NOT_FOUND_MSG,
                        screenshot_base64=self._last_screenshot_b64,
                    )

            self.done = True
            self.summary = action.text or "Task completed."
            if self.extracted_data:
                self.summary = f"Task completed with {self.result_count()} captured rows."
            self.step_history.append(action.model_dump())
            self.executed_actions.append(action.model_dump())
            self.last_timeline = timeline
            await self._persist()
            return self._status(
                "done",
                action=action.model_dump(),
                changed=True,
                timeline=timeline.model_dump(),
                reflection=reflection_reason,
                reflection_confidence=reflection_confidence,
                explanation=explanation,
                screenshot_base64=self._last_screenshot_b64,
            )

        # Safety: detect infinite loops
        if self._is_loop(action):
            return self._abort(
                "ABORTED_LOOP_DETECTED — same action repeated "
                f"{LOOP_DETECTION_WINDOW} times."
            )

        # Log reason (visual grounding)
        if action.reason:
            logger.info("Reason: %s", action.reason)

        # 3. ACT -------------------------------------------------------
        logger.info("ACT start step=%d action=%s element=%d", self.step, action.action, action.element_id)
        records_before = len(self.extracted_data)
        with StepTimer() as act_timer:
            try:
                await self._execute(action)
            except Exception as exc:
                if isinstance(exc, browser.StaleAgentElementError):
                    logger.warning(
                        "Stale target at step %d for %s element=%d: %s",
                        self.step,
                        action.action,
                        action.element_id,
                        exc,
                    )
                    self._record_action(action, dom, success=False)
                    self._last_plan_dom_hash = None
                    self._last_plan_action = None

                    if self._stale_recovery_attempts < 1:
                        self._stale_recovery_attempts += 1
                        logger.info("Retrying step %d after stale-target recovery", self.step)
                        return await self.run_step()

                    return self._status(
                        "error",
                        detail=(
                            "The page changed before the agent could act. "
                            "The agent refreshed its plan but still could not safely continue."
                        ),
                    )
                logger.exception("Execution failed at step %d", self.step)
                self._record_action(action, dom, success=False)
                return self._status("error", detail=str(exc))
        timeline.act_ms = act_timer.elapsed_ms
        logger.info("ACT end step=%d elapsed=%.0fms", self.step, timeline.act_ms)

        extracted_now = len(self.extracted_data) - records_before

        # Extraction is a read-only action; once we have rows, complete extraction goals.
        if action.action == "EXTRACT" and extracted_now > 0 and self._goal_requires_extraction():
            if not self._extraction_matches_goal():
                self.extracted_data = []
                self.done = True
                self.summary = REQUESTED_INFO_NOT_FOUND_MSG
                timeline.verify_ms = 0.0
                timeline.total_ms = round(
                    timeline.observe_ms + timeline.plan_ms + timeline.reflect_ms + timeline.act_ms, 1
                )
                self.last_timeline = timeline
                self._record_action(action, dom, success=False)
                self.step += 1
                self.step_history.append(action.model_dump())
                self.executed_actions.append(action.model_dump())
                await self._persist()
                return self._status(
                    "done",
                    action=action.model_dump(),
                    changed=False,
                    timeline=timeline.model_dump(),
                    reflection=reflection_reason,
                    reflection_confidence=reflection_confidence,
                    explanation=REQUESTED_INFO_NOT_FOUND_MSG,
                    screenshot_base64=self._last_screenshot_b64,
                )

            self.done = True
            self.summary = f"Extraction completed with {self.result_count()} rows."
            timeline.verify_ms = 0.0
            timeline.total_ms = round(
                timeline.observe_ms + timeline.plan_ms + timeline.reflect_ms + timeline.act_ms, 1
            )
            self.last_timeline = timeline
            self._record_action(action, dom, success=True)
            self.step += 1
            self.step_history.append(action.model_dump())
            self.executed_actions.append(action.model_dump())
            await self._persist()
            return self._status(
                "done",
                action=action.model_dump(),
                changed=True,
                timeline=timeline.model_dump(),
                reflection=reflection_reason,
                reflection_confidence=reflection_confidence,
                explanation=explanation,
                screenshot_base64=self._last_screenshot_b64,
            )

        # 4. VERIFY (with retry) ---------------------------------------
        with StepTimer() as verify_timer:
            retries = 0
            result: VerifyResult = await verify(action, dom, current_url)
            retryable = action.action not in ("EXTRACT", "DONE")
            while retryable and not result.changed and retries < MAX_RETRIES:
                retries += 1
                logger.info("Retrying action (attempt %d/%d)", retries, MAX_RETRIES)
                try:
                    await self._execute(action)
                except Exception:
                    break
                result = await verify(action, dom, current_url)
        timeline.verify_ms = verify_timer.elapsed_ms
        timeline.total_ms = round(
            timeline.observe_ms + timeline.plan_ms + timeline.reflect_ms
            + timeline.act_ms + timeline.verify_ms, 1
        )
        self.last_timeline = timeline

        # Record action memory
        self._record_action(action, dom, success=result.changed)

        # Record step
        self.step += 1
        self.step_history.append(action.model_dump())
        self.executed_actions.append(action.model_dump())
        await self._persist()

        # Structured observability log
        logger.info(
            "Step %d | action=%s element=%d changed=%s retries=%d reason=%r",
            self.step, action.action, action.element_id,
            result.changed, retries, action.reason,
        )
        logger.info(
            "Step %d reflection: %s confidence=%s",
            self.step,
            "Approved" if reflection.approved else "Rejected",
            reflection_confidence.upper(),
        )
        logger.info(
            "Step %d timeline: Observe %.0f ms | Plan %.0f ms | Reflect %.0f ms | Act %.0f ms | Verify %.0f ms | Total %.0f ms",
            self.step, timeline.observe_ms, timeline.plan_ms, timeline.reflect_ms,
            timeline.act_ms, timeline.verify_ms, timeline.total_ms,
        )

        return self._status(
            "ok",
            action=action.model_dump(),
            changed=result.changed,
            timeline=timeline.model_dump(),
            reflection=reflection_reason,
            reflection_confidence=reflection_confidence,
            explanation=explanation,
            screenshot_base64=self._last_screenshot_b64,
        )

    # ------------------------------------------------------------------
    # Full autonomous loop (``POST /run_all``)
    # ------------------------------------------------------------------

    async def run_all(self) -> dict[str, Any]:
        """Run the agent loop until DONE, ABORTED, or max steps."""
        while not self.done and self.step < MAX_STEPS:
            result = await self.run_step()
            if result["status"] in ("done", "error", "max_steps", "ABORTED", "ABORTED_LOOP_DETECTED"):
                return result
        if not self.done and self._goal_requires_extraction() and not self.extracted_data:
            return await self._finalize_extraction_or_no_data("Step budget exhausted; final extraction attempt executed.")
        return self._status("done" if self.done else "max_steps")

    async def _finalize_extraction_or_no_data(self, reason: str) -> dict[str, Any]:
        """Try one last whole-page extraction before ending an extraction task."""
        logger.info(reason)
        try:
            rows = await browser.extract_table(0)
        except Exception as exc:
            logger.warning("Final extraction attempt failed: %s", exc)
            rows = []

        if rows:
            self.extracted_data.extend(rows)
            if not self._extraction_matches_goal():
                self.extracted_data = []
                self.done = True
                self.summary = REQUESTED_INFO_NOT_FOUND_MSG
                done_action = AgentAction(
                    action="DONE",
                    element_id=0,
                    text=REQUESTED_INFO_NOT_FOUND_MSG,
                    reason="Requested information is not present in extracted content",
                )
                self.step_history.append(done_action.model_dump())
                self.executed_actions.append(done_action.model_dump())
                await self._persist()
                return self._status("done", action=done_action.model_dump(), changed=False)

            self.done = True
            self.summary = f"Extraction completed with {self.result_count()} rows."
            done_action = AgentAction(
                action="EXTRACT",
                element_id=0,
                text=None,
                reason="Final whole-page extraction at step limit",
            )
            self.step_history.append(done_action.model_dump())
            self.executed_actions.append(done_action.model_dump())
            await self._persist()
            return self._status("done", action=done_action.model_dump(), changed=True)

        no_data_msg = (
            REQUESTED_INFO_NOT_FOUND_MSG
            if self._goal_requests_recruiter_names()
            else NO_RELEVANT_DATA_MSG
        )
        self.done = True
        self.summary = no_data_msg
        done_action = AgentAction(
            action="DONE",
            element_id=0,
            text=no_data_msg,
            reason="No relevant data after final extraction attempt",
        )
        self.step_history.append(done_action.model_dump())
        self.executed_actions.append(done_action.model_dump())
        await self._persist()
        return self._status("done", action=done_action.model_dump(), changed=False)

    async def run_replay_step(self) -> dict[str, Any]:
        """Execute one deterministic replay step without planner/reflection."""
        if self.done:
            return self._status("done")

        if not self.replay_actions:
            return self._status("error", detail="No replay actions available for this task.")

        if self.replay_index >= len(self.replay_actions):
            self.done = True
            self.summary = self.summary or "Replay completed."
            await self._persist()
            return self._status("done", screenshot_base64=self._last_screenshot_b64)

        timeline = StepTimeline()
        action = self.replay_actions[self.replay_index]

        # Observe current page for screenshot, DOM context and verification.
        url = self.start_url if self.step == 0 else None
        with StepTimer() as obs_timer:
            try:
                obs: Observation = await browser.observe(
                    url=url, goal=self.goal, last_element_id=action.element_id,
                )
            except Exception as exc:
                return self._status("error", detail=f"Observation error: {exc}")
        timeline.observe_ms = obs_timer.elapsed_ms

        dom = obs.dom
        screenshot = obs.screenshot
        current_url = obs.url
        self._last_screenshot_b64 = base64.b64encode(screenshot).decode("ascii")

        if action.action != "DONE":
            replay_validation = validate_action(action, dom)
            if not replay_validation.valid:
                return self._status("error", detail=f"Replay action invalid: {replay_validation.reason}", screenshot_base64=self._last_screenshot_b64)

        element_label = self._extract_element_label(action.element_id, dom)
        explanation = explain_action(self.goal, action, element_label)

        if action.action == "DONE":
            self.done = True
            self.summary = action.text or "Replay completed."
            self.step_history.append(action.model_dump())
            self.executed_actions.append(action.model_dump())
            self.replay_index += 1
            self.last_timeline = timeline
            await self._persist()
            return self._status(
                "done",
                action=action.model_dump(),
                changed=True,
                timeline=timeline.model_dump(),
                explanation=explanation,
                screenshot_base64=self._last_screenshot_b64,
            )

        with StepTimer() as act_timer:
            try:
                await self._execute(action)
            except Exception as exc:
                return self._status("error", detail=str(exc), screenshot_base64=self._last_screenshot_b64)
        timeline.act_ms = act_timer.elapsed_ms

        with StepTimer() as verify_timer:
            retries = 0
            result: VerifyResult = await verify(action, dom, current_url)
            while not result.changed and retries < MAX_RETRIES:
                retries += 1
                try:
                    await self._execute(action)
                except Exception:
                    break
                result = await verify(action, dom, current_url)
        timeline.verify_ms = verify_timer.elapsed_ms
        timeline.total_ms = round(
            timeline.observe_ms + timeline.plan_ms + timeline.reflect_ms
            + timeline.act_ms + timeline.verify_ms, 1
        )

        self.step += 1
        self.step_history.append(action.model_dump())
        self.executed_actions.append(action.model_dump())
        self.replay_index += 1
        self.last_timeline = timeline
        await self._persist()

        return self._status(
            "ok",
            action=action.model_dump(),
            changed=result.changed,
            timeline=timeline.model_dump(),
            explanation=explanation,
            screenshot_base64=self._last_screenshot_b64,
        )

    async def replay_all(self) -> dict[str, Any]:
        """Run deterministic replay until done or error."""
        while not self.done and self.replay_actions and self.replay_index < len(self.replay_actions):
            result = await self.run_replay_step()
            if result["status"] in ("done", "error", "ABORTED", "ABORTED_LOOP_DETECTED", "max_steps"):
                return result
        return self._status("done" if self.done else "max_steps", screenshot_base64=self._last_screenshot_b64)

    def enable_replay_mode(self) -> bool:
        """Enable deterministic replay mode using persisted replay actions."""
        state = task_store.get_task(self.task_id)
        if not state:
            return False

        raw_actions = state.get("replay_actions")
        if not raw_actions:
            return False

        self.replay_actions = [
            a if isinstance(a, AgentAction) else AgentAction(**a)
            for a in raw_actions
        ]
        self.deterministic_mode = True
        self.done = False
        self.summary = ""
        self.step = 0
        self.replay_index = 0
        self.step_history = []
        self.executed_actions = []
        self.extracted_data = []
        return True

    # ------------------------------------------------------------------
    # Action dispatcher
    # ------------------------------------------------------------------

    async def _execute(self, action: AgentAction) -> None:
        """Dispatch the action to the appropriate Playwright method."""
        act = action.action
        eid = action.element_id
        text = action.text or ""

        if act == "CLICK":
            await browser.click(eid)
        elif act == "TYPE":
            await browser.type_text(eid, text)
        elif act == "SCROLL":
            self._scroll_attempts += 1
            await browser.scroll(text if text else "down")
        elif act == "EXTRACT":
            rows = await browser.extract_table(eid)
            self.extracted_data.extend(rows)
            logger.info("Extracted %d rows (total %d)", len(rows), len(self.extracted_data))
        else:
            raise ValueError(f"Unknown action: {act}")

    # ------------------------------------------------------------------
    # Safety helpers
    # ------------------------------------------------------------------

    def _is_loop(self, action: AgentAction) -> bool:
        """Return ``True`` if the last *N* actions are identical to *action*."""
        if len(self.step_history) < LOOP_DETECTION_WINDOW:
            return False
        recent = self.step_history[-LOOP_DETECTION_WINDOW:]
        candidate = action.model_dump()
        return all(
            h.get("action") == candidate["action"]
            and h.get("element_id") == candidate["element_id"]
            and h.get("text") == candidate["text"]
            for h in recent
        )

    def _goal_requires_extraction(self) -> bool:
        """Return True when the task goal implies collecting structured data."""
        goal_lower = self.goal.lower()
        keywords = (
            "extract",
            "scrape",
            "collect",
            "rows",
            "quotes",
            "authors",
            "table",
            "list",
        )
        return any(word in goal_lower for word in keywords)

    def _should_stop_scrolling(self, dom_text: str) -> bool:
        """Return True when repeated scrolling indicates the goal data is absent."""
        if self._scroll_attempts < MAX_SCROLL_ATTEMPTS:
            return False
        if len(self.extracted_data) > 0:
            return False
        return not self._dom_contains_goal_keywords(dom_text)

    def _dom_contains_goal_keywords(self, dom_text: str) -> bool:
        """Check whether goal-relevant keywords are still present in current DOM."""
        dom_lower = dom_text.lower()
        for keyword in self._goal_keywords():
            if keyword in dom_lower:
                return True
        return False

    def _goal_keywords(self) -> list[str]:
        """Extract useful keywords from the goal for DOM relevance checks."""
        stop_words = {
            "the", "and", "with", "from", "that", "this", "into", "your",
            "their", "there", "page", "given", "goal", "first", "three",
            "all", "for", "find", "get", "data", "show", "extract",
        }
        tokens = re.findall(r"[a-z0-9]+", self.goal.lower())
        keywords: list[str] = []
        for token in tokens:
            if len(token) < 3 or token in stop_words:
                continue
            if token not in keywords:
                keywords.append(token)
        return keywords

    def requested_result_limit(self) -> int | None:
        """Return a user-requested record limit parsed from the goal, if any."""
        goal_lower = self.goal.lower()
        patterns = (
            r"\b(?:first|top|last)\s+(\d+)\b",
            r"\b(\d+)\s+(?:rows?|records?|results?|quotes?|items?|products?|authors?)\b",
        )
        for pattern in patterns:
            match = re.search(pattern, goal_lower)
            if match:
                try:
                    limit = int(match.group(1))
                except ValueError:
                    continue
                if limit > 0:
                    return limit
        return None

    def _goal_requests_recruiter_names(self) -> bool:
        """Return True when the goal explicitly asks for recruiter/person names."""
        goal_lower = self.goal.lower()
        recruiter_terms = (
            "recruiter",
            "recruiters",
            "recruitment",
            "talent acquisition",
            "hiring manager",
            "hr contact",
            "human resources",
        )
        asks_names = any(term in goal_lower for term in ("name", "names", "contacts", "people"))
        return any(term in goal_lower for term in recruiter_terms) and asks_names

    def _is_probable_person_name(self, value: str) -> bool:
        """Heuristic detector for person-like names in extracted fields."""
        text = re.sub(r"\s+", " ", value).strip().strip('"\'')
        if not text:
            return False
        lowered = text.lower()
        if "http" in lowered or "www." in lowered:
            return False
        if any(ch.isdigit() for ch in text):
            return False
        words = [w for w in re.split(r"\s+", text) if w]
        if len(words) < 2 or len(words) > 4:
            return False
        return all(re.match(r"^[A-Z][a-zA-Z'\-]+$", w) is not None for w in words)

    def _rows_contain_people_info(self, rows: list[list[str]]) -> bool:
        """Return True when extracted rows appear to contain people/recruiter data."""
        records = rows_to_json(rows)
        if not records:
            return False

        name_like_keys = {
            "name",
            "full_name",
            "person",
            "person_name",
            "recruiter",
            "recruiter_name",
            "contact",
            "contact_name",
            "author",
        }

        keys = {str(k).strip().lower() for rec in records for k in rec.keys()}
        if keys & name_like_keys:
            return True

        for rec in records[:40]:
            for key, val in rec.items():
                if str(key).strip().lower() in {"url", "link", "href"}:
                    continue
                if self._is_probable_person_name(str(val)):
                    return True
        return False

    def _extraction_matches_goal(self) -> bool:
        """Validate extracted records are relevant enough for strict information requests."""
        if not self.extracted_data:
            return False
        if self._goal_requests_recruiter_names():
            return self._rows_contain_people_info(self.extracted_data)
        return True

    def result_rows(self) -> list[list[str]]:
        """Return extracted rows capped to the user-requested limit when present."""
        if not self.extracted_data:
            return []

        limit = self.requested_result_limit()
        if limit is None or len(self.extracted_data) <= 1:
            return list(self.extracted_data)

        header = self.extracted_data[0]
        data_rows = self.extracted_data[1:]
        return [header, *data_rows[:limit]]

    def result_count(self) -> int:
        """Return the number of exported records after goal-based limiting."""
        rows = self.result_rows()
        if not rows:
            return 0
        return len(rows_to_json(rows))

    def _abort(self, reason: str) -> dict[str, Any]:
        """Terminate the task with status ABORTED."""
        self.done = True
        self.summary = reason
        # Use specific status for loop detection
        status = "ABORTED_LOOP_DETECTED" if "LOOP_DETECTED" in reason else "ABORTED"
        logger.warning("ABORTED task %s: %s", self.task_id, reason)
        return self._status(status)

    # ------------------------------------------------------------------
    # Action memory
    # ------------------------------------------------------------------

    def _record_action(
        self, action: AgentAction, dom_text: str, *, success: bool
    ) -> None:
        """Record an action outcome in the success/fail memory lists."""
        label = self._extract_element_label(action.element_id, dom_text)

        record = {
            "action": action.action,
            "element": label,
            "result": "SUCCESS" if success else "FAILED",
        }
        if success:
            self.successful_actions.append(record)
        else:
            self.failed_actions.append(record)

    def _extract_element_label(self, element_id: int, dom_text: str) -> str:
        """Extract a human-readable DOM label for a target element ID."""
        if element_id <= 0:
            return "page"
        for line in dom_text.splitlines():
            if line.startswith(f"[{element_id}]"):
                return line
        return f"element_{element_id}"

    # ------------------------------------------------------------------
    # Persistence
    # ------------------------------------------------------------------

    async def _persist(self) -> None:
        """Save current state to the in-memory task store."""
        previous = task_store.get_task(self.task_id) or {}
        replay_actions = previous.get("replay_actions")
        if self.done and self.executed_actions:
            replay_actions = list(self.executed_actions)
        task_store.update_task(
            self.task_id,
            {
                "task_id": self.task_id,
                "goal": self.goal,
                "url": self.start_url,
                "step": self.step,
                "done": self.done,
                "status": "ABORTED" if (self.done and "bort" in self.summary.lower()) else ("done" if self.done else "running"),
                "summary": self.summary,
                "records_collected": self.result_count(),
                "step_history": self.step_history,
                "executed_actions": self.executed_actions,
                "successful_actions": self.successful_actions[-20:],
                "failed_actions": self.failed_actions[-20:],
                "last_timeline": self.last_timeline.model_dump() if self.last_timeline else None,
                "replay_actions": replay_actions,
                "deterministic_mode": self.deterministic_mode,
            },
        )

    # ------------------------------------------------------------------
    # Status builder
    # ------------------------------------------------------------------

    def _status(self, status: str, **kwargs: Any) -> dict[str, Any]:
        """Build a response dict for the API layer."""
        return {
            "task_id": self.task_id,
            "status": status,
            "step": self.step,
            "done": self.done,
            "summary": self.summary,
            "records_collected": self.result_count(),
            **kwargs,
        }
