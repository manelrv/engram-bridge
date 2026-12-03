// /engram-route tui: interactive panel built on ctx.ui.select/input/confirm/custom.
// Every action goes through the same engine calls and validation as the plain subcommands (passed in as `api`).
// The target token is typed in a masked component and sent to the engine on stdin only.
import { runEngine, PROJECT_RE, TARGET_RE } from "./engine.js";

export const NOT_INTERACTIVE = "engram-route tui needs an interactive Pi session (terminal UI).";
export const KEYCHAIN = "macOS Keychain";
export const SECRET_SERVICE = "Secret Service (secret-tool)";
// Engram's `security -i` path takes no quoting: same safe set as docs/CONTRACT.md for service/account.
export const KEYCHAIN_VALUE_RE = /^[A-Za-z0-9._~+/=:@][A-Za-z0-9._~+/=:@-]*$/;
export const ATTRIBUTE_RE = /^[A-Za-z0-9_.][A-Za-z0-9_.-]*=\S+$/;
export const CONTROL_RE = /[\u0000-\u001f\u007f-\u009f]/;

/** Masked single-line input. Resolves to the typed string, or null when cancelled. Stars only are ever rendered. */
export function maskedInput(ctx, title) {
  return ctx.ui.custom((tui, theme, keybindings, done) => {
    let value = "";
    const is = (data, id, raw) => raw.includes(data) || keybindings?.matches?.(data, id) === true;
    return {
      render(width) {
        const stars = "*".repeat(Math.min([...value].length, Math.max(width - 4, 0)));
        return [title, `> ${stars}`, "Enter: confirm · Esc: cancel"].map((l) => l.slice(0, Math.max(width, 1)));
      },
      handleInput(data) {
        if (is(data, "tui.select.confirm", ["\r", "\n"])) return done(value);
        if (is(data, "tui.select.cancel", ["\x1b", "\x03"])) return done(null);
        if (data === "\x7f" || data === "\b") value = [...value].slice(0, -1).join("");
        else {
          const chunk = data.replace(/^\x1b\[200~/, "").replace(/\x1b\[201~$/, "").replace(/\r?\n$/, "");
          if (chunk && !CONTROL_RE.test(chunk)) value += chunk;
        }
        tui?.requestRender?.();
      },
      invalidate() {},
    };
  });
}

async function fetchTargets(ctx, api) {
  const r = await runEngine(["list", "--json"], api.QUERY_TIMEOUT_MS);
  if (r.code !== 0 || !api.queryOk(r.json)) { ctx.ui.notify(api.engineError(r, "list"), "error"); return null; }
  if (!api.validTargets(r.json.targets, false)) { ctx.ui.notify("engram-bridge list returned an unexpected result", "error"); return null; }
  return r.json.targets;
}

/** Routed projects, the current directory's project and a typed name (add/sync); routed only for remove/move/sync. */
async function pickProject(ctx, api, targets, { routedOnly }) {
  const options = new Map();
  for (const t of targets) for (const p of t.projects) options.set(`${p}  (${t.name})`, { project: p, from: t.name });
  if (!routedOnly) {
    const cur = await api.resolveProject({}, ctx);
    if (cur.error && !cur.unresolved) { ctx.ui.notify(cur.error, "error"); return null; }
    if (cur.project) options.set(`Current directory: ${cur.project}`, { project: cur.project });
    options.set("Type a name…", { typed: true });
  }
  if (options.size === 0) { ctx.ui.notify("No routed projects.", "info"); return null; }
  const label = await ctx.ui.select("Project", [...options.keys()]);
  const hit = options.get(label);
  if (!hit) return null;
  if (!hit.typed) return hit;
  const name = String((await ctx.ui.input("Project name", "my-project")) ?? "").trim();
  if (!name) return null;
  if (!PROJECT_RE.test(name)) { ctx.ui.notify(`Invalid project name '${api.clean(name, 40)}'.`, "error"); return null; }
  return { project: name };
}

async function pickTarget(ctx, targets, exclude) {
  const names = targets.map((t) => t.name).filter((n) => n !== exclude);
  if (names.length === 0) { ctx.ui.notify("No other target configured. Add one first.", "info"); return null; }
  return (await ctx.ui.select("Target", names)) ?? null;
}

async function showStatus(ctx, api) {
  await api.panelStatus(ctx);
  const r = await runEngine(["doctor", "--json"], api.QUERY_TIMEOUT_MS);
  if (!api.validDoctor(r.json)) return ctx.ui.notify(api.engineError(r, "doctor"), "error");
  const lines = api.doctorLines(r.json);
  ctx.ui.notify(`doctor\n${lines.join("\n") || "(no checks)"}`, lines.some((l) => l.startsWith("fail")) ? "warning" : "info");
  ctx.ui.notify(await mainCloudBlock(api), "info");
}

// v1 `source --json` reply (read-only main store view); anything else is rejected whole.
const names = (v) => Array.isArray(v) && v.every((n) => typeof n === "string" && PROJECT_RE.test(n));
const validSource = (j) => j?.ok === true && typeof j.store === "string" && (j.server === null || typeof j.server === "string")
  && names(j.enrolled) && names(j.unknown) && [j.routed, j.local_only, j.total].every((n) => Number.isInteger(n) && n >= 0);

async function mainCloudBlock(api) {
  const r = await runEngine(["source", "--json"], api.QUERY_TIMEOUT_MS);
  if (r.code !== 0 || !validSource(r.json)) return "main cloud: unavailable";
  const j = r.json;
  return ["Main cloud — managed by Engram (engram cloud enroll)",
    ...j.enrolled.map((n) => `  ${n}`),
    ...j.unknown.map((n) => `  ? ${n}`),
    `  ${j.local_only} local-only`].join("\n");
}

async function moveProject(ctx, api, targets) {
  const p = await pickProject(ctx, api, targets, { routedOnly: true });
  if (!p) return;
  const to = await pickTarget(ctx, targets, p.from);
  if (!to) return;
  if (!(await api.mutate("remove", ["remove", p.project, "--json"], `Project '${p.project}' removed from routing.`, ctx))) return;
  if (!(await api.mutate("add", ["add", p.project, "--target", to, "--json"], `Project '${p.project}' now routes to '${to}'. Run sync to push now.`, ctx))) {
    // The remove succeeded: put the route back so a refused move never leaves the project unrouted.
    const back = await api.mutate("add", ["add", p.project, "--target", p.from, "--json"],
      `Move refused: '${p.project}' stays in '${p.from}'.`, ctx);
    if (!back) ctx.ui.notify(`Project '${p.project}' was removed from '${p.from}' and could not be restored: '${p.project}' is now unrouted; run /engram-route add ${p.from} --project ${p.project}`, "error");
  }
}

async function ask(ctx, title, placeholder) {
  return String((await ctx.ui.input(title, placeholder)) ?? "").trim();
}

export async function addTarget(ctx, api) {
  const bad = (msg) => { ctx.ui.notify(msg, "error"); };
  const name = await ask(ctx, "Target name", "personal");
  if (!name) return;
  if (!TARGET_RE.test(name)) return bad("Invalid target name (lowercase letters, digits, - and _; max 32).");
  const store = await ask(ctx, "Store directory", "~/.engram-personal");
  if (!store) return;
  if (CONTROL_RE.test(store) || store.startsWith("-")) return bad("Invalid store directory.");
  const server = await ask(ctx, "Server URL", "https://engram.example.com");
  if (!server) return;
  if (!/^https?:\/\/\S+$/.test(server)) return bad("Server must be an http(s) URL.");

  const backends = process.platform === "darwin" ? [KEYCHAIN, SECRET_SERVICE] : [SECRET_SERVICE, KEYCHAIN];
  const backend = await ctx.ui.select("Where to store the token", backends);
  if (!backend) return;
  let tokenArgs; let where;
  if (backend === KEYCHAIN) {
    const service = await ask(ctx, "Keychain service", `engram-bridge/${name}`);
    if (!service) return;
    if (!KEYCHAIN_VALUE_RE.test(service)) return bad("Invalid keychain service (letters, digits and . _ ~ + / = : @ -).");
    const rawAccount = await ctx.ui.input("Keychain account (empty = your user)", "");
    if (rawAccount === undefined) return ctx.ui.notify("Cancelled.", "info");
    const account = String(rawAccount ?? "").trim();
    if (account && !KEYCHAIN_VALUE_RE.test(account)) return bad("Invalid keychain account (letters, digits and . _ ~ + / = : @ -).");
    tokenArgs = ["--token-keychain", service, ...(account ? ["--token-keychain-account", account] : [])];
    where = `Keychain service ${service}`;
  } else {
    const attrs = (await ask(ctx, "secret-tool attributes (KEY=VALUE, space separated)", "service=engram-bridge target=" + name)).split(/\s+/).filter(Boolean);
    if (attrs.length === 0) return;
    if (!attrs.every((a) => ATTRIBUTE_RE.test(a))) return bad("Invalid attributes: use KEY=VALUE pairs without spaces.");
    tokenArgs = ["--token-secret-tool", ...attrs];
    where = `secret-tool ${attrs.join(" ")}`;
  }

  if (typeof ctx.ui.custom !== "function") return bad("Masked token input is not available in this UI.");
  const token = await maskedInput(ctx, "Token for the target server (hidden)");
  if (token === null || token === undefined) return ctx.ui.notify("Cancelled.", "info");
  if (token === "" || CONTROL_RE.test(token)) return bad("Empty token: nothing saved.");

  const summary = `Add target '${name}' (store ${store}, server ${server}) and store the token in ${where}? The token goes to the engine on stdin only.`;
  if (!(await ctx.ui.confirm("Add target", summary))) return ctx.ui.notify("Cancelled.", "info");

  const argv = ["target", "add", name, "--store", store, "--server", server, ...tokenArgs, "--token-stdin", "--json"];
  const r = await runEngine(argv, api.QUERY_TIMEOUT_MS, `${token}\n`);
  if (r.code === 0 && r.json?.ok === true) return ctx.ui.notify(`Target '${name}' added.`, "info");
  ctx.ui.notify(api.engineError(r, "target add", token), "error");
}

async function viewLog(ctx, api) {
  const r = await runEngine(["log", "--json"], api.QUERY_TIMEOUT_MS);
  if (r.code !== 0 || r.json?.ok !== true || typeof r.json.source !== "string" || !Array.isArray(r.json.lines) || !r.json.lines.every((l) => typeof l === "string")) {
    return ctx.ui.notify(api.engineError(r, "log"), "error");
  }
  const lines = r.json.lines.map((l) => l.replace(/[\u0000-\u0008\u000a-\u001f\u007f-\u009f]/g, " "));
  ctx.ui.notify(`log (${api.clean(r.json.source, 120)})\n${lines.join("\n") || "(empty: no scheduled run has written a log yet)"}`, "info");
}

const MENU = [
  ["Status", async (ctx, api) => showStatus(ctx, api)],
  ["Sync a project", async (ctx, api, ts) => { const p = await pickProject(ctx, api, ts, { routedOnly: true }); if (p) await api.handler(`sync --project ${p.project}`, ctx); }],
  ["Sync all", async (ctx, api) => api.handler("sync --all", ctx)],
  ["Add a project to a target", async (ctx, api, ts) => {
    const p = await pickProject(ctx, api, ts, { routedOnly: false });
    const to = p && await pickTarget(ctx, ts);
    if (to) await api.handler(`add ${to} --project ${p.project}`, ctx);
  }],
  ["Remove a project", async (ctx, api, ts) => { const p = await pickProject(ctx, api, ts, { routedOnly: true }); if (p) await api.handler(`remove --project ${p.project}`, ctx); }],
  ["Move a project", async (ctx, api, ts) => moveProject(ctx, api, ts)],
  ["View log", async (ctx, api) => viewLog(ctx, api)],
  ["Add a target", async (ctx, api) => addTarget(ctx, api)],
];

export async function runTui(ctx, api) {
  if (!ctx.hasUI || (ctx.mode !== undefined && ctx.mode !== "tui")) return ctx.ui.notify(NOT_INTERACTIVE, "warning");
  for (;;) {
    const choice = await ctx.ui.select("engram-route", [...MENU.map(([l]) => l), "Quit"]);
    const entry = MENU.find(([l]) => l === choice);
    if (!entry) return;
    try {
      const needsTargets = entry[0] !== "Status" && entry[0] !== "Sync all" && entry[0] !== "View log" && entry[0] !== "Add a target";
      const targets = needsTargets ? await fetchTargets(ctx, api) : [];
      if (targets) await entry[1](ctx, api, targets);
    } catch (e) {
      ctx.ui.notify(`engram-route tui: ${api.clean(e?.message, 120) || "unexpected error"}`, "error");
    }
  }
}
