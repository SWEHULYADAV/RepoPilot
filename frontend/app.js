"use strict";

const state = { view: "home", project: "", advanced: false, projectStatus: null, confirmResolver: null, busy: false, changesOffset: 0, changesLimit: 400, diffPath: "", diffStaged: false };
const $ = (id) => document.getElementById(id);
const escapeHTML = (value) => String(value ?? "").replace(/[&<>'"]/g, (ch) => ({"&":"&amp;","<":"&lt;",">":"&gt;","'":"&#39;",'"':"&quot;"}[ch]));

function repoUrl(repo) {
  if (!repo) return "#";
  const full = typeof repo === "string" ? repo : (repo.html_url || repo.url || repo.full_name || "");
  if (/^https?:\/\//i.test(full)) return full;
  const name = typeof repo === "object" ? repo.full_name : full;
  return name && name.includes("/") ? `https://github.com/${encodeURI(name)}` : "#";
}

// The backend mints a random token per launch and refuses any API call that
// does not carry it, so another process on this machine cannot drive Git or
// GitHub with the user's credentials just by knowing the port. The server
// plants it in a meta tag on our own page; nothing else can read it.
const API_TOKEN = (() => {
  const meta = document.querySelector('meta[name="grw-api-token"]');
  return meta ? meta.getAttribute("content") || "" : "";
})();

async function fetchJSON(url, options = {}) {
  const request = { method: options.method || "GET", headers: {"Accept":"application/json"} };
  if (API_TOKEN) request.headers["X-GRW-Token"] = API_TOKEN;
  if (options.body !== undefined) {
    request.headers["Content-Type"] = "application/json";
    request.body = JSON.stringify(options.body);
  }
  if (options.signal) request.signal = options.signal;
  let response;
  try {
    response = await fetch(url, request);
  } catch (cause) {
    if (cause && cause.name === "AbortError") throw cause;
    // A dead backend reaches the browser as an opaque "Failed to fetch". Two
    // different situations hide behind it, and the old single sentence gave
    // the wrong advice for one of them: a page left open from an app that has
    // since closed keeps working as a document, so every request fails while
    // the tab looks fine -- and reloading that same address cannot help,
    // because nothing is listening there any more. Naming the address is what
    // lets the user tell the two apart.
    const origin = (self.location && self.location.origin) || "the address this page was opened from";
    throw new Error(
      `Cannot reach this app's backend at ${origin}. The app process is no longer ` +
      "listening there. Open GitRepoWorkbench again and use the address it shows " +
      "(or the app window) - reloading this tab will not bring the old one back."
    );
  }
  let data = {};
  try { data = await response.json(); } catch (_) { data = { error: `HTTP ${response.status}` }; }
  if (!response.ok) throw new Error(data.error || `HTTP ${response.status}`);
  return data;
}

function setOperation(text) { $("operation-state").textContent = text || "Ready"; }

const MAX_LOG_ENTRIES = 400;
function logActivity(message, kind = "info") {
  const box = $("activity-log");
  if (!box) return;
  const stamp = new Date().toLocaleTimeString();
  const line = `[${stamp}] ${kind === "error" ? "ERROR ": ""}${message}`;
  const first = box.dataset.placeholder === "1";
  box.textContent = first ? line : `${box.textContent}\n${line}`;
  box.dataset.placeholder = "0";
  const count = box.textContent.split("\n").length;
  if (count > MAX_LOG_ENTRIES) box.textContent = box.textContent.split("\n").slice(-MAX_LOG_ENTRIES).join("\n");
  const label = $("activity-count");
  if (label) label.textContent = `${Math.min(count, MAX_LOG_ENTRIES)} entries`;
  box.scrollTop = box.scrollHeight;
}

class ActivityReport {
  write(text) { logActivity(text.trim()); }
  error(text) { logActivity(text.trim(), "error"); }
}
let activityReport = null;
function toast(message, kind = "info", { log = true } = {}) {
  const node = document.createElement("div");
  node.className = `toast ${kind === "error" ? "error" : ""}`;
  node.textContent = message;
  $("toast-region").appendChild(node);
  window.setTimeout(() => node.remove(), 4500);
  // `log: false` is for callers that write a richer line to the activity log
  // themselves. Without it every failure appeared twice -- once bare, once
  // prefixed with the operation -- because run() both toasts and logs.
  if (log) logActivity(message, kind === "error" ? "error" : "info");
}

// ---------------------------------------------------------------------------
// Live progress. Every operation in the app funnels through run(), so this is
// the single place that answers "is something happening, what, and how long?".
// The status card is fixed to the viewport on purpose: the workspace scrolls,
// and a banner in normal flow disappears exactly when a long operation is
// started from a panel further down the page.
// ---------------------------------------------------------------------------
const OP_STAGES = {
  push: [[0, "Contacting the remote…"], [4, "Uploading objects to the remote…"], [15, "Remote is processing the push…"], [45, "Still uploading — big repositories take a while…"]],
  pull: [[0, "Contacting the remote…"], [4, "Downloading new commits…"], [15, "Merging into your branch…"], [45, "Still working — large histories take a while…"]],
  fetch: [[0, "Contacting the remote…"], [4, "Downloading refs and objects…"], [20, "Still fetching — large repositories take a while…"]],
  clone: [[0, "Contacting the remote…"], [5, "Receiving objects — this can take minutes for big repositories…"], [40, "Still cloning — keep the window open…"]],
  search: [[0, "Understanding your task…"], [6, "Running GitHub queries…"], [18, "Reading evidence for the top candidates…"], [40, "Scoring and ranking…"], [75, "Almost done…"]],
  github: [[0, "Talking to GitHub…"], [8, "Still waiting on GitHub…"], [30, "GitHub is slow right now — still waiting…"]],
  local: [[0, "Running the Git command…"], [8, "Still running — large working trees take longer…"], [40, "Still running. Keep the window open."]],
};
function stagesFor(label) {
  const key = String(label || "").toLowerCase();
  if (key.includes("push")) return OP_STAGES.push;
  if (key.includes("pull") && !key.includes("pull request")) return OP_STAGES.pull;
  if (key.includes("fetch") || key.includes("sync")) return OP_STAGES.fetch;
  if (key.includes("clon")) return OP_STAGES.clone;
  if (key.includes("search") || key.includes("enhanc")) return OP_STAGES.search;
  if (key.includes("github") || key.includes("pull request") || key.includes("issue") || key.includes("release") || key.includes("workflow") || key.includes("sign") || key.includes("repository")) return OP_STAGES.github;
  return OP_STAGES.local;
}

let progressTimer = null;
let progressHideTimer = null;
let progressStarted = 0;
let progressStageText = "";
let progressDetailText = "";
const LF = String.fromCharCode(10);
// Operations call these to say what they are doing and what came back.
function progressStage(text) {
  progressStageText = String(text || "");
  const el = $("busy-banner-stage");
  if (el && progressStageText) el.textContent = progressStageText;
}
function progressDetail(text) { progressDetailText = String(text || "").trim(); }
function resultHighlight(text) {
  const rows = String(text || "").split(LF).map((row) => row.trim()).filter(Boolean);
  if (!rows.length) return "";
  const refUpdate = rows.filter((row) => row.includes("->")).pop();
  return refUpdate || rows[rows.length - 1];
}

function startProgress(label) {
  if (progressHideTimer) { window.clearTimeout(progressHideTimer); progressHideTimer = null; }
  progressStarted = Date.now();
  progressStageText = "";
  progressDetailText = "";
  const stages = stagesFor(label);
  const banner = $("busy-banner");
  const icon = $("busy-banner-icon");
  const cancelBtn = $("operation-cancel");
  if (cancelBtn) cancelBtn.classList.add("hidden");
  const closeBtn = $("busy-banner-close");
  if (banner) banner.classList.remove("hidden", "is-ok", "is-error");
  if (icon) { icon.className = "spinner"; icon.textContent = ""; }
  if (closeBtn) closeBtn.classList.add("hidden");
  const tick = () => {
    const secs = Math.round((Date.now() - progressStarted) / 1000);
    setOperation(`${label}… (${secs}s)`);
    const timerEl = $("operation-timer");
    if (timerEl) { timerEl.textContent = `${secs}s elapsed`; timerEl.classList.remove("hidden"); }
    if (!banner) return;
    $("busy-banner-text").textContent = label;
    $("busy-banner-time").textContent = `${secs}s`;
    if (!progressStageText) {
      const stage = [...stages].reverse().find(([at]) => secs >= at);
      $("busy-banner-stage").textContent = stage ? stage[1] : stages[0][1];
    }
  };
  tick();
  progressTimer = window.setInterval(tick, 1000);
}

function stopProgress(ok, label = "Operation", detail = "", state = "") {
  if (progressTimer) { window.clearInterval(progressTimer); progressTimer = null; }
  const secs = ((Date.now() - progressStarted) / 1000).toFixed(1);
  const timerEl = $("operation-timer");
  if (timerEl) timerEl.classList.add("hidden");
  // A failure must say what went wrong right here; sending the user off to
  // the activity log for the reason is not an error message.
  const highlight = String(detail || "").trim() || resultHighlight(progressDetailText);
  const mode = state || (ok ? "ok" : "error");
  setOperation(`${mode === "ok" ? "Done" : mode === "note" ? "Not set up" : "Failed"}: ${label} - ${secs}s${highlight ? "· " + highlight : ""}`);
  const banner = $("busy-banner");
  if (!banner) return;
  banner.classList.remove("is-ok", "is-error", "is-note");
  banner.classList.add(mode === "ok" ? "is-ok" : mode === "note" ? "is-note" : "is-error");
  const icon = $("busy-banner-icon");
  if (icon) { icon.className = "done-mark"; icon.textContent = mode === "ok" ? "✓" : mode === "note" ? "!" : "?"; }
  $("busy-banner-text").textContent = `${label} - ${mode === "ok" ? "done" : mode === "note" ? "needs setup" : "failed"} in ${secs}s`;
  $("busy-banner-stage").textContent = highlight || (mode === "ok" ? "Finished. Details are in the activity log." : mode === "note" ? "Nothing is broken — this optional integration is just not switched on yet." : "The operation failed - see the activity log.");
  $("busy-banner-time").textContent = `${secs}s`;
  const closeBtn = $("busy-banner-close");
  if (closeBtn) closeBtn.classList.remove("hidden");
  progressHideTimer = window.setTimeout(() => { banner.classList.add("hidden"); progressHideTimer = null; }, ok ? 9000 : 20000);
}

// Read-only lookups are safe to run alongside a slow operation, so the
// one-at-a-time guard does not apply to them. Anything that mutates a
// repository stays serialised: the backend already holds a per-repo lock, so
// letting a second one through would only make it queue invisibly and look
// even more stuck.
const CONCURRENT_SAFE = new Set([
  "status", "branches", "remotes", "log", "show_commit", "tags", "reflog",
  "stash_list", "worktrees", "list_trash", "conflicts", "conflict_detail",
  "diff", "compare", "remote_test", "lfs_available", "lfs_ls_files",
  "lfs_tracked_patterns", "notes_list", "notes_show", "blame", "cherry",
  "describe", "count_objects", "fsck", "prune", "bisect_state",
  "submodule_status", "hooks_list", "hook_show", "replace_list", "grafts_show",
  "filter_repo_available",
]);

let runningOperation = null;
let opSeq = 0;
// The cancel token of the run() whose callback is currently executing, or
// null outside one. gitAction/githubAction read it when they build the
// request body, so the server can map the request to its child process.
// Save/restore discipline in run() keeps overlapping lookups from leaking a
// token into each other (see the comment on gitAction).
let currentRunToken = null;

function cancelRunningOperation() {
  if (!runningOperation) { toast("Nothing is running.", "info"); return; }
  const label = runningOperation.label;
  const token = runningOperation.token;
  runningOperation.cancelled = true;
  const cancelBtn = $("operation-cancel");
  if (cancelBtn) cancelBtn.classList.add("hidden");
  try { runningOperation.controller.abort(); } catch (_) {}
  // Aborting the fetch only stops the waiting. The git/gh process on the
  // server keeps running unless told otherwise, so ask it to stop too — and
  // say honestly which of the two happened.
  if (token) {
    fetchJSON("/api/cancel", {method: "POST", body: {token}}).then((data) => {
      if (data && data.killed) {
        toast(`${label} stopped.`, "info");
        logActivity(`${label} stopped on the server as well. ${data.reason || ""}`.trim());
      } else {
        logActivity(`${label} cancelled locally. Server: ${(data && data.reason) || "nothing was running there"}.`);
      }
    }).catch(() => {
      logActivity(`${label} cancelled locally; the server could not be reached to stop it.`);
    });
  }
  stopProgress(false, label, "Cancelled.");
  toast(`${label} cancelled.`, "info");
  logActivity(`${label} cancelled.`);
}

async function run(label, fn, options = {}) {
  const concurrentSafe = options.concurrentSafe === true
    || CONCURRENT_SAFE.has(options.operation || "");
  if (state.busy && !concurrentSafe) {
    const who = runningOperation ? `"${runningOperation.label}"` : "Another operation";
    toast(`${who} is still running. Wait for it, or press Cancel in the status bar.`);
    return null;
  }
  const trigger = document.activeElement && document.activeElement.tagName === "BUTTON" ? document.activeElement : null;
  // Unpredictable per-run token (not Date.now + counter: that is guessable,
  // and while the API token already gates the endpoint, a cancel token must
  // not be the weak link if anything ever logs or leaks request bodies).
  const tokenBytes = new Uint32Array(2);
  (window.crypto || {}).getRandomValues ? window.crypto.getRandomValues(tokenBytes)
    : tokenBytes.forEach((_, i) => { tokenBytes[i] = (Math.random() * 0xffffffff) >>> 0; });
  const entry = { label, controller: new AbortController(), cancelled: false,
                  token: `op-${tokenBytes[0].toString(36)}${tokenBytes[1].toString(36)}` };
  // A read-only lookup does not take the single operation slot, so it neither
  // blocks others nor gets blocked.
  const ownSlot = !state.busy;
  if (ownSlot) {
    state.busy = true;
    document.body.classList.add("busy");
    $("main-content").setAttribute("aria-busy", "true");
    runningOperation = entry;
    if (trigger) { trigger.classList.add("is-working"); trigger.disabled = true; }
    setOperation(label + "…");
    logActivity(`${label} — started.`);
    startProgress(label);
    // Shown after startProgress(), which resets the banner and hides both of
    // its buttons. Doing this earlier meant Cancel never appeared.
    const cancelBtn = $("operation-cancel");
    if (cancelBtn) cancelBtn.classList.remove("hidden");
  }
  try {
    const previousToken = currentRunToken;
    currentRunToken = entry.token;
    let result;
    try {
      result = await fn(entry.controller.signal);
    } finally {
      currentRunToken = previousToken;
    }
    if (entry.cancelled) return null;
    // A read-only lookup that ran alongside another operation must not paint
    // over that operation's banner -- it would replace "Pushing (12s)" with
    // "Done: Reading branches" while the push is still going.
    if (!ownSlot) {
      if (progressDetailText) logActivity(progressDetailText);
      return result;
    }
    // An operation can finish without having achieved anything — an optional
    // integration that is simply not switched on. Reporting that as a green
    // "Done" is the bug this branch exists to prevent.
    // `installed` is its own case and wins over notReady: the install itself
    // worked, so calling it "not set up" undersells a download that succeeded.
    const installed = !!(result && result.installed === true);
    const note = !installed && !!(result && result.notReady === true);
  if (note) stopProgress(false, label, "", "note");
  else if (installed) {
    // The wording belongs to whoever performed the install. This branch used
    // to hardcode BrowserCode's "choose a model to switch it on", so an
    // Agent Reach check that succeeded was reported with BrowserCode's
    // sentence -- telling the user to pick an AI model for a tool that has
    // none. Fall back to plain "installed" when the operation said nothing.
    const detail = (result && typeof result.detail === "string" && result.detail.trim()) || "installed";
    stopProgress(true, label, detail);
  } else stopProgress(true, label);
    toast(note ? `${label} - not set up yet.` : installed ? `${label} - installed.` : `${label} - done.`);
    if (progressDetailText) logActivity(progressDetailText);
    return result;
  }
  catch (error) {
    if (entry.cancelled) return null;
    if (error && error.name === "AbortError") {
      stopProgress(false, label, "Cancelled.");
      return null;
    }
    if (!ownSlot) { toast(error.message, "error", { log: false }); throw error; }
    // An unfilled required field is a prompt, not a failure: neutral banner,
    // and it must not be logged as an error the user needs to worry about.
    if (error && error.needsInput) {
      stopProgress(false, label, error.message, "note");
      toast(error.message);
      logActivity(`${label} - waiting for input.`);
      return null;
    }
    stopProgress(false, label, error.message);
    toast(error.message, "error", { log: false });
    logActivity(`${label} failed: ${error.message}`, "error");
    throw error;
  }
  finally {
    if (ownSlot) {
      state.busy = false;
      runningOperation = null;
      const cancelBtn = $("operation-cancel");
      if (cancelBtn) cancelBtn.classList.add("hidden");
      document.body.classList.remove("busy");
      $("main-content").setAttribute("aria-busy", "false");
      if (trigger) { trigger.classList.remove("is-working"); trigger.disabled = false; }
    }
  }
}

let finderWorkingTimer = null;
const FINDER_STAGES = [
  [0, "Understanding your task — extracting language/stack/requirements…"],
  [6, "Running GitHub queries — gathering candidates…"],
  [18, "Reading evidence for top candidates (languages, README, manifests)…"],
  [40, "Scoring and ranking candidates…"],
  [75, "Almost done — assembling results…"],
];
function finderWorkingShow(title, stages = FINDER_STAGES) {
  const box = $("finder-working");
  if (!box) return;
  $("finder-working-title").textContent = title;
  box.classList.remove("hidden");
  const started = Date.now();
  const tick = () => {
    const secs = Math.round((Date.now() - started) / 1000);
    const stage = [...stages].reverse().find(([t]) => secs >= t);
    $("finder-working-stage").textContent = stage ? stage[1] : stages[0][1];
    $("finder-working-time").textContent = `${secs}s`;
  };
  tick();
  finderWorkingTimer = window.setInterval(tick, 1000);
}
function finderWorkingHide() {
  if (finderWorkingTimer) { window.clearInterval(finderWorkingTimer); finderWorkingTimer = null; }
  const box = $("finder-working");
  if (box) box.classList.add("hidden");
}
function projectRequired() { if (!state.project) throw new NeedsInputError("Open a local Git project first - use Choose... or type a folder path, then press Open."); return state.project; }
function githubRepoRequired() { const value = $("github-repo").value.trim(); if (!value) throw new Error("Enter owner/repo first."); return value; }
function githubHost() { const raw=githubRepoRequired(); if(/^https?:\/\//i.test(raw)){try{return new URL(raw).hostname||"github.com";}catch(_){return "github.com";}} const parts=raw.split("/"); return parts.length===3?parts[0]:"github.com"; }

async function copyText(text) {
  try {
    if (navigator.clipboard && typeof navigator.clipboard.writeText === "function") {
      await navigator.clipboard.writeText(text);
      toast("Copied.");
      return true;
    }
  } catch (_) {}
  try {
    const ta=document.createElement("textarea");
    ta.value=text; ta.setAttribute("readonly",""); ta.style.position="fixed"; ta.style.opacity="0";
    document.body.appendChild(ta); ta.select();
    const ok=document.execCommand("copy");
    ta.remove();
    if(ok){ toast("Copied."); return true; }
  } catch (_) {}
  toast("Copy failed — select the text manually.", "error");
  return false;
}

async function openExternal(url) {
  try {
    if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.open_url === "function") {
      if (await window.pywebview.api.open_url(url)) return true;
    }
  } catch (_) {}
  try {
    const win=window.open(url,"_blank","noreferrer");
    if(win){ win.opener=null; return true; }
  } catch (_) {}
  await copyText(url);
  toast("Browser blocked the popup — link copied. Paste it in your browser.");
  return false;
}

function updateNavAvailability() {
  document.querySelectorAll('.nav-item[data-requires-project="true"]').forEach((node) => node.classList.toggle("nav-waiting", !state.project));
}

function refreshHubStep(step) {
  if (step === "changes") refreshChanges();
  else if (step === "branches") refreshBranches();
  else if (step === "sync") refreshSync();
}

function showView(name) {
  state.view = name;
  document.querySelectorAll(".view").forEach((node) => node.classList.toggle("active", node.id === `view-${name}`));
  document.querySelectorAll(".nav-item").forEach((node) => node.classList.toggle("active", node.dataset.view === name));
  if (name === "home") loadProjects();
  if (name === "finder") { loadFinderModels(); loadFinderQuota(); }
  else if (state.project) refreshHubStep("changes");
}

function showStep(step) {
  showView("home");
  refreshHubStep(step);
  document.getElementById("view-home")?.scrollTo({ top: 0, behavior: "smooth" });
}

async function chooseProjectFolder() {
  // pywebview shell: it owns the window, so let it open its own dialog.
  if (window.pywebview && window.pywebview.api && typeof window.pywebview.api.choose_folder === "function") {
    const chosen = await window.pywebview.api.choose_folder();
    if (chosen) $("project-path").value = chosen;
    return;
  }
  // App window and browser mode: Chromium cannot open a folder picker, but
  // the local backend can - it is a desktop process on this machine.
  const data = await run("Choosing a folder", () => fetchJSON("/api/dialog/pick-folder", {
    method: "POST", body: { initial: $("project-path").value.trim() },
  }));
  if (data && data.path) { $("project-path").value = data.path; progressDetail(data.path); }
  else toast("No folder chosen.");
}

class NeedsInputError extends Error {
  constructor(message) { super(message); this.name = "NeedsInputError"; this.needsInput = true; }
}

async function openProject(path = $("project-path").value.trim()) {
  // A required field the user has not filled in yet is not a failed operation.
  // It used to paint a red "Opening project - failed" banner, which reads as
  // "the app is broken" rather than "type something here".
  if (!path) throw new NeedsInputError("Choose or enter a project folder first.");
  let payload;
  try {
    payload = await fetchJSON("/api/projects/add", {method:"POST", body:{path}});
  } catch (error) {
    // Git's own wording here ("fatal: not a git repository") tells the user
    // nothing about what to do next.
    if (/not a git repository/i.test(error.message)) {
      throw new Error(`This folder is not a Git repository yet: ${path} — use "Start a new repository" on this page to initialize it, or choose a folder that already contains a .git folder.`);
    }
    throw error;
  }
  state.project = path;
  state.changesOffset = 0;
  $("project-path").value = path;
  updateNavAvailability();
  await refreshProjectStatus();
  renderProjects(payload.projects || []);
  refreshHubStep("changes");
  refreshHubStep("branches");
  refreshHubStep("sync");
}

const CONFLICT_KIND_LABEL = {
  content: "both sides changed this file",
  delete_by_us: "you deleted it, the other side changed it",
  delete_by_them: "they deleted it, you changed it",
};

function renderConflicts(files) {
  const target = $("conflict-list");
  if (!target) return;
  if (!files || !files.length) { target.classList.add("hidden"); target.innerHTML = ""; return; }
  target.classList.remove("hidden");
  target.innerHTML = files.map((f) => {
    // Only offer a side that actually exists. In a modify/delete conflict one
    // of them does not, and `git checkout --ours|--theirs` fails on it, so the
    // button would be a dead end.
    const ours = f.has_ours === false ? "" :
      `<button class="text-button conflict-ours" data-path="${escapeHTML(f.path)}" title="Keep your version">${CONFLICT_SIDE_LABEL[f.kind]?.ours || "Keep mine"}</button>`;
    const theirs = f.has_theirs === false ? "" :
      `<button class="text-button conflict-theirs" data-path="${escapeHTML(f.path)}" title="Keep their version">${CONFLICT_SIDE_LABEL[f.kind]?.theirs || "Keep theirs"}</button>`;
    const why = CONFLICT_KIND_LABEL[f.kind] ? escapeHTML(CONFLICT_KIND_LABEL[f.kind]) : "";
    const edit = f.binary ? "" :
      `<button class="text-button conflict-edit" data-path="${escapeHTML(f.path)}">Resolve by hand</button>`;
    return `<div class="file-row conflict-row"><span class="row-main">${escapeHTML(f.path)}</span><span class="row-meta">${escapeHTML(f.xy)}${why ? ` · ${escapeHTML(why)}` : ""}</span><span class="button-row conflict-actions">${ours}${theirs}${edit}<button class="text-button conflict-resolved" data-path="${escapeHTML(f.path)}">Mark resolved</button></span></div>`;
  }).join("");
  const afterResolve = () => run("Refreshing", () => refreshChanges());
  target.querySelectorAll(".conflict-ours").forEach((b) => b.addEventListener("click", () => run("Resolving conflict", (grwSignal) => gitAction("resolve_conflict",  {path: b.dataset.path, side: "ours"}, true, grwSignal).then(afterResolve))));
  target.querySelectorAll(".conflict-theirs").forEach((b) => b.addEventListener("click", () => run("Resolving conflict", (grwSignal) => gitAction("resolve_conflict",  {path: b.dataset.path, side: "theirs"}, true, grwSignal).then(afterResolve))));
  target.querySelectorAll(".conflict-resolved").forEach((b) => b.addEventListener("click", () => run("Marking resolved", (grwSignal) => gitAction("stage",  {paths: [b.dataset.path]}, true, grwSignal).then(afterResolve))));
  target.querySelectorAll(".conflict-edit").forEach((b) => b.addEventListener("click", () => openMergeEditor(b.dataset.path)));
}

const CONFLICT_SIDE_LABEL = {
  delete_by_us: { ours: "Accept my deletion", theirs: "Keep their file" },
  delete_by_them: { ours: "Keep my file", theirs: "Accept their deletion" },
};

function openMergeEditor(path) {
  const panel = $("merge-editor");
  const box = $("merge-editor-text");
  const status = $("merge-editor-status");
  if (!panel || !box) return;
  panel.dataset.path = path;
  $("merge-editor-title").textContent = `Resolve by hand — ${path}`;
  status.textContent = "Loading…";
  panel.classList.remove("hidden");
  gitAction("conflict_detail", {path}, false).then((detail) => {
    if (panel.dataset.path !== path) return;
    if (detail?.binary) {
      status.textContent = "This file is binary — use Keep mine / Keep theirs, or edit it in another program.";
      box.value = "";
      box.disabled = true;
      return;
    }
    box.disabled = false;
    box.value = detail?.content || "";
    status.textContent = detail?.exists ? "" : "The file is not on disk right now; saving will write it back.";
  }).catch((error) => { status.textContent = error.message; });
}

function closeMergeEditor() {
  const panel = $("merge-editor");
  if (!panel) return;
  panel.classList.add("hidden");
  delete panel.dataset.path;
}

function renderOperationRecovery(status) {
  const panel = $("operation-recovery");
  if (!panel) return;
  const operation = status?.operation || null;
  // Conflicts must be shown whenever the index has unmerged entries, not only
  // when a MERGE_HEAD/REBASE_HEAD file exists. A `git stash pop` or a
  // `git switch --merge` conflict leaves an unmerged index with no such file,
  // so gating on `operation` hid the only resolve UI exactly when it was needed
  // and left the user with an unresolvable repository.
  gitAction("conflicts", {}, false).then((files) => {
    renderConflicts(files);
    const conflicted = (files || []).length > 0;
    panel.classList.toggle("hidden", !operation && !conflicted);
    if (operation) {
      $("operation-recovery-title").textContent = `${operation} is in progress`;
      panel.querySelectorAll(".recovery-action[data-operation]").forEach((button) => {
        button.classList.toggle("hidden", button.dataset.operation !== operation);
      });
    } else {
      $("operation-recovery-title").textContent = conflicted
        ? "Unresolved conflicts"
        : "Git operation needs attention";
      panel.querySelectorAll(".recovery-action[data-operation]").forEach((b) => b.classList.add("hidden"));
    }
    // "Mark all resolved" belongs to any conflicted state, merge or not.
    const markAll = panel.querySelector("#conflicts-stage-all");
    if (markAll) markAll.classList.toggle("hidden", !conflicted);
    $("operation-recovery-help").textContent = conflicted
      ? "Every conflicted file needs a decision below. When all of them are resolved, finish the operation."
      : "Resolve conflicted files, stage the resolution when needed, then continue or abort here.";
  }).catch(() => {});
}

function openSwitchConflictDialog(name) {
  const dialog = $("switch-conflict-dialog");
  $("switch-conflict-message").textContent = `Switching to "${name}" would overwrite uncommitted changes. Stash them and switch, or try to carry them onto ${name}?`;
  dialog.showModal();
  return new Promise((resolve) => { dialog.addEventListener("close", () => resolve(dialog.returnValue || "cancel"), {once: true}); });
}

async function switchBranchWithRecovery(name) {
  try {
    await gitAction("switch", {name});
  } catch (error) {
    if (!/local changes|overwritten/i.test(error.message)) throw error;
    const choice = await openSwitchConflictDialog(name);
    if (choice !== "stash" && choice !== "merge") throw error;
    const result = await gitAction("switch", {name, mode: choice});
    if (result?.stash_pop_conflict) toast("Switched branches, but your stashed changes conflicted. The conflict list under step 2 has the buttons to resolve each file.", "error");
  }
  await refreshBranches();
}

function applyProjectStatus(status) {
  state.projectStatus = status;
  $("branch-chip").textContent = status.branch || "(detached)";
  const total = Number.isInteger(status.total_files) ? status.total_files : (status.files || []).length;
  $("dirty-chip").textContent = status.clean ? "Clean" : `${total} changed`;
  const strip = $("project-status-strip");
  if (strip) {
    strip.classList.remove("hidden");
    $("status-branch").textContent = `On branch "${status.branch || "(detached)"}"`;
    $("status-clean").textContent = status.clean ? "working tree clean" : `${total} file(s) changed — see step 2`;
    // `remotes()` returns [{name, fetch, push}] -- not a map keyed by name, and
    // with no `url` field. Reading `remotes.origin.url` here always yielded
    // undefined, so the strip said "no remote configured yet" for every repo
    // that had one.
    const remotes = state.projectStatus?.remotes || [];
    const origin = remotes.find((r) => r && r.name === "origin") || remotes[0];
    const remote = origin && (origin.push || origin.fetch || "");
    $("status-remote").textContent = remote ? `pushes to ${remote}` : "no remote configured yet — see step 4";
  }
  renderOperationRecovery(status);
  return status;
}

async function refreshProjectStatus(args = {}) {
  if (!state.project) return;
  const status = await gitAction("status", args, false);
  return applyProjectStatus(status);
}

async function loadProjects() { const data = await fetchJSON("/api/projects"); renderProjects(data.projects || []); }
function renderProjects(projects) {
  const target = $("project-list");
  if (!projects.length) { target.className = "table-list empty-state"; target.textContent = "No projects opened yet."; return; }
  target.className = "table-list";
  target.innerHTML = projects.map((p) => `<div class="table-row"><span>${p.favorite ? "★" : ""}</span><button class="project-open text-button" data-path="${escapeHTML(p.path)}">${escapeHTML(p.path)}</button><span class="row-meta">${escapeHTML((p.last_opened || "").replace("T"," ").slice(0,16))}</span></div>`).join("");
  target.querySelectorAll(".project-open").forEach((button) => button.addEventListener("click", () => openProject(button.dataset.path).then(() => showStep("changes"))));
}

// Read-only operations must not trigger a project refresh.
const NO_REFRESH_OPS = new Set(["status","branches","remotes","log","show_commit","stash_list","tags","worktrees","list_trash","diff","compare","conflicts","conflict_detail","stash_diff","lfs_available","lfs_status","lfs_tracked_patterns","remote_test","reflog"]);

async function gitAction(operation, args = {}, record = true, signal = null) {
  const shouldRefresh = record && !NO_REFRESH_OPS.has(operation);
  let result;
  const body = {path:projectRequired(), operation, args};
  // The token links this request to its server-side process so /api/cancel
  // can stop it. run() sets it for the duration of its callback and restores
  // the previous value after, so overlapping read-only lookups cannot leak a
  // token into each other — and a confirmation dialog answered minutes later
  // still reads the right one, because the token stays set until that run
  // settles and mutating runs never overlap.
  if (typeof currentRunToken === "string" && currentRunToken) body.client_token = currentRunToken;
  try {
    result = await fetchJSON("/api/git/action", {method:"POST", body, signal});
  } catch (error) {
    // A conflicting operation answers 409 *after* it has already changed the
    // repository: the merge is half-done and the index holds unmerged entries.
    // Rethrowing without refreshing left the conflict list empty, so the user
    // got an error toast and a clean-looking screen while the repo was in a
    // state they could not see or undo from the UI.
    if (shouldRefresh) { await refreshProjectStatus().catch(() => {}); }
    throw error;
  }
  if (shouldRefresh) await refreshProjectStatus();
  return result;
}
async function githubAction(operation, args = {}, signal = null) {
  const body = {operation, args};
  if (typeof currentRunToken === "string" && currentRunToken) body.client_token = currentRunToken;
  return fetchJSON("/api/github/action", {method:"POST", body, signal});
}

function selectedChangePaths() { return [...document.querySelectorAll(".change-select:checked")].map((n) => n.dataset.path); }
function changeLabel(file) { return file.old_path ? `${file.old_path} → ${file.path}` : file.path; }
async function refreshChanges(offset = state.changesOffset) {
  if (!state.project) return;
  const status = await refreshProjectStatus({limit: state.changesLimit, offset: Math.max(0, Number(offset) || 0)});
  state.changesOffset = status.offset || 0;
  const target = $("changes-list");
  const files = status.files || [];
  const total = Number.isInteger(status.total_files) ? status.total_files : files.length;
  const startNumber = total ? state.changesOffset + 1 : 0;
  const endNumber = state.changesOffset + files.length;
  $("changes-summary").textContent = total ? `Showing ${startNumber}–${endNumber} of ${total} changes` : "Working tree is clean.";
  $("changes-page").textContent = total ? `Page ${Math.floor(state.changesOffset / state.changesLimit) + 1}` : "Page 1";
  $("changes-prev").disabled = status.prev_offset === null || status.prev_offset === undefined;
  $("changes-next").disabled = status.next_offset === null || status.next_offset === undefined;
  $("changes-prev").dataset.offset = status.prev_offset ?? "";
  $("changes-next").dataset.offset = status.next_offset ?? "";
  if (!files.length) { target.className="file-list empty-state"; target.textContent=total ? "No changes on this page." : "Working tree is clean."; return; }
  target.className="file-list";
  target.innerHTML = files.map((f) => `<div class="file-row"><input class="change-select" type="checkbox" data-path="${escapeHTML(f.path)}" aria-label="Select ${escapeHTML(changeLabel(f))}"><button class="diff-file text-button row-main" data-path="${escapeHTML(f.path)}">${escapeHTML(changeLabel(f))}</button><span class="row-meta">${escapeHTML(f.kind)} · ${escapeHTML(f.xy)}</span></div>`).join("");
  // A file can be both staged and modified in the working tree, so the diff
  // panel needs to say which side it is showing. The backend already supported
  // `staged`, but nothing in the UI ever passed it, so a staged change could
  // only ever be inspected as an unstaged one.
  target.querySelectorAll(".diff-file").forEach((button) => button.addEventListener("click", () => showFileDiff(button.dataset.path)));
  await refreshDiffToggle();
}

function currentDiffPath() { return state.diffPath || null; }

async function refreshDiffToggle() {
  const box = $("diff-scope");
  if (!box || !currentDiffPath()) return;
  const status = await gitAction("status", {}, false).catch(() => null);
  const row = (status?.files || []).find((f) => f.path === currentDiffPath());
  const staged = !!row && row.xy[0] !== " " && row.xy[0] !== "?";
  const unstaged = !!row && row.xy[1] !== " " && row.xy[1] !== "?";
  box.classList.remove("hidden");
  const stagedBtn = $("diff-show-staged");
  const unstagedBtn = $("diff-show-unstaged");
  if (stagedBtn) { stagedBtn.disabled = !staged; stagedBtn.classList.toggle("is-active", state.diffStaged === true); }
  if (unstagedBtn) { unstagedBtn.disabled = !unstaged; unstagedBtn.classList.toggle("is-active", state.diffStaged !== true); }
  const note = $("diff-scope-note");
  if (note) note.textContent = !row ? "This file is no longer in the change list." : (!staged && !unstaged) ? "No unstaged edits for this file." : "";
}

async function showFileDiff(path) {
  state.diffPath = path;
  const out = $("diff-output");
  try {
    out.textContent = unwrapResult(await gitAction("diff", { path, staged: state.diffStaged === true }, false)) || "No textual diff available for this file.";
  } catch (error) {
    // Swallowing this left the previous file's diff on screen with no
    // explanation, which reads as "this file has no changes".
    out.textContent = `Could not read the diff for ${path}: ${error.message}`;
  }
  await refreshDiffToggle();
}
async function stageSelected(unstage=false) { const paths=selectedChangePaths(); if(!paths.length) throw new Error("Select at least one changed file."); await gitAction(unstage?"unstage":"stage",{paths}); await refreshChanges(); }
async function stageAllChanges(unstage=false) { await gitAction(unstage?"unstage_all":"stage_all",{}); state.changesOffset=0; await refreshChanges(0); }
async function recoverOperation(operation) { await gitAction(operation,{}); state.changesOffset=0; await refreshChanges(0); await refreshBranches(); }

async function saveIdentity() { const name=$("identity-name").value.trim(), email=$("identity-email").value.trim(); await gitAction("set_identity",{name,email}); toast("Commit identity saved for this repository."); }
async function commitChanges(amend=false) { const message=$("commit-message").value.trim(); await gitAction("commit",{message,amend}); $("commit-message").value=""; toast(amend?"Commit amended.":"Commit created."); await refreshChanges(); }

function historyFilters() {
  const val = id => ($(id)?.value || "").trim();
  const filters = {
    search: val("history-search"),
    author: val("history-author"),
    since: val("history-since"),
    until: val("history-until"),
    path: val("history-path"),
    all_refs: !!$("history-all-refs")?.checked,
  };
  for (const key of Object.keys(filters)) if (filters[key] === "") delete filters[key];
  return filters;
}

function historyHasFilters() { return Object.keys(historyFilters()).length > 0; }

async function loadHistory(extra = {}) {
  const list = $("history-list");
  if (!list) return;
  const args = { limit: 30, ...historyFilters(), ...extra };
  const history = await gitAction("log", args, false) || [];
  if (extra.offset) {
    // "Load more" appends instead of replacing.
    const existing = [...list.querySelectorAll(".history-row")];
    list.insertAdjacentHTML("beforeend", historyRows(history));
    void existing;
  } else {
    list.innerHTML = historyRows(history) || "";
    if (!history.length) {
      list.className = "history-list empty-state";
      list.textContent = historyHasFilters() ? "No commits match these filters." : "No commits yet.";
    } else {
      list.className = "history-list";
    }
  }
  list.querySelectorAll(".copy-sha").forEach((b) => b.addEventListener("click", () => { $("history-sha").value = b.dataset.sha; }));
  list.querySelectorAll(".commit-open").forEach((b) => b.addEventListener("click", () => run("Loading commit", () => openCommit(b.dataset.sha), {operation: "show_commit"})));
}

function historyRows(history) {
  return (history || []).map((h) => `<div class="history-row"><code>${escapeHTML(h.short)}</code><div class="row-main">${escapeHTML(h.subject)}<div class="row-meta">${escapeHTML(h.author)} · ${escapeHTML(h.date)}</div></div><span class="button-row"><button class="commit-open text-button" data-sha="${escapeHTML(h.sha)}">Details</button><button class="copy-sha text-button" data-sha="${escapeHTML(h.sha)}">Use SHA</button></span></div>`).join("");
}

async function openCommit(sha) {
  const detail = await gitAction("show_commit", { ref: sha }, false);
  const panel = $("commit-detail");
  panel.classList.remove("hidden");
  $("commit-detail-title").textContent = `${detail.short} — ${(detail.message || "").split("\n")[0] || "(no message)"}`;
  const parents = detail.parents ? detail.parents.split(" ")[0].slice(0, 8) : "(root commit)";
  $("commit-detail-meta").textContent = `${detail.author} <${detail.email}> · ${detail.date} · parents: ${parents}\n\n${detail.message}`;
  $("commit-detail-patch").textContent = [detail.stat, detail.patch].filter(Boolean).join("\n") || "(no textual changes)";
  panel.scrollIntoView({ block: "nearest" });
}

function clearHistoryFilters() {
  ["history-search", "history-author", "history-since", "history-until", "history-path"].forEach((id) => { if ($(id)) $(id).value = ""; });
  if ($("history-all-refs")) $("history-all-refs").checked = false;
}

async function refreshBranches() {
  if (!state.project) return;
  const branches = await gitAction("branches", {}, false);
  const list=$("branch-list"); list.className="table-list";
  list.innerHTML=(branches||[]).map((b)=>`<div class="table-row"><span>${b.current?"●":""}</span><button class="branch-switch text-button row-main" data-branch="${escapeHTML(b.name)}">${escapeHTML(b.name)}</button><span class="row-meta">${escapeHTML(b.upstream||"")}</span></div>`).join("") || "No branches.";
  list.querySelectorAll(".branch-switch").forEach((button)=>button.addEventListener("click",()=>run("Switch branch",()=>switchBranchWithRecovery(button.dataset.branch))));
  await loadHistory();
}

async function refreshSync() {
  if (!state.project) return;
  const remotes=await gitAction("remotes",{},false); const target=$("remote-list"); target.className="table-list";
  target.innerHTML=(remotes||[]).map((r)=>`<div class="table-row"><strong>${escapeHTML(r.name)}</strong><div class="row-main"><div>${escapeHTML(r.fetch||"")}</div><div class="row-meta">push: ${escapeHTML(r.push||"")}</div></div><span></span></div>`).join("") || "No remotes configured.";
  await refreshStashList();
}

async function refreshStashList() {
  const list = $("stash-list"); if (!list) return;
  const stashes = await gitAction("stash_list", {}, false);
  if (!stashes || !stashes.length) { list.className="table-list empty-state"; list.textContent="No stashes."; return; }
  list.className="table-list";
  list.innerHTML = stashes.map((s)=>`<div class="table-row"><code>${escapeHTML(s.ref)}</code><div class="row-main">${escapeHTML(s.message)}</div><span class="button-row"><button class="text-button stash-apply" data-ref="${escapeHTML(s.ref)}">Apply</button><button class="text-button stash-pop-one" data-ref="${escapeHTML(s.ref)}">Pop</button><button class="text-button stash-diff-one" data-ref="${escapeHTML(s.ref)}">Diff</button><button class="text-button stash-branch-one" data-ref="${escapeHTML(s.ref)}">Branch</button><button class="text-button stash-drop-one" data-ref="${escapeHTML(s.ref)}">Drop</button></span></div>`).join("");
  list.querySelectorAll(".stash-apply").forEach((b)=>b.addEventListener("click",()=>run("Applying stash",(grwSignal)=>gitAction("stash_apply", {ref:b.dataset.ref}, true, grwSignal).then(refreshStashList))));
  list.querySelectorAll(".stash-pop-one").forEach((b)=>b.addEventListener("click",()=>run("Popping stash",(grwSignal)=>gitAction("stash_pop", {ref:b.dataset.ref}, true, grwSignal).then(refreshStashList))));
  list.querySelectorAll(".stash-diff-one").forEach((b)=>b.addEventListener("click",()=>run("Loading stash diff",async(grwSignal)=>{$("git-advanced-output").textContent=unwrapResult(await gitAction("stash_diff",{ref:b.dataset.ref},false, grwSignal))||"No diff.";})));
  list.querySelectorAll(".stash-branch-one").forEach((b)=>b.addEventListener("click",()=>run("Creating branch from stash",async(grwSignal)=>{const name=$("stash-branch-name").value.trim();if(!name)throw new Error("Enter a branch name first.");await gitAction("stash_branch", {name,ref:b.dataset.ref}, true, grwSignal);await refreshStashList();await refreshBranches();toast(`Branch "${name}" created from stash.`);})));
  list.querySelectorAll(".stash-drop-one").forEach((b)=>b.addEventListener("click",()=>run("Dropping stash",(grwSignal)=>requirePlainConfirm(`Drop ${b.dataset.ref}? This cannot be undone.`,()=>gitAction("stash_drop", {ref:b.dataset.ref}, true, grwSignal).then(refreshStashList)))));
}
async function syncAction(kind, force=false) { const remote=$("sync-remote").value.trim()||"origin", branch=$("sync-branch").value.trim()||undefined; const args={remote}; if(branch) args.branch=branch; if(kind==="push"&&force) args.force_with_lease=true; const out=unwrapResult(await gitAction(kind,args)); if(typeof out==="string"&&out.trim()) progressDetail(out); toast(`${kind} completed.`); await refreshSync(); }

async function refreshAccounts(hostOverride) {
  let host=hostOverride;
  if(!host){ try { host=githubHost(); } catch (_) { host="github.com"; } }
  const data=await githubAction("auth_status",{host});
  // `gh auth status --json hosts` nests everything one level down:
  //   {"hosts":{"github.com":[{login,active,scopes,...}]}}
  // Reading the top level as the host map iterated the literal key "hosts"
  // and spread a string, so the account list rendered garbage and the
  // "Continue with GitHub" success state never showed who signed in.
  const source=(data&&typeof data==="object"&&data.hosts&&typeof data.hosts==="object")?data.hosts:((data&&typeof data==="object")?data:{});
  const rows=[];
  for(const [h,accounts] of Object.entries(source)){
    if(!Array.isArray(accounts)) continue;
    for(const acc of accounts) if(acc&&typeof acc==="object") rows.push({host:acc.host||h,...acc});
  }
  const list=$("accounts-list");
  if(!list) return rows;
  // The container was missing from the markup, so this returned early and the
  // account list never rendered at all -- the user got a one-line "signed in"
  // and no way to see which hosts and scopes the token actually has.
  const refresh=$("accounts-refresh");
  if(refresh && rows.length) refresh.classList.remove("hidden");
  if(!rows.length){list.className="table-list empty-state";list.textContent="No authenticated accounts found - follow the sign-in steps above.";return rows;}
  list.className="table-list";
  list.innerHTML=rows.map((r)=>`<div class="table-row"><span>${r.active?"&#10003;":""}</span><span class="row-main">${escapeHTML(r.login||r.user||"")}</span><span class="row-meta">${escapeHTML(r.host||"")}${r.scopes?` · ${escapeHTML(r.scopes)}`:""}</span><button class="text-button account-switch" data-host="${escapeHTML(r.host||"")}" data-user="${escapeHTML(r.login||r.user||"")}">Switch</button></div>`).join("");
  list.querySelectorAll(".account-switch").forEach((b)=>b.addEventListener("click",()=>run("Switching account",(grwSignal)=>githubAction("auth_switch",{host:b.dataset.host,user:b.dataset.user}, grwSignal).then(()=>$("accounts-refresh").click()))));
  return rows;
}

function repoFromRemoteUrl(url) {
  if(!url) return null;
  let m=String(url).match(/^https?:\/\/([^/]+)\/([^/]+)\/([^/]+?)(?:\.git)?\/?$/i);
  if(m) return m[1].toLowerCase()==="github.com"?`${m[2]}/${m[3]}`:`${m[1]}/${m[2]}/${m[3]}`;
  m=String(url).match(/^git@([^:]+):([^/]+)\/([^/]+?)(?:\.git)?$/);
  if(m) return m[1].toLowerCase()==="github.com"?`${m[2]}/${m[3]}`:`${m[1]}/${m[2]}/${m[3]}`;
  return null;
}

async function flowStartFeature() {
  projectRequired();
  const name=$("flow-branch").value.trim();
  if(!name) throw new Error("Enter a branch name first (e.g. feature/my-change).");
  await gitAction("branch_create",{name});
  await switchBranchWithRecovery(name);
  $("flow-branch").value="";
  toast(`On branch ${name} — stage and commit in Changes, then flow 2 publishes it.`);
}

async function flowPublish() {
  projectRequired();
  const message=$("flow-message").value.trim();
  if(!message) throw new Error("Enter a commit message first.");
  const branch=state.projectStatus?.branch;
  if(!branch) throw new Error("Detached HEAD — switch to a branch first.");
  await gitAction("commit",{message});
  await gitAction("push",{remote:"origin",branch,set_upstream:true});
  const remotes=await gitAction("remotes",{},false);
  const origin=(remotes||[]).find((r)=>r.name==="origin");
  const repo=origin?repoFromRemoteUrl(origin.fetch||origin.push||""):null;
  if(!repo){ $("flow-message").value=""; toast("Pushed. Remote is not a GitHub URL — create the PR on your host."); return; }
  let base="main";
  try { const info=await githubAction("repo_view",{repo}); base=(info&&info.defaultBranchRef&&info.defaultBranchRef.name)||"main"; } catch (_) {}
  await githubAction("pr_create",{repo,title:message.split("\n")[0].slice(0,120),body:"",base,head:branch});
  $("flow-message").value="";
  toast(`Published ${branch} and opened a PR against ${base}.`);
}

async function flowSync() {
  projectRequired();
  await gitAction("fetch",{remote:"origin",prune:true});
  await gitAction("pull",{remote:"origin"});
  toast("Fetched with prune and pulled from origin.");
}


function updateQuickBranchControls() {
  const isNew = $("quick-branch-mode").value === "new";
  $("quick-new-branch-wrap").classList.toggle("hidden", !isNew);
  $("quick-new-branch").disabled = !isNew;
}

function githubOwnerRepoFromUrl(url) {
  const m = String(url || "").match(/github\.com[:/]+([^/]+)\/([^/.]+?)(?:\.git)?\/?$/i);
  return m ? `${m[1]}/${m[2]}` : null;
}

async function checkProtectedBranchWarning(repo, branchMode, newBranch) {
  const targetBranch = branchMode === "new" ? newBranch : (branchMode === "main" ? "main" : (state.projectStatus?.branch || ""));
  if (targetBranch !== "main" && targetBranch !== "master") return;
  try {
    const rulesets = await githubAction("ruleset_list", {repo});
    const active = (rulesets || []).filter((r) => r && r.enforcement === "active" && /branch/i.test(r.target || ""));
    if (active.length) toast(`"${targetBranch}" has ${active.length} active branch ruleset(s) on GitHub — a direct push may be rejected. Consider a feature branch + PR.`, "error");
  } catch (_) { /* best-effort only; ruleset visibility/auth failures never block Quick Push */ }
}

async function offerForkAfterPushDenied(repo) {
  const offer = await openPlainConfirmDialog(`Push to ${repo} was rejected (no write access). Fork it to your account now? You will need to click Commit & Push again afterward.`);
  if (!offer) return;
  await githubAction("repo_fork", {repo, clone: false});
  const status = await githubAction("auth_status", {host: "github.com"});
  const accounts = Object.values(status || {}).flat();
  const login = (accounts.find((a) => a && a.active) || accounts[0])?.login;
  const repoName = repo.split("/").pop();
  if (login) { $("quick-remote").value = `https://github.com/${login}/${repoName}.git`; toast("Forked. Remote URL updated — click Commit & Push again."); }
  else toast("Forked. Update the remote URL to your fork, then push again.");
}

async function quickPush() {
  const body={
    path:projectRequired(),
    remote_url:$("quick-remote").value.trim(),
    name:$("quick-name").value.trim(),
    email:$("quick-email").value.trim(),
    branch_mode:$("quick-branch-mode").value,
    new_branch:$("quick-new-branch").value.trim()||undefined,
    commit_message:$("quick-message").value.trim(),
  };
  const repo = githubOwnerRepoFromUrl(body.remote_url);
  if (repo) checkProtectedBranchWarning(repo, body.branch_mode, body.new_branch);
  try {
    progressStage("Checking the remote, identity and branch…");
    const result=await fetchJSON("/api/git/quick-push",{method:"POST",body});
    if(result && result.transcript) progressDetail(result.transcript);
    toast(`Pushed ${result.branch} to ${result.remote}.`);
    if(Array.isArray(result.warnings) && result.warnings.length){
      toast(`Large-file warning: ${result.warnings.slice(0,3).join(" · ")}`);
    }
    await refreshProjectStatus();
    return result;
  } catch (error) {
    if (repo && /permission|denied|403/i.test(error.message)) await offerForkAfterPushDenied(repo);
    throw error;
  }
}

function renderFinder(data) {
  const summary=$("finder-summary"); summary.classList.remove("hidden");
  const notes=Array.isArray(data.enhancement_notes)?data.enhancement_notes:[];
  const ai=data.ai||{}; const aiPick=ai.pick||null;
  const aiNote=ai.enabled?(ai.prompt_enhanced?" · AI-enhanced query":" · AI enabled"):"";
  const refineNote=data.refined?" · Deep refine ran":"";
  summary.textContent=`${data.coverage?.candidate_pool ?? 0} candidates · ${data.coverage?.returned ?? 0} returned${data.errors?.length?` · ${data.errors.length} provider warning(s)`:""}${notes.length?` · Tip: ${notes.join(" ")}`:""}${aiNote}${refineNote}${data.refine_reason?` (${data.refine_reason})`:""}`;
  const target=$("finder-results"); const results=data.results||[];
  if(!results.length){target.innerHTML='<div class="panel empty-state">No evidence-backed matches were returned. Review provider/network status and try a more descriptive task.</div>';return;}
  target.innerHTML=results.map((r)=>{
    const evidenceMap=(r.evidence && typeof r.evidence === "object" && !Array.isArray(r.evidence))?r.evidence:{}; const ev=Object.values(r.evidence || {}).filter((e)=>e && typeof e === "object"); const missing=Array.isArray(r.missing)?r.missing:[]; const risks=Array.isArray(r.risks)?r.risks:[]; const constraints=Object.entries(evidenceMap).map(([name,value])=>({name,state:value.state||"UNKNOWN"}));
    const fullName = String(r.full_name || "");
    const pageUrl = repoUrl(r);
    const aiBadge = (aiPick && aiPick.full_name===fullName) ? `<div class="evidence-block"><strong>AI opinion (not evidence):</strong> ${escapeHTML(aiPick.reason||"Selected as the closest match.")}</div>` : "";
    return `<article class="result-item"><div class="result-top"><div><a class="result-title" href="${escapeHTML(pageUrl)}" target="_blank" rel="noreferrer">${escapeHTML(r.full_name||r.name||"repository")}</a><p>${escapeHTML(r.description||"")}</p></div><div class="score">${escapeHTML((r.score??0).toFixed?Number(r.score||0).toFixed(1):r.score)}</div></div><div class="constraint-grid">${constraints.map((c)=>`<span class="constraint ${escapeHTML(String(c.state||"").toLowerCase())}">${escapeHTML(c.name||c.requirement||"")}: ${escapeHTML(c.state||"")}</span>`).join("")}</div><div class="evidence-block"><strong>Evidence:</strong> ${escapeHTML(ev.map((e)=>typeof e==="string"?e:(e.subject||e.source||e.name||"")).filter(Boolean).slice(0,6).join(" · ")||"See ranking evidence")}</div><div class="evidence-block"><strong>Missing:</strong> ${escapeHTML(missing.join(" · ")||"None reported")}</div><div class="evidence-block"><strong>Risks:</strong> ${escapeHTML(risks.join(" · ")||"None reported")}</div>${aiBadge}${fullName?`<div class="button-row"><button class="secondary finder-clone" data-full-name="${escapeHTML(fullName)}">Clone</button><button class="secondary finder-fork" data-full-name="${escapeHTML(fullName)}">Fork</button>${pageUrl!=="#"?`<button class="secondary finder-copy" data-url="${escapeHTML(pageUrl)}">Copy link</button><button class="secondary finder-open" data-url="${escapeHTML(pageUrl)}">Open</button>`:""}</div>`:""}</article>`;
  }).join("");
  target.querySelectorAll("a.result-title").forEach((a)=>a.addEventListener("click",(ev)=>{ if(a.href && a.href!=="#"){ ev.preventDefault(); openExternal(a.href); } }));
  target.querySelectorAll(".finder-copy").forEach((b)=>b.addEventListener("click",()=>copyText(b.dataset.url)));
  target.querySelectorAll(".finder-open").forEach((b)=>b.addEventListener("click",()=>openExternal(b.dataset.url)));
  target.querySelectorAll(".finder-clone").forEach((b)=>b.addEventListener("click",()=>run("Cloning repository",async()=>{
    const fullName=b.dataset.fullName;
    const suggested=fullName.split("/").pop();
    const dest=$("clone-destination").value.trim() || suggested;
    $("clone-url").value=`https://github.com/${fullName}.git`; $("clone-destination").value=dest;
    showView("home");
    toast(`Step 1 is ready: destination folder is filled in — click Clone.`);
  })));
  target.querySelectorAll(".finder-fork").forEach((b)=>b.addEventListener("click",()=>run("Forking repository",async(grwSignal)=>{
    await githubAction("repo_fork",{repo:b.dataset.fullName,clone:false}, grwSignal);
    toast(`Forked ${b.dataset.fullName}. Open the GitHub tab to find it under your account.`);
  })));
}

// The language/stack fields next to the task box. Empty fields are omitted
// entirely so an unanswered question never narrows the search.
function finderConstraints() {
  const out = {};
  const language = $("finder-language"); const stack = $("finder-stack");
  if (language && language.value.trim()) out.language = language.value.trim();
  if (stack && stack.value.trim()) out.stack = stack.value.trim();
  return out;
}

async function runSearch(event) { event.preventDefault(); const task=$("finder-task").value.trim(); if(!task){ toast("Describe the repository you need first.", "error"); return; } const limit=Number($("finder-limit").value); const body={task,limit,...finderConstraints()}; const depthEl=$("finder-depth"); if(depthEl && depthEl.value) body.depth=depthEl.value; const modelEl=$("finder-models"); if(modelEl && modelEl.value) body.models=[modelEl.value]; const deep = body.depth === "deep"; finderWorkingShow(deep ? "Deep search in progress…" : "Search in progress…"); try { const data=await run(deep ? "Deep search" : "Searching repositories",()=>fetchJSON("/api/search",{method:"POST",body})); renderFinder(data); } finally { finderWorkingHide(); } }

function selectedFinderModel() { const modelEl=$("finder-models"); const value=modelEl?modelEl.value.trim():""; return value || null; }

async function fetchNDJSON(url, body, onEvent, signal) {
  // Read a newline-delimited JSON response as it arrives. fetchJSON cannot do
  // this: it resolves once the whole body is buffered, which is exactly the
  // wait we are trying to remove.
  const request = { method: "POST", headers: { "Accept": "application/x-ndjson" } };
  if (API_TOKEN) request.headers["X-GRW-Token"] = API_TOKEN;
  request.headers["Content-Type"] = "application/json";
  request.body = JSON.stringify(body);
  if (signal) request.signal = signal;
  const response = await fetch(url, request);
  if (!response.ok || !response.body) {
    let message = `Request failed (${response.status})`;
    try {
      const data = await response.json();
      if (data && data.error) message = data.error;
    } catch (_) { /* keep the generic message */ }
    throw new Error(message);
  }
  const reader = response.body.getReader();
  const decoder = new TextDecoder("utf-8");
  let buffer = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    let cut = buffer.indexOf("\n");
    while (cut !== -1) {
      const line = buffer.slice(0, cut).trim();
      buffer = buffer.slice(cut + 1);
      if (line) {
        try { onEvent(JSON.parse(line)); } catch (_) { /* skip a partial line */ }
      }
      cut = buffer.indexOf("\n");
    }
  }
  const tail = buffer.trim();
  if (tail) { try { onEvent(JSON.parse(tail)); } catch (_) { /* ignore */ } }
}

async function loadFinderModels() {
  const select=$("finder-models"); if(!select) return;
  const current=select.value;
  try {
    const data=await fetchJSON("/api/browsercode/models",{method:"POST",body:{}});
    const models=Array.isArray(data.models)?data.models:[];
    // Show which model Auto will actually pick. "Auto (env pool)" was left
    // over from when BCODE_MODELS had to be set by hand, and it reads as
    // "nothing configured" - which looks like the feature is off.
    let active="";
    try {
      const st=await fetchJSON("/api/browsercode/status",{method:"POST",body:{}});
      if(st&&st.enabled&&st.model) active=st.model;
    } catch (_) { /* the label is a nicety, not a dependency */ }
    const autoLabel=active?`Auto (uses ${active})`:"Auto (best available)";
    select.innerHTML=`<option value="">${escapeHTML(autoLabel)}</option>`+models.map((m)=>`<option value="${escapeHTML(m)}">${escapeHTML(m)}</option>`).join("");
    if(current && models.includes(current)) select.value=current;
    const checked=!!data.checked;
    const recommended=(data.recommended||"").trim();
    select.title=models.length
      ? `${models.length} verified zero-cost model(s) available.${recommended?` ${recommended} answered last and is listed first.`:""}`
      : "No verified models right now - search still works without AI";
    const note=$("finder-models-note");
    if(note){
      note.textContent = !models.length
        ? "No verified model available. Search still works - just type the language and stack yourself."
        : (active
            ? `Auto uses ${active}, the last model to answer. To pin another one, pick it below.`
            : `${models.length} verified zero-cost model(s) available.`);
      note.classList.remove("hidden");
    }
  } catch (_) { select.title="Could not load model list"; }
}

async function loadFinderQuota() {
  const el=$("finder-quota"); if(!el) return;
  try {
    const q=await fetchJSON("/api/search/quota",{method:"POST",body:{}});
    if(q && q.ok && q.core){
      const reset=q.core.reset?new Date(q.core.reset*1000).toLocaleTimeString():"";
      el.textContent=`API quota: core ${q.core.remaining}/${q.core.limit}${q.search?` · search ${q.search.remaining}/${q.search.limit}`:""}${q.authenticated?"":" (no token — set GITHUB_TOKEN for 5000/hr)"}${reset?` · resets ${reset}`:""}`;
    } else el.textContent="";
  } catch (_) { el.textContent=""; }
}

const ENHANCE_STAGES = [
  [0, "Sending your task to the model…"],
  [8, "The model is rewriting your task…"],
  [45, "Still waiting on the model — it gives up at the timeout and leaves your text unchanged."],
];

function renderEnhancement(data) {
  const note = $("enhance-note");
  // Only overwrite the user's own words when there is a real rewrite. A model
  // that declined returns `refused` with enhanced === null, so the field is
  // left alone and the reason is shown instead.
  if (data.enhanced) $("finder-task").value = data.enhanced;
  const bits = [];
  if (data.enhanced && data.assumptions && data.assumptions.length) bits.push(`Assumed: ${data.assumptions.join(", ")} - edit the field if anything is wrong.`);
  if (data.questions && data.questions.length) bits.push(`Open questions: ${data.questions.join(" ")}`);
  if (data.refused) {
    const why = data.refusal_note ? ` The model answered: "${data.refusal_note}"` : "";
    bits.push(`Your text was NOT changed - the model declined to rephrase it rather than failing.${why} Try naming the technical category yourself, or pick another model from "More options".`);
  } else if (!data.enhanced && data.ai && data.ai.enabled) {
    bits.push(`Your text was NOT changed - the model call failed${data.error ? `: ${data.error}` : ""}. Pick another model from "More options", or answer the questions above and search directly.`);
  } else if (!data.enhanced && !(data.ai && data.ai.enabled)) {
    bits.push(data.ai && data.ai.reason ? `Your text was NOT changed - AI is unavailable (${data.ai.reason}). Answer the questions above, then search.` : "Your text was NOT changed - AI is unavailable. Answer the questions above, then search.");
  }
  if (data.enhanced) bits.push("Review the rewritten prompt, then press Search GitHub.");
  if (note) { note.classList.remove("hidden"); note.textContent = bits.join(" "); }
  else toast(bits.join(" "));
}

async function enhancePrompt() {
  const task = $("finder-task").value.trim();
  if (!task) { toast("Describe the repository you need first.", "error"); return; }
  const body = { task, ...finderConstraints() };
  const picked = selectedFinderModel();
  if (picked) body.models = [picked];
  finderWorkingShow("Enhancing your prompt…", ENHANCE_STAGES);
  try {
    await run("Enhancing prompt", async (grwSignal) => {
      const before = $("finder-task").value.trim();
      // Streamed, so the progress card can name the model it is waiting on
      // instead of showing a frozen "still running" for half a minute. The
      // rewrite itself is still applied once, at the end, so a call that dies
      // mid-way never leaves a half-finished sentence in the field.
      let final = null;
      let failure = null;
      const seen = [];
      await fetchNDJSON("/api/search/enhance/stream", body, (event) => {
        const kind = event && event.type;
        if (kind === "status" && event.model) {
          seen.push(event.model);
          const label = String(event.model).replace(/^opencode\//, "");
          progressDetail(`Asking ${label}…`);
          // A second call to a "working stage" helper used to follow this line.
          // No such helper exists anywhere in this file, so it threw a
          // ReferenceError from inside the NDJSON callback -- which aborted the
          // whole enhance stream and reported "the model call ended without a
          // reply" for a model that was answering fine.
        } else if (kind === "failed") {
          failure = event.error || "the request failed";
        } else if (kind === "done" || kind === "refused") {
          final = event;
        }
      }, grwSignal);
      if (failure) throw new Error(failure);
      if (!final) throw new Error("The model call ended without a reply. Your text is unchanged.");
      const data = final;
      data.ai = data.ai || { enabled: true, model: seen[seen.length - 1] || null };
      renderEnhancement(data);
      if (!data.enhanced) {
        const why = data.refused
          ? "the model declined to rephrase it"
          : (data.error ? `the model call failed (${data.error})` : "the model call failed");
        throw new Error(`Prompt not rewritten — ${why}. Your text is unchanged.`);
      }
      progressDetail(data.enhanced === before
        ? "The model returned the same wording — your task was already clear."
        : "Prompt rewritten — review it, then press Search GitHub.");
      return data;
    });
  } catch (_) {
    // run() already showed the reason in the status card, a toast and the log.
  } finally {
    finderWorkingHide();
  }
}

function renderRemoteRows(containerId, rows, kind) {
  const target=$(containerId); if(!target) return;
  target.innerHTML=(rows||[]).map((row)=>`<div class="table-row"><span>${escapeHTML(row.number??row.tagName??row.databaseId??"")}</span><div class="row-main">${escapeHTML(row.title||row.name||row.workflowName||row.tagName||row.login||"")}</div><span class="row-meta">${escapeHTML(row.state||row.status||row.publishedAt||"")}</span></div>`).join("") || '<div class="empty-state">No items.</div>';
}
function applyGithubPermission(data) {
  const canAdminister = data?.viewerCanAdminister !== false; // unknown/undefined stays visible; explicit false hides
  const panel = $("repo-admin-panel");
  if (panel) panel.classList.toggle("hidden", !canAdminister);
}
async function inspectGithub() { const repo=githubRepoRequired(); const data=await githubAction("repo_view",{repo}); $("github-repo-info").textContent=`${data.nameWithOwner||repo} · ${data.visibility||""} · ${data.defaultBranchRef?.name||""} · ${data.viewerPermission||""}`; applyGithubPermission(data); }
async function loadPRs(){renderRemoteRows("pr-list",await githubAction("pr_list",{repo:githubRepoRequired(),state:"open",limit:50}),"pr");}
async function loadIssues(){renderRemoteRows("issue-list",await githubAction("issue_list",{repo:githubRepoRequired(),state:"open",limit:50}),"issue");}
async function loadReleases(){renderRemoteRows("release-list",await githubAction("release_list",{repo:githubRepoRequired(),limit:50}),"release");}
async function createPR(){const args={repo:githubRepoRequired(),title:$("pr-title").value.trim(),body:$("pr-body").value,base:$("pr-base").value.trim()||"main"};const head=$("pr-head").value.trim();if(head)args.head=head;await githubAction("pr_create",args);toast("Pull request created.");await loadPRs();}
async function createIssue(){await githubAction("issue_create",{repo:githubRepoRequired(),title:$("issue-title").value.trim(),body:$("issue-body").value});toast("Issue created.");await loadIssues();}
async function createRelease(){const args={repo:githubRepoRequired(),tag:$("release-tag").value.trim(),title:$("release-title").value.trim()||undefined,notes:$("release-notes").value};await githubAction("release_create",args);toast("Release created.");await loadReleases();}

function openExactConfirmation(message, expected) {
  const dialog=$("confirm-dialog"); $("confirm-message").textContent=message; $("confirm-expected").textContent=expected; $("confirm-token").value="";
  dialog.showModal();
  return new Promise((resolve)=>{state.confirmResolver=resolve; dialog.addEventListener("close",()=>{const ok=dialog.returnValue==="default" && $("confirm-token").value===expected; const fn=state.confirmResolver; state.confirmResolver=null; if(fn)fn(ok);},{once:true});});
}
async function requireExact(message, expected, action) { if(await openExactConfirmation(message,expected)) return action(expected); throw new Error("Operation cancelled or confirmation text did not match."); }

function openPlainConfirmDialog(message) {
  const dialog = $("plain-confirm-dialog"); $("plain-confirm-message").textContent = message;
  dialog.showModal();
  return new Promise((resolve) => { dialog.addEventListener("close", () => resolve(dialog.returnValue === "default"), {once: true}); });
}
async function requirePlainConfirm(message, action) { if (await openPlainConfirmDialog(message)) return action(); throw new Error("Operation cancelled."); }

async function deleteRepo(){const repo=githubRepoRequired(), token=`delete:${repo}`;await requireExact(`Permanently delete ${repo}. This cannot be undone.`,token,(confirmation)=>githubAction("repo_delete",{repo,confirmation}));toast("Repository deleted.");}
async function archiveRepo(){const repo=githubRepoRequired(),token=`archive:${repo}`;await requireExact(`Archive ${repo}.`,token,(confirmation)=>githubAction("repo_archive",{repo,confirmation}));toast("Repository archived.");}
async function renameRepo(){const repo=githubRepoRequired(),new_name=$("repo-rename-name").value.trim(),token=`rename:${repo}->${new_name}`;await requireExact(`Rename ${repo} to ${new_name}.`,token,(confirmation)=>githubAction("repo_rename",{repo,new_name,confirmation}));toast("Repository renamed.");}
async function forcePush(){const remote=$("sync-remote").value.trim()||"origin",branch=$("sync-branch").value.trim()||state.projectStatus?.branch||"";const token=`force-with-lease:${remote}:${branch}`;await requireExact(`Force push ${branch||"current branch"} using --force-with-lease.`,token,()=>syncAction("push",true));}


function unwrapResult(value) { return value && typeof value === "object" && Object.prototype.hasOwnProperty.call(value, "result") ? value.result : value; }
function positiveInt(id, label) { const value=Number($(id).value); if(!Number.isInteger(value)||value<1) throw new Error(`${label} must be a positive integer.`); return value; }
async function showGitAdvanced(operation,args={}) { const data=await gitAction(operation,args,false); $("git-advanced-output").textContent=JSON.stringify(data,null,2); return data; }
function githubData(data) {
  const box=$("github-advanced-output");
  if(box) box.textContent = typeof data === "string" ? data : JSON.stringify(data, null, 2);
  return data;
}
async function showGithubAdvanced(operation,args={}) { const data=await githubAction(operation,args); $("github-advanced-output").textContent=typeof data==="string"?data:JSON.stringify(data,null,2); return data; }

// The remaining GitHub surface: secrets, variables, Actions runs, collaborator
// changes, review decisions, account. These existed in the backend but had no
// control anywhere, which meant dropping to a terminal for them.
// ---------------------------------------------------------------------------
// "Continue with GitHub" — the device flow, driven from inside the window.
//
// `gh auth login --web` prints a one-time code and then blocks until the user
// approves it in a browser. The backend keeps that process in the background,
// reads the code out of its output, and reports progress here, so the code is
// visible in the app and the verification page is one click away.
// ---------------------------------------------------------------------------
let devicePollTimer = null;

function showDeviceStep(state) {
  const box = $("github-device");
  const codeBox = $("github-device-code");
  const message = $("github-device-message");
  const startBtn = $("github-signin-start");
  const openBtn = $("github-signin-open");
  const checkBtn = $("github-signin-check");
  const cancelBtn = $("github-signin-cancel");
  if (!box) return;
  const waiting = state.state === "waiting";
  box.classList.remove("hidden");
  if (codeBox) codeBox.textContent = state.code || "--------";
  if (message) message.textContent = state.message || "";
  if (openBtn) {
    openBtn.classList.toggle("hidden", !state.url);
    if (state.url) openBtn.dataset.url = state.url;
  }
  if (startBtn) startBtn.classList.add("hidden");
  if (checkBtn) checkBtn.classList.toggle("hidden", !waiting);
  if (cancelBtn) cancelBtn.classList.toggle("hidden", !(waiting || state.state === "expired"));
  if (state.code && codeBox) codeBox.classList.add("is-filled");
}

function stopDevicePolling() {
  if (devicePollTimer) { window.clearInterval(devicePollTimer); devicePollTimer = null; }
}

function markSignedIn(who) {
  stopDevicePolling();
  const box = $("github-device");
  const ok = $("github-signed-in");
  if (box) box.classList.add("hidden");
  ["github-signin-start", "github-signin-open", "github-signin-check", "github-signin-cancel"]
    .forEach((id) => $(id)?.classList.add("hidden"));
  if (ok) {
    ok.classList.remove("hidden");
    ok.textContent = `Signed in to GitHub${who ? ` as ${who}` : ""}. Everything below is unlocked.`;
  }
  toast("Signed in to GitHub.", "success");
  updateNavAvailability();
  refreshAccounts().catch(() => {});
}

function resetSigninCard() {
  stopDevicePolling();
  const box = $("github-device");
  if (box) box.classList.add("hidden");
  $("github-signed-in")?.classList.add("hidden");
  $("github-signin-start")?.classList.remove("hidden");
  ["github-signin-open", "github-signin-check", "github-signin-cancel"].forEach((id) => $(id)?.classList.add("hidden"));
}

async function pollDeviceLogin() {
  let state;
  try {
    state = await githubAction("device_login_state", {});
  } catch (error) {
    stopDevicePolling();
    toast(`Could not read the sign-in progress: ${error.message}`, "error");
    return;
  }
  if (state.state === "done") { markSignedIn(); return; }
  if (state.state === "failed" || state.state === "expired") {
    stopDevicePolling();
    showDeviceStep(state);
    $("github-signin-start")?.classList.remove("hidden");
    toast(state.message || "GitHub sign-in did not complete.", "error");
    return;
  }
  showDeviceStep(state);
}

function bindGithubSignin() {
  bind("github-signin-start", "click", () => run("Starting GitHub sign-in", async (grwSignal) => {
    resetSigninCard();
    const host = $("auth-host")?.value.trim() || "github.com";
    const state = await githubAction("begin_device_login", { host }, grwSignal);
    showDeviceStep(state);
    if (state.state === "waiting") {
      // "Starting sign-in" succeeded, but the sign-in itself is not finished —
      // the strip must not read as if the user is now signed in.
      progressDetail(`One-time code ${state.code} issued. Open the page, enter it, approve — this panel updates itself.`);
      stopDevicePolling();
      devicePollTimer = window.setInterval(pollDeviceLogin, 2000);
    } else if (state.state === "done") {
      markSignedIn();
    } else {
      toast(state.message || "Could not start GitHub sign-in.", "error");
      $("github-signin-start")?.classList.remove("hidden");
    }
  }));

  bind("github-signin-open", "click", () => {
    const url = $("github-signin-open")?.dataset.url;
    if (url) window.open(url, "_blank", "noreferrer");
  });

  bind("github-signin-check", "click", () => run("Checking GitHub sign-in", pollDeviceLogin));

  bind("github-signin-cancel", "click", () => run("Cancelling GitHub sign-in", async (grwSignal) => {
    resetSigninCard();
    await githubAction("cancel_device_login", {}, grwSignal).catch(() => {});
  }));

  bind("github-device-copy", "click", async () => {
    const code = $("github-device-code")?.textContent?.trim();
    if (code && code !== "--------") { await copyText(code); toast("One-time code copied.", "info"); }
  });

  // If gh already has a session, say so instead of showing a sign-in button.
  refreshAccounts().then((rows) => {
    const active = (rows || []).find((r) => r.active);
    if (active) markSignedIn(active.login || active.user);
  }).catch(() => {});
}

function bindGithubTools() {
  const repo = () => githubRepoRequired();
  const text = (id, label) => { const value = $(id).value.trim(); if (!value) throw new Error(`${label} is required.`); return value; };

  bind("repo-list-load","click",()=>run("Listing repositories",async()=>{const owner=$("repo-list-owner").value.trim();await showGithubAdvanced("repo_list",owner?{owner,limit:100}:{limit:100});}));
  bind("repo-edit-apply","click",()=>run("Updating repository settings",async()=>{
    const changes={};
    const description=$("repo-edit-description").value.trim(); if(description) changes.description=description;
    const homepage=$("repo-edit-homepage").value.trim(); if(homepage) changes.homepage=homepage;
    const visibility=$("repo-edit-visibility").value; if(visibility) changes.visibility=visibility;
    if(!Object.keys(changes).length) throw new Error("Fill in at least one field to change.");
    await showGithubAdvanced("repo_edit",{repo:repo(),...changes});
    toast("Repository settings updated.");
  }));

  bind("secret-list","click",()=>run("Listing secrets",()=>showGithubAdvanced("secret_list",{repo:repo()})));
  bind("secret-set","click",()=>run("Setting secret",async(grwSignal)=>{
    const name=text("secret-name","Secret name"), value=text("secret-value","Secret value");
    await githubAction("secret_set",{repo:repo(),name,value}, grwSignal);
    $("secret-value").value="";  // a secret must not sit in the DOM after it is sent
    toast(`Secret ${name} set.`);
  }));
  bind("secret-delete","click",()=>run("Deleting secret",(grwSignal)=>{
    const target=repo(), name=text("secret-name","Secret name"), token=`delete-secret:${target}:${name}`;
    return requireExact(`Delete secret ${name} from ${target}.`,token,(confirmation)=>githubAction("secret_delete",{repo:target,name,confirmation}, grwSignal)).then(()=>toast(`Secret ${name} deleted.`));
  }));
  bind("variable-list","click",()=>run("Listing variables",()=>showGithubAdvanced("variable_list",{repo:repo()})));
  bind("variable-set","click",()=>run("Setting variable",async(grwSignal)=>{
    const name=text("variable-name","Variable name");
    await githubAction("variable_set",{repo:repo(),name,value:$("variable-value").value}, grwSignal);
    toast(`Variable ${name} set.`);
  }));
  bind("variable-delete","click",()=>run("Deleting variable",(grwSignal)=>{
    const target=repo(), name=text("variable-name","Variable name"), token=`delete-variable:${target}:${name}`;
    return requireExact(`Delete variable ${name} from ${target}.`,token,(confirmation)=>githubAction("variable_delete",{repo:target,name,confirmation}, grwSignal)).then(()=>toast(`Variable ${name} deleted.`));
  }));

  const runId = () => positiveInt("run-id","Run ID");
  bind("workflow-dispatch","click",()=>run("Starting workflow",async()=>{
    const args={repo:repo(),workflow:text("workflow-name","Workflow file or name")};
    const ref=$("workflow-ref").value.trim(); if(ref) args.ref=ref;
    await showGithubAdvanced("workflow_run",args);
    toast("Workflow dispatched.");
  }));
  bind("run-view","click",()=>run("Viewing run",()=>showGithubAdvanced("run_view",{repo:repo(),run_id:runId()})));
  bind("run-rerun","click",()=>run("Re-running",()=>showGithubAdvanced("run_rerun",{repo:repo(),run_id:runId()})));
  bind("run-rerun-failed","click",()=>run("Re-running failed jobs",()=>showGithubAdvanced("run_rerun",{repo:repo(),run_id:runId(),failed_only:true})));
  bind("run-cancel","click",()=>run("Cancelling run",()=>requirePlainConfirm("Cancel this workflow run?",()=>showGithubAdvanced("run_cancel",{repo:repo(),run_id:runId()}))));

  bind("collab-add","click",()=>run("Inviting collaborator",async()=>{
    const user=text("collab-user","GitHub username");
    await showGithubAdvanced("collaborator_add",{repo:repo(),user,permission:$("collab-permission").value});
    toast(`Invited ${user}.`);
  }));
  bind("collab-remove","click",()=>run("Removing collaborator",(grwSignal)=>{
    const target=repo(), user=text("collab-user","GitHub username"), token=`remove-collaborator:${target}:${user}`;
    return requireExact(`Remove ${user}'s access to ${target}.`,token,(confirmation)=>githubAction("collaborator_remove",{repo:target,user,confirmation}, grwSignal)).then(()=>toast(`${user} removed.`));
  }));

  const review = (action, label) => run(label, async (grwSignal) => {
    const number=positiveInt("pr-number","PR number"), body=$("review-body").value.trim();
    if(action!=="approve" && !body) throw new Error("Write the review comment first.");
    await githubAction("pr_review",{repo:repo(),number,action,body}, grwSignal);
    $("review-body").value="";
    toast(`Review submitted on PR #${number}.`);
  });
  bind("review-approve","click",()=>review("approve","Approving pull request"));
  bind("review-comment","click",()=>review("comment","Commenting on pull request"));
  bind("review-request-changes","click",()=>review("request-changes","Requesting changes"));
  bind("pr-update-branch","click",()=>run("Updating PR branch",()=>showGithubAdvanced("pr_update_branch",{repo:repo(),number:positiveInt("pr-number","PR number")})));
  bind("pr-update-branch-rebase","click",()=>run("Rebasing PR branch",()=>showGithubAdvanced("pr_update_branch",{repo:repo(),number:positiveInt("pr-number","PR number"),rebase:true})));

  bind("gh-version","click",()=>run("Reading gh version",()=>showGithubAdvanced("version",{})));
  bind("gh-auth-status","click",()=>run("Checking sign-in",()=>showGithubAdvanced("auth_status",{})));
  bind("gh-logout","click",()=>run("Signing out",()=>requirePlainConfirm(`Sign out of ${githubHost()}? You will need to sign in again to push or manage repositories.`,()=>showGithubAdvanced("auth_logout",{host:githubHost()}))));

  // ---------------------------------------------------------------- gists
  const renderGistList = (rows) => {
    const box = $("gist-list-box");
    if (!box) return;
    if (!rows || !rows.length) { box.className = "table-list empty-state"; box.textContent = "No gists."; return; }
    box.className = "table-list";
    box.innerHTML = rows.map((g) => `<div class="table-row"><span>${escapeHTML(String(g.id || "").slice(0, 8))}</span><div class="row-main">${escapeHTML(g.description || "(no description)")}</div><span class="row-meta">${escapeHTML(`${Object.keys(g.files || {}).length} file(s) · ${g.public ? "public" : "secret"}`)}</span></div>`).join("");
  };
  const loadGists = (label, isPublic) => run(label, async (grwSignal) => {
    renderGistList(await githubAction("gist_list", {public: !!isPublic}, grwSignal));
  });
  bind("gist-list","click",()=>loadGists("Loading gists", false));
  bind("gist-list-public","click",()=>loadGists("Loading public gists", true));
  bind("gist-view","click",()=>run("Opening gist",async(grwSignal)=>{ githubData(await githubAction("gist_view", {gist_id:text("gist-id","Gist id")}, grwSignal)); }));
  bind("gist-create","click",()=>run("Creating gist",async()=>{
    const description=$("gist-description").value.trim(), files=$("gist-files").value, isPublic=$("gist-public").checked;
    if(!files.trim()) throw new Error("Add at least one file: a filename on the first line, then its content.");
    const created=await githubAction("gist_create",{description,files,public:isPublic});
    githubData(created);
    if(created && created.id) $("gist-id").value=created.id;
    toast(created && created.html_url ? `Gist created: ${created.html_url}` : "Gist created.");
  }));
  bind("gist-update","click",()=>run("Updating gist",async()=>{
    const gistId=text("gist-id","Gist id");
    const description=$("gist-description").value.trim(), files=$("gist-files").value, remove=$("gist-delete-file").value.trim();
    if(!description && !files.trim() && !remove) throw new Error("Nothing to update: give a description, file content, or a file to remove.");
    githubData(await githubAction("gist_update",{gist_id:gistId,description,files,delete_filename:remove}));
    toast("Gist updated.");
  }));
  bind("gist-delete","click",()=>run("Deleting gist",async()=>{
    const gistId=text("gist-id","Gist id"), token=`delete-gist:${gistId}`;
    await requireExact(`Delete gist ${gistId}? This cannot be undone.`,token,(confirmation)=>githubAction("gist_delete",{gist_id:gistId,confirmation}));
    toast("Gist deleted.");
  }));

  // ------------------------------------------- branch protection and rulesets
  const protectionBranch = () => text("protection-branch","Branch");
  const rulesetId = () => positiveInt("ruleset-id","Ruleset id");
  bind("protection-get","click",()=>run("Reading branch protection",async(grwSignal)=>{
    githubData(await githubAction("branch_protection_get",{repo:repo(),branch:protectionBranch()}, grwSignal));
  }));
  bind("protection-apply","click",()=>run("Applying branch protection",async(grwSignal)=>{
    const theRepo=repo(), branch=protectionBranch(), token=`set-protection:${theRepo}:${branch}`;
    const args={repo:theRepo,branch,
      enforce_admins:$("protection-enforce-admins").checked,
      require_reviews:$("protection-reviews").checked,
      required_approving_review_count:Number($("protection-review-count").value||1),
      dismiss_stale_reviews:$("protection-dismiss-stale").checked,
      require_code_owner_reviews:$("protection-code-owners").checked,
      require_status_checks:$("protection-checks").checked,
      strict_status_checks:$("protection-strict").checked,
      status_checks:$("protection-check-contexts").value.trim(),
      restrictions:$("protection-restrictions").value.trim()};
    await requireExact(`Replace the protection rules on ${theRepo}:${branch}. Anyone without admin rights can undo this, but the branch is exposed until they do.`,token,(confirmation)=>githubAction("branch_protection_set",Object.assign({},args,{confirmation}), grwSignal));
    toast("Branch protection applied.");
  }));
  bind("protection-clear","click",()=>run("Removing branch protection",async(grwSignal)=>{
    const theRepo=repo(), branch=protectionBranch(), token=`delete-protection:${theRepo}:${branch}`;
    await requireExact(`Remove every protection rule from ${theRepo}:${branch}?`,token,(confirmation)=>githubAction("branch_protection_delete",{repo:theRepo,branch,confirmation}, grwSignal));
    toast("Branch protection removed.");
  }));
  bind("ruleset-view","click",()=>run("Opening ruleset",async(grwSignal)=>{
    githubData(await githubAction("ruleset_view",{repo:repo(),ruleset_id:rulesetId()}, grwSignal));
  }));
  bind("ruleset-create","click",()=>run("Creating ruleset",async(grwSignal)=>{
    const theRepo=repo(), name=text("ruleset-name","Ruleset name"), rules=$("ruleset-rules").value.trim();
    if(!rules) throw new Error(`Add the rules as a JSON array, for example [{"type":"deletion"}].`);
    const token=`create-ruleset:${theRepo}:${name}`;
    await requireExact(`Create the ruleset "${name}" on ${theRepo}.`,token,(confirmation)=>githubAction("ruleset_create",{repo:theRepo,name,rules,target:$("ruleset-target").value,enforcement:$("ruleset-enforcement").value,confirmation}, grwSignal));
    toast("Ruleset created.");
  }));
  bind("ruleset-update","click",()=>run("Updating ruleset",async(grwSignal)=>{
    const theRepo=repo(), id=rulesetId(), token=`update-ruleset:${theRepo}:${id}`;
    await requireExact(`Update ruleset ${id} on ${theRepo}.`,token,(confirmation)=>githubAction("ruleset_update",{repo:theRepo,ruleset_id:id,name:$("ruleset-name").value.trim(),enforcement:$("ruleset-enforcement").value,rules:$("ruleset-rules").value.trim(),confirmation}, grwSignal));
    toast("Ruleset updated.");
  }));
  bind("ruleset-delete","click",()=>run("Deleting ruleset",async(grwSignal)=>{
    const theRepo=repo(), id=rulesetId(), token=`delete-ruleset:${theRepo}:${id}`;
    await requireExact(`Delete ruleset ${id} from ${theRepo}?`,token,(confirmation)=>githubAction("ruleset_delete",{repo:theRepo,ruleset_id:id,confirmation}, grwSignal));
    toast("Ruleset deleted.");
  }));

  // ------------------------------------------------- organizations and teams
  const orgName = () => text("org-name","Organization login");
  const teamSlug = () => text("team-slug","Team slug");
  const teamUser = () => text("team-user","Username");
  bind("org-list","click",()=>run("Loading organizations",async(grwSignal)=>{
    const rows=await githubAction("org_list",{}, grwSignal);
    const box=$("org-list-box");
    if(!rows||!rows.length){ box.className="table-list empty-state"; box.textContent="No organizations this token can see."; return; }
    box.className="table-list";
    box.innerHTML=rows.map((o)=>`<div class="table-row"><span>${escapeHTML(o.login||"")}</span><div class="row-main">${escapeHTML(o.description||"(no description)")}</div></div>`).join("");
  }));
  bind("org-view","click",()=>run("Reading organization",async(grwSignal)=>{ githubData(await githubAction("org_view",{org:orgName()}, grwSignal)); }));
  bind("org-members","click",()=>run("Listing organization members",async(grwSignal)=>{ githubData(await githubAction("org_members",{org:orgName()}, grwSignal)); }));
  bind("org-teams","click",()=>run("Listing teams",async(grwSignal)=>{ githubData(await githubAction("org_teams",{org:orgName()}, grwSignal)); }));
  bind("org-invitations","click",()=>run("Listing organization invitations",async(grwSignal)=>{ githubData(await githubAction("org_invitations",{org:orgName()}, grwSignal)); }));
  bind("org-invitation-cancel","click",()=>run("Cancelling invitation",async(grwSignal)=>{
    const org=orgName(), id=positiveInt("org-invitation-id","Invitation id"), token=`cancel-org-invitation:${org}:${id}`;
    await requireExact(`Cancel invitation ${id} to ${org}?`,token,(confirmation)=>githubAction("org_invitation_cancel",{org,invitation_id:id,confirmation}, grwSignal));
    toast("Invitation cancelled.");
  }));
  bind("team-view","click",()=>run("Reading team",async(grwSignal)=>{ githubData(await githubAction("team_view",{org:orgName(),slug:teamSlug()}, grwSignal)); }));
  bind("team-add","click",()=>run("Adding team member",async(grwSignal)=>{
    const org=orgName(), slug=teamSlug(), user=teamUser();
    await githubAction("team_add_member",{org,slug,user}, grwSignal);
    toast(`${user} added to ${org}/${slug}.`);
  }));
  bind("team-remove","click",()=>run("Removing team member",async(grwSignal)=>{
    const org=orgName(), slug=teamSlug(), user=teamUser(), token=`remove-team-member:${org}:${slug}:${user}`;
    await requireExact(`Remove ${user} from ${org}/${slug}?`,token,(confirmation)=>githubAction("team_remove_member",{org,slug,user,confirmation}, grwSignal));
    toast(`${user} removed from ${org}/${slug}.`);
  }));

  // ---------------------------------------------------------------- transfer
  bind("repo-transfer-api","click",()=>run("Transferring repository",async(grwSignal)=>{
    const theRepo=repo(), newOwner=text("transfer-owner","New owner"), teams=$("transfer-teams").value.trim();
    const token=`transfer:${theRepo}->${newOwner}`;
    await requireExact(`Transfer ${theRepo} to ${newOwner}? They gain full control, and for a personal account you cannot undo this yourself afterwards.`,token,(confirmation)=>githubAction("repo_transfer",{repo:theRepo,new_owner:newOwner,team_ids:teams,confirmation}, grwSignal));
    toast(`${theRepo} transferred to ${newOwner}.`);
  }));

  // -------------------------------------------------------------- codespaces
  const codespaceName = () => text("codespace-name","Codespace name");
  bind("codespace-list","click",()=>run("Loading codespaces",async(grwSignal)=>{
    const rows=await githubAction("codespace_list",{}, grwSignal);
    const box=$("codespace-list-box");
    if(!rows||!rows.length){ box.className="table-list empty-state"; box.textContent="No codespaces."; return; }
    box.className="table-list";
    box.innerHTML=rows.map((c)=>`<div class="table-row"><span>${escapeHTML(c.name||"")}</span><div class="row-main">${escapeHTML(c.repository||"")}</div><span class="row-meta">${escapeHTML(c.state||"")}</span></div>`).join("");
  }));
  bind("codespace-machines","click",()=>run("Loading available machines",async(grwSignal)=>{ githubData(await githubAction("codespace_machines",{}, grwSignal)); }));
  bind("codespace-view","click",()=>run("Reading codespace",async(grwSignal)=>{ githubData(await githubAction("codespace_view",{name:codespaceName()}, grwSignal)); }));
  bind("codespace-start","click",()=>run("Starting codespace",async(grwSignal)=>{ await githubAction("codespace_start",{name:codespaceName()}, grwSignal); toast("Start requested. GitHub builds it in the background; refresh the list in a minute."); }));
  bind("codespace-stop","click",()=>run("Stopping codespace",async(grwSignal)=>{ await githubAction("codespace_stop",{name:codespaceName()}, grwSignal); toast("Stop requested."); }));
  bind("codespace-delete","click",()=>run("Deleting codespace",async()=>{
    const name=codespaceName(), token=`delete-codespace:${name}`;
    await requireExact(`Delete codespace "${name}"? Everything stored in it is lost.`,token,(confirmation)=>githubAction("codespace_delete",{name,confirmation}));
    toast("Codespace deleted.");
  }));
  bind("codespace-create","click",()=>run("Creating codespace",async(grwSignal)=>{
    githubData(await githubAction("codespace_create",{repo:repo(),machine:text("codespace-machine","Machine"),ref:$("codespace-ref").value.trim()}, grwSignal));
    toast("Codespace creation started.");
  }));

  // --------------------------------------------------------- REST API console
  bind("api-send","click",()=>run("Sending API request",async(grwSignal)=>{
    const endpoint=text("api-endpoint","Path"), verb=$("api-method").value;
    const body=$("api-body").value.trim(), select=$("api-select").value.trim(), paginate=$("api-paginate").checked;
    if(verb==="GET" && body) throw new Error("GET cannot carry a body. Pick POST, PUT or PATCH, or clear the body field.");
    // Parse before asking for confirmation. Making someone confirm a write and
    // only then telling them their JSON was malformed is backwards.
    if(body){ try{ JSON.parse(body); }catch(cause){ throw new Error(`The body is not valid JSON: ${cause.message}`); } }
    const send=async(confirmation)=>{ githubData(await githubAction("api_request",{endpoint,method:verb,body,select,paginate,confirmation}, grwSignal)); };
    if(verb==="DELETE"){
      await requireExact(`Send DELETE to ${endpoint}? This can remove data on GitHub.`,`api-delete:DELETE ${endpoint}`,send);
    } else if(verb==="GET"){
      await send(undefined);
    } else {
      await requirePlainConfirm(`Send ${verb} to ${endpoint}?`,()=>send(undefined));
    }
  }));

  // ------------------------------------------- transfer completion and pages
  bind("repo-transfer-check","click",()=>run("Checking where the repository lives",async(grwSignal)=>{
    const result=await githubAction("repo_transfer_check",{repo:repo()}, grwSignal);
    const where=result.transferred
      ? `It has moved: it is now ${result.full_name}. The transfer completed.`
      : `It is still ${result.full_name}. A transfer completes only when the recipient accepts it, so this is expected until they do.`;
    // Also in the activity log, not just the toast: a toast is gone in a few
    // seconds, and this sentence is the entire answer to "did it work?".
    logActivity(where);
    toast(where);
    githubData(result);
  }));

  const pagesArgs = () => ({repo:repo(), build_type:$("pages-build-type").value, source_branch:$("pages-branch").value.trim()});
  bind("pages-get","click",()=>run("Reading Pages settings",async(grwSignal)=>{ githubData(await githubAction("pages_get",{repo:repo()}, grwSignal)); }));
  bind("pages-builds","click",()=>run("Listing Pages builds",async(grwSignal)=>{ githubData(await githubAction("pages_builds",{repo:repo()}, grwSignal)); }));
  bind("pages-build-latest","click",()=>run("Reading the latest Pages build",async(grwSignal)=>{ githubData(await githubAction("pages_build_latest",{repo:repo()}, grwSignal)); }));
  bind("pages-create","click",()=>run("Enabling Pages",async(grwSignal)=>{
    const theRepo=repo(), args=pagesArgs(), token=`create-pages:${theRepo}`;
    await requireExact(`Enable GitHub Pages on ${theRepo}? A Pages site is public the moment it exists.`,token,(confirmation)=>githubAction("pages_create",Object.assign({},args,{confirmation}), grwSignal));
    toast("Pages enabled.");
  }));
  bind("pages-update","click",()=>run("Changing Pages build settings",async(grwSignal)=>{
    const theRepo=repo(), args=pagesArgs(), token=`update-pages:${theRepo}`;
    await requireExact(`Change how Pages is built on ${theRepo}? This changes what gets published.`,token,(confirmation)=>githubAction("pages_update",Object.assign({},args,{confirmation}), grwSignal));
    toast("Pages build settings updated.");
  }));
  bind("pages-rebuild","click",()=>run("Requesting a Pages rebuild",async(grwSignal)=>{
    const theRepo=repo(), token=`rebuild-pages:${theRepo}`;
    await requireExact(`Request a fresh Pages build for ${theRepo}?`,token,(confirmation)=>githubAction("pages_build_request",{repo:theRepo,confirmation}, grwSignal));
    toast("Rebuild requested.");
  }));
  bind("pages-delete","click",()=>run("Removing Pages",async(grwSignal)=>{
    const theRepo=repo(), token=`delete-pages:${theRepo}`;
    await requireExact(`Remove GitHub Pages from ${theRepo}? The published site goes away.`,token,(confirmation)=>githubAction("pages_delete",{repo:theRepo,confirmation}, grwSignal));
    toast("Pages removed.");
  }));

  // ------------------------------------------------ environments and deploys
  const envName = () => text("env-name","Environment name");
  const deployId = () => positiveInt("deploy-id","Deployment id");
  bind("env-list","click",()=>run("Listing environments",async(grwSignal)=>{ githubData(await githubAction("environment_list",{repo:repo()}, grwSignal)); }));
  bind("env-get","click",()=>run("Reading environment",async(grwSignal)=>{ githubData(await githubAction("environment_get",{repo:repo(),name:envName()}, grwSignal)); }));
  bind("env-apply","click",()=>run("Saving environment",async(grwSignal)=>{
    const theRepo=repo(), name=envName(), token=`set-environment:${theRepo}:${name}`;
    const args={repo:theRepo,name,
      wait_timer:Number($("env-wait-timer").value||0),
      prevent_self_review:$("env-prevent-self-review").checked,
      reviewers:$("env-reviewers").value.trim(),
      deployment_branch_policy:$("env-branch-policy").value.trim()};
    await requireExact(`Create or update the "${name}" environment on ${theRepo}. Protection rules start applying immediately.`,token,(confirmation)=>githubAction("environment_update",Object.assign({},args,{confirmation}), grwSignal));
    toast(`Environment ${name} saved.`);
  }));
  bind("env-delete","click",()=>run("Deleting environment",async(grwSignal)=>{
    const theRepo=repo(), name=envName(), token=`delete-environment:${theRepo}:${name}`;
    await requireExact(`Delete the "${name}" environment? Its protection rules stop applying.`,token,(confirmation)=>githubAction("environment_delete",{repo:theRepo,name,confirmation}, grwSignal));
    toast(`Environment ${name} deleted.`);
  }));
  bind("deploy-list","click",()=>run("Listing deployments",async(grwSignal)=>{
    const filter=$("deploy-env-filter").value.trim();
    githubData(await githubAction("deployment_list",{repo:repo(),environment:filter}, grwSignal));
  }));
  bind("deploy-statuses","click",()=>run("Reading deployment statuses",async(grwSignal)=>{ githubData(await githubAction("deployment_statuses",{repo:repo(),deployment_id:deployId()}, grwSignal)); }));
  bind("deploy-create","click",()=>run("Recording a deployment",async(grwSignal)=>{
    const job=$("deploy-job").value.trim();
    githubData(await githubAction("deployment_create",{repo:repo(),ref:text("deploy-ref","Ref"),deployment:job,environment:$("deploy-env").value.trim(),description:$("deploy-description").value.trim()}, grwSignal));
    toast("Deployment recorded. Environment protection rules are evaluated against it.");
  }));
  bind("deploy-status-create","click",()=>run("Reporting deployment status",async(grwSignal)=>{
    githubData(await githubAction("deployment_status_create",{repo:repo(),deployment_id:deployId(),state:$("deploy-state").value,target_url:$("deploy-target-url").value.trim()}, grwSignal));
    toast("Status reported.");
  }));
}
async function lifecyclePR(operation) { const repo=githubRepoRequired(),number=positiveInt("pr-number","PR number"),args={repo,number}; if(operation==="pr_edit"){args.title=$("pr-title").value.trim()||undefined;args.body=$("pr-body").value;} if(operation==="pr_merge"){args.method="squash";args.delete_branch=false;} const data=await githubAction(operation,args); if(operation==="pr_view"||operation==="pr_checks") $("github-advanced-output").textContent=JSON.stringify(data,null,2); else await loadPRs(); return data; }
async function lifecycleIssue(operation) { const repo=githubRepoRequired(),number=positiveInt("issue-number","Issue number"),args={repo,number}; if(operation==="issue_edit"){args.title=$("issue-title").value.trim()||undefined;args.body=$("issue-body").value;} if(operation==="issue_comment")args.body=$("issue-comment-body").value; const data=await githubAction(operation,args); if(operation==="issue_view") $("github-advanced-output").textContent=JSON.stringify(data,null,2); else await loadIssues(); return data; }
async function lifecycleRelease(operation) { const repo=githubRepoRequired(),tag=$("release-tag").value.trim(); if(!tag)throw new Error("Release tag is required."); const args={repo,tag}; if(operation==="release_edit"){args.title=$("release-title").value.trim()||undefined;args.notes=$("release-notes").value;} if(operation==="release_upload"){const file=$("release-file").value.trim();if(!file)throw new Error("Asset file path is required.");args.files=[file];} if(operation==="release_download"){const directory=$("release-directory").value.trim();if(!directory)throw new Error("Download folder is required.");args.directory=directory;} if(operation==="release_delete"){const token=`delete-release:${repo}:${tag}`;return requireExact(`Delete release ${tag} from ${repo}.`,token,(confirmation)=>githubAction(operation,{repo,tag,confirmation}));} const data=await githubAction(operation,args); if(operation==="release_view") $("github-advanced-output").textContent=JSON.stringify(data,null,2); else if(!["release_upload","release_download"].includes(operation)) await loadReleases(); return data; }
// A provider check that answers "not configured" must not be reported as a
// successful operation. Returning normally made run() paint the green
// "Done" banner directly above a payload reading "enabled": false, which reads
// as "it worked". Each reason below becomes an instruction instead.
const PROVIDER_REASONS = {
  "model-not-configured": "BrowserCode is installed, but no model is selected and auto-discovery is switched off. Either pick a verified zero-cost model in the AI model dropdown on the Find Repos screen, or remove the BCODE_AUTO_DISCOVER=0 setting so the app can pick a live model for you at run time.",
  "binary-missing": "The BrowserCode runtime (bcode.exe) is not present. Press INSTALL BROWSERCODE to download it into this app's BCODE/ folder — nothing is installed system-wide.",
  "model-unverified": "The configured BrowserCode model is not verified as zero-cost, so it stays disabled. Choose a different model from the verified list.",
  "agent-reach-unavailable": "Agent Reach is not installed. It is an optional diagnostic helper only — the app works without it, and nothing else here depends on it.",
};

function providerVerdict(route, data) {
  const isBrowserCode = route.includes("browsercode");
  if (isBrowserCode && data?.enabled) {
    const models = Array.isArray(data.models) && data.models.length
      ? data.models.join(", ") : (data.model || "the configured model");
    return { ready: true, banner: "ready", text: `BrowserCode is ready.\nModel pool: ${models}\nIt will be used for prompt enhancement and a best-repo pick only — never to decide PASS/FAIL evidence.` };
  }
  if (isBrowserCode && route.includes("/install")) {
    // The runtime is on disk, which is the whole point of pressing Install.
    // Saying only "not set up" undersells a 200 MB download that worked -- and
    // claiming "no model selected" is simply false when the install response
    // already carries a live pool. Prefer what the server just measured.
    if (data?.enabled) {
      const models = Array.isArray(data.models) && data.models.length
        ? data.models.join(", ") : (data.model || "a live model");
      return { ready: true, installed: true, banner: "installed - choose a model to switch it on", text: `BrowserCode is installed and ready.\nModel pool: ${models}\nIt will be used for prompt enhancement and a best-repo pick only — never to decide PASS/FAIL evidence.` };
    }
    return { ready: false, installed: true, banner: "installed - choose a model to switch it on", text: PROVIDER_REASONS["model-not-configured"] };
  }
  if (isBrowserCode && data?.binary_available === false) {
    return { ready: false, banner: "runtime not downloaded", text: PROVIDER_REASONS["binary-missing"] };
  }
  if (!isBrowserCode && route.includes("/install") && data?.launcher) {
    // The install endpoint reports what it did, not a readiness state. Saying
    // "not installed" here after a successful download is simply false — the
    // files are on disk and doctor can find them.
    const checked = data?.check_ok
      ? "Its own safe environment check passed too."
      : "Its own safe environment check reported a problem — press Check Agent Reach for details.";
    return { ready: !!data?.check_ok, installed: true, banner: "installed and checked",
             text: `agent-reach is installed isolated under .grw/tools/agent-reach. ${checked}` };
  }
  if (!isBrowserCode && data?.available) {
    // doctor succeeded. Falling through to the generic branch printed
    // "not installed" here, which is the exact opposite of the truth.
    const channels = (data.channels && typeof data.channels === "object") ? data.channels : {};
    const names = Object.keys(channels);
    const tally = { ok: 0, warn: 0, off: 0, other: 0 };
    for (const name of names) {
      const status = String(channels[name]?.status || "").toLowerCase();
      if (status in tally) tally[status] += 1; else tally.other += 1;
    }
    const summary = names.length
      ? `${names.length} channels checked — ${tally.ok} ready, ${tally.warn} need setup, ${tally.off} not installed.`
      : "It reported no channel details.";
    return { ready: true, installed: true, banner: "installed and checked",
             text: `Agent Reach is installed and its diagnostic check ran.\n${summary}\nIt stays optional: the app does not need it.` };
  }
  const reason = String(data?.reason || "");
  const text = PROVIDER_REASONS[reason]
    || (isBrowserCode
      ? "BrowserCode is not active yet. It is optional — the finder works without it, using the deterministic evidence path only."
      : "Agent Reach is an optional diagnostic helper. It is not installed, and the app does not need it.");
  return { ready: false, banner: "not installed", text };
}

async function checkProvider(route) {
  const data = await fetchJSON(route, {method:"POST", body:{}});
  const verdict = providerVerdict(route, data);
  const box = $("provider-output");
  if (box) {
    box.textContent = verdict.text;
    box.classList.toggle("is-warning", !verdict.ready);
  }
  // `notReady` is a real outcome, not a failure: run() uses it to end on the
  // neutral "not set up yet" banner instead of a green "Done". `detail`
  // carries the first line of this provider's own verdict, because run() is
  // shared by every provider and must not describe one on another's behalf.
  return { ...verdict, notReady: !verdict.ready, detail: verdict.banner };
}

// The free tier is shared and throttles, so "verified zero-cost" is not the same
// as "answering right now". This probes each model and reports which are
// reachable, without changing which models the app uses.
async function verifyModels() {
  const data = await fetchJSON("/api/browsercode/verify-models", {method:"POST", body:{}});
  const live = Array.isArray(data.live) ? data.live : [];
  const dead = Array.isArray(data.dead) ? data.dead : [];
  const box = $("provider-output");
  if (box) {
    const probed = data.probed ?? (live.length + dead.length);
    const lines = [
      `Probed ${probed} models.`,
      live.length ? `Live now: ${live.join(", ")}` : "No model is answering right now.",
      dead.length ? `Not answering: ${dead.join(", ")}` : "",
      "",
      "Read-only: this reports reachability and does not change which models the app uses.",
    ].filter(Boolean);
    box.textContent = lines.join("\n");
    box.classList.toggle("is-warning", live.length === 0);
  }
  return data;
}

// The install POST stays open for the whole download, so the bar is fed
// from a second connection polling the server's own progress snapshot. Without
// it the app looks frozen for a couple of minutes.
function paintInstallProgress(phase, percent, caption) {
  const box=$("bcode-progress"); if(!box) return;
  box.classList.remove("hidden");
  const label=$("bcode-progress-phase"); if(label) label.textContent=phase||"Working…";
  const pct=Math.max(0, Math.min(100, Number(percent)||0));
  const value=$("bcode-progress-pct"); if(value) value.textContent=`${pct}%`;
  const fill=$("bcode-progress-fill"); if(fill) fill.style.width=`${pct}%`;
  const cap=$("bcode-progress-caption"); if(cap && caption !== undefined) cap.textContent=caption;
}

async function installBrowserCode() {
  paintInstallProgress("Starting install…", 0);
  let polling = true;
  const poll = async () => {
    while (polling) {
      try {
        const state = await fetchJSON("/api/browsercode/install/status", { method: "POST", body: {} });
        if (state && state.state === "running") paintInstallProgress(state.phase, state.percent);
      } catch (_) { /* a dropped poll must never fail the install itself */ }
      await new Promise(resolve => setTimeout(resolve, 500));
    }
  };
  poll();
  try {
    const data = await checkProvider("/api/browsercode/install");
    // The download finishing is not the same as the integration working. The
    // bar used to say "Installed 100%" and the run then finished on "not set
    // up yet", which reads as a contradiction. Verify, then report what is
    // actually true: the runtime is on disk, but it will not run until a
    // verified zero-cost model is selected.
    if (data?.installed) {
      paintInstallProgress("Installed — choose a model to switch it on", 100);
      return data;
    }
    if (data?.notReady) {
      paintInstallProgress("Runtime downloaded — a model still needs selecting", 100);
      return data;
    }
    paintInstallProgress("Installed and ready", 100);
    return data;
  } catch (error) {
    paintInstallProgress(`Failed — ${error.message}`, 0);
    throw error;
  } finally {
    polling = false;
  }
}

async function installAgentReach() {
  // Same progress-bar machinery as the BrowserCode install: the POST stays
  // open for the pip download plus the safe environment check, and a second
  // connection polls for the bar. Only the caption differs, because this one
  // lands isolated under .grw/tools rather than BCODE/.
  const caption = "Installs isolated under .grw/tools/agent-reach — your system Python is untouched, and only the safe read-only check runs (never --system).";
  paintInstallProgress("Starting install…", 0, caption);
  let polling = true;
  const poll = async () => {
    while (polling) {
      try {
        const state = await fetchJSON("/api/agent-reach/install/status", { method: "POST", body: {} });
        if (state && state.state === "running") paintInstallProgress(state.phase, state.percent);
      } catch (_) { /* a dropped poll must never fail the install itself */ }
      await new Promise(resolve => setTimeout(resolve, 500));
    }
  };
  poll();
  try {
    const data = await checkProvider("/api/agent-reach/install");
    if (data?.installed) {
      paintInstallProgress("Installed and checked", 100);
      return data;
    }
    if (data?.notReady) {
      paintInstallProgress("Downloaded — the environment check still needs to pass", 100);
      return data;
    }
    paintInstallProgress("Installed and ready", 100);
    return data;
  } catch (error) {
    paintInstallProgress(`Failed — ${error.message}`, 0);
    throw error;
  } finally {
    polling = false;
  }
}

// One picker, one tool on screen: these drawers replaced seven stacked
// sections you had to scroll through to reach anything.
function bindInvestigateTools() {
  const val = id => ($(id)?.value || "").trim();

  // ---- blame ----
  bind("blame-load", "click", () => run("Reading blame", async (grwSignal) => {
    const path = val("blame-path");
    if (!path) throw new Error("Enter a file path to blame.");
    const rows = await gitAction("blame", { path }, false, grwSignal) || [];
    const list = $("blame-list");
    if (!rows.length) { list.className = "history-list empty-state"; list.textContent = "No lines to show."; return; }
    list.className = "history-list";
    list.innerHTML = rows.map((r) => `<div class="history-row"><code>${escapeHTML(r.short)}</code><div class="row-main"><code>${escapeHTML(r.text)}</code><div class="row-meta">${escapeHTML(r.author)} · ${escapeHTML(r.summary)}</div></div><span class="row-meta">L${escapeHTML(r.line)}</span></div>`).join("");
  }, {operation: "blame"}));

  // ---- bisect ----
  const paintBisect = (state) => {
    const panel = $("bisect-panel");
    if (!panel) return;
    const active = state.active === "true";
    panel.classList.toggle("hidden", !active);
    const label = $("bisect-state");
    if (!label) return;
    if (!active) { label.textContent = ""; return; }
    if (state.culprit) {
      label.textContent = `Bisect finished: ${state.short} "${state.subject}" is the first bad commit.`;
    } else if (state.test) {
      label.textContent = `Test this commit: ${state.short} "${state.subject}". Mark it good or bad to narrow down.`;
    } else {
      label.textContent = "Bisect is running. Mark the commit git asks about.";
    }
  };
  bind("bisect-start", "click", () => run("Starting bisect", async (grwSignal) => {
    const state = await gitAction("bisect_start", { ref: val("bisect-ref") || "HEAD" }, false, grwSignal);
    paintBisect(state);
    toast("Bisect started. Your working tree is untouched.");
  }));
  for (const [id, verdict] of [["bisect-good", "good"], ["bisect-bad", "bad"]]) {
    bind(id, "click", () => run(`Marking ${verdict}`, async (grwSignal) => {
      const state = await gitAction("bisect_mark", { verdict }, false, grwSignal);
      paintBisect(state);
      if (state.culprit) toast(`First bad commit: ${state.short} ${state.subject}`, "success");
    }));
  }
  bind("bisect-stop", "click", () => run("Stopping bisect", async (grwSignal) => {
    paintBisect(await gitAction("bisect_reset", {}, false, grwSignal));
    toast("Bisect stopped. You are back on your branch.", "info");
  }));

  // ---- notes ----
  bind("notes-show", "click", () => run("Reading note", async (grwSignal) => {
    const ref = val("notes-ref") || "HEAD";
    $("notes-list-box").className = "table-list";
    $("notes-list-box").textContent = unwrapResult(await gitAction("notes_show", { ref }, false, grwSignal)) || "(no note on this commit)";
  }, {operation: "notes_show"}));
  bind("notes-add", "click", () => run("Saving note", async (grwSignal) => {
    const ref = val("notes-ref") || "HEAD";
    const text = $("notes-text").value;
    if (!text.trim()) throw new Error("Write the note text first.");
    await gitAction("notes_add",  { ref, text }, true, grwSignal);
    $("notes-text").value = "";
    toast("Note saved to the commit.", "success");
  }));
  bind("notes-list", "click", () => run("Listing notes", async (grwSignal) => {
    const rows = await gitAction("notes_list", {}, false, grwSignal) || [];
    const box = $("notes-list-box");
    if (!rows.length) { box.className = "table-list empty-state"; box.textContent = "No notes in this repository."; return; }
    box.className = "table-list";
    box.innerHTML = rows.map((r) => `<div class="table-row"><code>${escapeHTML(r.short)}</code><div class="row-main">${escapeHTML(r.note)}</div></div>`).join("");
  }, {operation: "notes_list"}));
  bind("notes-remove", "click", () => run("Removing note", async (grwSignal) => {
    const ref = val("notes-ref") || "HEAD";
    await gitAction("notes_remove",  { ref }, true, grwSignal);
    toast("Note removed.", "info");
  }));

  // ---- repository health ----
  const health = (id, op, args) => bind(id, "click", () => run("Checking repository", async (grwSignal) => {
    $("repo-health-output").textContent = unwrapResult(await gitAction(op, args || {}, false, grwSignal)) || "(no output)";
  }));
  health("repo-describe", "describe");
  health("repo-count", "count_objects");
  health("repo-fsck", "fsck");
  health("repo-prune", "prune");
  bind("bisect-state-refresh", "click", () => run("Reading bisect state", async (grwSignal) => {
    const state = await gitAction("bisect_state", {}, false, grwSignal);
    const panel = $("bisect-panel");
    panel.classList.toggle("hidden", state.active !== "true");
    $("bisect-state").textContent = state.active === "true"
      ? (state.culprit ? `First bad commit: ${state.short} "${state.subject}"` : `Testing ${state.short || "(waiting)"} "${state.subject || ""}"`)
      : "No bisect in progress.";
  }, {operation: "bisect_state"}));
  bind("repo-gc", "click", () => run("Repacking repository", async (grwSignal) => {
    toast("Repacking can take a while on a large history.", "info");
    $("repo-health-output").textContent = await gitAction("gc", {}, false, grwSignal) || "(done - nothing to report)";
  }));

  // ---- hooks ----
  const renderHooks = (rows) => {
    const box = $("hooks-list");
    const opts = $("hook-name-options");
    if (!rows.length) { box.className = "table-list empty-state"; box.textContent = "No hooks and no samples."; if (opts) opts.innerHTML = ""; return; }
    box.className = "table-list";
    box.innerHTML = rows.map((r) => `<div class="table-row"><span>${r.state === "active" ? "&#10003;" : r.state === "disabled" ? "&#8211;" : "&#9673;"}</span><div class="row-main">${escapeHTML(r.name)}</div><span class="row-meta">${r.state}${r.has_sample && r.state !== "sample-only" ? " · sample" : ""}</span></div>`).join("");
    if (opts) opts.innerHTML = rows.map((r) => `<option value="${escapeHTML(r.name)}">`).join("");
  };
  bind("hooks-refresh", "click", () => run("Listing hooks", async (grwSignal) => {
    renderHooks(await gitAction("hooks_list", {}, false, grwSignal) || []);
  }, {operation: "hooks_list"}));
  bind("hook-show", "click", () => run("Reading hook", async (grwSignal) => {
    const name = val("hook-name");
    if (!name) throw new Error("Pick a hook first (List hooks, then choose).");
    const data = await gitAction("hook_show", { name }, false, grwSignal);
    $("hook-editor").value = data.content || "";
    toast(`Showing ${data.source} — reading only, nothing was run.`, "info");
  }, {operation: "hook_show"}));
  bind("hook-save", "click", () => run("Saving hook", async (grwSignal) => {
    const name = val("hook-name");
    if (!name) throw new Error("Pick a hook first.");
    await gitAction("hook_save", { name, content: $("hook-editor").value }, true, grwSignal);
    toast(`Saved ${name} as disabled. Enable it explicitly to arm it.`, "success");
    renderHooks(await gitAction("hooks_list", {}, false, grwSignal) || []);
  }));
  bind("hook-enable", "click", () => run("Enabling hook", async (grwSignal) => {
    const name = val("hook-name");
    if (!name) throw new Error("Pick a hook first.");
    const detail = unwrapResult(await gitAction("hook_enable", { name }, true, grwSignal));
    toast(detail === "already active" ? `${name} is already active.` : `${name} enabled — it will now run on its event.`, detail === "already active" ? "info" : "success");
    renderHooks(await gitAction("hooks_list", {}, false, grwSignal) || []);
  }));
  bind("hook-disable", "click", () => run("Disabling hook", async (grwSignal) => {
    const name = val("hook-name");
    if (!name) throw new Error("Pick a hook first.");
    const detail = unwrapResult(await gitAction("hook_disable", { name }, true, grwSignal));
    toast(detail === "already inactive" ? `${name} is already inactive.` : `${name} disabled — its content is preserved.`, "info");
    renderHooks(await gitAction("hooks_list", {}, false, grwSignal) || []);
  }));

  // ---- LFS objects ----
  bind("lfs-objects", "click", () => run("Listing LFS files", async (grwSignal) => {
    const rows = await gitAction("lfs_ls_files", {}, false, grwSignal) || [];
    const box = $("lfs-objects-list");
    if (!rows.length) { box.className = "table-list empty-state"; box.textContent = "No LFS-tracked files."; return; }
    box.className = "table-list";
    box.innerHTML = rows.map((r) => `<div class="table-row"><span>${r.downloaded ? "&#10003;" : "&#8211;"}</span><div class="row-main">${escapeHTML(r.path)}</div><span class="row-meta">${escapeHTML(r.size)}${r.downloaded ? "" : " · not downloaded"}</span></div>`).join("");
  }, {operation: "lfs_ls_files"}));
  bind("lfs-pull", "click", () => run("Downloading LFS files", async (grwSignal) => {
    $("repo-health-output").textContent = unwrapResult(await gitAction("lfs_pull", {}, false, grwSignal)) || "(done)";
  }));
  bind("lfs-push", "click", () => run("Uploading LFS files", async (grwSignal) => {
    $("repo-health-output").textContent = unwrapResult(await gitAction("lfs_push", {}, false, grwSignal)) || "(done)";
  }));
  bind("lfs-prune", "click", () => run("Pruning LFS cache", (grwSignal) => requirePlainConfirm(
    "Delete local LFS objects that are already on the remote? Anything not yet pushed would have to be downloaded again.",
    () => gitAction("lfs_prune", { confirm: true }, false, grwSignal))));
}

// A rebase plan is a list of rows the user marks; nothing is applied until
// they press Apply, and a recovery branch is created before anything moves.
let rebasePlan = [];

function renderRebasePlan() {
  const box = $("rebase-plan");
  if (!box) return;
  if (!rebasePlan.length) { box.className = "table-list empty-state"; box.textContent = "Load a plan first."; return; }
  box.className = "table-list";
  box.innerHTML = rebasePlan.map((row, i) => `<div class="table-row"><code>${escapeHTML(row.short)}</code><div class="row-main">${escapeHTML(row.subject)}</div><select class="rebase-action" data-index="${i}" aria-label="Action for ${escapeHTML(row.short)}">${["pick", "reword", "squash", "fixup", "drop"].map((a) => `<option value="${a}"${a === row.action ? " selected" : ""}>${a}</option>`).join("")}</select></div>`).join("");
  box.querySelectorAll(".rebase-action").forEach((sel) => sel.addEventListener("change", () => {
    rebasePlan[Number(sel.dataset.index)].action = sel.value;
  }));
}

function bindHistoryEditTools() {
  const val = id => ($(id)?.value || "").trim();

  bind("rebase-plan-load", "click", () => run("Loading commits to reshape", async (grwSignal) => {
    const upstream = val("rebase-upstream") || "main";
    rebasePlan = await gitAction("rebase_todo", { upstream }, false, grwSignal) || [];
    renderRebasePlan();
    if (!rebasePlan.length) toast("That ref has no commits to reshape.", "info");
  }));
  bind("rebase-plan-reset", "click", () => run("Resetting selections", async () => {
    for (const row of rebasePlan) row.action = "pick";
    renderRebasePlan();
  }));
  bind("rebase-plan-apply", "click", () => run("Reshaping history", (grwSignal) => requirePlainConfirm(
    "Rewrite these commits? A recovery branch is created first, so this can be undone.",
    async () => {
      const upstream = val("rebase-upstream") || "main";
      const plan = rebasePlan.map((r) => ({ sha: r.sha, action: r.action, message: val("rebase-message") || undefined }));
      const result = await gitAction("rebase_todo_apply", { upstream, plan }, false, grwSignal);
      toast(unwrapResult(result)?.note || "History rewritten.", "success");
      await refreshBranches();
    }), {operation: "branches"}));

  bind("cherry-load", "click", () => run("Checking pending commits", async (grwSignal) => {
    const upstream = val("cherry-upstream");
    if (!upstream) throw new Error("Enter the ref to compare against, e.g. origin/main");
    const rows = await gitAction("cherry", { upstream }, false, grwSignal) || [];
    const box = $("cherry-list");
    if (!rows.length) { box.className = "table-list empty-state"; box.textContent = "Everything is already upstream."; return; }
    box.className = "table-list";
    box.innerHTML = rows.map((r) => `<div class="table-row"><span>${r.upstream ? "=" : "+"}</span><code>${escapeHTML(r.short)}</code><div class="row-main">${escapeHTML(r.subject)}</div></div>`).join("");
  }, {operation: "cherry"}));

  // ---- replace objects ----
  const renderReplacements = (rows) => {
    const box = $("replace-list");
    if (!rows.length) { box.className = "table-list empty-state"; box.textContent = "None."; return; }
    box.className = "table-list";
    box.innerHTML = rows.map((r) => `<div class="table-row"><code>${escapeHTML(String(r.original).slice(0, 8))}</code><span>&#8594;</span><div class="row-main"><code>${escapeHTML(r.replacement)}</code></div></div>`).join("");
  };
  bind("replace-refresh", "click", () => run("Listing replacements", async (grwSignal) => {
    renderReplacements(await gitAction("replace_list", {}, false, grwSignal) || []);
  }, {operation: "replace_list"}));
  bind("replace-create", "click", () => run("Creating replacement", async (grwSignal) => {
    const original = val("replace-original"), replacement = val("replace-replacement");
    if (!original || !replacement) throw new Error("Enter both the original and the replacement commit.");
    await gitAction("replace_create", { original, replacement, confirmation: `replace:${original.slice(0, 8)}` }, true, grwSignal);
    toast("Replacement created — git now shows the replacement everywhere.", "success");
    renderReplacements(await gitAction("replace_list", {}, false, grwSignal) || []);
  }));
  bind("replace-delete", "click", () => run("Deleting replacement", async (grwSignal) => {
    const original = val("replace-original");
    if (!original) throw new Error("Enter the original commit whose replacement should go.");
    await gitAction("replace_delete", { original, confirmation: `unreplace:${original.slice(0, 8)}` }, true, grwSignal);
    toast("Replacement deleted — the original view is restored.", "info");
    renderReplacements(await gitAction("replace_list", {}, false, grwSignal) || []);
  }));

  // ---- grafts ----
  bind("grafts-refresh", "click", () => run("Reading grafts file", async (grwSignal) => {
    const data = await gitAction("grafts_show", {}, false, grwSignal);
    $("grafts-editor").value = (data.lines || []).join("\n");
    if (!data.exists) toast("No grafts file — nothing to show.", "info");
  }, {operation: "grafts_show"}));
  bind("grafts-save", "click", () => run("Rewriting grafts file", (grwSignal) => requirePlainConfirm(
    "Rewrite .git/info/grafts? This changes how history is displayed. Prefer replace objects unless this old repository needs grafts specifically.",
    async () => {
      const lines = $("grafts-editor").value.split("\n");
      await gitAction("grafts_save", { lines, confirmation: "rewrite-grafts" }, true, grwSignal);
      toast("Grafts file rewritten.", "success");
    })));

  // ---- filter-repo ----
  bind("filter-repo-check", "click", () => run("Checking history-rewrite support", async (grwSignal) => {
    const data = await gitAction("filter_repo_available", {}, false, grwSignal);
    $("filter-repo-status").textContent = data.available
      ? `Ready: ${data.detail}`
      : `Not available — ${data.detail}`;
    if (!data.available) toast("git-filter-repo is not installed.", "info");
  }, {operation: "filter_repo_available"}));
  bind("filter-repo-strip-paths", "click", () => run("Deleting paths from history", (grwSignal) => {
    const paths = $("filter-repo-paths").value.split("\n").map((l) => l.trim()).filter(Boolean);
    if (!paths.length) throw new Error("Enter at least one path, one per line.");
    return requirePlainConfirm(
      `Delete ${paths.length} path(s) from EVERY commit? All later SHAs change and the result must be force-pushed. This cannot be undone.`,
      async () => {
        const out = await gitAction("filter_repo_strip_paths", { paths, confirmation: `strip-${paths.length}-paths-from-history` }, true, grwSignal);
        toast("History rewritten. Force-push to publish it.", "success");
        return out;
      });
  }));
  bind("filter-repo-strip-blobs", "click", () => run("Deleting big blobs from history", (grwSignal) => {
    const size = val("filter-repo-size");
    if (!size) throw new Error("Enter a size threshold, e.g. 10M.");
    return requirePlainConfirm(
      `Delete every blob bigger than ${size} from EVERY commit? All later SHAs change and the result must be force-pushed.`,
      async () => {
        const out = await gitAction("filter_repo_strip_blobs", { size, confirmation: `strip-blobs-bigger-than-${size}` }, true, grwSignal);
        toast("History rewritten. Force-push to publish it.", "success");
        return out;
      });
  }));
}

function bindToolDrawers() {
  document.querySelectorAll("select[data-drawer]").forEach(select => {
    const drawer = select.closest(".tool-drawer");
    if (!drawer) return;
    const panes = Array.from(drawer.querySelectorAll(".tool-pane"));
    const key = `grw_tool_${select.dataset.drawer}`;
    const show = value => {
      panes.forEach(pane => { pane.hidden = pane.dataset.tool !== value; });
      try { localStorage.setItem(key, value); } catch (_) {}
    };
    select.addEventListener("change", () => show(select.value));
    let remembered = "";
    try { remembered = localStorage.getItem(key) || ""; } catch (_) {}
    if (remembered && panes.some(pane => pane.dataset.tool === remembered)) select.value = remembered;
    show(select.value);
  });
}

function bind(id,event,fn){const node=$(id);if(!node)return;node.addEventListener(event,(ev)=>{try{Promise.resolve(fn(ev)).catch(()=>{});}catch(error){/* A handler that throws before returning a promise would otherwise be an
   unhandled rejection with no visible feedback, e.g. clicking Transfer with an
   empty Repository field. Show it the same way a failed operation does. */ if(error&&error.message)toast(error.message,"error");}});}
function bindUI(){
  document.querySelectorAll(".nav-item").forEach((b)=>b.addEventListener("click",()=>showView(b.dataset.view)));
  document.querySelectorAll(".step-jump").forEach((b)=>b.addEventListener("click",()=>showStep(b.dataset.step)));
  bind("advanced-toggle","change",(e)=>{state.advanced=e.target.checked;document.body.classList.toggle("advanced",state.advanced);});
  bind("theme-toggle","click",toggleTheme);
  bind("sidebar-toggle","click",toggleSidebar);
  bind("choose-project","click",chooseProjectFolder); bind("open-project","click",()=>run("Opening project",()=>openProject()));
  bind("clone-button","click",()=>run("Cloning repository",async()=>{const branch=$("clone-branch").value.trim();const body={remote:$("clone-url").value.trim(),destination:$("clone-destination").value.trim()};if(branch)body.branch=branch;const data=await fetchJSON("/api/git/clone",{method:"POST",body});await openProject(data.path);showStep("changes");}));
  bind("init-button","click",()=>run("Initializing repository",async()=>{const data=await fetchJSON("/api/git/init",{method:"POST",body:{path:$("init-path").value.trim(),initial_branch:$("init-branch").value.trim()||"main"}});await openProject(data.path);showStep("changes");}));
  bind("quick-push","click",()=>run("Quick push",quickPush)); bind("quick-branch-mode","change",updateQuickBranchControls);
  bind("finder-form","submit",runSearch);
  bind("finder-enhance","click",enhancePrompt);
  bind("browsercode-status","click",()=>run("Checking BrowserCode",()=>checkProvider("/api/browsercode/status")));bind("verify-models","click",()=>run("Checking which models are live",()=>verifyModels()));bind("agent-reach-status","click",()=>run("Checking Agent Reach",()=>checkProvider("/api/agent-reach/doctor")));
  bind("browsercode-install","click",()=>run("Installing BrowserCode",()=>requirePlainConfirm("Download uv + BrowserCode (bcode.exe) from GitHub releases into this project's BCODE/ folder? Windows only, needs internet access.",installBrowserCode)));
  bind("agent-reach-install","click",()=>run("Installing agent-reach",()=>requirePlainConfirm("Download the agent-reach Python package from GitHub and install it isolated under .grw/tools/agent-reach (your system Python is untouched)? Afterwards only its safe read-only environment check runs — never --system.",installAgentReach)));
  bind("refresh-changes","click",()=>refreshChanges());bind("stage-selected","click",()=>run("Staging selected files",()=>stageSelected(false)));bind("unstage-selected","click",()=>run("Unstaging selected files",()=>stageSelected(true)));bind("stage-all","click",()=>run("Staging all changes",()=>stageAllChanges(false)));bind("unstage-all","click",()=>run("Unstaging all changes",()=>stageAllChanges(true)));bind("changes-prev","click",()=>refreshChanges(Number($("changes-prev").dataset.offset||0)));bind("changes-next","click",()=>refreshChanges(Number($("changes-next").dataset.offset||0)));bind("save-identity","click",()=>run("Saving identity",saveIdentity));bind("commit-button","click",()=>run("Committing",()=>commitChanges(false)));bind("amend-button","click",()=>run("Amending commit",()=>requirePlainConfirm("Amend the previous commit? This rewrites its message/contents.",()=>commitChanges(true))));
  bind("merge-continue","click",()=>run("Finishing merge",()=>recoverOperation("merge_continue")));bind("merge-abort","click",()=>run("Aborting merge",()=>recoverOperation("merge_abort")));bind("rebase-abort","click",()=>run("Aborting rebase",()=>recoverOperation("rebase_abort")));bind("rebase-continue","click",()=>run("Continuing rebase",()=>recoverOperation("rebase_continue")));bind("cherry-pick-abort","click",()=>run("Aborting cherry-pick",()=>recoverOperation("cherry_pick_abort")));bind("cherry-pick-continue","click",()=>run("Continuing cherry-pick",()=>recoverOperation("cherry_pick_continue")));bind("revert-abort","click",()=>run("Aborting revert",()=>recoverOperation("revert_abort")));bind("revert-continue","click",()=>run("Continuing revert",()=>recoverOperation("revert_continue")));
  bind("conflicts-stage-all","click",()=>run("Marking all resolved",async(grwSignal)=>{const files=await gitAction("conflicts",{},false, grwSignal);if(!files||!files.length){toast("No conflicts left to mark.","info");return;}for(const f of files)await gitAction("stage", {paths:[f.path]}, true, grwSignal);toast(`Staged ${files.length} resolved file(s).`,"success");await refreshChanges(0);}));
  bind("merge-editor-close","click",closeMergeEditor);bind("merge-editor-save","click",()=>run("Saving resolution",async(grwSignal)=>{const panel=$("merge-editor");const path=panel?.dataset.path;if(!path)return;const status=$("merge-editor-status");status.textContent="Saving…";await gitAction("resolve_conflict_content", {path,content:$("merge-editor-text").value}, true, grwSignal);status.textContent="Saved and staged.";closeMergeEditor();await refreshChanges(0);}));
  bind("refresh-branches","click",refreshBranches);
  bind("history-filter-apply","click",()=>run("Filtering history",()=>loadHistory(), {operation: "log"}));
  bind("history-filter-clear","click",()=>run("Clearing filters",()=>{clearHistoryFilters();return loadHistory();}, {operation: "log"}));
  bind("history-more","click",()=>run("Loading more commits",async()=>{const rows=document.querySelectorAll("#history-list .history-row").length;await loadHistory({offset:rows});toast("Loaded more commits.","info");}, {operation: "log"}));
  bind("commit-detail-close","click",()=>$("commit-detail").classList.add("hidden"));
  bind("diff-show-unstaged","click",()=>run("Reading diff",async()=>{state.diffStaged=false;await showFileDiff(currentDiffPath());}));
  bind("diff-show-staged","click",()=>run("Reading staged diff",async()=>{state.diffStaged=true;await showFileDiff(currentDiffPath());}));bind("create-branch","click",()=>run("Creating branch",(grwSignal)=>gitAction("branch_create", {name:$("new-branch").value.trim()}, true, grwSignal).then(refreshBranches)));bind("create-switch-branch","click",()=>run("Creating branch",async(grwSignal)=>{const name=$("new-branch").value.trim();await gitAction("branch_create", {name}, true, grwSignal);await gitAction("switch", {name}, true, grwSignal);await refreshBranches();}));bind("switch-branch","click",()=>run("Switching branch",()=>switchBranchWithRecovery($("branch-target").value.trim())));bind("merge-branch","click",()=>run("Merging branch",(grwSignal)=>gitAction("merge", {ref:$("branch-target").value.trim()}, true, grwSignal).then(refreshBranches)));bind("rename-branch","click",()=>run("Renaming branch",async(grwSignal)=>{const current=state.projectStatus?.branch;if(!current)throw new Error("No current branch.");await gitAction("branch_rename", {old:current,new:$("branch-target").value.trim()}, true, grwSignal);await refreshBranches();}));bind("delete-branch","click",()=>run("Deleting branch",(grwSignal)=>gitAction("branch_delete", {name:$("branch-target").value.trim(),force:false}, true, grwSignal).then(refreshBranches)));bind("delete-remote-branch","click",()=>run("Deleting remote branch",(grwSignal)=>requirePlainConfirm(`Delete branch "${$("branch-target").value.trim()}" on the remote? This cannot be undone.`,()=>gitAction("branch_delete_remote", {name:$("branch-target").value.trim(),remote:$("sync-remote").value.trim()||"origin"}, true, grwSignal)).then(refreshBranches)));bind("rebase-branch","click",()=>run("Rebasing",(grwSignal)=>gitAction("rebase", {ref:$("branch-target").value.trim()}, true, grwSignal).then(refreshBranches)));bind("reset-soft","click",()=>run("Resetting (soft)",(grwSignal)=>gitAction("reset", {ref:$("branch-target").value.trim()||"HEAD",mode:"soft"}, true, grwSignal).then(refreshBranches)));bind("reset-mixed","click",()=>run("Resetting (mixed)",(grwSignal)=>gitAction("reset", {ref:$("branch-target").value.trim()||"HEAD",mode:"mixed"}, true, grwSignal).then(refreshBranches)));bind("reset-hard","click",()=>run("Resetting (hard)",(grwSignal)=>{const ref=$("branch-target").value.trim()||"HEAD";return requirePlainConfirm(`Hard reset to ${ref}? Working-tree and staged changes after that point are lost.`,()=>gitAction("reset", {ref,mode:"hard",confirmation:`reset-hard:${ref}`}, true, grwSignal)).then(()=>Promise.all([refreshBranches(),refreshChanges()]));}));bind("clean-preview","click",()=>run("Previewing cleanup",async(grwSignal)=>{const files=unwrapResult(await gitAction("clean_preview",{},false, grwSignal))||[];$("clean-preview-list").innerHTML=files.map((f)=>`<div class="history-row"><div class="row-main">${escapeHTML(f)}</div></div>`).join("")||"Nothing to clean.";toast(files.length?`${files.length} untracked item(s) would be removed.`:"Nothing to clean.");}));bind("clean-apply","click",()=>run("Cleaning untracked files",(grwSignal)=>requirePlainConfirm("Delete ALL untracked files? This cannot be undone.",()=>gitAction("clean_untracked", {confirmation:"clean-untracked"}, true, grwSignal)).then(async(data)=>{const removed=(data&&data.result)||[];toast(`Removed ${removed.length} untracked item(s).`);await refreshChanges();})));bind("discard-selected","click",()=>run("Discarding changes",(grwSignal)=>{const paths=selectedChangePaths();if(!paths.length)throw new Error("Select at least one changed file in the Changes tab first.");return requirePlainConfirm(`Discard uncommitted changes in ${paths.length} selected file(s)? This cannot be undone.`,()=>gitAction("discard_changes", {paths,confirmation:"discard-changes"}, true, grwSignal)).then(()=>refreshChanges());}));bind("recovery-branch","click",()=>run("Creating recovery branch",async(grwSignal)=>{const data=await gitAction("create_recovery_branch", {label:"manual-checkpoint"}, true, grwSignal);toast(`Recovery branch: ${data.result}`);}));bind("revert-commit","click",()=>run("Reverting commit",(grwSignal)=>gitAction("revert", {sha:$("history-sha").value.trim()}, true, grwSignal).then(refreshBranches)));bind("cherry-pick","click",()=>run("Cherry-picking",(grwSignal)=>gitAction("cherry_pick", {sha:$("history-sha").value.trim()}, true, grwSignal).then(refreshBranches)));
  bind("refresh-sync","click",refreshSync);bind("fetch-button","click",()=>run("Fetching",()=>syncAction("fetch")));bind("pull-button","click",()=>run("Pulling",()=>syncAction("pull")));bind("push-button","click",()=>run("Pushing",()=>syncAction("push")));bind("force-push-button","click",()=>run("Force pushing with lease",forcePush));bind("remote-add","click",()=>run("Adding remote",(grwSignal)=>gitAction("remote_add", {name:$("remote-name").value.trim(),url:$("remote-url").value.trim()}, true, grwSignal).then(refreshSync)));bind("remote-set","click",()=>run("Updating remote",(grwSignal)=>gitAction("remote_set_url", {name:$("remote-name").value.trim(),url:$("remote-url").value.trim()}, true, grwSignal).then(refreshSync)));bind("remote-set-push","click",()=>run("Updating push URL",(grwSignal)=>gitAction("remote_set_push_url", {name:$("remote-name").value.trim(),url:$("remote-url").value.trim()}, true, grwSignal).then(refreshSync)));bind("remote-remove","click",()=>run("Removing remote",(grwSignal)=>gitAction("remote_remove", {name:$("remote-name").value.trim()}, true, grwSignal).then(refreshSync)));bind("remote-test","click",()=>run("Testing remote connectivity",async(grwSignal)=>{const result=await gitAction("remote_test",{name:$("remote-name").value.trim()},false, grwSignal);toast(result.ok?"Remote reachable.":`Remote unreachable: ${result.detail}`,result.ok?"info":"error");}, {operation: "remote_test"}));bind("remote-open-github","click",()=>{const url=$("remote-url").value.trim();const target=repoUrl(url.replace(/\.git$/,""));if(target!=="#")window.open(target,"_blank","noreferrer");else toast("Enter a GitHub remote URL first.");});bind("remote-set-default","click",()=>run("Setting default remote",(grwSignal)=>gitAction("set_default_remote", {name:$("remote-name").value.trim()}, true, grwSignal)));
  bind("stash-save","click",()=>run("Saving stash",(grwSignal)=>gitAction("stash_save", {message:$("stash-message").value.trim()||"GitRepoWorkbench",include_untracked:$("stash-include-untracked").checked}, true, grwSignal).then(refreshStashList)));bind("stash-pop","click",()=>run("Applying stash",(grwSignal)=>gitAction("stash_pop", {}, true, grwSignal).then(refreshStashList)));
  bind("tag-create","click",()=>run("Creating tag",(grwSignal)=>gitAction("tag_create", {name:$("tag-name").value.trim()}, true, grwSignal)));bind("tag-push","click",()=>run("Pushing tag",(grwSignal)=>gitAction("push", {remote:$("sync-remote").value.trim()||"origin",branch:$("tag-name").value.trim()}, true, grwSignal)));bind("tag-delete-remote","click",()=>run("Deleting remote tag",(grwSignal)=>requirePlainConfirm(`Delete tag ${$("tag-name").value.trim()} from the remote? This cannot be undone.`,()=>gitAction("tag_delete_remote", {name:$("tag-name").value.trim(),remote:$("sync-remote").value.trim()||"origin"}, true, grwSignal))));
  bind("tag-list","click",()=>run("Listing tags",()=>showGitAdvanced("tags"), {operation: "tags"}));
  bind("tag-delete","click",()=>run("Deleting local tag",(grwSignal)=>{const name=$("tag-name").value.trim();if(!name)throw new Error("Enter a tag name first.");return requirePlainConfirm(`Delete the local tag ${name}? The remote copy is not touched.`,()=>gitAction("tag_delete", {name}, true, grwSignal));}));
  bind("remote-prune","click",()=>run("Pruning deleted remote branches",(grwSignal)=>gitAction("remote_prune", {name:$("remote-name").value.trim()||"origin"}, true, grwSignal).then(refreshSync)));
  const renderSubmodules = (rows) => {
    const box = $("submodule-list");
    if (!rows.length) { box.className = "table-list empty-state"; box.textContent = "No submodules. Empty folders after a clone usually mean they were never initialized — Update fixes that."; return; }
    box.className = "table-list";
    box.innerHTML = rows.map((r) => `<div class="table-row"><span>${r.state === "in-sync" ? "&#10003;" : "!"}</span><div class="row-main">${escapeHTML(r.path)}</div><span class="row-meta">${escapeHTML(r.state)}${r.sha ? " · " + escapeHTML(r.sha.slice(0, 8)) : ""}</span></div>`).join("");
  };
  bind("submodule-refresh","click",()=>run("Listing submodules",async(grwSignal)=>{renderSubmodules(await gitAction("submodule_status", {}, false, grwSignal) || []);}, {operation: "submodule_status"}));
  bind("submodule-update","click",()=>run("Updating submodules",async(grwSignal)=>{toast("Cloning missing submodules and checking out the recorded commits — this can take a while.", "info");await gitAction("submodule_update", {}, true, grwSignal);renderSubmodules(await gitAction("submodule_status", {}, false, grwSignal) || []);toast("Submodules updated.", "success");}));
  bind("submodule-sync","click",()=>run("Syncing submodule URLs",(grwSignal)=>gitAction("submodule_sync", {}, true, grwSignal).then(()=>{toast("Submodule URLs synced from .gitmodules.", "success");})));
  bind("submodule-add","click",()=>run("Adding submodule",async(grwSignal)=>{const url=$("submodule-url").value.trim(),path=$("submodule-path").value.trim();if(!url||!path)throw new Error("Enter both the repository URL and the path.");await gitAction("submodule_add", {url, path}, true, grwSignal);$("submodule-url").value="";$("submodule-path").value="";renderSubmodules(await gitAction("submodule_status", {}, false, grwSignal) || []);toast("Submodule added.", "success");}));
  // These two buttons shipped without handlers: the panel offered a
  // .gitignore editor that silently did nothing when clicked.
  bind("gitignore-load","click",()=>run("Reading .gitignore",async(grwSignal)=>{const body=unwrapResult(await gitAction("gitignore_get",{},false, grwSignal));$("gitignore-content").textContent=body||"(.gitignore is empty or missing)";}));
  bind("gitignore-add","click",()=>run("Updating .gitignore",async(grwSignal)=>{
    const patterns=$("gitignore-patterns").value.split("\n").map((line)=>line.trim()).filter(Boolean);
    if(!patterns.length)throw new Error("Enter at least one pattern, one per line.");
    const body=unwrapResult(await gitAction("gitignore_append", {patterns}, true, grwSignal));
    $("gitignore-content").textContent=body||"";
    $("gitignore-patterns").value="";
    toast(`Added ${patterns.length} pattern(s) to .gitignore.`);
  }));
  bind("lfs-refresh","click",()=>run("Checking Git LFS",async(grwSignal)=>{const [available,tracked]=await Promise.all([gitAction("lfs_available",{},false, grwSignal),gitAction("lfs_tracked_patterns",{},false, grwSignal)]);const list=$("lfs-tracked");if(!available){list.className="table-list empty-state";list.textContent="Git LFS is not installed.";return;}const patterns=unwrapResult(tracked)||[];list.className=patterns.length?"table-list":"table-list empty-state";list.innerHTML=patterns.length?patterns.map((p)=>`<div class="table-row">${escapeHTML(p)}</div>`).join(""):"No patterns tracked.";}, {operation: "lfs_available"}));
  bind("lfs-track","click",()=>run("Tracking LFS pattern",(grwSignal)=>gitAction("lfs_track", {pattern:$("lfs-pattern").value.trim()}, true, grwSignal).then(()=>$("lfs-refresh").click())));
  bind("lfs-untrack","click",()=>run("Untracking LFS pattern",(grwSignal)=>gitAction("lfs_untrack", {pattern:$("lfs-pattern").value.trim()}, true, grwSignal).then(()=>$("lfs-refresh").click())));
  bind("worktree-add","click",()=>run("Adding worktree",(grwSignal)=>gitAction("worktree_add", {path:$("worktree-path").value.trim(),branch:$("worktree-branch").value.trim(),create_branch:false}, true, grwSignal).then(()=>showGitAdvanced("worktrees"))));bind("worktree-remove","click",()=>run("Removing worktree",(grwSignal)=>gitAction("worktree_remove", {path:$("worktree-path").value.trim(),force:false}, true, grwSignal).then(()=>showGitAdvanced("worktrees"))));bind("trash-list","click",()=>run("Listing recoverable files",()=>showGitAdvanced("list_trash"), {operation: "list_trash"}));bind("trash-file","click",()=>run("Moving file to recoverable trash",async(grwSignal)=>{const data=await gitAction("trash_file", {path:$("trash-path").value.trim()}, true, grwSignal);$("trash-id").value=unwrapResult(data)||"";await showGitAdvanced("list_trash");}));bind("trash-restore","click",()=>run("Restoring file",(grwSignal)=>gitAction("restore_trash", {ident:$("trash-id").value.trim()}, true, grwSignal).then(()=>showGitAdvanced("list_trash"))));
  bind("reflog-load","click",()=>run("Loading reflog",async(grwSignal)=>{const rows=await gitAction("reflog",{limit:30},false, grwSignal);$("reflog-list").innerHTML=(rows||[]).map((h)=>`<div class="history-row"><code>${escapeHTML(h.short)}</code><div class="row-main">${escapeHTML(h.action)}<div class="row-meta">${escapeHTML(h.selector)} · ${escapeHTML(h.date)}</div></div><button class="copy-sha text-button" data-sha="${escapeHTML(h.sha)}">Use SHA</button></div>`).join("");document.querySelectorAll("#reflog-list .copy-sha").forEach((b)=>b.addEventListener("click",()=>{$("history-sha").value=b.dataset.sha;}));}, {operation: "reflog"}));
  bind("restore-branch","click",()=>run("Restoring branch",async(grwSignal)=>{const name=$("restore-branch-name").value.trim();const sha=$("history-sha").value.trim();if(!name||!sha)throw new Error("Enter a branch name and pick a SHA from the reflog first.");await gitAction("branch_create", {name,start:sha}, true, grwSignal);await refreshBranches();toast(`Branch "${name}" restored at ${sha.slice(0,7)}.`);}));
  bind("file-create","click",()=>run("Creating file",(grwSignal)=>gitAction("create_file", {path:$("file-path").value.trim()}, true, grwSignal).then(()=>refreshChanges(0))));
  bind("file-create-folder","click",()=>run("Creating folder",(grwSignal)=>gitAction("create_folder", {path:$("file-path").value.trim()}, true, grwSignal)));
  bind("file-move","click",()=>run("Moving/renaming file",(grwSignal)=>gitAction("move_path", {src:$("file-path").value.trim(),dest:$("file-dest").value.trim()}, true, grwSignal).then(()=>refreshChanges(0))));
  bind("github-inspect","click",()=>run("Inspecting repository",inspectGithub));
  bindGithubSignin();bind("load-prs","click",()=>run("Loading pull requests",loadPRs));bind("load-issues","click",()=>run("Loading issues",loadIssues));bind("load-releases","click",()=>run("Loading releases",loadReleases));bind("create-pr","click",()=>run("Creating pull request",createPR));bind("create-issue","click",()=>run("Creating issue",createIssue));bind("create-release","click",()=>run("Creating release",createRelease));bind("repo-create","click",()=>run("Creating repository",(grwSignal)=>githubAction("repo_create",{name:$("repo-create-name").value.trim(),visibility:$("repo-create-visibility").value}, grwSignal)));bind("repo-rename","click",()=>run("Renaming repository",renameRepo));bind("repo-archive","click",()=>run("Archiving repository",archiveRepo));bind("repo-unarchive","click",()=>run("Unarchiving repository",(grwSignal)=>githubAction("repo_unarchive",{repo:githubRepoRequired()}, grwSignal)));bind("repo-delete","click",()=>run("Deleting repository",deleteRepo));
  bind("pr-view","click",()=>run("Viewing pull request",()=>lifecyclePR("pr_view")));bind("pr-edit","click",()=>run("Editing pull request",()=>lifecyclePR("pr_edit")));bind("pr-close","click",()=>run("Closing pull request",()=>lifecyclePR("pr_close")));bind("pr-reopen","click",()=>run("Reopening pull request",()=>lifecyclePR("pr_reopen")));bind("pr-merge","click",()=>run("Merging pull request",()=>lifecyclePR("pr_merge")));bind("pr-checks","click",()=>run("Loading PR checks",()=>lifecyclePR("pr_checks")));
  bind("issue-view","click",()=>run("Viewing issue",()=>lifecycleIssue("issue_view")));bind("issue-edit","click",()=>run("Editing issue",()=>lifecycleIssue("issue_edit")));bind("issue-close","click",()=>run("Closing issue",()=>lifecycleIssue("issue_close")));bind("issue-reopen","click",()=>run("Reopening issue",()=>lifecycleIssue("issue_reopen")));bind("issue-comment","click",()=>run("Adding comment",()=>lifecycleIssue("issue_comment")));
  bind("release-view","click",()=>run("Viewing release",()=>lifecycleRelease("release_view")));bind("release-edit","click",()=>run("Editing release",()=>lifecycleRelease("release_edit")));bind("release-delete","click",()=>run("Deleting release",()=>lifecycleRelease("release_delete")));bind("release-upload","click",()=>run("Uploading release asset",()=>lifecycleRelease("release_upload")));bind("release-download","click",()=>run("Downloading release assets",()=>lifecycleRelease("release_download")));
  bind("load-workflows","click",()=>run("Loading workflows",async(grwSignal)=>{$("github-advanced-output").textContent=JSON.stringify(await githubAction("workflow_list",{repo:githubRepoRequired()}, grwSignal),null,2);}));bind("load-runs","click",()=>run("Loading runs",async(grwSignal)=>{$("github-advanced-output").textContent=JSON.stringify(await githubAction("run_list",{repo:githubRepoRequired(),limit:30}, grwSignal),null,2);}));bind("load-collaborators","click",()=>run("Loading collaborators",async(grwSignal)=>{$("github-advanced-output").textContent=JSON.stringify(await githubAction("collaborators",{repo:githubRepoRequired()}, grwSignal),null,2);}));bind("load-contributors","click",()=>run("Loading contributors",async(grwSignal)=>{$("github-advanced-output").textContent=JSON.stringify(await githubAction("contributors",{repo:githubRepoRequired(),limit:30}, grwSignal),null,2);}));bind("setup-git-auth","click",()=>run("Configuring Git authentication",async(grwSignal)=>{toast(unwrapResult(await githubAction("setup_git_credentials",{protocol:"https"}, grwSignal))||"gh is now your Git credential helper.");}));bind("ssh-key-load","click",()=>run("Loading SSH keys",async(grwSignal)=>{$("github-advanced-output").textContent=JSON.stringify(await githubAction("ssh_key_list",{}, grwSignal),null,2);}));bind("ssh-key-add","click",()=>run("Adding SSH key",async(grwSignal)=>{const key=$("ssh-key-input").value.trim();if(!key)throw new Error("Paste a public SSH key first (ssh-ed25519 ... or ssh-rsa ...).");await githubAction("ssh_key_add",{public_key:key,title:"GitRepoWorkbench"}, grwSignal);$("ssh-key-input").value="";toast("SSH public key added to your GitHub account.");}));
  bind("load-rulesets","click",()=>run("Loading branch rulesets",async(grwSignal)=>{$("github-advanced-output").textContent=JSON.stringify(await githubAction("ruleset_list",{repo:githubRepoRequired()}, grwSignal),null,2);}));
  bind("remote-show","click",()=>run("Reading remote details",async(grwSignal)=>{const name=$("remote-name").value.trim()||"origin";$("remote-detail").textContent=unwrapResult(await gitAction("remote_show",{name},false, grwSignal))||"(no details)";}));
  bind("remote-set-head","click",()=>run("Setting remote HEAD",async(grwSignal)=>{const name=$("remote-name").value.trim()||"origin";const branch=($("branch-target").value||"").trim();const out=unwrapResult(await gitAction("remote_set_head",{name,mode:branch?"hard":"auto",branch:branch||undefined},false, grwSignal));$("remote-detail").textContent=out||"Set.";}));
  bind("remote-rename","click",()=>run("Renaming remote",async(grwSignal)=>{const from=$("remote-name").value.trim();const to=$("remote-rename-to").value.trim();if(!from||!to)throw new Error("Enter both the current name and the new name.");await gitAction("remote_rename", {old:from,new:to}, true, grwSignal);$("remote-name").value=to;toast(`Remote renamed to ${to}.`,"success");await refreshSync();}));
  bind("fetch-all","click",()=>run("Fetching every remote",(grwSignal)=>gitAction("fetch_all",{prune:true},false, grwSignal).then(out=>{$("remote-detail").textContent=unwrapResult(out)||"(done)";})));
  bind("push-all","click",()=>run("Pushing every branch",(grwSignal)=>requirePlainConfirm("Push every local branch to this remote?",async()=>{const name=$("remote-name").value.trim()||"origin";$("remote-detail").textContent=unwrapResult(await gitAction("push_all",{remote:name},false, grwSignal))||"(done)";})));
  bind("push-tags","click",()=>run("Pushing every tag",(grwSignal)=>gitAction("push_tags",{remote:$("remote-name").value.trim()||"origin"},false, grwSignal).then(out=>{$("remote-detail").textContent=unwrapResult(out)||"(done)";})));
  bind("switch-orphan","click",()=>run("Starting a history-free branch",(grwSignal)=>requirePlainConfirm("Start a branch with NO history? The files stay in place, but the new branch shares no commits with the old one.",async()=>{const name=$("new-branch").value.trim();if(!name)throw new Error("Enter a name for the new branch first.");await gitAction("switch_orphan", {name}, true, grwSignal);toast(`On ${name} with an empty history.`,"success");await refreshBranches();})));
  bind("switch-detach","click",()=>run("Detaching HEAD",(grwSignal)=>requirePlainConfirm("Detach HEAD at this ref? You will be in a read-only-ish state until you switch back to a branch.",async()=>{const ref=$("branch-target").value.trim()||"HEAD";await gitAction("switch_detach", {ref}, true, grwSignal);toast("HEAD detached. Switch back to a branch to continue.","info");await refreshBranches();})));
  bind("worktree-prune","click",()=>run("Pruning worktree entries",async(grwSignal)=>{$("remote-detail").textContent=unwrapResult(await gitAction("worktree_prune",{},false, grwSignal))||"(nothing stale)";}));
  bind("worktree-lock","click",()=>run("Locking worktree",async(grwSignal)=>{const path=$("worktree-path").value.trim();if(!path)throw new Error("Enter the worktree folder first.");await gitAction("worktree_lock", {path,lock:true}, true, grwSignal);toast("Worktree locked — it will not be pruned or removed.","info");}));
  bindGithubTools();
  bind("load-invitations","click",()=>run("Loading pending invitations",async(grwSignal)=>{
    const rows=await githubAction("collaborator_invitations",{repo:githubRepoRequired()}, grwSignal);
    const list=$("invitation-list");
    if(!rows||!rows.length){list.className="table-list empty-state";list.textContent="No pending invitations.";return;}
    list.className="table-list";
    list.innerHTML=rows.map((row)=>`<div class="table-row"><span>${escapeHTML(row.invitee?.login||"")}</span><span class="row-meta">${escapeHTML(row.permissions||"")}</span><button class="text-button invitation-cancel" data-id="${row.id}">Cancel</button></div>`).join("");
    list.querySelectorAll(".invitation-cancel").forEach((b)=>b.addEventListener("click",()=>run("Cancelling invitation",(grwSignal)=>githubAction("collaborator_invitation_cancel",{repo:githubRepoRequired(),invitation_id:Number(b.dataset.id)}, grwSignal).then(()=>$("load-invitations").click()))));
  }));
  bind("repo-transfer","click",()=>{const repo=githubRepoRequired();window.open(`https://github.com/${repo}/settings`,"_blank","noreferrer");toast("Opened repository settings on GitHub — transfer is in the Danger Zone there.");});
  bind("accounts-refresh","click",()=>run("Checking accounts",()=>refreshAccounts()));
  bind("copy-winget","click",()=>copyText("winget install GitHub.cli"));
  bind("github-auth-token","click",()=>run("Signing in with token",async(grwSignal)=>{
    const host=$("auth-host").value.trim()||"github.com";
    const field=$("auth-token");
    const token=field.value;
    if(!token.trim()) throw new Error("Paste your token first — Step 2 above shows where to create it.");
    try {
      await githubAction("auth_login_token",{token:token.trim(),host}, grwSignal);
      toast("Signed in. Token field cleared — the token stays only in gh's own store.");
      await refreshAccounts(host);
    } finally { field.value=""; }
  }));
  bind("flow-start-feature","click",()=>run("Starting feature branch",flowStartFeature));
  bind("flow-publish","click",()=>run("Publishing branch",flowPublish));
  bind("flow-sync","click",()=>run("Syncing from origin",flowSync));
  bind("copy-log","click",async()=>{const box=$("activity-log");if(!box)return;const body=box.dataset.placeholder==="1"?"":box.textContent;if(!body.trim()){toast("Nothing to copy yet.");return;}await copyText(body);});
  bind("busy-banner-close","click",()=>{const banner=$("busy-banner");if(banner)banner.classList.add("hidden");});
  bind("operation-cancel","click",cancelRunningOperation);
  bind("clear-log","click",()=>{const box=$("activity-log");if(box){box.textContent="Activity will appear here as you use the app — every operation, result, and error is recorded.";box.dataset.placeholder="1";}const label=$("activity-count");if(label)label.textContent="0 entries";setOperation("Ready");});
  const moreToggle=$("finder-more-toggle");
  if (moreToggle) bind("finder-more-toggle","click",()=>{ const box=$("finder-more"); const open=box.classList.toggle("hidden")===false; moreToggle.textContent=open?"Fewer options ▴":"More options ▾"; moreToggle.dataset.open=open?"true":"false"; });
  const emptyGuide=$("finder-empty");
  if (emptyGuide) {
    const hideGuide=()=>emptyGuide.classList.add("hidden");
    $("finder-form").addEventListener("submit",hideGuide,{once:false});
    new MutationObserver(()=>{ if(!$("finder-results").children.length && !state.busy) emptyGuide.classList.remove("hidden"); }).observe($("finder-results"),{childList:true});
  }
}

// The button shows the mode you would switch *to*, so the label and the
// accessible name track the icons rather than duplicating them in text.
function paintTheme(){
  const dark=document.documentElement.dataset.theme==="dark";
  const b=$("theme-toggle");
  if(!b) return;
  const label=b.querySelector(".theme-label");
  const text=dark?"Light mode":"Dark mode";
  if(label) label.textContent=text;
  b.setAttribute("aria-label",`Switch to ${dark?"light":"dark"} theme`);
  b.setAttribute("title",`Switch to ${dark?"light":"dark"} theme`);
}
function toggleTheme(){ const next=document.documentElement.dataset.theme==="dark"?"light":"dark"; document.documentElement.dataset.theme=next; try{localStorage.setItem("grw_theme",next);}catch(_){} paintTheme(); }
function paintSidebar(){ const collapsed=document.querySelector(".app-shell").classList.contains("sidebar-collapsed"); const b=$("sidebar-toggle"); if(b){ b.title=collapsed?"Expand sidebar":"Collapse sidebar"; b.setAttribute("aria-label",collapsed?"Expand sidebar":"Collapse sidebar"); b.setAttribute("aria-expanded",collapsed?"false":"true"); } }
function toggleSidebar(){ const shell=document.querySelector(".app-shell"); const collapsed=!shell.classList.contains("sidebar-collapsed"); shell.classList.toggle("sidebar-collapsed",collapsed); try{localStorage.setItem("grw_sidebar",collapsed?"1":"0");}catch(_){} paintSidebar(); }
function restoreSidebar(){ let collapsed=false; try{collapsed=localStorage.getItem("grw_sidebar")==="1";}catch(_){} document.querySelector(".app-shell").classList.toggle("sidebar-collapsed",collapsed); paintSidebar(); }

async function boot(){bindUI();bindToolDrawers();bindInvestigateTools();bindHistoryEditTools();paintTheme();restoreSidebar();updateQuickBranchControls();updateNavAvailability();if(window.pywebview&&window.pywebview.api&&typeof window.pywebview.api.write_console==="function"){activityReport=new ActivityReport();window.pywebview.api.write_console("UI ready.\n").catch(()=>{});}logActivity("App started.");try{const status=await fetchJSON("/api/system/status");$("system-summary").textContent=`Git ${status.git?.available?"ready":"missing"} · gh ${status.gh?.available?"ready":"optional"} · Python ${status.python}`;logActivity(`Tools: Git ${status.git?.available?"ready":"missing"} · gh ${status.gh?.available?"ready":"optional"} · Python ${status.python}`);}catch(_){$("system-summary").textContent="Backend status unavailable";logActivity("Backend status unavailable.","error");}try{await loadProjects();}catch(_){} }

document.addEventListener("DOMContentLoaded",boot);
