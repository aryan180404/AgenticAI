"use strict";
(function () {
  const { el, link, humanise, isObject, isEmpty } = window.Render;
  const $ = (id) => document.getElementById(id);
  const SVG = "http://www.w3.org/2000/svg";
  const STATUS_WORDS = {
    waiting: "Waiting", running: "Running", done: "Done", reused: "Reused",
    sent: "Sent back", stopped: "Stopped", refused: "Refused",
  };

  let graph = null;          // nodes, edges and limits from the server
  let nodeById = {};
  let buttons = {};          // node id -> its button in the diagram
  let run = null;            // everything known about the run on screen
  let stream = null;         // the open EventSource
  let config = { hosted: false, live_runs: true };   // which mode the server is in
  let planAddress = null;    // the downloadable copy of the plan held by this page (hosted only)

  function freshRun(mode, id) {
    const steps = {};
    for (const node of graph.nodes) steps[node.id] = { status: "waiting", attempts: [], notes: [] };
    return {
      mode, id, steps, lastSeq: 0, over: false, sources: {}, returns: [], sentBack: [],
      unresolved: null, selected: null, picked: false, shownAttempt: null, simulated: mode === "example",
    };
  }

  /* ---------- diagram ---------- */

  function buildDiagram() {
    const columns = $("columns");
    columns.replaceChildren();
    buttons = {};
    const numbers = [...new Set(graph.nodes.map((node) => node.column))].sort((a, b) => a - b);
    for (const number of numbers) {
      const members = graph.nodes.filter((node) => node.column === number).sort((a, b) => a.lane - b.lane);
      const together = members.length > 1;
      const column = el("li", { class: together ? "column parallel" : "column" });
      if (together) column.append(el("p", { class: "together" }, "Run at the same time"));
      const group = el("div", { class: "lanes" });
      for (const node of members) {
        const button = el("button", { type: "button", class: "node shape-" + node.kind, "data-node": node.id },
          el("span", { class: "node-name" }, node.label),
          el("span", { class: "node-kind" }, node.kind === "code" ? "Code" : "Agent"),
          el("span", { class: "node-status" }, el("span", { class: "mark" }), el("span", { class: "status-word" })));
        button.addEventListener("click", () => select(node.id, true));
        buttons[node.id] = button;
        group.append(button);
      }
      column.append(group);
      columns.append(column);
    }
  }

  function paintNodes() {
    for (const node of graph.nodes) {
      const step = run.steps[node.id];
      const button = buttons[node.id];
      button.dataset.status = step.status;
      button.setAttribute("aria-pressed", String(run.selected === node.id));
      let word = STATUS_WORDS[step.status];
      const attempt = step.attempts.length ? step.attempts[step.attempts.length - 1].number : 1;
      if (attempt > 1 && (step.status === "running" || step.status === "done")) word += ", second pass";
      button.querySelector(".status-word").textContent = word;
    }
  }

  function box(element, origin) {
    const r = element.getBoundingClientRect();
    return {
      left: r.left - origin.left, right: r.right - origin.left, top: r.top - origin.top,
      bottom: r.bottom - origin.top, x: (r.left + r.right) / 2 - origin.left, y: (r.top + r.bottom) / 2 - origin.top,
    };
  }

  function wire(svg, d, className, arrow) {
    const path = document.createElementNS(SVG, "path");
    path.setAttribute("d", d);
    path.setAttribute("class", className);
    if (arrow) path.setAttribute("marker-end", "url(#arrow-" + arrow + ")");
    svg.append(path);
  }

  function marker(name) {
    const element = document.createElementNS(SVG, "marker");
    const attributes = { id: "arrow-" + name, viewBox: "0 0 8 8", refX: "7", refY: "4",
      markerWidth: "7", markerHeight: "7", orient: "auto", markerUnits: "userSpaceOnUse" };
    for (const [key, value] of Object.entries(attributes)) element.setAttribute(key, value);
    const head = document.createElementNS(SVG, "path");
    head.setAttribute("d", "M0 0L8 4L0 8Z");
    head.setAttribute("class", "head-" + name);
    element.append(head);
    return element;
  }

  function drawWires() {
    if (!graph || !run) return;
    const flow = $("flow");
    const svg = $("wires");
    const origin = flow.getBoundingClientRect();
    const narrow = getComputedStyle(flow).getPropertyValue("--direction").trim() === "down";
    svg.setAttribute("viewBox", `0 0 ${origin.width} ${origin.height}`);
    const defs = document.createElementNS(SVG, "defs");
    defs.append(marker("plain"), marker("live"), marker("back"));
    svg.replaceChildren(defs);

    const boxes = {};
    for (const [id, button] of Object.entries(buttons)) boxes[id] = box(button, origin);
    const bar = box($("orchestrator"), origin);
    const columns = [...$("columns").children].map((column) => box(column, origin));

    // The orchestrator sits above every step: one rail with a branch to each column.
    if (narrow) {
      const x = 9;
      const last = columns[columns.length - 1];
      wire(svg, `M${x} ${bar.bottom}V${last.y}`, "control");
      for (const column of columns) wire(svg, `M${x} ${column.y}H${column.left}`, "control");
    } else {
      const y = bar.bottom + 13;
      wire(svg, `M${columns[0].x} ${y}H${columns[columns.length - 1].x}`, "control");
      wire(svg, `M${bar.x} ${bar.bottom}V${y}`, "control");
      for (const column of columns) wire(svg, `M${column.x} ${y}V${column.top}`, "control");
    }

    for (const [from, to] of graph.edges) {
      const a = boxes[from];
      const b = boxes[to];
      if (!a || !b) continue;
      const travelled = ["done", "reused"].includes(run.steps[from].status) &&
        run.steps[to].status !== "waiting";
      const style = travelled ? "edge travelled" : "edge";
      const head = travelled ? "live" : "plain";
      if (narrow) {
        const middle = from === "product_manager_brief" || from === "product_manager_requirements"
          ? a.bottom + 8 : b.top - 8;
        wire(svg, `M${a.x} ${a.bottom}V${middle}H${b.x}V${b.top}`, style, head);
      } else {
        const middle = (a.right + b.left) / 2;
        wire(svg, `M${a.right} ${a.y}H${middle}V${b.y}H${b.left}`, style, head);
      }
    }

    // The return line: faint when unused, highlighted to the step that receives work again.
    const review = boxes.quality_review;
    const label = $("return-label");
    if (!review) return;
    const targets = run.returns.filter((id) => boxes[id]);
    const firstReturn = boxes.user_research;
    if (narrow) {
      const rail = origin.width - 9;
      const draw = (target, style, head) => {
        const b = boxes[target];
        const entry = b.x + Math.min(28, (b.right - b.left) / 4);
        wire(svg, `M${review.right} ${review.y}H${rail}V${b.top - 17}H${entry}V${b.top}`, style, head);
      };
      if (!targets.length && firstReturn) draw("user_research", "return idle");
      for (const id of targets) draw(id, "return active", "back");
      label.style.removeProperty("left");
      label.style.removeProperty("top");
    } else {
      const rail = Math.max(...Object.values(boxes).map((b) => b.bottom)) + 18;
      const draw = (target, style, head) => {
        const b = boxes[target];
        const side = b.left - 8;
        wire(svg, `M${review.x} ${review.bottom}V${rail}H${side}V${b.y + 12}H${b.left}`, style, head);
      };
      if (!targets.length && firstReturn) draw("user_research", "return idle");
      for (const id of targets) draw(id, "return active", "back");
      const start = targets.length ? Math.min(...targets.map((id) => boxes[id].left)) : firstReturn.left;
      label.style.left = `${start}px`;
      label.style.top = `${rail + 4}px`;
    }
    label.classList.toggle("active", targets.length > 0);
    label.textContent = targets.length
      ? "Quality Review sent work back to " + targets.map((id) => nodeById[id].label).join(" and ")
      : "Quality Review can send work back once";
  }

  /* ---------- step output ---------- */

  function select(id, byPerson) {
    run.selected = id;
    run.shownAttempt = null;
    if (byPerson) run.picked = true;
    paintNodes();
    paintOutput();
    if (byPerson && window.matchMedia("(max-width: 979px)").matches) {
      $("output-title").scrollIntoView({ block: "start", behavior: motion() });
    }
  }

  function paintOutput() {
    const holder = $("output");
    if (!run.selected) {
      holder.replaceChildren(el("p", { class: "empty" }, "Choose a step in the diagram to read what it produced."));
      return;
    }
    const node = nodeById[run.selected];
    const step = run.steps[node.id];
    const parts = [el("div", { class: "output-head" },
      el("h3", null, node.label),
      el("p", { class: "output-state", "data-status": step.status },
        el("span", { class: "mark" }), STATUS_WORDS[step.status]))];

    const results = step.attempts.filter((attempt) => attempt.output !== undefined);
    const shown = results.find((attempt) => attempt.number === run.shownAttempt) || results[results.length - 1];
    if (results.length > 1) {
      parts.push(el("div", { class: "attempts", role: "group", "aria-label": "Choose a pass" },
        results.map((attempt) => {
          const button = el("button", { type: "button", class: "button small",
            "aria-pressed": String(attempt === shown) }, attempt.number === 1 ? "First pass" : "Second pass");
          button.addEventListener("click", () => { run.shownAttempt = attempt.number; paintOutput(); });
          return button;
        })));
    }
    for (const note of step.notes) parts.push(el("p", { class: "step-note" }, note));

    if (shown) {
      const facts = [];
      if (typeof shown.seconds === "number") facts.push(count(Math.round(shown.seconds * 10) / 10, "second"));
      if (typeof shown.modelCalls === "number") facts.push(count(shown.modelCalls, "model call"));
      if (typeof shown.tokens === "number") facts.push(count(shown.tokens, "token"));
      if (facts.length) parts.push(el("p", { class: "facts" }, facts.join(", ")));
      parts.push(isEmpty(shown.output)
        ? el("p", { class: "empty" }, "This step returned nothing to show.")
        : window.Render.value(shown.output, "", run.sources));
    } else {
      const words = {
        waiting: "This step has not run yet.", running: "This step is working now.",
        refused: "The input filter refused this idea, so no step ran after it.",
        stopped: "The run stopped before this step finished.",
      };
      parts.push(el("p", { class: "empty" }, words[step.status] || "This step has no output to show."));
    }
    holder.replaceChildren(...parts);
  }

  const count = (number, word) => `${number.toLocaleString("en-GB")} ${word}${number === 1 ? "" : "s"}`;

  /* ---------- issues, activity, plan ---------- */

  function issueItem(issue) {
    if (!isObject(issue)) return el("li", null, String(issue));
    const mainKey = ["description", "problem", "issue", "detail", "message", "summary"]
      .find((key) => typeof issue[key] === "string" && issue[key]);
    const tags = [];
    if (issue.severity) tags.push(el("span", { class: "tag severity-" + String(issue.severity).toLowerCase().replace(/[^a-z]/g, "") },
      humanise(issue.severity)));
    if (issue.owner) tags.push(el("span", { class: "tag" },
      "For " + (nodeById[issue.owner] ? nodeById[issue.owner].label : humanise(issue.owner))));
    const rest = Object.fromEntries(Object.entries(issue)
      .filter(([key, value]) => ![mainKey, "severity", "owner"].includes(key) && !isEmpty(value)));
    return el("li", null,
      mainKey ? el("p", null, issue[mainKey]) : null,
      tags.length ? el("p", { class: "tags" }, tags) : null,
      isEmpty(rest) ? null : window.Render.value(rest, "", run.sources));
  }

  function paintIssues() {
    const groups = [];
    for (const entry of run.sentBack) {
      groups.push(el("h3", null, "Sent back to " + nodeById[entry.step].label),
        entry.issues.length ? el("ul", { class: "issues" }, entry.issues.map(issueItem))
          : el("p", null, entry.message));
    }
    if (run.unresolved) {
      groups.push(el("h3", null, "Still unresolved in the plan"),
        run.unresolved.length ? el("ul", { class: "issues" }, run.unresolved.map(issueItem))
          : el("p", { class: "empty" }, "Quality Review left no unresolved issues."));
    }
    $("issues").replaceChildren(...(groups.length ? groups
      : [el("p", { class: "empty" }, "Problems found by Quality Review appear here.")]));
  }

  function logEvent(event) {
    const node = event.step && nodeById[event.step];
    const fallback = {
      run_started: "Run started", step_started: "started", step_finished: "finished",
      step_reused: "reused its earlier result", step_repaired: "had its output repaired",
      sent_back: "was sent work again", notice: "Notice", run_finished: "Plan ready",
      run_refused: "Idea refused", run_failed: "Run failed",
    }[event.kind];
    const text = event.message || (node ? `${node.label} ${fallback}` : fallback);
    const when = new Date(event.time);
    const list = $("activity");
    const atEnd = list.scrollHeight - list.scrollTop - list.clientHeight < 30;
    list.append(el("li", { "data-kind": event.kind },
      el("time", { datetime: event.time }, isNaN(when) ? "" : when.toLocaleTimeString([], { hour12: false })),
      el("span", null, text)));
    if (atEnd) list.scrollTop = list.scrollHeight;
    $("activity-empty").hidden = true;
    return text;
  }

  function paintPlan(data) {
    $("plan-section").hidden = false;
    offerDownload(data);
    $("download-link").textContent = run.simulated ? "Download the simulated plan" : "Download the plan";
    const facts = [];
    if (run.simulated) facts.push(run.mode === "example" ? "Simulated example, not real output." : "Simulated run, not real output.");
    if (typeof data.model_calls === "number") facts.push(`Written using ${count(data.model_calls, "model call")}.`);
    $("plan-meta").textContent = facts.join(" ");
    $("plan-body").replaceChildren(typeof data.plan_markdown === "string" && data.plan_markdown.trim()
      ? window.Render.markdown(data.plan_markdown)
      : el("p", { class: "empty" }, "The run finished without any plan text."));
    const sources = Array.isArray(data.sources) ? data.sources.filter(isObject) : [];
    // The plan normally ends with its own list of sources and excerpts; do not print it twice.
    const listed = /^##\s+Sources\s*$/m.test(data.plan_markdown || "");
    $("sources").replaceChildren(...(listed ? [] : [el("h3", null, "Sources cited (search excerpts)"),
      sources.length
        ? el("ul", { class: "sources" }, sources.map((source) => el("li", null,
          el("span", { class: "chip" }, source.id),
          el("div", null,
            el("p", null, link(source.url, source.title || source.url || "Untitled source")),
            source.excerpt ? el("p", { class: "excerpt" }, source.excerpt) : null))))
        : el("p", { class: "empty" }, "No sources were retrieved, so treat research claims as assumptions.")]));
  }

  // On a hosted copy the server keeps nothing, so the download is made from what the page already has.
  function offerDownload(data) {
    const anchor = $("download-link");
    if (!config.hosted) {
      anchor.href = `/api/runs/${encodeURIComponent(run.id)}/plan.md`;
      return;
    }
    if (planAddress) URL.revokeObjectURL(planAddress);
    let plan = typeof data.plan_markdown === "string" ? data.plan_markdown : "";
    if (run.simulated && !plan.includes("Simulated example")) {
      plan = "> Simulated example. This plan was not produced by a real model and its research is not real.\n\n" + plan;
    }
    planAddress = URL.createObjectURL(new Blob([plan], { type: "text/markdown;charset=utf-8" }));
    anchor.href = planAddress;
    anchor.download = run.mode === "example" ? "simulated-example-plan.md" : "plan.md";
  }

  function collectSources(value, depth) {
    if (depth > 6 || value === null || typeof value !== "object") return;
    if (!Array.isArray(value) && /^S\d+$/.test(value.id || "") && value.url) run.sources[value.id] = value;
    for (const child of Object.values(value)) collectSources(child, depth + 1);
  }

  // Simulated output is always labelled, whether it is the saved example or a simulated run.
  function paintSimulated() {
    const banner = $("simulated-banner");
    banner.hidden = !run.simulated;
    const example = run.mode === "example";
    banner.replaceChildren(
      el("strong", null, example ? "Simulated example." : "Simulated run."),
      el("span", null, example
        ? "This is a saved run replayed at reading speed. Nothing in it is live model output or real research."
        : "A stand-in replaced the real model. Nothing here is real model output or real research."));
  }

  function showOutcome(kind, title, message) {
    const banner = $("outcome-banner");
    banner.className = "banner " + kind;
    banner.replaceChildren(el("strong", null, title), el("span", null, message));
    banner.hidden = false;
  }

  /* ---------- events ---------- */

  function downstreamOf(start) {
    const found = new Set();
    const queue = [start];
    while (queue.length) {
      const from = queue.shift();
      for (const [a, b] of graph.edges) {
        if (a === from && !found.has(b)) { found.add(b); queue.push(b); }
      }
    }
    return found;
  }

  function attemptFor(step, number) {
    let attempt = step.attempts.find((item) => item.number === number);
    if (!attempt) {
      attempt = { number };
      step.attempts.push(attempt);
    }
    return attempt;
  }

  function apply(event) {
    if (event.seq <= run.lastSeq) return;   // already seen before a reconnect
    run.lastSeq = event.seq;
    if (event.simulated && !run.simulated) run.simulated = true;
    paintSimulated();
    const data = event.data || {};
    const id = event.step && nodeById[event.step] ? event.step : null;
    const step = id ? run.steps[id] : null;
    const text = logEvent(event);

    switch (event.kind) {
      case "step_started":
        if (step) { step.status = "running"; attemptFor(step, event.attempt || 1); }
        break;
      case "step_finished":
        if (step) {
          step.status = "done";
          Object.assign(attemptFor(step, event.attempt || 1), {
            output: data.output ?? null, seconds: data.seconds, modelCalls: data.model_calls, tokens: data.tokens,
          });
          collectSources(data.output, 0);
          if (!run.picked) { run.selected = id; run.shownAttempt = null; }
        }
        break;
      case "step_reused":
        if (step) {
          step.status = "reused";
          step.notes.push(event.message || "Its earlier result was reused without a model call.");
          if (!isEmpty(data.output) && !step.attempts.some((a) => a.output !== undefined)) {
            attemptFor(step, event.attempt || 1).output = data.output;
          }
        }
        break;
      case "step_repaired":
        if (step) step.notes.push(event.message || "The first reply did not match the required shape, so it was asked for again.");
        break;
      case "sent_back":
        if (step) {
          step.status = "sent";
          if (!run.returns.includes(id)) run.returns.push(id);
          run.sentBack.push({ step: id, message: event.message, issues: Array.isArray(data.issues) ? data.issues : [] });
          for (const later of downstreamOf(id)) {
            if (run.steps[later].status !== "sent") run.steps[later].status = "waiting";
          }
          paintIssues();
        }
        break;
      case "run_finished":
        run.unresolved = Array.isArray(data.unresolved_issues) ? data.unresolved_issues : [];
        for (const source of Array.isArray(data.sources) ? data.sources : []) {
          if (isObject(source) && source.id) run.sources[source.id] = source;
        }
        paintIssues();
        paintPlan(data);
        showOutcome("success", run.simulated ? "The simulated plan is ready." : "Your plan is ready.",
          run.unresolved.length ? `It lists ${count(run.unresolved.length, "unresolved issue")}.` : "Read it below or download it.");
        break;
      case "run_refused":
        run.steps.input_guard.status = "refused";
        run.selected = "input_guard";
        showOutcome("refused", "This idea was refused.",
          (event.message || "The input filter did not accept it.") + " Change the idea and start again.");
        break;
      case "run_failed":
        for (const item of Object.values(run.steps)) if (item.status === "running") item.status = "stopped";
        showOutcome("failed", "The run failed.", event.message || "No reason was given.");
        break;
    }

    $("run-status").textContent = text;
    paintNodes();
    paintOutput();
    drawWires();
    if (["run_finished", "run_refused", "run_failed"].includes(event.kind)) finish();
  }

  function closeStream() {
    if (stream) stream.close();
    stream = null;
  }

  function finish() {
    run.over = true;
    closeStream();
    setBusy();
  }

  function setBusy() {
    const busy = Boolean(run && !run.over && run.mode === "live");
    $("start-button").disabled = busy || !graph || !config.live_runs;
    $("start-button").textContent = busy ? "Run in progress" : "Start the run";
    $("example-button").disabled = busy || !graph || !graph.example_available;
    const replaying = Boolean(run && !run.over && run.mode === "example");
    $("example-button").textContent = replaying ? "Restart example run" : "View example run";
  }

  // Clear the screen for a new run or a replay.
  function prepare(mode, id) {
    closeStream();
    run = freshRun(mode, id);
    $("activity").replaceChildren();
    $("activity-empty").hidden = false;
    $("plan-section").hidden = true;
    $("outcome-banner").hidden = true;
    paintSimulated();
    $("run-status").textContent = mode === "example" ? "Loading the example." : "Starting the run.";
    paintNodes();
    paintOutput();
    paintIssues();
    drawWires();
    setBusy();
  }

  function watch(mode, id, restoring) {
    prepare(mode, id);
    const address = mode === "example" ? "/api/example/events" : `/api/runs/${encodeURIComponent(id)}/events`;
    const source = new EventSource(address);
    stream = source;
    source.onmessage = (message) => {
      if (source !== stream) return;
      if ($("outcome-banner").classList.contains("offline")) $("outcome-banner").hidden = true;
      apply(JSON.parse(message.data));
    };
    source.onerror = () => {
      if (source !== stream) return;
      if (source.readyState === EventSource.CLOSED) {
        sessionStorage.removeItem("run");
        if (restoring && run.lastSeq === 0) {   // the remembered run is gone: start clean
          $("run-status").textContent = "Nothing is running. Start a run or view the example.";
          finish();
          return;
        }
        showOutcome("failed offline", "The connection to this run was lost.",
          "The server may have stopped or restarted. Check the terminal, then reload this page.");
        finish();
      } else {
        $("run-status").textContent = "Connection interrupted. Reconnecting.";
      }
    };
  }

  /* On a hosted copy the run lives inside one request, and the events arrive as its response. The
     response is read to its end even after the plan, because the server is still saving to memory. */
  async function follow(response) {
    prepare("live", "hosted");
    const mine = run;
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let waiting = "";
    try {
      for (;;) {
        const { value, done } = await reader.read();
        if (done) break;
        waiting += decoder.decode(value, { stream: true });
        const frames = waiting.split("\n\n");
        waiting = frames.pop();
        for (const frame of frames) {
          const data = frame.split("\n").find((line) => line.startsWith("data: "));
          if (data && run === mine) apply(JSON.parse(data.slice(6)));
        }
      }
    } catch {
      // A broken connection is reported below, in the same way as an early end.
    }
    if (run === mine && !mine.over) {
      for (const item of Object.values(mine.steps)) if (item.status === "running") item.status = "stopped";
      showOutcome("failed", "The connection ended before a plan arrived.",
        "The network may have dropped, or the hosting service stopped the request. Start the run again.");
      paintNodes();
      paintOutput();
      drawWires();
      finish();
    }
  }

  /* ---------- starting ---------- */

  const motion = () => window.matchMedia("(prefers-reduced-motion: reduce)").matches ? "auto" : "smooth";
  const showDiagram = () => $("drawing-title").scrollIntoView({ block: "start", behavior: motion() });

  function formMessage(text) {
    $("form-message").textContent = text || "";
    $("form-message").hidden = !text;
  }

  function paintCount() {
    const length = [...$("idea").value.trim()].length;
    const limit = graph ? graph.idea_max_length : null;
    $("idea-count").textContent = limit ? `${length} of ${limit} characters` : "";
    $("idea-count").classList.toggle("over", Boolean(limit) && length > limit);
  }

  async function start(event) {
    event.preventDefault();
    formMessage("");
    const idea = $("idea").value.trim();
    if (!idea) {
      formMessage("Write a product idea first.");
      $("idea").focus();
      return;
    }
    const headers = { "Content-Type": "application/json" };
    if (config.access_code_required) {
      const code = $("access-code").value.trim();
      if (!/^[\x20-\x7e]+$/.test(code)) {
        formMessage(code ? "The access code can only contain ordinary letters, numbers and symbols."
          : "Enter the access code first.");
        $("access-code").focus();
        return;
      }
      headers["X-Access-Code"] = code;
    }
    $("start-button").disabled = true;
    let response;
    let body = {};
    try {
      response = await fetch(config.hosted ? "/api/runs/stream" : "/api/runs", {
        method: "POST", headers, body: JSON.stringify({ idea }),
      });
      if (config.hosted && response.ok) {
        follow(response);
        showDiagram();
        return;
      }
      body = await response.json();
    } catch {
      formMessage("The server did not answer. Check that it is still running, then try again.");
      setBusy();
      return;
    }
    if (response.status === 202) {
      sessionStorage.setItem("run", body.run_id);
      watch("live", body.run_id);
      showDiagram();
    } else if (response.status === 409 && body.run_id) {
      watch("live", body.run_id);
      formMessage("A run was already in progress, so you are now watching it. Your new idea was not started.");
    } else {
      formMessage(body.message || "The run could not be started.");
      setBusy();
    }
  }

  function applyMode() {
    $("hosted-note").hidden = !(config.hosted && config.live_runs);
    $("code-row").hidden = !config.access_code_required;
    $("idea").disabled = !config.live_runs;
    const notes = [config.message];
    if (config.shared_memory) {
      notes.push("Ideas from live runs are saved to the site owner's memory, and others who have the access code may see them.");
    }
    $("mode-note").textContent = notes.filter(Boolean).join(" ");
    $("mode-note").hidden = !$("mode-note").textContent;
  }

  async function begin() {
    try {
      const answers = await Promise.all([fetch("/api/graph"), fetch("/api/config")]);
      if (!answers.every((answer) => answer.ok)) throw new Error();
      [graph, config] = await Promise.all(answers.map((answer) => answer.json()));
    } catch {
      showOutcome("failed", "The page could not load.", "Check that the server is running, then reload.");
      return;
    }
    nodeById = Object.fromEntries(graph.nodes.map((node) => [node.id, node]));
    for (const node of graph.nodes) window.Render.names[node.id] = node.label;
    buildDiagram();
    run = freshRun("idle", null);
    run.over = true;
    paintNodes();
    paintCount();
    applyMode();
    setBusy();
    if (!graph.example_available) $("example-button").title = "No saved example run was found.";

    $("idea-form").addEventListener("submit", start);
    $("idea").addEventListener("input", () => { paintCount(); formMessage(""); });
    $("example-button").addEventListener("click", () => { watch("example", "example"); showDiagram(); });
    new ResizeObserver(drawWires).observe($("flow"));
    drawWires();

    window.addEventListener("beforeunload", (event) => {
      if (config.hosted && run.mode === "live" && !run.over) event.preventDefault();
    });

    // After a reload, rejoin the run that is going, or show the last one again.
    if (config.hosted) return;
    const previous = graph.active_run_id || sessionStorage.getItem("run");
    if (previous) watch("live", previous, true);
  }

  begin();
})();
