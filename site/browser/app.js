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
    const box = $("loading-error");
    box.textContent =
      "CiteProof could not start in this browser: " +
      m.message +
      ". Use a current version of Chrome, Edge, Firefox or Safari, or install CiteProof on your computer.";
    show(box, true);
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
  $("progress-elapsed").textContent = "Running for " + seconds + " s. Large PDF files can take a few minutes.";
}

function onProgress(m) {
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
  for (const name of names) {
    list.append(element("li", {}, name + " (" + formatBytes(state.files.get(name).size) + ")"));
  }
  show($("clear-files"), names.length > 0);
  updateRunButton();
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

function showRunError(error) {
  const box = $("run-error");
  box.replaceChildren(element("p", {}, error.message));
  if (error.hint) box.append(element("p", {}, error.hint));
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
  $("attention").replaceChildren();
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
    const p = element("p", { class: "gate-line tone-" + tone, id: "gate-line" }, gate.text);
    p.dataset.exitStatus = String(gate.exit_status);
    box.append(p);
  }
  const a = s.attention;
  if (a && a.count > 0) {
    box.append(element("h3", { id: "attention-title" }, "Needs attention (" + a.count + ")"));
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
    box.append(list);
  }
  if (a && a.closer_look.length) {
    box.append(element("h3", { id: "closer-title" }, "Needs a closer look (" + a.closer_look.length + ")"));
    const list = element("ul", { class: "attention-list", "aria-labelledby": "closer-title" });
    for (const f of a.closer_look) {
      const li = element("li");
      li.append(element("span", { class: "mono" }, f.key), " ");
      li.append(element("strong", { class: "tone-warning" }, f.label), ": " + f.detail);
      if (f.where) li.append(" ", element("span", { class: "muted mono" }, "(" + f.where + ")"));
      list.append(li);
    }
    box.append(list);
  }
  show(box, box.children.length > 0);
}

function renderSummary(answer) {
  const s = answer.summary;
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

function addDownload(list, label, name, url, size) {
  const li = element("li");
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
  // srcdoc, not a blob: URL: the sandboxed frame has an opaque origin and may not load blobs.
  if (html) $("report-frame").srcdoc = frameHtml(new TextDecoder().decode(html));
  show($("report-frame"), Boolean(html));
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
  $("snapshot").addEventListener("change", updateRunButton);
  $("clear-store").addEventListener("click", () => worker.postMessage({ type: "store-clear" }));
  $("run-form").addEventListener("submit", (e) => {
    onSubmit(e).catch((err) => {
      finishRun();
      showRunError({ message: "The files could not be read: " + err, hint: null });
    });
  });
  $("cancel-run").addEventListener("click", cancelRun);
  $("results-title").setAttribute("tabindex", "-1");
  startWorker();
}

wire();
