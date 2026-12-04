// /engram-route setup: guided first run for a missing engram-bridge config (S13.4).
// Same questions as `engram-bridge setup`, asked with the panel's prompts; the engine does the work
// through `init` (no --source) and `target add … --token-stdin` (no --store). The token goes to stdin only.
import { homedir } from "node:os";
import { join } from "node:path";
import { runEngine, TARGET_RE } from "./engine.js";
import { KEYCHAIN, SECRET_SERVICE, KEYCHAIN_VALUE_RE, ATTRIBUTE_RE, CONTROL_RE, maskedInput, addTarget } from "./tui.js";

const SETUP_NOT_INTERACTIVE = "engram-route setup needs an interactive Pi session (terminal UI).";
const NO_TOKEN = "No token (tokenless localhost only)";

export async function runSetup(ctx, api) {
  if (!ctx.hasUI || (ctx.mode !== undefined && ctx.mode !== "tui")) return ctx.ui.notify(SETUP_NOT_INTERACTIVE, "warning");
  const say = (m, l = "info") => ctx.ui.notify(m, l);
  const cancelled = () => say("Cancelled.");
  const bad = (m) => say(m, "error");
  // Enter on an empty answer takes the default; Esc (undefined) cancels.
  const ask = async (title, def) => {
    const raw = await ctx.ui.input(title, def);
    return raw === undefined || raw === null ? null : String(raw).trim() || def;
  };

  // A config exists unless the engine says exactly that it is missing (exit 2, contract 1, code "config_not_found").
  // Engines older than this field send no `code`: for those only, fall back to the old error text prefix
  // ("config not found at …"). Keep this narrow: any other failure is reported, never treated as "no config".
  const probe = await runEngine(["list", "--json"], api.QUERY_TIMEOUT_MS);
  const missingConfig = probe.code === 2 && !probe.unsupportedContract && (probe.json?.code === "config_not_found"
    || (probe.json?.code === undefined && typeof probe.json?.error === "string" && probe.json.error.startsWith("config not found")));
  if (probe.code === 0 && api.queryOk(probe.json)) {
    say("An engram-bridge config already exists, so setup has nothing to initialise.");
    const more = await ctx.ui.confirm("Add target", "Add another target now?");
    if (more === undefined || more === null) return cancelled();
    if (more) await addTarget(ctx, api);
    return;
  }
  if (!missingConfig) return bad(api.engineError(probe, "list"));

  const name = await ask("Target name", "personal");
  if (name === null) return cancelled();
  if (!TARGET_RE.test(name)) return bad("Invalid target name (lowercase letters, digits, - and _; max 32).");
  const server = await ask("Server URL", "");
  if (server === null) return cancelled();
  if (!server) return bad("Server URL is required.");
  if (!/^https?:\/\/\S+$/.test(server)) return bad("Server must be an http(s) URL.");

  const backend = await ctx.ui.select("Where to store the token", [process.platform === "darwin" ? KEYCHAIN : SECRET_SERVICE, NO_TOKEN]);
  if (!backend) return cancelled();
  let tokenArgs = []; let where = "no token";
  if (backend === KEYCHAIN) {
    const service = await ask("Keychain service", `engram-bridge/${name}`);
    if (service === null) return cancelled();
    if (!KEYCHAIN_VALUE_RE.test(service)) return bad("Invalid keychain service (letters, digits and . _ ~ + / = : @ -).");
    tokenArgs = ["--token-keychain", service]; where = `Keychain service ${service}`;
  } else if (backend === SECRET_SERVICE) {
    const attrs = await ask("secret-tool attributes (KEY=VALUE, space separated)", `service=engram-bridge target=${name}`);
    if (attrs === null) return cancelled();
    const list = attrs.split(/\s+/).filter(Boolean);
    if (!list.every((a) => ATTRIBUTE_RE.test(a))) return bad("Invalid attributes: use KEY=VALUE pairs without spaces.");
    tokenArgs = ["--token-secret-tool", ...list]; where = `secret-tool ${list.join(" ")}`;
  }

  let token;
  if (tokenArgs.length) {
    if (typeof ctx.ui.custom !== "function") return bad("Masked token input is not available in this UI.");
    token = await maskedInput(ctx, "Token for the target server (hidden)");
    if (token === null || token === undefined) return cancelled();
    if (token === "" || CONTROL_RE.test(token)) return bad("Empty token: nothing saved.");
  }

  const mainStore = process.env.ENGRAM_DATA_DIR || join(homedir(), ".engram");
  const summary = `Create the config (detected main store: ${mainStore}), add target '${name}' (server ${server}, store ~/.engram-${name}) and keep the token in ${where}?${token === undefined ? "" : " The token goes to the engine on stdin only."}`;
  if (!(await ctx.ui.confirm("Set up engram-bridge", summary))) return cancelled();

  const init = await runEngine(["init", "--json"], api.QUERY_TIMEOUT_MS);
  // The engine refuses a source that is not an initialized Engram store (exit 2): show its error and stop.
  if (!(init.code === 0 && init.json?.ok === true)) return bad(api.engineError(init, "init"));
  const source = typeof init.json.source === "string" ? api.clean(init.json.source) : "";
  say(source ? `Config created. Main store: ${source}` : "Config created.");
  const r = await runEngine(["target", "add", name, "--server", server, ...tokenArgs, ...(token === undefined ? [] : ["--token-stdin"]), "--json"],
    api.QUERY_TIMEOUT_MS, token === undefined ? undefined : `${token}\n`);
  if (!(r.code === 0 && r.json?.ok === true)) return bad(`${api.engineError(r, "target add", token)} (the config was created; run /engram-route setup again or add the target with /engram-route tui)`);
  say(`Target '${name}' added.`);

  const addProject = await ctx.ui.confirm("Add current project", `Route the current directory's project to '${name}'?`);
  if (addProject === undefined || addProject === null) return cancelled();
  if (addProject) {
    const cur = await api.resolveProject({}, ctx);
    if (cur.project) await api.handler(`add ${name} --project ${cur.project}`, ctx);
    else if (cur.error) bad(cur.error);
  }
  const schedule = await ctx.ui.confirm("Install schedule", "Install the scheduled sync (launchd / systemd timer)?");
  if (schedule === undefined || schedule === null) return cancelled();
  if (schedule) {
    await api.mutate("install-schedule", ["install-schedule", "--json"], "Schedule installed.", ctx);
  }
  say("Setup done. Next: /engram-route (status), /engram-route sync, /engram-route tui, or `engram-bridge doctor`.");
}
