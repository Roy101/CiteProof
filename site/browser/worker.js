// CiteProof browser edition: the worker that runs the Python analysis.
//
// The Python runtime (Pyodide) and every package are loaded from this site's own
// "pyodide/" folder, checked against the SHA-256 sums of "pyodide/pyodide-lock.json".
// The user's files are written into the runtime's in-memory file system; they never
// leave the browser. Registry lookups (online mode only) are the only network traffic.
//
// Messages from the page:
//   {type: "init"}
//   {type: "run", request, files: [{path, data}], snapshot}
//   {type: "store-size"} / {type: "store-clear"}
// Messages to the page:
//   {type: "loading", text, percent}, {type: "ready", env}, {type: "failed", message}
//   {type: "progress", stage, done, total}
//   {type: "done", answer, outputs: {name: bytes}, snapshot}
//   {type: "store", bytes}

import { loadPyodide } from "./pyodide/pyodide.mjs";

const JOB = "/tmp/citeproof-job";
const TEX_ROOT = "/opt/citeproof";
const DB_NAME = "citeproof";
const DB_STORE = "kv";
const STORE_KEY = "user-store";

let pyodide = null;
let runJobJson = null;
let texTree = null;

// ---------------------------------------------------------------- IndexedDB (stored answers)
function openDb() {
  return new Promise((resolve, reject) => {
    const req = indexedDB.open(DB_NAME, 1);
    req.onupgradeneeded = () => req.result.createObjectStore(DB_STORE);
    req.onsuccess = () => resolve(req.result);
    req.onerror = () => reject(req.error);
  });
}

async function dbOp(mode, op) {
  const db = await openDb();
  try {
    return await new Promise((resolve, reject) => {
      const tx = db.transaction(DB_STORE, mode);
      const req = op(tx.objectStore(DB_STORE));
      tx.oncomplete = () => resolve(req.result);
      tx.onerror = () => reject(tx.error);
      tx.onabort = () => reject(tx.error);
    });
  } finally {
    db.close();
  }
}

async function loadStore() {
  try {
    const value = await dbOp("readonly", (s) => s.get(STORE_KEY));
    return value instanceof ArrayBuffer ? new Uint8Array(value) : null;
  } catch (err) {
    return null; // IndexedDB unavailable (private window): the run keeps answers in memory only
  }
}

async function saveStore(bytes) {
  try {
    const copy = bytes.slice().buffer;
    await dbOp("readwrite", (s) => s.put(copy, STORE_KEY));
    return true;
  } catch (err) {
    return false;
  }
}

async function clearStore() {
  try {
    await dbOp("readwrite", (s) => s.delete(STORE_KEY));
  } catch (err) {
    // nothing stored
  }
}

// ---------------------------------------------------------------- runtime
function post(message, transfer) {
  self.postMessage(message, transfer || []);
}

function hex(buffer) {
  return [...new Uint8Array(buffer)].map((b) => b.toString(16).padStart(2, "0")).join("");
}

// The official BibTeX styles shipped with the page (texmf/...), each checked against the
// SHA-256 that bundle.json lists for it. Returns the tree's folder, or null without styles.
async function installTexStyles() {
  const manifest = await (await fetch(new URL("./bundle.json", import.meta.url))).json();
  const styles = manifest.tex_styles || [];
  if (!styles.length) return null;
  for (const rel of styles) {
    const response = await fetch(new URL("./" + rel, import.meta.url));
    if (!response.ok) throw new Error("could not load " + rel);
    const data = await response.arrayBuffer();
    const digest = hex(await crypto.subtle.digest("SHA-256", data));
    if (digest !== manifest.files[rel]) throw new Error(rel + " does not match its checksum");
    writeFile(TEX_ROOT + "/" + rel, new Uint8Array(data));
  }
  return TEX_ROOT + "/" + styles[0].split("/")[0];
}

async function init() {
  const base = new URL("./pyodide/", import.meta.url).href;
  post({ type: "loading", text: "Starting the Python runtime", percent: 10 });
  pyodide = await loadPyodide({
    indexURL: base,
    lockFileURL: base + "pyodide-lock.json",
    env: { RAPIDFUZZ_IMPLEMENTATION: "python", HOME: "/home/pyodide" },
    stdout: () => {},
    stderr: () => {},
  });
  post({ type: "loading", text: "Loading CiteProof and its libraries", percent: 40 });
  await pyodide.loadPackage(["citeproof"], { messageCallback: () => {}, errorCallback: () => {} });
  post({ type: "loading", text: "Preparing the rules", percent: 85 });
  texTree = await installTexStyles();
  const env = pyodide.runPython(
    [
      "import json",
      "from citeproof.browser.runner import environment_info, run_job_json",
      "json.dumps(environment_info())",
    ].join("\n"),
  );
  runJobJson = pyodide.globals.get("run_job_json");
  post({ type: "ready", env: JSON.parse(env) });
}

function removeTree(path) {
  const FS = pyodide.FS;
  const info = FS.analyzePath(path);
  if (!info.exists) return;
  if (FS.isDir(info.object.mode)) {
    for (const name of FS.readdir(path)) {
      if (name !== "." && name !== "..") removeTree(path + "/" + name);
    }
    FS.rmdir(path);
  } else {
    FS.unlink(path);
  }
}

function safeParts(path) {
  const parts = String(path).replace(/\\/g, "/").split("/");
  const kept = parts.filter((p) => p !== "" && p !== "." && p !== "..");
  return kept.length ? kept : null;
}

function writeFile(path, data) {
  const FS = pyodide.FS;
  const slash = path.lastIndexOf("/");
  if (slash > 0) FS.mkdirTree(path.slice(0, slash));
  FS.writeFile(path, data);
}

function readOptional(path) {
  const info = pyodide.FS.analyzePath(path);
  return info.exists ? pyodide.FS.readFile(path) : null;
}

async function run(message) {
  removeTree(JOB);
  pyodide.FS.mkdirTree(JOB + "/project");
  for (const file of message.files) {
    const parts = safeParts(file.path);
    if (parts) writeFile(JOB + "/project/" + parts.join("/"), new Uint8Array(file.data));
  }
  if (message.snapshot) writeFile(JOB + "/snapshot-in.cpsnap", new Uint8Array(message.snapshot));
  const request = message.request;
  if (request.use_store && request.mode !== "replay") {
    const image = await loadStore();
    if (image) writeFile(JOB + "/store-in.sqlite", image);
  }
  const onProgress = (stage, done, total) => post({ type: "progress", stage, done, total });
  const answerText = runJobJson(JOB, JSON.stringify(request), onProgress, texTree);
  const answer = JSON.parse(answerText);
  const outputs = {};
  const transfer = [];
  let snapshot = null;
  if (answer.ok) {
    for (const item of answer.outputs) {
      const bytes = pyodide.FS.readFile(JOB + "/out/" + item.name);
      outputs[item.name] = bytes;
      transfer.push(bytes.buffer);
    }
    if (answer.snapshot) {
      snapshot = pyodide.FS.readFile(JOB + "/" + answer.snapshot);
      transfer.push(snapshot.buffer);
    }
    if (answer.store) {
      const image = readOptional(JOB + "/" + answer.store);
      if (image) answer.store_saved = await saveStore(image);
    }
  }
  removeTree(JOB);
  post({ type: "done", answer, outputs, snapshot }, transfer);
}

async function storeSize() {
  const image = await loadStore();
  post({ type: "store", bytes: image ? image.length : 0 });
}

let queue = Promise.resolve();

self.onmessage = (event) => {
  const message = event.data;
  queue = queue.then(async () => {
    try {
      if (message.type === "init") await init();
      else if (message.type === "run") await run(message);
      else if (message.type === "store-size") await storeSize();
      else if (message.type === "store-clear") {
        await clearStore();
        await storeSize();
      }
    } catch (err) {
      const text = err && err.message ? err.message : String(err);
      post({ type: "failed", phase: message.type, message: text.split("\n").slice(-3).join("\n") });
    }
  });
};
