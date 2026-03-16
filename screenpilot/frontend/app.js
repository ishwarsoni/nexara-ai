/**
 * Nexara — frontend controller
 *
 * Drives the control-panel UI: starts tasks, polls steps, renders logs
 * and extracted-data tables.
 */
(function () {
  "use strict";

  const API = window.location.origin;
  const MAX_STEPS = 20;

  // ----- DOM refs -----
  const elUrl         = document.getElementById("url");
  const elGoal        = document.getElementById("goal");
  const elTaskId      = document.getElementById("task-id");
  const elLog         = document.getElementById("log");
  const elTable       = document.getElementById("results-table");
  const elBadge       = document.getElementById("records-badge");
  const btnRunAgent   = document.getElementById("btn-run-agent");
  const btnStep       = document.getElementById("btn-step");
  const btnReplay     = document.getElementById("btn-replay");
  const btnCsv        = document.getElementById("btn-csv");
  const statusDot     = document.getElementById("status-dot");
  const statusText    = document.getElementById("status-text");
  const plannerSpinner = document.getElementById("planner-spinner");
  const execStatus    = document.getElementById("exec-status");
  const stepCounter   = document.getElementById("step-counter");
  const rowsCount     = document.getElementById("rows-count");
  const elLogHeader   = document.getElementById("log-header");

  // Agent live view refs
  const elAgentView       = document.getElementById("agent-view");
  const elAgentScreenshot = document.getElementById("agent-screenshot");
  const elAgentOverlay    = document.getElementById("agent-overlay");
  const elAgentStepLabel  = document.getElementById("agent-step-label");
  const elAgentPlaceholder = document.getElementById("agent-placeholder");

  let currentTaskId = null;

  // ----- helpers -----

  function ts() {
    return new Date().toLocaleTimeString();
  }

  function setStatus(state, text) {
    if (!statusDot || !statusText) return;
    statusDot.className = "status-dot " + state;
    statusText.textContent = text;
  }

  function setPlannerRunning(running) {
    if (!plannerSpinner) return;
    plannerSpinner.className = running ? "spinner running" : "spinner";
  }

  function setStepCounter(step) {
    if (!stepCounter) return;
    stepCounter.textContent = "Step " + step + " / " + MAX_STEPS;
  }

  function setRowsCount(count) {
    if (rowsCount) rowsCount.textContent = String(count);
    if (elBadge) elBadge.textContent = count + " rows";
  }

  function setExecStatus(text) {
    if (!execStatus) return;
    execStatus.textContent = text;
  }

  function setExecutionSummary(status, step, rows) {
    setExecStatus(status);
    setStepCounter(step);
    setRowsCount(rows);
  }

  function log(html) {
    if (!elLog) return;
    elLog.innerHTML += '<span class="ts">' + ts() + "</span>  " + html + "\n";
    elLog.scrollTop = elLog.scrollHeight;
  }

  function clearLog() {
    if (!elLog) return;
    elLog.innerHTML = "";
  }

  function setBusy(busy) {
    if (btnRunAgent) btnRunAgent.disabled = busy;
    if (btnStep) btnStep.disabled = busy || !currentTaskId;
    if (btnReplay) btnReplay.disabled = busy || !currentTaskId;
  }

  function setLogHeaderReplay(isReplay) {
    if (!elLogHeader) return;
    elLogHeader.textContent = isReplay ? "Agent Log - Replay Mode" : "Agent Log";
  }

  /** Sanitise text to prevent XSS when inserting into innerHTML. */
  function esc(str) {
    const el = document.createElement("span");
    el.textContent = str;
    return el.innerHTML;
  }

  // ----- agent live view helpers -----

  /** Update the Live Agent View screenshot image. */
  function updateScreenshot(base64) {
    if (!base64) return;
    elAgentPlaceholder.style.display = "none";
    elAgentScreenshot.style.display = "block";
    elAgentScreenshot.src = "data:image/png;base64," + base64;
    // Resize overlay canvas once image loads
    elAgentScreenshot.onload = function () {
      elAgentOverlay.width = elAgentScreenshot.naturalWidth;
      elAgentOverlay.height = elAgentScreenshot.naturalHeight;
    };
  }

  /** Draw a highlight marker on the overlay canvas. */
  function drawHighlight(elementId) {
    var ctx = elAgentOverlay.getContext("2d");
    var w = elAgentOverlay.width;
    var h = elAgentOverlay.height;
    ctx.clearRect(0, 0, w, h);
    if (!w || !h || elementId == null) return;

    // Place a pulsing crosshair in the centre (exact element coords are not available)
    var cx = w / 2;
    var cy = h / 2;
    var r = Math.min(w, h) * 0.06;

    ctx.strokeStyle = "rgba(239, 68, 68, 0.85)";
    ctx.lineWidth = 2;
    ctx.setLineDash([6, 4]);

    // Outer ring
    ctx.beginPath();
    ctx.arc(cx, cy, r, 0, 2 * Math.PI);
    ctx.stroke();

    // Crosshair lines
    ctx.beginPath();
    ctx.moveTo(cx - r * 1.4, cy);
    ctx.lineTo(cx + r * 1.4, cy);
    ctx.moveTo(cx, cy - r * 1.4);
    ctx.lineTo(cx, cy + r * 1.4);
    ctx.stroke();

    ctx.setLineDash([]);

    // Label
    ctx.font = "bold " + Math.max(12, r * 0.7) + "px sans-serif";
    ctx.fillStyle = "rgba(239, 68, 68, 0.9)";
    ctx.fillText("[" + elementId + "]", cx + r * 1.1, cy - r * 0.4);
  }

  /** Update the step label beneath the screenshot. */
  function updateStepLabel(step, actionStr) {
    elAgentStepLabel.innerHTML =
      '<span class="step-num">Step ' + step + '</span>' +
      '<span class="step-action">' + esc(actionStr) + '</span>';
  }

  /** Set border colour on the agent view container based on status. */
  function setViewStatus(state) {
    elAgentView.className = "agent-view-container";
    if (state === "running") elAgentView.classList.add("status-running");
    else if (state === "done") elAgentView.classList.add("status-done");
    else if (state === "aborted" || state === "error") elAgentView.classList.add("status-aborted");
  }

  async function api(method, path, body) {
    const opts = { method, headers: { "Content-Type": "application/json" } };
    if (body) opts.body = JSON.stringify(body);
    const res = await fetch(API + path, opts);
    if (!res.ok) {
      const err = await res.text();
      throw new Error(err);
    }
    return res;
  }

  // ----- actions -----

  async function createTask(url, goal) {
    const res = await api("POST", "/start_task", { url, goal });
    const data = await res.json();
    currentTaskId = data.task_id;
    if (elTaskId) elTaskId.value = currentTaskId;
    if (btnCsv) btnCsv.disabled = false;
    return data;
  }

  // Phase label cycler — rotates Observing / Planning / Acting while a step is in flight
  var PHASE_LABELS = ["Observing...", "Planning...", "Acting..."];
  function startStatusCycler(stepNum) {
    var i = 0;
    setExecStatus("Step " + stepNum + " \u2014 " + PHASE_LABELS[0]);
    return setInterval(function () {
      i = (i + 1) % PHASE_LABELS.length;
      setExecStatus("Step " + stepNum + " \u2014 " + PHASE_LABELS[i]);
    }, 1200);
  }

  async function runAgent() {
    const url  = elUrl.value.trim();
    const goal = elGoal.value.trim();
    if (!url || !goal) { alert("Please provide a URL and goal."); return; }

    clearLog();
    setStatus("running", "Running");
    setPlannerRunning(true);
    setExecutionSummary("Running", 0, 0);
    renderTable([], "Waiting for extraction results...");
    setBusy(true);

    try {
      setLogHeaderReplay(false);
      const created = await createTask(url, goal);
      log('<span class="step">Task created: ' + esc(created.task_id) + "</span>");

      let step = 0;
      let done = false;

      while (!done && step < MAX_STEPS) {
        var cycler = startStatusCycler(step + 1);
        var data;
        try {
          const res = await api("POST", "/next_step?task_id=" + encodeURIComponent(currentTaskId));
          data = await res.json();
        } finally {
          clearInterval(cycler);
        }

        renderStep(data);
        step = (data.step != null ? data.step : step + 1);

        const terminal = data.done
          || data.status === "error"
          || data.status === "ABORTED"
          || data.status === "ABORTED_LOOP_DETECTED"
          || data.status === "max_steps";

        if (terminal) {
          done = true;
          if (data.status === "error") {
            setStatus("error", "Failed");
            setExecutionSummary("Failed", data.step || 0, data.records_collected || 0);
          } else {
            setStatus("done", "Completed");
            setExecutionSummary("Completed", data.step || 0, data.records_collected || 0);
          }
          await fetchResults(data.summary || data.detail);
        } else {
          setExecutionSummary("Running", data.step || 0, data.records_collected || 0);
        }
      }

      if (!done) {
        setStatus("done", "Max steps");
        setExecutionSummary("Max steps", step, 0);
        await fetchResults("Reached step limit.");
      }
    } catch (e) {
      log('<span class="err-msg">Error: ' + esc(e.message) + "</span>");
      setStatus("error", "Failed");
      setExecutionSummary("Failed", 0, 0);
    } finally {
      setPlannerRunning(false);
      setBusy(false);
    }
  }

  async function nextStep() {
    if (!currentTaskId) return;
    setLogHeaderReplay(false);
    setStatus("running", "Running");
    setPlannerRunning(true);
    setExecStatus("Running");
    setBusy(true);

    try {
      const res  = await api("POST", "/next_step?task_id=" + encodeURIComponent(currentTaskId));
      const data = await res.json();
      renderStep(data);
      if (data.done) {
        const failed = data.status === "error";
        setStatus(failed ? "error" : "done", failed ? "Failed" : "Completed");
        setExecutionSummary(failed ? "Failed" : "Completed", data.step || 0, data.records_collected || 0);
        await fetchResults(data.summary || data.detail);
      } else {
        setExecutionSummary("Running", data.step || 0, data.records_collected || 0);
      }
    } catch (e) {
      log('<span class="err-msg">Error: ' + esc(e.message) + "</span>");
      setStatus("error", "Failed");
      setExecStatus("Failed");
    } finally {
      setPlannerRunning(false);
      setBusy(false);
    }
  }

  async function replayTask() {
    if (!currentTaskId) return;
    setLogHeaderReplay(true);
    setStatus("running", "Running");
    setPlannerRunning(true);
    setExecStatus("Running");
    setBusy(true);

    try {
      const res = await api("POST", "/replay_task?task_id=" + encodeURIComponent(currentTaskId));
      const data = await res.json();
      renderStep(data);
      const failed = data.status === "error";
      setStatus(failed ? "error" : "done", failed ? "Failed" : "Completed");
      setExecutionSummary(failed ? "Failed" : "Completed", data.step || 0, data.records_collected || 0);
      await fetchResults(data.summary || data.detail);
    } catch (e) {
      log('<span class="err-msg">Error: ' + esc(e.message) + "</span>");
      setStatus("error", "Failed");
      setExecStatus("Failed");
    } finally {
      setPlannerRunning(false);
      setBusy(false);
    }
  }

  function renderStep(data) {
    const action = data.action
      ? '<span class="action">' + esc(data.action.action) + "</span>"
        + " element=" + data.action.element_id
        + ' text="' + esc(data.action.text || "") + '"'
      : "";
    const changed = data.changed != null ? (data.changed ? " ✓" : " (no change)") : "";

    if (data.status === "ABORTED_LOOP_DETECTED") {
      log('<span class="loop-msg">🔁 LOOP DETECTED — ' + esc(data.summary) + "</span>");
    } else if (data.status === "ABORTED") {
      log('<span class="abort-msg">⚠ ABORTED — ' + esc(data.summary) + "</span>");
    } else if (data.done) {
      log('<span class="done-msg">✔ DONE — ' + esc(data.summary) + "</span>");
    } else if (data.status === "error") {
      log('<span class="err-msg">✖ Error at step ' + data.step + ": " + esc(data.detail || "") + "</span>");
    } else {
      log('<span class="step">Step ' + data.step + ":</span> " + action + changed);
    }

    // Show reflection result
    if (data.reflection) {
      log('<span class="reflect">  🧠 Reflection: ' + esc(data.reflection) + "</span>");
    }

    if (data.action) {
      var actionLine = data.action.action + " element=" + data.action.element_id;
      if (data.action.text) actionLine += ' text="' + data.action.text + '"';
      var reasonLine = data.action.reason || "-";
      var confidenceLine = data.reflection_confidence
        ? data.reflection_confidence.toUpperCase()
        : "-";
      var explanationLine = data.explanation || "No explanation available.";

      var explainHtml = ''
        + '<details class="explain-block">'
        + '  <summary>Decision details</summary>'
        + '  <div class="explain-grid">'
        + '    <div class="explain-row"><span class="explain-key">Action</span><span>' + esc(actionLine) + '</span></div>'
        + '    <div class="explain-row"><span class="explain-key">Reason</span><span>' + esc(reasonLine) + '</span></div>'
        + '    <div class="explain-row"><span class="explain-key">Confidence</span><span>' + esc(confidenceLine) + '</span></div>'
        + '    <div class="explain-row"><span class="explain-key">Explanation</span><span>' + esc(explanationLine) + '</span></div>'
        + '  </div>'
        + '</details>';
      log(explainHtml);
    }

    // Show step timeline
    if (data.timeline) {
      var t = data.timeline;
      log('<span class="timeline">  ⏱ Observe ' + t.observe_ms + ' ms | Plan ' + t.plan_ms
        + ' ms | Reflect ' + (t.reflect_ms || 0) + ' ms | Act ' + t.act_ms
        + ' ms | Verify ' + t.verify_ms + ' ms | Total ' + t.total_ms + ' ms</span>');
    }

    setStepCounter(data.step || 0);
    setRowsCount(data.records_collected || 0);

    // ----- Live Agent View updates -----
    if (data.screenshot_base64) {
      updateScreenshot(data.screenshot_base64);
    }

    // Highlight interacted element
    if (data.action && data.action.element_id != null) {
      drawHighlight(data.action.element_id);
    }

    // Step label
    if (data.action) {
      var actionLabel = data.action.action;
      if (data.action.text) actionLabel += ' "' + data.action.text + '"';
      updateStepLabel(data.step, actionLabel);
    }

    // Visual status border
    if (data.done) {
      var viewState = (data.status === "ABORTED" || data.status === "ABORTED_LOOP_DETECTED") ? "aborted" : "done";
      setViewStatus(viewState);
    } else if (data.status === "error") {
      setViewStatus("error");
    } else {
      setViewStatus("running");
    }
  }

  async function fetchResults(emptyMessage) {
    if (!currentTaskId) return;
    try {
      const res  = await api("GET", "/results?task_id=" + encodeURIComponent(currentTaskId));
      const data = await res.json();
      renderTable(data.records || [], emptyMessage || "No data found.");
      setRowsCount(data.count || 0);
    } catch (_) { /* best-effort */ }
  }

  function renderTable(records, emptyMessage) {
    if (!elTable) return;
    if (!records.length) {
      var msg = emptyMessage || "No data found.";
      elTable.innerHTML =
        "<thead><tr><th>Result</th></tr></thead>" +
        "<tbody><tr><td>" + esc(msg) + "</td></tr></tbody>";
      return;
    }
    const keys = Object.keys(records[0]);
    let html = "<thead><tr>" + keys.map(k => "<th>" + esc(k) + "</th>").join("") + "</tr></thead><tbody>";
    for (const row of records) {
      html += "<tr>" + keys.map(k => "<td>" + esc(String(row[k] ?? "")) + "</td>").join("") + "</tr>";
    }
    html += "</tbody>";
    elTable.innerHTML = html;
  }

  async function downloadCsv() {
    if (!currentTaskId) return;
    try {
      const url = API + "/results?task_id=" + encodeURIComponent(currentTaskId) + "&fmt=pdf";
      const res = await fetch(url);
      if (!res.ok) throw new Error("PDF export failed");
      const blob = await res.blob();
      const objectUrl = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = objectUrl;
      a.download = (currentTaskId || "nexara") + ".pdf";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(objectUrl);
    } catch (e) {
      log('<span class="err-msg">PDF download failed: ' + esc((e && e.message) || "unknown error") + "</span>");
    }
  }

  // ----- bindings -----
  if (btnRunAgent) {
    btnRunAgent.addEventListener("click", runAgent);
  } else {
    console.error("RUN AGENT button not found; check frontend cache and reload /ui");
  }
  if (btnStep) btnStep.addEventListener("click", nextStep);
  if (btnReplay) btnReplay.addEventListener("click", replayTask);
  if (btnCsv) btnCsv.addEventListener("click", downloadCsv);

  setExecutionSummary("Idle", 0, 0);
})();
