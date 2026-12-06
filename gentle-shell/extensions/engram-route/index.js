// /engram-route: manage engram-bridge routing from Gentle Shell (Pi). No model calls, no tokens.
import { runEngine, badBinPath, PROJECT_RE, TARGET_RE, SUPPORTED_CONTRACT } from "./engine.js";
import { runTui } from "./tui.js";
import { runSetup } from "./setup.js";

const QUERY_TIMEOUT_MS = 30_000;
const RUN_TIMEOUT_MS = 15 * 60_000;
const USAGE = "Usage: /engram-route [--project P] | add <target> [--project P] | remove [--project P] | sync [--project P | --all] | tui | setup";
const NOT_INSTALLED = "engram-bridge not installed (put it on PATH or set ENGRAM_BRIDGE_BIN). Install: uv tool install engram-bridge (or pipx install engram-bridge; latest from main: uv tool install git+https://github.com/manelrv/engram-bridge), then run `engram-bridge setup`";
// How many unrouted project names the session-start notice lists before an ellipsis.
const UNROUTED_NAMES_SHOWN = 3;
const SUBCOMMANDS = ["add", "remove", "sync", "tui", "setup"];

let pending = Promise.resolve();
/** Resolves when the in-flight session_start check is done (tests; Pi never awaits it). */
export const settled = () => pending;

const startupTimeout = () => Number(process.env.ENGRAM_ROUTE_STARTUP_TIMEOUT_MS) || 8_000;

// Engine text is already redacted; still keep notices one-line-ish and bounded.
const clean = (s, max = 300) => String(s ?? "").replace(/[\u0000-\u001f\u007f]+/g, " ").trim().slice(0, max);

function parseArgs(raw) {
  const tokens = String(raw ?? "").trim().split(/\s+/).filter(Boolean);
  const out = { positional: [], all: false, project: undefined, error: null };
  for (let i = 0; i < tokens.length; i++) {
    const t = tokens[i];
    if ((t === "--all" && out.all) || (t === "--project" && out.project !== undefined)) {
      out.error = `Repeated option '${t}'. ${USAGE}`;
      return out;
    }
    if (t === "--all") out.all = true;
    else if (t === "--project") {
      const v = tokens[++i];
      if (v === undefined || !PROJECT_RE.test(v)) { out.error = `Invalid or missing value for --project. ${USAGE}`; return out; }
      out.project = v;
    } else if (t.startsWith("-")) { out.error = `Unknown option '${clean(t, 40)}'. ${USAGE}`; return out; }
    else out.positional.push(t);
  }
  return out;
}

const USE_PROJECT = "Use --project <name>.";

/**
 * Current project: explicit --project, else `engram-bridge project --cwd <cwd> --json` (the engine resolves it as Engram does).
 * @returns {Promise<{project?:string, target?:string|null, error?:string, unresolved?:boolean}>}
 * `target` is undefined for an explicit --project (caller looks it up in `list`).
 */
async function resolveProject(parsed, ctx) {
  if (parsed.project) return { project: parsed.project };
  const r = await runEngine(["project", "--cwd", String(ctx.cwd ?? ""), "--json"], QUERY_TIMEOUT_MS);
  if (r.code === 2) {
    // Never show text from a response whose contract version was not verified.
    const detail = r.unsupportedContract ? "" : clean(r.json?.error);
    return { unresolved: true, error: `Engram cannot resolve a project for this directory${detail ? ` (${detail})` : ""}. ${USE_PROJECT}` };
  }
  if (r.unsupportedContract || r.code !== 0 || (r.json != null && !queryOk(r.json))) return { error: engineError(r, "project") };
  const { project, target } = r.json ?? {};
  if (typeof project !== "string" || !PROJECT_RE.test(project) || !(target === null || (typeof target === "string" && TARGET_RE.test(target)))) {
    return { error: `engram-bridge project returned an unexpected result. ${USE_PROJECT}` };
  }
  return { project, target };
}

// Query replies (list, status, project) carry no `ok` on success; one that is present must be true.
const queryOk = (json) => json != null && (json.ok === undefined || json.ok === true);

/** `secret`, when given, is removed from the engine's text before it is truncated. */
function engineError(r, what, secret) {
  if (r.missing) {
    const bad = badBinPath();
    return bad === null ? NOT_INSTALLED : `ENGRAM_BRIDGE_BIN does not point to an executable file: ${clean(bad)}. Unset it to use engram-bridge from PATH, or fix the path.`;
  }
  if (r.timedOut) return `engram-bridge ${what} timed out.`;
  const raw = String(r.json?.error ?? "");
  const detail = clean(secret ? raw.split(secret).join("[redacted]") : raw);
  const base = r.code === 3 ? `engram-bridge refused ${what} (a safety check stopped it before the next write)`
    : r.code === 2 ? `engram-bridge ${what}: usage or configuration error (run 'engram-bridge doctor')`
    : r.code === 1 ? `engram-bridge ${what} failed`
    : r.code === 0 ? `engram-bridge ${what} returned no verifiable result`
    : `engram-bridge ${what} failed (exit ${r.code ?? "?"})`;
  // The exit code is trusted; text from a reply with another contract version is not.
  const note = r.unsupportedContract
    ? ` (unsupported JSON contract, expected v${SUPPORTED_CONTRACT}; result not verified)` : "";
  return detail ? `${base}${note}: ${detail}` : `${base}${note}`;
}

// Array of objects only: anything else in a reply is skipped, never thrown on.
const objects = (v) => (Array.isArray(v) ? v : []).filter((x) => x !== null && typeof x === "object");

// Nested v1 data: valid target names, project names (strings, or objects with a `name` in status).
const validTargets = (targets, objectsProjects) => Array.isArray(targets) && targets.every((t) =>
  t !== null && typeof t === "object" && typeof t.name === "string" && TARGET_RE.test(t.name) && Array.isArray(t.projects)
  && t.projects.every((p) => { const n = objectsProjects ? p?.name : p; return typeof n === "string" && PROJECT_RE.test(n) && (!objectsProjects || validLastRun(p.last_run)); }));

// v1 run record (status `last_run` and `run` results): `ok` is a boolean; the other fields, when present, keep their documented type.
const optional = (v, type) => v == null || typeof v === type;
const validRecord = (r) => typeof r.ok === "boolean"
  && ["imported", "updated", "skipped"].every((k) => optional(r[k], "number"))
  && optional(r.pending_remirror, "boolean") && optional(r.error, "string") && optional(r.waiting, "boolean");
const validLastRun = (lr) => lr === null || lr === undefined
  || (typeof lr === "object" && validRecord(lr) && optional(lr.time, "string"));

// `withError` is only for the tui panel; the plain command's output stays as it was.
// The cause of a multi-line error is on its last non-empty line.
const lastLine = (s) => String(s).split(/\r?\n/).map((l) => l.trim()).filter(Boolean).pop() ?? "";
// Optional `pull` counts (S15): three non-negative integers, else ignored whole (older engines, bad values).
const pullCounts = (p) => p !== null && typeof p === "object" && ["imported", "updated", "skipped"].every((k) => Number.isInteger(p[k]) && p[k] >= 0)
  ? `pulled ${p.imported} new, ${p.updated} upd, ${p.skipped} already present` : "";
// A failed result is never shown as waiting: `ok` decides first.
const lastRunText = (lr, withError = false) => lr == null ? "never"
  : lr.ok === true && lr.waiting === true ? `waiting (no memories yet) ${clean(lr.time, 25)}${pullCounts(lr.pull) ? ` [${pullCounts(lr.pull)}]` : ""}`
  : `${lr.ok ? "ok" : "FAILED"} ${clean(lr.time, 25)} (${lr.imported ?? 0} new, ${lr.updated ?? 0} upd, ${lr.skipped ?? 0} already present)${pullCounts(lr.pull) ? ` [${pullCounts(lr.pull)}]` : ""}${lr.pending_remirror ? " pending-remirror" : ""}${withError && typeof lr.error === "string" && lr.error ? ` — ${clean(lastLine(lr.error), 300)}` : ""}`;

function table(rows) {
  const w = rows[0].map((_, c) => Math.max(...rows.map((r) => r[c].length)));
  return rows.map((r) => r.map((cell, c) => cell.padEnd(w[c])).join("  ").trimEnd()).join("\n");
}

async function showStatus(parsed, ctx, withError = false) {
  const [resolved, list, status] = await Promise.all([resolveProject(parsed, ctx), runEngine(["list", "--json"], QUERY_TIMEOUT_MS), runEngine(["status", "--json"], QUERY_TIMEOUT_MS)]);
  if (resolved.error && !resolved.unresolved) return ctx.ui.notify(resolved.error, "error");
  const project = resolved.project;
  for (const [r, what] of [[list, "list"], [status, "status"]]) {
    if (r.code !== 0 || !queryOk(r.json)) return ctx.ui.notify(engineError(r, what), "error");
    if (!validTargets(r.json.targets, what === "status")) return ctx.ui.notify(`engram-bridge ${what} returned an unexpected result`, "error");
  }
  const targetName = resolved.target !== undefined ? resolved.target
    : (objects(list.json.targets).find((t) => Array.isArray(t.projects) && t.projects.includes(project)) ?? {}).name ?? null;
  const head = project === undefined
    ? `engram-route — project: unknown. ${USE_PROJECT}`
    : `engram-route — project: ${project} → ${targetName ?? "source only"}`;
  const rows = [["TARGET", "PROJECT", "LAST RUN"]];
  // `pull` is optional in `list`: only a real boolean true marks a target.
  const pulls = new Set(objects(list.json.targets).filter((t) => t.pull === true).map((t) => t.name));
  const label = (n) => (pulls.has(n) ? `${n} [pull]` : n);
  const seen = new Set();
  for (const t of objects(status.json.targets)) {
    for (const p of objects(t.projects)) {
      seen.add(`${t.name}/${p.name}`);
      rows.push([label(t.name), (p.name === project ? "* " : "") + p.name, lastRunText(p.last_run, withError)]);
    }
  }
  for (const t of objects(list.json.targets)) {
    for (const p of Array.isArray(t.projects) ? t.projects : []) if (!seen.has(`${t.name}/${p}`)) rows.push([label(t.name), (p === project ? "* " : "") + p, "never"]);
  }
  ctx.ui.notify(rows.length === 1 ? `${head}\n(no routed projects)` : `${head}\n${table(rows)}`, "info");
}

async function mutate(verb, argv, okMessage, ctx) {
  const r = await runEngine(argv, QUERY_TIMEOUT_MS);
  const ok = r.code === 0 && r.json?.ok === true && optional(r.json.warning, "string");
  if (ok) ctx.ui.notify(r.json.warning ? `${okMessage}\n${clean(r.json.warning)}` : okMessage, "info");
  else ctx.ui.notify(engineError(r, verb), "error");
  return ok;
}

async function sync(parsed, ctx) {
  let argv;
  if (parsed.all) argv = ["run", "--json"];
  else {
    const { project, error } = await resolveProject(parsed, ctx);
    if (error) return ctx.ui.notify(error, "error");
    argv = ["run", "--project", project, "--json"];
  }
  const r = await runEngine(argv, RUN_TIMEOUT_MS);
  const results = r.json?.results;
  if (!Array.isArray(results) || typeof r.json.ok !== "boolean") return ctx.ui.notify(engineError(r, "sync"), "error");
  if (!results.every((x) => x !== null && typeof x === "object" && typeof x.target === "string" && typeof x.project === "string" && validRecord(x))) {
    return ctx.ui.notify("engram-bridge sync returned an unexpected result", "error");
  }
  if (r.code === 0 && r.json.ok !== true) return ctx.ui.notify("engram-bridge sync returned an unexpected result", "error");
  if (results.length === 0) return ctx.ui.notify("Nothing to sync (no routed projects matched).", r.code === 0 ? "info" : "error");
  const lines = results.map((x) => x.ok === true && x.waiting === true ? `${x.target}/${x.project}: waiting (no memories yet)${pullCounts(x.pull) ? `; ${pullCounts(x.pull)}` : ""}` : x.ok === true
    ? `${x.target}/${x.project}: ok (${x.imported ?? 0} new, ${x.updated ?? 0} upd, ${x.skipped ?? 0} already present)${pullCounts(x.pull) ? `, ${pullCounts(x.pull)}` : ""}`
    : `${x.target}/${x.project}: FAILED${x.pending_remirror ? " (remirror pending)" : ""} — ${clean(x.error) || "unknown error"}`);
  const prefix = r.code === 0 ? "Sync ok" : r.code === 3 ? "Sync refused (safety check)" : "Sync finished with failures";
  ctx.ui.notify(`${prefix}\n${lines.join("\n")}`, r.code === 0 ? "info" : "error");
}

async function handler(args, ctx) {
  const parsed = parseArgs(args);
  if (parsed.error) return ctx.ui.notify(parsed.error, "error");
  const [sub, ...rest] = parsed.positional;
  if (sub !== undefined && !SUBCOMMANDS.includes(sub)) return ctx.ui.notify(`Unknown subcommand '${clean(sub, 40)}'. ${USAGE}`, "error");

  if (parsed.all && sub !== "sync") return ctx.ui.notify(USAGE, "error");
  if (sub === "tui") {
    if (rest.length || parsed.project) return ctx.ui.notify(USAGE, "error");
    return runTui(ctx, { handler, panelStatus: (c) => showStatus({ positional: [], all: false, project: undefined, error: null }, c, true), mutate, resolveProject, validTargets, queryOk, engineError, doctorLines, validDoctor, clean, QUERY_TIMEOUT_MS });
  }
  if (sub === "setup") {
    if (rest.length || parsed.project) return ctx.ui.notify(USAGE, "error");
    return runSetup(ctx, { mutate, resolveProject, validTargets, queryOk, engineError, clean, QUERY_TIMEOUT_MS, handler });
  }
  if (sub === "sync") {
    if (rest.length || (parsed.all && parsed.project)) return ctx.ui.notify(USAGE, "error");
    return sync(parsed, ctx);
  }
  if (sub === undefined) return showStatus(parsed, ctx);

  if (sub === "add" && (rest.length !== 1 || !TARGET_RE.test(rest[0]))) return ctx.ui.notify(`Missing or invalid target name. ${USAGE}`, "error");
  if (sub === "remove" && rest.length) return ctx.ui.notify(USAGE, "error");
  const { project, error } = await resolveProject(parsed, ctx);
  if (error) return ctx.ui.notify(error, "error");
  if (sub === "add") {
    const target = rest[0];
    return mutate("add", ["add", project, "--target", target, "--json"], `Project '${project}' now routes to '${target}'. Run /engram-route sync to push now.`, ctx);
  }
  return mutate("remove", ["remove", project, "--json"], `Project '${project}' removed from routing (source only). Data is not deleted.`, ctx);
}

async function getArgumentCompletions(prefix) {
  try {
    const m = /^(\S*)(\s+(.*))?$/s.exec(prefix ?? "");
    if (!m) return null;
    if (m[2] === undefined) {
      const items = SUBCOMMANDS.filter((s) => s.startsWith(m[1])).map((s) => ({ value: s, label: s }));
      return items.length ? items : null;
    }
    if (m[1] !== "add" || /\s/.test(m[3] ?? "")) return null;
    const r = await runEngine(["list", "--json"], 5_000);
    if (r.code !== 0 || !Array.isArray(r.json?.targets)) return null;
    const items = r.json.targets.map((t) => t.name).filter((n) => typeof n === "string" && n.startsWith(m[3] ?? ""))
      .map((n) => ({ value: `add ${n}`, label: n }));
    return items.length ? items : null;
  } catch { return null; }
}

// v1 doctor reply: boolean `ok` and a list of well-formed checks (documented status set).
const validDoctor = (json) => typeof json?.ok === "boolean" && Array.isArray(json.checks) && json.checks.every((c) =>
  c !== null && typeof c === "object" && typeof c.id === "string" && ["ok", "warn", "fail"].includes(c.status)
  && typeof c.message === "string" && (c.target === null || typeof c.target === "string"));

// Doctor checks as one line each; malformed entries are skipped.
function doctorLines(json) {
  return objects(json?.checks).filter((c) => typeof c.id === "string" && typeof c.status === "string")
    .map((c) => `${clean(c.status, 8)} ${clean(c.id, 40)}${typeof c.target === "string" ? ` [${clean(c.target, 40)}]` : ""}: ${clean(c.message, 120)}`);
}

async function startupCheck(ctx) {
  const t = startupTimeout();
  const [status, doctor] = await Promise.all([runEngine(["status", "--json"], t), runEngine(["doctor", "--json"], t)]);
  const problems = [];
  for (const tg of objects(status.json?.targets)) {
    for (const p of objects(tg.projects)) {
      const lr = p.last_run;
      if (lr?.ok === false) problems.push(`${tg.name}/${p.name}: last sync failed${lr.error ? ` (${clean(lr.error, 120)})` : ""}`);
      else if (lr?.pending_remirror) problems.push(`${tg.name}/${p.name}: remirror pending`);
    }
  }
  const un = status.json?.unrouted;
  if (Array.isArray(un) && un.length > 0 && un.every((n) => typeof n === "string" && PROJECT_RE.test(n))) {
    problems.push(`${un.length} project${un.length === 1 ? "" : "s"} in no cloud: ${un.slice(0, UNROUTED_NAMES_SHOWN).join(", ")}${un.length > UNROUTED_NAMES_SHOWN ? ", …" : ""} — route with /engram-route add <target>, or keep local with 'engram-bridge keep-local <project>'`);
  }
  for (const c of objects(doctor.json?.checks)) {
    if (c.status === "fail") problems.push(`doctor ${clean(c.id, 40)}${c.target ? ` [${clean(c.target, 40)}]` : ""}: ${clean(c.message, 120)}`);
  }
  if (problems.length === 0) return;
  ctx.ui.notify(`engram-route: ${problems.length} problem(s)\n${problems.slice(0, 5).join("\n")}${problems.length > 5 ? "\n…" : ""}\nRun /engram-route sync, or 'engram-bridge doctor' for details.`, "warning");
}

export default function (pi) {
  pi.registerCommand("engram-route", {
    description: "Show/manage engram-bridge routing: add <target> | remove | sync [--all] | tui | setup",
    getArgumentCompletions,
    handler,
  });
  pi.on("session_start", (_event, ctx) => {
    // Fire and forget: never block or crash startup.
    pending = startupCheck(ctx).catch(() => {});
  });
}
