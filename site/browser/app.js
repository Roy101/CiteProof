// CiteProof browser edition: the page. It collects the user's files, hands them to the
// worker (which runs the analysis in this browser) and shows the report it produces.

const $ = (id) => document.getElementById(id);

const state = {
  files: new Map(), // relative path -> File
  ready: false,
  running: false,
  runStarted: 0,
  timer: null,
  urls: [],
  runMode: null, // "online", "offline" or "replay" of the check in progress
};

const STAGES = {
  inputs: "Reading the files",
  analysis: "Analysing",
  lookups: "Looking references up",
  reports: "Writing the reports",
};

// The files most people want, in this order; every other report file is listed under
// "All report files" (machine-readable tables and data).
const MAIN_DOWNLOADS = ["report.html", "refs.corrected.bib", "review-required.bib", "changes.diff"];

const DOWNLOAD_LABELS = {
  "report.html": "Report (HTML, open in any browser)",
  "refs.corrected.bib": "Corrected bibliography (.bib)",
  "review-required.bib": "Entries needing review (.bib)",
  "changes.diff": "Proposed changes (diff)",
  "report.json": "Full report (JSON)",
  "report.sarif": "Code-scanning report (SARIF)",
  "evidence.json": "Registry evidence (JSON)",
  "references.csv": "References and verdicts (CSV)",
  "issues.csv": "Findings (CSV)",
  "duplicates.csv": "Duplicate entries (CSV)",
  "duplicates.json": "Duplicate entries (JSON)",
  "related.csv": "Related works, such as preprint and published version (CSV)",
  "extracted.bib": "References read from the PDF or .bbl (.bib)",
  "metrics.csv": "Statistics (CSV)",
  "metrics_breakdown.csv": "Statistics by group (CSV)",
  "migration-map.csv": "Citation key changes for duplicates (CSV)",
  "migration-map.json": "Citation key changes for duplicates (JSON)",
  "suggestions.csv": "Suggested fixes (CSV)",
  "suggestions.json": "Suggested fixes (JSON)",
  "suggestions.md": "Suggested fixes (text)",
};

function setState(name) {
  document.body.dataset.state = name;
}

function show(el, visible) {
  el.hidden = !visible;
}

function formatBytes(n) {
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  return (n / (1024 * 1024)).toFixed(1) + " MB";
}

function element(tag, attrs, text) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) el.setAttribute(k, v);
  if (text !== undefined) el.textContent = text;
  return el;
}

// ---------------------------------------------------------------- worker
let worker = null;
let loadStarted = performance.now();

function startWorker() {
  loadStarted = performance.now();
  worker = new Worker(new URL("./worker.js", import.meta.url), { type: "module" });
  worker.onmessage = onWorkerMessage;
  worker.onerror = (event) => {
    event.preventDefault();
    onFailed({ phase: "init", message: event.message || "the worker could not start" });
  };
  worker.postMessage({ type: "init" });
}

function onWorkerMessage(event) {
  const m = event.data;
  if (m.type === "loading") {
    $("loading-text").textContent = m.text + "...";
    $("loading-progress").value = m.percent;
  } else if (m.type === "ready") {
    onReady(m.env);
  } else if (m.type === "failed") {
    onFailed(m);
  } else if (m.type === "progress") {
    onProgress(m);
  } else if (m.type === "done") {
    onDone(m);
  } else if (m.type === "store") {
    $("store-size").textContent = m.bytes
      ? "Stored now: " + formatBytes(m.bytes) + "."
      : "Nothing is stored yet.";
  }
}

// A running check cannot be interrupted inside the worker: stop the worker and start a new one.
function cancelRun() {
  if (!state.running) return;
  worker.terminate();
  state.ready = false;
  finishRun();
  setState("loading");
  $("engine-status").textContent = "Starting...";
  $("loading-text").textContent = "The check was cancelled. CiteProof is starting again...";
  $("loading-progress").value = 0;
  show($("loading-panel"), true);
  updateRunButton();
  startWorker();
}

function onReady(env) {
  state.ready = true;
  const seconds = ((performance.now() - loadStarted) / 1000).toFixed(1);
  document.body.dataset.loadSeconds = seconds;
  show($("loading-panel"), false);
  $("engine-status").textContent = "Ready";
  $("versions").textContent =
    "CiteProof " + env.citeproof + " | Python " + env.python + " | regex engine " + env.regex_engine;
  setState("ready");
  updateRunButton();
  worker.postMessage({ type: "store-size" });
}

function onFailed(m) {
  if (m.phase === "init" || !state.ready) {
    fillError($("loading-error"), {
      title: "CiteProof could not start",
      text: "This browser could not run CiteProof. Use a current version of Chrome, Edge, Firefox or Safari, or install CiteProof on your computer.",
      detail: "CiteProof could not start in this browser: " + m.message + ".",
    });
    show($("loading-error"), true);
    $("engine-status").textContent = "Not available";
    $("run-hint").textContent = "CiteProof could not start.";
    setState("broken");
    return;
  }
  finishRun();
  showRunError({ kind: "internal", message: m.message, hint: null });
}

function tickElapsed() {
  const seconds = Math.floor((performance.now() - state.runStarted) / 1000);
  $("progress-elapsed").textContent =
    seconds < 1 ? "" : "Running for " + seconds + " s. Large PDF files can take a few minutes.";
}

// The step list under the progress bar: the stages before the current one are done. A stage
// the list does not know leaves it as it is.
function markStage(stage) {
  const order = Object.keys(STAGES);
  const at = order.indexOf(stage);
  if (at < 0) return;
  for (const li of document.querySelectorAll("#progress-steps li")) {
    const i = order.indexOf(li.dataset.stage);
    li.toggleAttribute("data-done", i < at);
    li.toggleAttribute("data-current", i === at);
    if (i === at) li.setAttribute("aria-current", "step");
    else li.removeAttribute("aria-current");
  }
}

function resetStages() {
  for (const li of document.querySelectorAll("#progress-steps li")) {
    li.removeAttribute("data-done");
    li.removeAttribute("data-current");
    li.removeAttribute("aria-current");
  }
}

function onProgress(m) {
  markStage(m.stage);
  const label = STAGES[m.stage] || m.stage;
  const bar = $("progress-bar");
  if (m.total > 0) {
    $("progress-text").textContent = label + ": " + m.done + " of " + m.total;
    bar.max = m.total;
    bar.value = m.done;
  } else {
    $("progress-text").textContent = label + "...";
    bar.removeAttribute("value");
  }
}

// ---------------------------------------------------------------- files
function addFile(path, file) {
  const clean = path.replace(/\\/g, "/").replace(/^\/+/, "");
  if (clean) state.files.set(clean, file);
}

function renderFileList() {
  const list = $("file-list");
  list.replaceChildren();
  const names = [...state.files.keys()].sort();
  let total = 0;
  for (const name of names) {
    const size = state.files.get(name).size;
    total += size;
    const li = element("li", { class: "file-row" });
    const remove = element("button", { type: "button", class: "link-button file-remove", "aria-label": "Remove " + name }, "Remove");
    remove.addEventListener("click", () => removeFile(name));
    li.append(element("span", { class: "file-name mono" }, name), element("span", { class: "file-size" }, formatBytes(size)), remove);
    list.append(li);
  }
  const count = $("file-count");
  count.textContent = names.length + (names.length === 1 ? " file, " : " files, ") + formatBytes(total);
  show(count, names.length > 0);
  show($("clear-files"), names.length > 0);
  updateRunButton();
}

// Removing a file moves the focus to the next file's Remove button (or the file chooser when
// the list is empty), so a keyboard user does not lose their place.
function removeFile(name) {
  const names = [...state.files.keys()].sort();
  const next = names[names.indexOf(name) + 1] || names[names.indexOf(name) - 1];
  state.files.delete(name);
  renderFileList();
  const target = next
    ? [...document.querySelectorAll("#file-list .file-remove")].find((b) => b.getAttribute("aria-label") === "Remove " + next)
    : $("files");
  if (target) target.focus();
}

function readEntries(reader) {
  return new Promise((resolve, reject) => reader.readEntries(resolve, reject));
}

async function walkEntry(entry, prefix) {
  if (entry.isFile) {
    const file = await new Promise((resolve, reject) => entry.file(resolve, reject));
    addFile(prefix + entry.name, file);
  } else if (entry.isDirectory) {
    const reader = entry.createReader();
    for (;;) {
      const batch = await readEntries(reader);
      if (!batch.length) break;
      for (const child of batch) await walkEntry(child, prefix + entry.name + "/");
    }
  }
}

async function onDrop(event) {
  event.preventDefault();
  $("dropzone").classList.remove("is-dragover");
  const items = [...(event.dataTransfer.items || [])];
  const entries = items.map((i) => (i.webkitGetAsEntry ? i.webkitGetAsEntry() : null));
  if (entries.length && entries.every((e) => e)) {
    for (const entry of entries) await walkEntry(entry, "");
  } else {
    for (const file of event.dataTransfer.files) addFile(file.name, file);
  }
  renderFileList();
}

function onPick(input) {
  for (const file of input.files) addFile(file.webkitRelativePath || file.name, file);
  input.value = "";
  renderFileList();
}

// ---------------------------------------------------------------- form
function mode() {
  return document.querySelector('input[name="mode"]:checked').value;
}

function updateRunButton() {
  const hasFiles = state.files.size > 0;
  const needsSnapshot = mode() === "replay" && !$("snapshot").files.length;
  $("run-button").disabled = !state.ready || state.running || !hasFiles || needsSnapshot;
  let hint = "";
  if (!state.ready) hint = "Loading CiteProof...";
  else if (state.running) hint = "Checking...";
  else if (!hasFiles) hint = "Add your files first.";
  else if (needsSnapshot) hint = "Choose the snapshot to replay.";
  $("run-hint").textContent = hint;
}

// What an error of each kind means, in plain words; the engine's own message goes under
// "Details". Kinds are the error codes of CiteProof (citeproof.errors).
function errorText(kind) {
  const k = kind || "";
  if (k === "snapshot.miss") {
    return "The snapshot has no recorded answer for a lookup this check needs, and Strict is on.";
  }
  if (k === "snapshot.integrity") return "The snapshot file is damaged or was changed after it was made.";
  if (k.startsWith("snapshot")) return "The snapshot file could not be used.";
  if (k.startsWith("input")) return "Some of the files could not be read.";
  if (k.startsWith("usage") || k.startsWith("config") || k.startsWith("rules")) {
    return "The settings of this check were not accepted.";
  }
  if (k.startsWith("engine") || k.startsWith("sandbox")) return "A program this check needs is not available here.";
  if (k.startsWith("storage")) return "The answers stored in this browser could not be read or written.";
  if (k === "internal") return "CiteProof stopped because of an internal error.";
  return "The check could not finish.";
}

// An error box: a heading, one sentence, an optional action and the technical detail folded away.
function fillError(box, { title, text, hint, detail, action }) {
  box.replaceChildren(element("h3", { class: "error-title" }, title), element("p", { class: "error-text" }, text));
  if (hint) box.append(element("p", { class: "error-text" }, hint));
  if (action) {
    const row = element("p", { class: "error-actions" });
    const button = element("button", { type: "button", class: "button" }, action.label);
    button.addEventListener("click", action.run);
    row.append(button);
    box.append(row);
  }
  if (detail) {
    const more = element("details", { class: "error-detail" });
    more.append(element("summary", {}, "Details"), element("pre", { class: "mono" }, detail));
    box.append(more);
  }
}

function checkAgain() {
  $("run-form").requestSubmit();
}

function showRunError(error) {
  const box = $("run-error");
  const kind = error.kind || "";
  let action = null;
  if (kind === "snapshot.miss" && $("strict").checked) {
    action = {
      label: "Untick Strict and check again",
      run: () => {
        $("strict").checked = false;
        checkAgain();
      },
    };
  } else if (!kind.startsWith("input") && !kind.startsWith("usage") && !kind.startsWith("config")) {
    action = { label: "Check again", run: checkAgain };
  }
  fillError(box, { title: "The check stopped", text: errorText(kind), hint: error.hint, detail: error.message, action });
  show(box, true);
  show($("results"), true);
  show($("result-body"), false);
  setState("error");
}

async function onSubmit(event) {
  event.preventDefault();
  if ($("run-button").disabled) return;
  const request = {
    command: document.querySelector('input[name="command"]:checked').value,
    mode: mode(),
    as_of: $("as-of").value || null,
    strict: $("strict").checked,
    contact_email: $("email").value.trim() || null,
    use_store: $("use-store").checked,
  };
  const files = [];
  for (const [path, file] of state.files) files.push({ path, data: await file.arrayBuffer() });
  let snapshot = null;
  if (request.mode === "replay") snapshot = await $("snapshot").files[0].arrayBuffer();
  state.running = true;
  state.runMode = request.mode;
  updateRunButton();
  setState("running");
  clearResults();
  show($("progress-panel"), true);
  $("progress-text").textContent = "Starting...";
  resetStages();
  state.runStarted = performance.now();
  tickElapsed();
  state.timer = setInterval(tickElapsed, 1000);
  worker.postMessage(
    { type: "run", request, files, snapshot },
    files.map((f) => f.data).concat(snapshot ? [snapshot] : []),
  );
}

function finishRun() {
  state.running = false;
  if (state.timer) clearInterval(state.timer);
  state.timer = null;
  show($("progress-panel"), false);
  updateRunButton();
}

// ---------------------------------------------------------------- results
function clearResults() {
  for (const url of state.urls) URL.revokeObjectURL(url);
  state.urls = [];
  $("report-frame").removeAttribute("srcdoc");
  $("report-details").open = false;
  $("result-overview").replaceChildren();
  show($("result-overview"), false);
  $("attention").replaceChildren();
  $("result-status").replaceChildren();
  show($("results"), false);
  show($("run-error"), false);
  show($("result-body"), false);
}

function blobUrl(bytes, type) {
  const url = URL.createObjectURL(new Blob([bytes], { type }));
  state.urls.push(url);
  return url;
}

function fact(dl, term, value, attrs) {
  dl.append(element("dt", {}, term));
  dl.append(element("dd", attrs || {}, value));
}

function countsText(counts) {
  const parts = Object.entries(counts)
    .filter(([, n]) => n > 0)
    .map(([k, n]) => n + " " + k.toLowerCase().replace(/_/g, " "));
  return parts.length ? parts.join(", ") : "none";
}

// Finding counts as the command line prints them: "3 errors, 1 warning, 8 notes".
const SEVERITY_WORDS = [
  ["error", "error", "errors"],
  ["warning", "warning", "warnings"],
  ["info", "note", "notes"],
];

function findingsText(counts) {
  const parts = [];
  for (const [key, one, many] of SEVERITY_WORDS) {
    const n = counts[key] || counts[key.toUpperCase()] || 0;
    if (n > 0) parts.push(n + " " + (n === 1 ? one : many));
  }
  return parts.length ? parts.join(", ") : "none";
}

// "Needs attention" and the final "Passed:" / "Failed:" line, in the command line's words.
function renderAttention(s) {
  const box = $("attention");
  box.replaceChildren();
  const gate = s.gate;
  if (gate) {
    const tone = gate.tone === "error" ? "error" : gate.tone === "warning" ? "warning" : "verified";
    // the line keeps the command line's exact words (its text is compared with it); the first
    // word is drawn as a status tag and the exit status is set apart
    const p = element("p", { class: "gate-line tone-" + tone, id: "gate-line" });
    const parts = /^(Passed|Failed)(:\s*)(.*?)(\s*\(exit status \d+\)\.?)?$/.exec(gate.text);
    if (parts) {
      p.append(
        element("strong", { class: "gate-tag" }, parts[1]),
        element("span", { class: "visually-hidden" }, parts[2]),
        element("span", { class: "gate-text" }, parts[3]),
      );
      if (parts[4]) p.append(element("span", { class: "gate-exit" }, parts[4]));
    } else {
      p.textContent = gate.text;
    }
    p.dataset.exitStatus = String(gate.exit_status);
    box.append(p);
  }
  const a = s.attention;
  // The findings tables above already name these keys: the lists are folded, except when
  // part of the input could not be read (that is not in the tables).
  const fold = (titleId, title, open) => {
    const details = element("details", { class: "attention-fold" });
    if (open) details.open = true;
    const summary = element("summary");
    summary.append(element("h3", { id: titleId }, title));
    details.append(summary);
    box.append(details);
    return details;
  };
  if (a && a.count > 0) {
    const group = fold("attention-title", "Needs attention (" + a.count + ")", a.incomplete.length > 0);
    const list = element("ul", { class: "attention-list", "aria-labelledby": "attention-title" });
    for (const line of a.incomplete) {
      const li = element("li");
      li.append(element("strong", { class: "tone-warning" }, "Incomplete"), ": " + line);
      list.append(li);
    }
    for (const f of a.findings) {
      const li = element("li");
      li.append(element("span", { class: "mono" }, f.key), " ");
      li.append(element("strong", { class: "tone-" + (f.tone === "warning" ? "warning" : "error") }, f.label));
      li.append(": " + f.detail);
      if (f.where) li.append(" ", element("span", { class: "muted mono" }, "(" + f.where + ")"));
      list.append(li);
    }
    if (a.uncited.length) {
      const li = element("li");
      li.append(
        element("strong", { class: "tone-warning" }, "Never cited"),
        " (" + a.uncited.length + "): ",
        element("span", { class: "mono" }, a.uncited.join(", ")),
      );
      list.append(li);
    }
    group.append(list);
  }
  if (a && a.closer_look.length) {
    const group = fold("closer-title", "Needs a closer look (" + a.closer_look.length + ")", false);
    const list = element("ul", { class: "attention-list", "aria-labelledby": "closer-title" });
    for (const f of a.closer_look) {
      const li = element("li");
      li.append(element("span", { class: "mono" }, f.key), " ");
      li.append(element("strong", { class: "tone-warning" }, f.label), ": " + f.detail);
      if (f.where) li.append(" ", element("span", { class: "muted mono" }, "(" + f.where + ")"));
      list.append(li);
    }
    group.append(list);
  }
  show(box, box.children.length > 0);
}

// The line under the results heading, as the app's run page has it: the state, then what ran.
function renderStatus(answer) {
  $("result-status").replaceChildren(
    element("span", { class: "badge tone-verified" }, "Finished"),
    " " + (answer.command === "check" ? "Full check" : "References only") + ", " + answer.mode + ", as of ",
    element("span", { class: "mono" }, answer.as_of),
    ", in " + (answer.elapsed_ms / 1000).toFixed(1) + " s.",
  );
}

function renderSummary(answer) {
  const s = answer.summary;
  renderStatus(answer);
  renderAttention(s);
  const dl = $("summary");
  dl.replaceChildren();
  fact(dl, "Result hash", answer.result_hash, { id: "result-hash", class: "hash mono" });
  fact(dl, "Snapshot", answer.snapshot_id, { id: "snapshot-id", class: "hash mono" });
  fact(dl, "Analysis", answer.command === "check" ? "Full check" : "References only");
  fact(dl, "Registries", answer.mode);
  fact(dl, "As of", answer.as_of);
  fact(dl, "Inputs", answer.inputs.join(", "), { class: "mono" });
  // Count publications like the command line does: one work found in the .bib, the .bbl and
  // the PDF is one reference, not three.
  const refs = s.publications !== undefined && s.publications !== s.references
    ? `${s.publications} (${s.references} records across the input files)`
    : String(s.references);
  fact(dl, "References", refs);
  if (answer.command === "check") fact(dl, "Citations", String(s.citations));
  fact(dl, "Verdicts", countsText(s.verdicts));
  fact(dl, "Findings", findingsText(s.issues));
  fact(dl, "Corrections", String(s.corrections));
  fact(dl, "Duplicate groups", String(s.duplicate_groups));
  fact(dl, "Time", (answer.elapsed_ms / 1000).toFixed(1) + " s");
  const notes = $("notes");
  notes.replaceChildren();
  for (const r of s.renders_unavailable) notes.append(element("li", {}, "Style rendering unavailable: " + r));
  for (const n of answer.notes) notes.append(element("li", {}, n));
  if (answer.store_saved === false) {
    notes.append(element("li", {}, "This browser did not allow storing the registry answers."));
  }
  show(notes, notes.children.length > 0);
}

// ---------------------------------------------------------------- overview board
// The run at a glance, as the app's run overview shows it: the sentence, the numbers board and
// the findings tables. They are read from the report the run produced (an inert document from
// DOMParser: no script in it runs and nothing is loaded) and rebuilt here from text and known
// class names only; no node or markup of the report is inserted into this page.
const TALLY_KINDS = ["error", "warning", "fix", "ok", "neutral"];
const TONES = ["error", "warning", "info", "verified", "corrected", "neutral"];

// Without the report's board: one row per verdict, counted per record, in the board's order.
const VERDICT_ROWS = [
  ["LIKELY_FABRICATED", "error", "Likely fabricated"],
  ["ID_POINTS_ELSEWHERE", "error", "Identifier points elsewhere"],
  ["IDENTIFIER_CONFLICT", "warning", "Identifier conflict"],
  ["HYBRID_SUSPECTED", "warning", "Hybrid suspected"],
  ["AMBIGUOUS", "warning", "Ambiguous"],
  ["METADATA_MISMATCH", "warning", "Metadata mismatch"],
  ["VERIFIED_WITH_CORRECTIONS", "fix", "Verified with corrections"],
  ["VERIFIED", "ok", "Verified"],
  ["UNVERIFIED", "neutral", "Unverified"],
  ["UNRESOLVED", "neutral", "Unresolved"],
  ["NOT_CHECKED", "neutral", "Not checked"],
];

function classFrom(el, prefix, allowed) {
  if (!el) return null;
  for (const name of el.classList) {
    if (name.startsWith(prefix) && allowed.includes(name.slice(prefix.length))) return name.slice(prefix.length);
  }
  return null;
}

function cleanText(el) {
  return el ? el.textContent.replace(/\s+/g, " ").trim() : "";
}

// the label of a board row without its note
function ownText(el) {
  let text = "";
  for (const node of el.childNodes) if (node.nodeType === Node.TEXT_NODE) text += node.textContent;
  return text.replace(/\s+/g, " ").trim();
}

function boardFromReport(doc) {
  const col = doc.querySelector("section.tally-col");
  const title = col && col.querySelector(".tally-title");
  if (!col || !title) return null;
  const rows = [];
  for (const li of col.querySelectorAll("li.tally-row")) {
    const kind = classFrom(li, "is-", TALLY_KINDS);
    const count = parseInt(li.dataset.count, 10);
    const label = li.querySelector(".tally-label");
    if (!kind || !(count > 0) || !label) continue;
    rows.push({ kind, count, label: ownText(label), note: cleanText(label.querySelector(".tally-note")) });
  }
  return { title: cleanText(title), rows };
}

function boardFromVerdicts(answer) {
  const verdicts = (answer.summary && answer.summary.verdicts) || {};
  const rows = [];
  for (const [code, kind, label] of VERDICT_ROWS) {
    const count = verdicts[code] || 0;
    if (count > 0) rows.push({ kind, count, label, note: "" });
  }
  const sum = rows.reduce((n, r) => n + r.count, 0);
  return { title: sum + (sum === 1 ? " record" : " records"), rows };
}

function renderTally(board) {
  const col = element("section", { class: "tally-col", "aria-labelledby": "overview-board-title" });
  col.append(element("h3", { id: "overview-board-title", class: "tally-title" }, board.title));
  if (!board.rows.length) return col;
  const list = element("ol", { class: "tally" });
  for (const row of board.rows) {
    const li = element("li", { class: "tally-row is-" + row.kind, "data-count": String(row.count) });
    const label = element("span", { class: "tally-label" }, row.label);
    if (row.note) label.append(element("span", { class: "tally-note" }, row.note));
    const inner = element("span");
    inner.append(element("span", { class: "tally-n" }, String(row.count)), label);
    li.append(inner);
    list.append(li);
  }
  col.append(list);
  const ns = "http://www.w3.org/2000/svg";
  const sum = board.rows.reduce((n, r) => n + r.count, 0);
  const svg = document.createElementNS(ns, "svg");
  for (const [k, v] of Object.entries({ class: "strip", viewBox: `0 0 ${sum} 12`, preserveAspectRatio: "none", "aria-hidden": "true", focusable: "false" })) {
    svg.setAttribute(k, v);
  }
  let x = 0;
  for (const row of board.rows) {
    const rect = document.createElementNS(ns, "rect");
    for (const [k, v] of Object.entries({ class: "s-" + row.kind, x: String(x), y: "0", width: String(row.count), height: "12" })) {
      rect.setAttribute(k, v);
    }
    svg.append(rect);
    x += row.count;
  }
  col.append(svg);
  return col;
}

// The affected keys of a finding, one per line (a key is never broken inside).
function affectedCell(cell) {
  const td = element("td", { class: "affected", "data-label": "Affected" });
  const keys = cell
    ? [...cell.children].filter((el) => ["A", "SPAN"].includes(el.tagName) && !el.classList.contains("muted") && !el.classList.contains("secondary-key"))
    : [];
  if (!keys.length) {
    td.append(element("span", { class: "muted" }, cell ? cleanText(cell) || "none" : "none"));
    return td;
  }
  const list = element("ul", { class: "keys" });
  for (const key of keys) {
    const li = element("li");
    li.append(element("code", {}, cleanText(key)));
    list.append(li);
  }
  td.append(list);
  return td;
}

function renderFindings(table) {
  const caption = cleanText(table.querySelector("caption"));
  const wrap = element("div", { class: "table-wrap" });
  const out = element("table", { class: "findings" });
  out.append(element("caption", {}, caption));
  const rows = [...table.querySelectorAll("tbody tr[data-finding]")];
  if (rows.length) {
    const head = element("thead");
    const tr = element("tr");
    tr.append(
      element("th", { scope: "col" }, "Finding"),
      element("th", { scope: "col", class: "num" }, "Count"),
      element("th", { scope: "col" }, "Affected"),
    );
    head.append(tr);
    out.append(head);
  }
  const body = element("tbody");
  for (const row of rows) {
    const badge = row.querySelector("th .badge");
    const cells = row.querySelectorAll("td");
    const tr = element("tr");
    const th = element("th", { scope: "row" });
    const tone = classFrom(badge, "tone-", TONES) || "neutral";
    th.append(element("span", { class: "badge tone-" + tone }, cleanText(badge)));
    const explanation = cleanText(row.querySelector("th .muted"));
    if (explanation) th.append(element("div", { class: "muted" }, explanation));
    tr.append(th);
    tr.append(element("td", { class: "num", "data-label": "Count" }, cleanText(row.querySelector("td.num"))));
    tr.append(affectedCell(cells.length ? cells[cells.length - 1] : null));
    body.append(tr);
  }
  const none = table.querySelector("tr.findings-none td");
  if (none) {
    const tr = element("tr", { class: "findings-none" });
    tr.append(element("td", { colspan: "3" }, cleanText(none)));
    body.append(tr);
  }
  out.append(body);
  wrap.append(out);
  return wrap;
}

function renderOverview(doc, answer) {
  const box = $("result-overview");
  box.replaceChildren();
  box.className = "result-overview board";
  const fromReport = doc ? boardFromReport(doc) : null;
  const board = fromReport || boardFromVerdicts(answer);
  // the sentence and the findings come from the report only; this page writes no sentence of
  // its own about the result
  const summary = element("div", { class: "summary" });
  const heading = fromReport ? doc.querySelector("#summary-title > span") : null;
  if (heading) {
    const p = element("p", { class: "headline", role: "heading", "aria-level": "3" });
    const key = heading.classList.contains("headline-key")
      ? "headline-key"
      : heading.classList.contains("headline-calm")
        ? "headline-calm"
        : null;
    p.append(element("span", key ? { class: key } : {}, cleanText(heading)));
    summary.append(p);
    const rest = cleanText(doc.querySelector("p.headline-rest"));
    if (rest) summary.append(element("p", { class: "headline-rest" }, rest));
    const lead = cleanText(doc.querySelector("#summary p.lead"));
    if (lead) summary.append(element("p", { class: "lead" }, lead));
    const action = cleanText(doc.querySelector("p.primary-action a"));
    if (action) {
      const next = element("p", { class: "next-step" }, "Start with: " + action + ", ");
      next.append(element("a", { href: "#report-details" }, "in the full report below"), ".");
      summary.append(next);
    }
  }
  if (summary.children.length) box.append(summary);
  box.append(renderTally(board));
  if (fromReport) {
    const findings = element("div", { class: "board-findings" });
    for (const id of ["key-findings", "other-findings"]) {
      const table = doc.getElementById(id);
      if (table) findings.append(renderFindings(table));
    }
    if (findings.children.length) box.append(findings);
  }
  if (!summary.children.length) box.classList.add("is-board-only");
  show(box, board.rows.length > 0 || summary.children.length > 0);
}

function addDownload(list, label, name, url, size) {
  const li = element("li", { class: "download-row" });
  const a = element("a", { href: url, download: name }, label);
  li.append(a, " ", element("span", { class: "muted mono" }, name + ", " + formatBytes(size)));
  list.append(li);
}

function renderDownloads(answer, outputs, snapshot) {
  const list = $("downloads");
  const more = $("downloads-more");
  list.replaceChildren();
  more.replaceChildren();
  const order = Object.keys(DOWNLOAD_LABELS);
  const rank = (name) => (order.indexOf(name) < 0 ? order.length : order.indexOf(name));
  const listed = answer.outputs.slice();
  listed.sort((a, b) => rank(a.name) - rank(b.name) || a.name.localeCompare(b.name));
  for (const item of listed) {
    const url = blobUrl(outputs[item.name], item.media_type);
    const target = MAIN_DOWNLOADS.includes(item.name) ? list : more;
    addDownload(target, DOWNLOAD_LABELS[item.name] || item.name, item.name.split("/").pop(), url, item.size);
  }
  if (snapshot) {
    const name = "citeproof-" + answer.snapshot_id.replace(/[^A-Za-z0-9]/g, "").slice(0, 16) + ".cpsnap";
    const url = blobUrl(snapshot, "application/zip");
    addDownload(list, "Evidence snapshot, to replay this check (.cpsnap)", name, url, snapshot.length);
  }
  $("downloads-more-count").textContent = String(more.children.length);
  show($("downloads-more-box"), more.children.length > 0);
}

// The report is shown in a sandboxed srcdoc frame, whose relative links resolve against this
// page's address. The report's own links point inside it ("#issues"): keep them on the frame's
// document ("about:srcdoc#issues") so that they scroll the report instead of loading this page.
function frameHtml(html) {
  return html.replace(/(<a\b[^>]*?\shref=)(["'])#/gi, "$1$2about:srcdoc#");
}

function onDone(m) {
  finishRun();
  const answer = m.answer;
  if (!answer.ok) {
    showRunError(answer.error);
    return;
  }
  renderSummary(answer);
  renderDownloads(answer, m.outputs, m.snapshot);
  const html = m.outputs["report.html"];
  const text = html ? new TextDecoder().decode(html) : "";
  renderOverview(text ? new DOMParser().parseFromString(text, "text/html") : null, answer);
  // srcdoc, not a blob: URL: the sandboxed frame has an opaque origin and may not load blobs.
  if (html) $("report-frame").srcdoc = frameHtml(text);
  show($("report-frame"), Boolean(html));
  show($("report-details"), Boolean(html));
  show($("results"), true);
  show($("result-body"), true);
  setState("done");
  $("results-title").focus();
  worker.postMessage({ type: "store-size" });
  announceFinishedCheck();
}

// Tell the page that an online check finished. The event carries no data at all. The page of
// this folder does nothing with it; only the public website, when it is built with visit
// counting switched on, adds a script that counts it (see the website's privacy page).
// Offline checks and replays promise to contact nothing, so they are never announced.
function announceFinishedCheck() {
  if (state.runMode !== "online") return;
  document.dispatchEvent(new CustomEvent("citeproof:check-finished"));
}

// ---------------------------------------------------------------- wiring
function wire() {
  const zone = $("dropzone");
  zone.addEventListener("dragover", (e) => {
    e.preventDefault();
    zone.classList.add("is-dragover");
  });
  zone.addEventListener("dragleave", () => zone.classList.remove("is-dragover"));
  zone.addEventListener("drop", (e) => {
    onDrop(e).catch((err) => showRunError({ message: "The dropped files could not be read: " + err, hint: null }));
  });
  $("files").addEventListener("change", (e) => onPick(e.target));
  $("folder").addEventListener("change", (e) => onPick(e.target));
  $("clear-files").addEventListener("click", () => {
    state.files.clear();
    renderFileList();
  });
  for (const radio of document.querySelectorAll('input[name="mode"]')) {
    radio.addEventListener("change", () => {
      show($("snapshot-field"), mode() === "replay");
      updateRunButton();
    });
  }
  $("snapshot").addEventListener("change", () => {
    const file = $("snapshot").files[0];
    $("snapshot-name").textContent = file ? file.name : "No snapshot chosen.";
    updateRunButton();
  });
  $("clear-store").addEventListener("click", () => worker.postMessage({ type: "store-clear" }));
  $("run-form").addEventListener("submit", (e) => {
    onSubmit(e).catch((err) => {
      finishRun();
      showRunError({ message: "The files could not be read: " + err, hint: null });
    });
  });
  $("cancel-run").addEventListener("click", cancelRun);
  $("results-title").setAttribute("tabindex", "-1");
  wireResultNav();
  startWorker();
}

// A link to the full report opens it: the report is folded away until it is asked for.
function wireResultNav() {
  document.addEventListener("click", (event) => {
    const link = event.target.closest('a[href="#report-details"]');
    if (link) $("report-details").open = true;
  });
}

wire();
