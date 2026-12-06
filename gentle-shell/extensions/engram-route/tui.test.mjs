import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync, readFileSync, chmodSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import extension from "./index.js";

// Fake engine: records argv and (for --token-stdin) stdin, one JSON line each; replies from a spec keyed by argv words.
const FAKE = `#!/usr/bin/env node
const fs = require("node:fs");
const argv = process.argv.slice(2);
fs.appendFileSync(process.env.FAKE_LOG, JSON.stringify(argv) + "\\n");
if (argv.includes("--token-stdin")) fs.appendFileSync(process.env.FAKE_STDIN, JSON.stringify(fs.readFileSync(0, "utf8")) + "\\n");
const spec = JSON.parse(fs.readFileSync(process.env.FAKE_SPEC, "utf8"));
const key = argv[0] === "target" ? "target add" : argv[0];
let r = spec[key] ?? { code: 2, stdout: "" };
if (argv[0] === "project" && !spec.project) {
  const cwd = argv[argv.indexOf("--cwd") + 1];
  r = { stdout: { contract: 1, project: require("node:path").basename(cwd), source: "git_root", directory: cwd, target: null } };
}
process.stdout.write(typeof r.stdout === "string" ? r.stdout : JSON.stringify(r.stdout));
process.stderr.write("STDERR-LEAK\\n");
process.exit(r.code ?? 0);
`;

const LIST = { contract: 1, targets: [
  { name: "personal", server: "https://x", projects: ["alpha", "beta"] },
  { name: "client-b", server: "https://y", projects: [] },
] };
const STATUS = { contract: 1, targets: [{ name: "personal", projects: [
  { name: "alpha", last_run: { time: "2026-12-02T10:29:10+01:00", ok: true, imported: 0, updated: 1, skipped: 11, pending_remirror: false, error: null } },
  { name: "beta", last_run: null },
] }] };
const DOCTOR = { contract: 1, ok: false, checks: [
  { id: "engram.version", target: null, status: "ok", message: "engram 3.7.2" },
  { id: "target.token", target: "personal", status: "fail", message: "token rejected by server" },
] };
const OK = { stdout: { contract: 1, ok: true } };
const RUN = { stdout: { contract: 1, ok: true, results: [{ target: "personal", project: "alpha", ok: true, imported: 1, updated: 0, skipped: 2, remirrored: false, pending_remirror: false, error: null }] } };
const TOKEN = "tok-SECRET-9f8e7d";

function env(spec = {}) {
  const dir = mkdtempSync(join(tmpdir(), "engram-route-tui-"));
  const bin = join(dir, "engram-bridge");
  writeFileSync(bin, FAKE.replace("#!/usr/bin/env node", `#!${process.execPath}`));
  chmodSync(bin, 0o755);
  const files = { spec: join(dir, "spec.json"), log: join(dir, "log"), stdin: join(dir, "stdin") };
  writeFileSync(files.spec, JSON.stringify({ list: { stdout: LIST }, status: { stdout: STATUS }, doctor: { stdout: DOCTOR, code: 1 }, add: OK, remove: OK, run: RUN, "target add": OK, ...spec }));
  writeFileSync(files.log, ""); writeFileSync(files.stdin, "");
  const saved = { ...process.env };
  Object.assign(process.env, { ENGRAM_BRIDGE_BIN: bin, FAKE_SPEC: files.spec, FAKE_LOG: files.log, FAKE_STDIN: files.stdin });
  const lines = (f) => readFileSync(f, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l));
  return {
    calls: () => lines(files.log).filter((c) => !["project", "list", "status", "doctor", "source"].includes(c[0])),
    allCalls: () => lines(files.log),
    stdins: () => lines(files.stdin),
    done() {
      for (const k of ["ENGRAM_BRIDGE_BIN", "FAKE_SPEC", "FAKE_LOG", "FAKE_STDIN"]) if (saved[k] === undefined) delete process.env[k]; else process.env[k] = saved[k];
      rmSync(dir, { recursive: true });
    },
  };
}

// Scripted UI: answers are consumed in order per kind; a string answers select by label prefix.
function harness(script, { cwd = "/x/gamma", hasUI = true, mode = "tui" } = {}) {
  const commands = {};
  extension({ registerCommand: (n, o) => { commands[n] = o; }, on() {} });
  const notes = []; const shown = [];
  const q = { select: [...(script.select ?? [])], input: [...(script.input ?? [])], confirm: [...(script.confirm ?? [])], custom: [...(script.custom ?? [])] };
  const ui = {
    notify: (m, l) => notes.push({ m, l }),
    select: async (title, options) => {
      shown.push({ title, options });
      const a = q.select.shift();
      if (a === undefined) return undefined;
      const hit = options.find((o) => o.startsWith(a));
      assert.ok(hit, `no option starting with ${JSON.stringify(a)} in ${JSON.stringify(options)}`);
      return hit;
    },
    input: async (title) => { shown.push({ title }); return q.input.shift(); },
    confirm: async (title, msg) => { shown.push({ title, msg }); return q.confirm.length ? q.confirm.shift() : false; },
    custom: async (factory) => {
      const keys = q.custom.shift();
      if (keys === undefined) return undefined;
      let result; let finished = false;
      const kb = { matches: (d, id) => (id === "tui.select.confirm" && d === "\r") || (id === "tui.select.cancel" && d === "\x1b") };
      const comp = factory({}, { fg: (_c, s) => s, bold: (s) => s }, kb, (v) => { result = v; finished = true; });
      const frames = [];
      for (const k of keys) { comp.handleInput(k); frames.push(comp.render(80).join("\n")); if (finished) break; }
      shown.push({ custom: frames });
      return result;
    },
  };
  return { cmd: commands["engram-route"], notes, shown, ctx: { cwd, hasUI, mode, ui } };
}

const typed = (s) => [...s];

test("tui is a completion; existing subcommands still complete", async () => {
  const { cmd } = harness({});
  assert.deepEqual((await cmd.getArgumentCompletions("")).map((i) => i.value), ["add", "remove", "sync", "tui", "setup"]);
  assert.deepEqual((await cmd.getArgumentCompletions("t")).map((i) => i.value), ["tui"]);
});

test("tui without interactive UI: one short notice, engine never called", async () => {
  const e = env();
  try {
    for (const opts of [{ hasUI: false }, { mode: "rpc" }]) {
      const h = harness({}, opts);
      await h.cmd.handler("tui", h.ctx);
      assert.equal(h.notes.length, 1);
      assert.match(h.notes[0].m, /interactive/i);
      assert.equal(h.shown.length, 0);
    }
    assert.deepEqual(e.allCalls(), []);
  } finally { e.done(); }
});

test("tui rejects extra arguments and flags with the usage notice", async () => {
  const e = env();
  try {
    for (const a of ["tui extra", "tui --all", "tui --project alpha"]) {
      const h = harness({});
      await h.cmd.handler(a, h.ctx);
      assert.equal(h.notes[0].l, "error");
      assert.match(h.notes[0].m, /Usage/);
      assert.equal(h.shown.length, 0);
    }
    assert.deepEqual(e.allCalls(), []);
  } finally { e.done(); }
});

test("tui status: routed table plus doctor checks", async () => {
  const e = env();
  try {
    const h = harness({ select: ["Status"] });
    await h.cmd.handler("tui", h.ctx);
    const text = h.notes.map((n) => n.m).join("\n");
    assert.match(text, /alpha/);
    assert.match(text, /2026-12-02T10:29/);
    assert.match(text, /fail.*target\.token.*personal.*token rejected by server/);
    assert.match(text, /ok.*engram\.version/);
    assert.deepEqual(e.calls(), []);
  } finally { e.done(); }
});

test("tui sync all and sync one routed project use the existing engine argv", async () => {
  const e = env();
  try {
    const h = harness({ select: ["Sync all", "Sync a project", "alpha"] });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(e.calls(), [["run", "--json"], ["run", "--project", "alpha", "--json"]]);
    assert.ok(h.notes.some((n) => /Sync ok/.test(n.m)));
  } finally { e.done(); }
});

test("tui add: current directory's project, and a typed name; typed names are validated", async () => {
  const e = env();
  try {
    const h = harness({
      select: ["Add a project", "Current directory", "client-b", "Add a project", "Type a name", "client-b"],
      input: ["new-proj"],
    });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(e.calls(), [["add", "gamma", "--target", "client-b", "--json"], ["add", "new-proj", "--target", "client-b", "--json"]]);

    const bad = harness({ select: ["Add a project", "Type a name"], input: ["bad name;rm"] });
    const before = e.calls().length;
    await bad.cmd.handler("tui", bad.ctx);
    assert.equal(e.calls().length, before);
    assert.ok(bad.notes.some((n) => n.l === "error" && /name/i.test(n.m)));
  } finally { e.done(); }
});

test("tui remove uses the existing remove argv", async () => {
  const e = env();
  try {
    const h = harness({ select: ["Remove a project", "beta"] });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(e.calls(), [["remove", "beta", "--json"]]);
    assert.ok(h.notes.some((n) => /beta.*removed/.test(n.m)));
  } finally { e.done(); }
});

test("tui move: remove then add; a failed remove never adds", async () => {
  const e = env();
  try {
    const h = harness({ select: ["Move a project", "alpha", "client-b"] });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(e.calls(), [["remove", "alpha", "--json"], ["add", "alpha", "--target", "client-b", "--json"]]);
  } finally { e.done(); }
  const f = env({ remove: { code: 1, stdout: { contract: 1, ok: false, error: "nope" } } });
  try {
    const h = harness({ select: ["Move a project", "alpha", "client-b"] });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(f.calls(), [["remove", "alpha", "--json"]]);
    assert.ok(h.notes.some((n) => n.l === "error"));
  } finally { f.done(); }
});

for (const [name, restoreFails, check] of [
  ["restored", false, (h) => {
    assert.ok(h.notes.some((n) => n.l === "info" && /refused/.test(n.m) && /stays in 'personal'/.test(n.m)));
    assert.ok(!h.notes.some((n) => /unrouted/.test(n.m)));
  }],
  ["restore failed", true, (h) => {
    assert.ok(h.notes.some((n) => n.l === "error" && /removed from 'personal'.*'alpha' is now unrouted; run \/engram-route add personal --project alpha/.test(n.m)));
  }],
]) {
  test(`tui move: add to the new target fails after remove, compensating add (${name})`, async () => {
    const bad = { code: 3, stdout: { contract: 1, ok: false, error: "refused" } };
    const e = env({ add: restoreFails ? bad : OK });
    // The add to the new target always fails; the compensating add answers per scenario.
    const bin = process.env.ENGRAM_BRIDGE_BIN;
    writeFileSync(bin, readFileSync(bin, "utf8").replace("let r = spec[key]", `let r = key === "add" && argv.includes("client-b") ? ${JSON.stringify(bad)} : spec[key]`));
    try {
      const h = harness({ select: ["Move a project", "alpha", "client-b"] });
      await h.cmd.handler("tui", h.ctx);
      assert.deepEqual(e.calls(), [["remove", "alpha", "--json"], ["add", "alpha", "--target", "client-b", "--json"], ["add", "alpha", "--target", "personal", "--json"]]);
      check(h);
    } finally { e.done(); }
  });
}

test("tui actions with an engine reply that is not ok:true never report success", async () => {
  const e = env({ remove: { stdout: { contract: 1 } } });
  try {
    const h = harness({ select: ["Remove a project", "beta"] });
    await h.cmd.handler("tui", h.ctx);
    assert.ok(h.notes.length > 0 && h.notes.every((n) => n.l === "error"));
  } finally { e.done(); }
});

test("masked token component: stars only, paste, backspace; declined confirm leaves the engine untouched", async () => {
  const e = env();
  try {
    const h = harness({
      select: ["Add a target", "macOS Keychain"],
      input: ["lab", "/tmp/store-lab", "https://lab.example.com", "engram-bridge/lab", ""],
      custom: [[...typed("tok-"), "\x1b[200~SECRET-9f8e7d\x1b[201~", "x", "\x7f", "\r"]],
      confirm: [false],
    });
    await h.cmd.handler("tui", h.ctx);
    const frames = h.shown.find((s) => s.custom).custom;
    for (const f of frames) assert.ok(!f.includes("SECRET") && !f.includes("tok-"), f);
    assert.match(frames[frames.length - 2], /\*{17}/); // "tok-" + 13 pasted chars, "x" removed by backspace
    assert.deepEqual(e.calls(), []);
    assert.deepEqual(e.stdins(), []);
  } finally { e.done(); }
});

test("add target (keychain): token only on stdin, argv/notices/logs token-free, v1 ok reply confirms", async () => {
  const e = env();
  try {
    const h = harness({
      select: ["Add a target", "macOS Keychain"],
      input: ["lab", "/tmp/store-lab", "https://lab.example.com", "engram-bridge/lab", "me"],
      custom: [[...typed(TOKEN), "\r"]],
      confirm: [true],
    });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(e.calls(), [["target", "add", "lab", "--store", "/tmp/store-lab", "--server", "https://lab.example.com",
      "--token-keychain", "engram-bridge/lab", "--token-keychain-account", "me", "--token-stdin", "--json"]]);
    assert.deepEqual(e.stdins(), [`${TOKEN}\n`]);
    const everything = JSON.stringify([e.allCalls(), h.notes, h.shown.filter((s) => !s.custom)]);
    assert.ok(!everything.includes(TOKEN));
    assert.ok(!everything.includes("SECRET"));
    assert.ok(h.notes.some((n) => n.l === "info" && /lab/.test(n.m)));
  } finally { e.done(); }
});

test("add target (secret-tool): attributes in argv, token on stdin, no account flag", async () => {
  const e = env();
  try {
    const h = harness({
      select: ["Add a target", "Secret Service"],
      input: ["lab", "/tmp/store-lab", "https://lab.example.com", "service=engram-bridge target=lab"],
      custom: [[...typed(TOKEN), "\r"]],
      confirm: [true],
    });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(e.calls(), [["target", "add", "lab", "--store", "/tmp/store-lab", "--server", "https://lab.example.com",
      "--token-secret-tool", "service=engram-bridge", "target=lab", "--token-stdin", "--json"]]);
    assert.deepEqual(e.stdins(), [`${TOKEN}\n`]);
  } finally { e.done(); }
});

test("add target: engine failure shows the exit meaning, never the token", async () => {
  const e = env({ "target add": { code: 3, stdout: { contract: 1, ok: false, error: `token store failed for ${TOKEN}` } } });
  try {
    const h = harness({
      select: ["Add a target", "macOS Keychain"],
      input: ["lab", "/tmp/store-lab", "https://lab.example.com", "engram-bridge/lab", ""],
      custom: [[...typed(TOKEN), "\r"]],
      confirm: [true],
    });
    await h.cmd.handler("tui", h.ctx);
    const errs = h.notes.filter((n) => n.l === "error");
    assert.equal(errs.length, 1);
    assert.match(errs[0].m, /refused/);
    assert.ok(!JSON.stringify(h.notes).includes(TOKEN));
    assert.ok(!h.notes.some((n) => n.l === "info"));
  } finally { e.done(); }
});

test("add target: success exit without ok:true is not confirmed; stderr never shown", async () => {
  const e = env({ "target add": { stdout: { contract: 1 } } });
  try {
    const h = harness({
      select: ["Add a target", "macOS Keychain"],
      input: ["lab", "/tmp/store-lab", "https://lab.example.com", "engram-bridge/lab", ""],
      custom: [[...typed(TOKEN), "\r"]],
      confirm: [true],
    });
    await h.cmd.handler("tui", h.ctx);
    assert.ok(h.notes.length > 0 && h.notes.every((n) => n.l === "error"));
    assert.ok(!JSON.stringify(h.notes).includes("STDERR-LEAK"));
  } finally { e.done(); }
});

test("add target: invalid inputs and cancelled/empty token never reach the engine", async () => {
  const e = env();
  try {
    const cases = [
      { input: ["Bad Name"] },
      { input: ["lab", "-rf", "https://lab.example.com"] },
      { input: ["lab", "/tmp/s", "ftp://nope"] },
      { input: ["lab", "/tmp/s", "https://lab.example.com", "-bad-service", ""] },
      { input: ["lab", "/tmp/s", "https://lab.example.com", "engram-bridge/lab", ""], custom: [["\x1b"]], confirm: [true] },
      { input: ["lab", "/tmp/s", "https://lab.example.com", "engram-bridge/lab", ""], custom: [["\r"]], confirm: [true] },
    ];
    for (const c of cases) {
      const reachesBackend = c.input.length >= 4;
      const h = harness({ ...c, select: reachesBackend ? ["Add a target", "macOS Keychain"] : ["Add a target"] });
      await h.cmd.handler("tui", h.ctx);
    }
    assert.deepEqual(e.allCalls().filter((c) => c[0] === "target"), []);
    assert.deepEqual(e.stdins(), []);
  } finally { e.done(); }
});

test("tui engine missing: notice, no throw", async () => {
  const e = env();
  process.env.ENGRAM_BRIDGE_BIN = "/nonexistent/engram-bridge";
  try {
    const h = harness({ select: ["Remove a project"] });
    await h.cmd.handler("tui", h.ctx);
    assert.ok(h.notes.some((n) => n.l === "error" && n.m === "ENGRAM_BRIDGE_BIN does not point to an executable file: /nonexistent/engram-bridge. Unset it to use engram-bridge from PATH, or fix the path."));
  } finally { e.done(); }
});

const LOG = { stdout: { contract: 1, ok: true, source: "/home/u/Library/Logs/engram-bridge.log", lines: ["run ok", "a\tb", "x\u001b[2Jy"] } };

test("tui view log: calls engram-bridge log --json and shows the lines (no targets lookup)", async () => {
  const e = env({ log: LOG });
  try {
    const h = harness({ select: ["View log"] });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(e.allCalls(), [["log", "--json"]]);
    const text = h.notes.map((n) => n.m).join("\n");
    assert.match(text, /engram-bridge\.log/);
    assert.match(text, /run ok/);
    assert.match(text, /a\tb/);
    assert.doesNotMatch(text, /\u001b/);
    assert.ok(h.shown[0].options.includes("View log"));
  } finally { e.done(); }
});

test("tui view log: empty log is said so; invalid replies are errors", async () => {
  const bad = [
    { stdout: { contract: 1, ok: true, source: "s", lines: [] } },
    { stdout: { contract: 1, ok: false, lines: ["x"] } },
    { stdout: { contract: 1, ok: true, lines: "nope" } },
    { stdout: { contract: 1, ok: true, lines: ["a", 3] } },
    { stdout: { contract: 2, ok: true, lines: ["a"] } },
    { code: 1, stdout: { contract: 1, ok: false, error: "cannot read x" } },
  ];
  const levels = [];
  for (const log of bad) {
    const e = env({ log });
    try {
      const h = harness({ select: ["View log"] });
      await h.cmd.handler("tui", h.ctx);
      levels.push([h.notes[0].l, h.notes[0].m]);
    } finally { e.done(); }
  }
  assert.equal(levels[0][0], "info");
  assert.match(levels[0][1], /empty/);
  for (const [l] of levels.slice(1)) assert.equal(l, "error");
  assert.match(levels[5][1], /cannot read x/);
});

test("target errors redact the token before truncating diagnostics", async () => {
  const e = env({ "target add": { code: 3, stdout: { contract: 1, ok: false, error: "p".repeat(292) + TOKEN } } });
  try {
    const h = harness({ select: ["Add a target", "macOS Keychain"], input: ["lab", "/tmp/s", "https://lab.example.com", "engram-bridge/lab", ""], custom: [[...typed(TOKEN), "\r"]], confirm: [true] });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(e.stdins(), [`${TOKEN}\n`]);
    assert.deepEqual(h.notes.map((n) => n.l), ["error"]);
    assert.ok(!h.notes[0].m.includes(TOKEN.slice(0, 8)));
  } finally { e.done(); }
});

test("Esc in the optional Keychain account prompt cancels target setup", async () => {
  const e = env();
  try {
    const h = harness({ select: ["Add a target", "macOS Keychain"], input: ["lab", "/tmp/s", "https://lab.example.com", "engram-bridge/lab", undefined], custom: [[...typed(TOKEN), "\r"]], confirm: [true] });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(e.allCalls(), []);
    assert.ok(!h.shown.some((s) => s.custom));
  } finally { e.done(); }
});

test("panel rejects malformed engine envelopes and nested data", async () => {
  const cases = [
    ["Remove a project", "list", { ...LIST, ok: false }],
    ["Add a project", "project", { contract: 1, ok: false, project: "gamma", source: "git_root", directory: "/x/gamma", target: null }],
    ["Status", "status", { ...STATUS, ok: false }],
    ["Status", "doctor", { contract: 1, ok: true, checks: {} }],
    ["Status", "doctor", { contract: 1, ok: true, checks: [{ id: "engram.version", target: null, status: "maybe", message: {} }] }],
    ["Status", "doctor", { contract: 1, checks: DOCTOR.checks }],
    ["Sync all", "run", { contract: 1, results: RUN.stdout.results }],
    ["Sync all", "run", { ...RUN.stdout, ok: false }],
    ["View log", "log", { contract: 1, ok: true, lines: ["a"], source: {} }],
  ];
  for (const [action, cmd, stdout] of cases) {
    const e = env({ [cmd]: { stdout } });
    try {
      const h = harness({ select: [action] });
      await h.cmd.handler("tui", h.ctx);
      assert.ok(h.notes.some((n) => n.l === "error"), `${cmd} must report an error`);
      const unverified = { status: "LAST RUN", doctor: "doctor\n", run: "Sync ok", log: "log (" }[cmd];
      if (unverified) assert.ok(!h.notes.some((n) => n.l === "info" && n.m.includes(unverified)));
      if (cmd === "list") assert.ok(!h.shown.some((s) => s.title === "Project"));
      if (cmd === "project") assert.ok(!h.shown.some((s) => s.options?.some((o) => o.startsWith("Current directory:"))));
      assert.ok(!e.calls().some(([verb]) => ["add", "remove"].includes(verb)));
    } finally { e.done(); }
  }
});

const CAUSE = 'engram: cloud: fetch manifest: Get "https://…": context deadline exceeded (Client.Timeout exceeded while awaiting headers)';

test("panel Status shows the last non-empty line of a multi-line failure, not the first", async () => {
  const status = structuredClone(STATUS);
  Object.assign(status.targets[0].projects[0].last_run, {
    ok: false,
    error: `engram sync exited 1: Exporting memories for project "x" to cloud...\n${CAUSE}\n`,
  });
  const e = env({ status: { stdout: status } });
  try {
    const h = harness({ select: ["Status"] });
    await h.cmd.handler("tui", h.ctx);
    const row = h.notes[0].m.split("\n").find((line) => line.includes("FAILED"));
    assert.equal(row?.split(" — ").at(-1), CAUSE);
    assert.doesNotMatch(h.notes[0].m, /Exporting memories/);
  } finally { e.done(); }
});

test("panel Status includes the recorded failure reason", async () => {
  const status = structuredClone(STATUS);
  Object.assign(status.targets[0].projects[0].last_run, { ok: false, pending_remirror: true, error: "fixture safety refusal" });
  const e = env({ status: { stdout: status } });
  try {
    const h = harness({ select: ["Status"] });
    await h.cmd.handler("tui", h.ctx);
    assert.match(h.notes[0].m, /fixture safety refusal/);
  } finally { e.done(); }
});

const SOURCE = { contract: 1, ok: true, store: "/s", server: "https://main.example", enrolled: ["alpha-main", "beta.main"], unknown: ["odd"], routed: 1, local_only: 3, total: 7 };
const mainCloud = (h) => h.notes.map((n) => n.m).find((m) => /^Main cloud/.test(m) || /^main cloud/.test(m));

test("tui status: Main cloud block from source --json, read-only", async () => {
  const e = env({ source: { stdout: SOURCE } });
  try {
    const h = harness({ select: ["Status"] });
    await h.cmd.handler("tui", h.ctx);
    const m = mainCloud(h);
    assert.match(m, /^Main cloud — managed by Engram \(engram cloud enroll\)/);
    assert.match(m, /alpha-main/); assert.match(m, /beta\.main/);
    assert.match(m, /\? odd/);
    assert.match(m, /3 local-only/);
    assert.deepEqual(e.allCalls().filter((c) => c[0] === "source"), [["source", "--json"]]);
    assert.deepEqual(e.calls(), []);
  } finally { e.done(); }
});

test("tui status: Main cloud failure or malformed reply is one line, never unverified text", async () => {
  const bad = [
    { code: 1, stdout: { contract: 1, ok: false, error: "LEAKED-TEXT" } },
    { stdout: { ...SOURCE, ok: false, error: "LEAKED-TEXT" } },
    { stdout: { ...SOURCE, contract: 2 } },
    { stdout: "not json LEAKED-TEXT" },
    { stdout: { ...SOURCE, enrolled: ["ok", "bad name\nLEAKED-TEXT"] } },
    { stdout: { ...SOURCE, enrolled: "alpha" } },
    { stdout: { ...SOURCE, unknown: [1] } },
    { stdout: { ...SOURCE, local_only: "3" } },
    { stdout: { ...SOURCE, server: 5 } },
    { stdout: { ...SOURCE, ok: undefined } },
  ];
  for (const source of bad) {
    const e = env({ source });
    try {
      const h = harness({ select: ["Status"] });
      await h.cmd.handler("tui", h.ctx);
      assert.equal(mainCloud(h), "main cloud: unavailable");
      assert.ok(!h.notes.some((n) => n.m.includes("LEAKED-TEXT")));
      assert.ok(h.notes.some((n) => n.m.startsWith("doctor")));
    } finally { e.done(); }
  }
});

test("plain /engram-route never calls source", async () => {
  const e = env({ source: { stdout: SOURCE } });
  try {
    const h = harness({});
    await h.cmd.handler("", h.ctx);
    await h.cmd.handler("--project alpha", h.ctx);
    assert.ok(!e.allCalls().some((c) => c[0] === "source"));
  } finally { e.done(); }
});

// ---- /engram-route setup (S13.4) ----
const NOCONFIG = { code: 2, stdout: { contract: 1, ok: false, code: "config_not_found", error: "config not found at /x/config.json; run `engram-bridge init --source DIR`" } };
const withPlatform = async (platform, fn) => {
  const orig = Object.getOwnPropertyDescriptor(process, "platform");
  Object.defineProperty(process, "platform", { value: platform });
  try { return await fn(); } finally { Object.defineProperty(process, "platform", orig); }
};
const setupEnv = (extra = {}) => env({ list: NOCONFIG, init: OK, "install-schedule": OK, ...extra });
const setupCalls = (e) => e.allCalls().filter((c) => c[0] !== "project");

test("setup is listed in completions and the usage text", async () => {
  const e = env();
  try {
    const h = harness({});
    assert.deepEqual((await h.cmd.getArgumentCompletions("se")).map((i) => i.value), ["setup"]);
    await h.cmd.handler("bogus", h.ctx);
    assert.match(h.notes[0].m, /\| setup/);
    assert.match(h.notes[0].m, /tui/);
  } finally { e.done(); }
});

test("setup rejects extra arguments and flags with the usage notice", async () => {
  const e = setupEnv();
  try {
    for (const a of ["setup extra", "setup --all", "setup --project alpha"]) {
      const h = harness({});
      await h.cmd.handler(a, h.ctx);
      assert.equal(h.notes[0].l, "error");
      assert.match(h.notes[0].m, /Usage/);
    }
    assert.deepEqual(e.allCalls(), []);
  } finally { e.done(); }
});

test("setup without interactive UI: one short notice, engine never called", async () => {
  const e = setupEnv();
  try {
    for (const opts of [{ hasUI: false }, { mode: "rpc" }]) {
      const h = harness({}, opts);
      await h.cmd.handler("setup", h.ctx);
      assert.equal(h.notes.length, 1);
      assert.match(h.notes[0].m, /interactive/i);
    }
    assert.deepEqual(e.allCalls(), []);
  } finally { e.done(); }
});

test("setup with the engine missing shows the real install command and engram-bridge setup", async () => {
  const e = setupEnv();
  const savedPath = process.env.PATH;
  const empty = mkdtempSync(join(tmpdir(), "engram-route-path-"));
  delete process.env.ENGRAM_BRIDGE_BIN;
  process.env.PATH = empty;
  try {
    const h = harness({});
    await h.cmd.handler("setup", h.ctx);
    assert.equal(h.notes.length, 1);
    assert.match(h.notes[0].m, /^engram-bridge not installed \(put it on PATH or set ENGRAM_BRIDGE_BIN\)\./);
    assert.match(h.notes[0].m, /uv tool install git\+https:\/\/github\.com\/manelrv\/engram-bridge/);
    assert.match(h.notes[0].m, /pipx/);
    assert.match(h.notes[0].m, /engram-bridge setup/);
    assert.doesNotMatch(h.notes[0].m, /uv tool install engram-bridge/);
  } finally { process.env.PATH = savedPath; rmSync(empty, { recursive: true }); e.done(); }
});

test("setup with ENGRAM_BRIDGE_BIN pointing to a missing file names the variable and the path", async () => {
  const e = setupEnv();
  process.env.ENGRAM_BRIDGE_BIN = "/nonexistent/engram-bridge";
  try {
    const h = harness({});
    await h.cmd.handler("setup", h.ctx);
    assert.deepEqual(h.notes, [{ l: "error", m: "ENGRAM_BRIDGE_BIN does not point to an executable file: /nonexistent/engram-bridge. Unset it to use engram-bridge from PATH, or fix the path." }]);
  } finally { e.done(); }
});

test("setup with an existing config says so and offers the Add target flow", async () => {
  const e = setupEnv({ list: { stdout: LIST } });
  try {
    const h = harness({ confirm: [false] });
    await h.cmd.handler("setup", h.ctx);
    assert.ok(h.notes.some((n) => /already/i.test(n.m)));
    assert.deepEqual(setupCalls(e), [["list", "--json"]]);
    const h2 = harness({
      confirm: [true, true], select: ["macOS Keychain"],
      input: ["lab", "/tmp/s", "https://lab.example.com", "engram-bridge/lab", ""],
      custom: [[...typed(TOKEN), "\r"]],
    });
    await h2.cmd.handler("setup", h2.ctx);
    assert.deepEqual(setupCalls(e).filter((c) => c[0] === "target").length, 1);
    assert.ok(!setupCalls(e).some((c) => c[0] === "init"));
  } finally { e.done(); }
});

test("setup (macOS): init without --source, target add without --store, token only on stdin, then project and schedule", async () => {
  const e = setupEnv();
  try {
    await withPlatform("darwin", async () => {
      const h = harness({
        select: ["macOS Keychain"],
        input: ["", "https://lab.example.com", ""],
        custom: [[...typed(TOKEN), "\r"]],
        confirm: [true, true, true],
      });
      await h.cmd.handler("setup", h.ctx);
      assert.deepEqual(setupCalls(e), [
        ["list", "--json"],
        ["init", "--json"],
        ["target", "add", "personal", "--server", "https://lab.example.com", "--token-keychain", "engram-bridge/personal", "--token-stdin", "--json"],
        ["add", "gamma", "--target", "personal", "--json"],
        ["install-schedule", "--json"],
      ]);
      assert.deepEqual(e.stdins(), [`${TOKEN}\n`]);
      const everything = JSON.stringify([e.allCalls(), h.notes, h.shown.filter((s) => !s.custom)]);
      assert.ok(!everything.includes(TOKEN) && !everything.includes("SECRET"));
      assert.ok(!h.shown.find((s) => s.custom).custom.some((f) => f.includes("tok-")));
      assert.ok(h.notes.every((n) => n.l !== "error"));
    });
  } finally { e.done(); }
});

test("setup (linux): secret-tool default attributes, optional steps declined", async () => {
  const e = setupEnv();
  try {
    await withPlatform("linux", async () => {
      const h = harness({
        select: ["Secret Service"],
        input: ["lab", "https://lab.example.com", ""],
        custom: [[...typed(TOKEN), "\r"]],
        confirm: [true, false, false],
      });
      await h.cmd.handler("setup", h.ctx);
      assert.deepEqual(setupCalls(e), [
        ["list", "--json"], ["init", "--json"],
        ["target", "add", "lab", "--server", "https://lab.example.com", "--token-secret-tool", "service=engram-bridge", "target=lab", "--token-stdin", "--json"],
      ]);
      assert.deepEqual(e.stdins(), [`${TOKEN}\n`]);
    });
  } finally { e.done(); }
});

test("setup: no-token option sends no token flags and no stdin", async () => {
  const e = setupEnv();
  try {
    const h = harness({ select: ["No token"], input: ["", "http://localhost:18080"], confirm: [true, false, false] });
    await h.cmd.handler("setup", h.ctx);
    assert.deepEqual(setupCalls(e).slice(1), [["init", "--json"], ["target", "add", "personal", "--server", "http://localhost:18080", "--json"]]);
    assert.deepEqual(e.stdins(), []);
  } finally { e.done(); }
});

test("setup: cancel at any prompt says Cancelled. and makes no engine call beyond the config check", async () => {
  const e = setupEnv();
  try {
    const keychain = (extra) => ({ select: ["macOS Keychain"], input: ["", "https://lab.example.com", ""], custom: [[...typed(TOKEN), "\r"]], confirm: [true], ...extra });
    await withPlatform("darwin", async () => {
      const cases = [
        { input: [undefined] },
        { input: ["", undefined] },
        { input: ["", "https://lab.example.com"], select: [] },
        keychain({ input: ["", "https://lab.example.com", undefined] }),
        keychain({ custom: [["\x1b"]] }),
        keychain({ confirm: [false] }),
      ];
      for (const c of cases) {
        const h = harness(c);
        await h.cmd.handler("setup", h.ctx);
        assert.equal(h.notes[h.notes.length - 1].m, "Cancelled.", JSON.stringify(c));
      }
    });
    assert.deepEqual(setupCalls(e), cases_list_only(6));
    assert.deepEqual(e.stdins(), []);
  } finally { e.done(); }
});
const cases_list_only = (n) => Array.from({ length: n }, () => ["list", "--json"]);

test("setup: invalid answers never reach init or target add", async () => {
  const e = setupEnv();
  try {
    const cases = [
      { input: ["Bad Name"] },
      { input: ["", ""] },
      { input: ["", "ftp://nope"] },
      { input: ["", "https://lab.example.com", "-bad-service"], select: ["macOS Keychain"] },
      { input: ["", "https://lab.example.com", ""], select: ["macOS Keychain"], custom: [["\r"]], confirm: [true] },
    ];
    await withPlatform("darwin", async () => {
      for (const c of cases) { const h = harness(c); await h.cmd.handler("setup", h.ctx); }
    });
    assert.deepEqual(setupCalls(e), cases_list_only(cases.length));
    assert.deepEqual(e.stdins(), []);
  } finally { e.done(); }
});

test("setup: init failure stops before target add; target add failure never shows the token", async () => {
  const run = async (spec) => {
    const e = setupEnv(spec);
    try {
      return await withPlatform("darwin", async () => {
        const h = harness({ select: ["macOS Keychain"], input: ["", "https://lab.example.com", ""], custom: [[...typed(TOKEN), "\r"]], confirm: [true, true, true] });
        await h.cmd.handler("setup", h.ctx);
        return { calls: setupCalls(e).map((c) => c[0]), notes: h.notes, everything: JSON.stringify([h.notes, h.shown.filter((s) => !s.custom)]) };
      });
    } finally { e.done(); }
  };
  const a = await run({ init: { code: 2, stdout: { contract: 1, ok: false, error: "config exists" } } });
  assert.deepEqual(a.calls, ["list", "init"]);
  assert.ok(a.notes.some((n) => n.l === "error" && /init/.test(n.m)));
  const b = await run({ "target add": { code: 3, stdout: { contract: 1, ok: false, error: `bad ${TOKEN} here` } } });
  assert.deepEqual(b.calls, ["list", "init", "target"]);
  assert.ok(!b.everything.includes(TOKEN));
  assert.ok(b.notes.some((n) => n.l === "error" && /target add/.test(n.m)));
  const c = await run({ "target add": { stdout: { contract: 1 } } });
  assert.deepEqual(c.calls, ["list", "init", "target"]);
  assert.ok(!c.notes.some((n) => /ready|added/i.test(n.m) && n.l === "info"));
});

test("setup: a missing config is detected by its code, or by the old text prefix of older engines", async () => {
  for (const list of [
    { code: 2, stdout: { contract: 1, ok: false, code: "config_not_found", error: "reworded message" } },
    { code: 2, stdout: { contract: 1, ok: false, error: "config not found at /x/config.json; run `engram-bridge init --source DIR`" } },
  ]) {
    const e = setupEnv({ list });
    try {
      await withPlatform("darwin", async () => {
        const h = harness({ select: ["macOS Keychain"], input: ["", "https://lab.example.com", ""], custom: [[...typed(TOKEN), "\r"]], confirm: [true, true, true] });
        await h.cmd.handler("setup", h.ctx);
      });
      assert.deepEqual(setupCalls(e).map((c) => c[0]).slice(0, 3), ["list", "init", "target"]);
    } finally { e.done(); }
  }
});

test("setup: other list failures are reported, not treated as a missing config", async () => {
  for (const list of [{ code: 2, stdout: { contract: 1, ok: false, error: "config invalid" } }, { code: 1, stdout: "" }, { code: 2, stdout: { contract: 2, ok: false, error: "config not found at /x" } },
    { code: 2, stdout: { contract: 2, ok: false, code: "config_not_found", error: "x" } }, { code: 1, stdout: { contract: 1, ok: false, code: "config_not_found", error: "x" } },
    { code: 2, stdout: { contract: 1, ok: false, code: "config_invalid", error: "config not found at /x" } }]) {
    const e = setupEnv({ list });
    try {
      const h = harness({});
      await h.cmd.handler("setup", h.ctx);
      assert.deepEqual(setupCalls(e), [["list", "--json"]]);
      assert.equal(h.notes[h.notes.length - 1].l, "error");
    } finally { e.done(); }
  }
});

test("setup: refused optional steps still report; failed schedule is an error notice", async () => {
  const e = setupEnv({ "install-schedule": { code: 1, stdout: { contract: 1, ok: false, error: "launchctl failed" } } });
  try {
    await withPlatform("darwin", async () => {
      const h = harness({ select: ["macOS Keychain"], input: ["", "https://lab.example.com", ""], custom: [[...typed(TOKEN), "\r"]], confirm: [true, false, true] });
      await h.cmd.handler("setup", h.ctx);
      assert.ok(!setupCalls(e).some((c) => c[0] === "add"));
      assert.ok(h.notes.some((n) => n.l === "error" && /install-schedule/.test(n.m)));
    });
  } finally { e.done(); }
});

test("setup: Esc at Add current project cancels setup before the schedule", async () => {
  const e = setupEnv();
  try {
    const h = harness({ input: ["", "http://localhost:18080"], select: ["No token"], confirm: [true, undefined, true] });
    await h.cmd.handler("setup", h.ctx);
    assert.equal(h.notes.at(-1).m, "Cancelled.");
    assert.deepEqual(setupCalls(e).map((args) => args[0]), ["list", "init", "target"]);
  } finally { e.done(); }
});

test("setup: Esc at Install schedule says Cancelled., not Setup done.", async () => {
  const e = setupEnv();
  try {
    const h = harness({ input: ["", "http://localhost:18080"], select: ["No token"], confirm: [true, false, undefined] });
    await h.cmd.handler("setup", h.ctx);
    assert.equal(h.notes.at(-1).m, "Cancelled.");
    assert.ok(!h.notes.some((n) => /Setup done/.test(n.m)));
    assert.ok(!setupCalls(e).some((c) => c[0] === "install-schedule"));
  } finally { e.done(); }
});

test("setup: Esc at the existing-config Add target offer says Cancelled.", async () => {
  const e = setupEnv({ list: { stdout: LIST } });
  try {
    const h = harness({ confirm: [undefined] });
    await h.cmd.handler("setup", h.ctx);
    assert.equal(h.notes.at(-1).m, "Cancelled.");
    assert.deepEqual(setupCalls(e), [["list", "--json"]]);
  } finally { e.done(); }
});

test("setup: shows the detected main store before init and the engine's source after", async () => {
  const e = setupEnv({ init: { stdout: { contract: 1, ok: true, source: "/data/main-store" } } });
  const saved = process.env.ENGRAM_DATA_DIR;
  process.env.ENGRAM_DATA_DIR = "/data/detected";
  try {
    const h = harness({ input: ["", "http://localhost:18080"], select: ["No token"], confirm: [true, false, false] });
    await h.cmd.handler("setup", h.ctx);
    const confirmMsg = h.shown.find((s) => s.title === "Set up engram-bridge").msg;
    assert.match(confirmMsg, /detected main store: \/data\/detected/);
    assert.ok(h.notes.some((n) => /Config created\./.test(n.m) && n.m.includes("/data/main-store")));
  } finally { if (saved === undefined) delete process.env.ENGRAM_DATA_DIR; else process.env.ENGRAM_DATA_DIR = saved; e.done(); }
});

test("setup: engine refusing a non-initialized store shows its error and stops", async () => {
  const e = setupEnv({ init: { code: 2, stdout: { contract: 1, ok: false, error: "source /x/.engram is not an initialized Engram store (no engram.db)\u001b[31m" } } });
  try {
    const h = harness({ input: ["", "http://localhost:18080"], select: ["No token"], confirm: [true, true, true] });
    await h.cmd.handler("setup", h.ctx);
    const last = h.notes.at(-1);
    assert.equal(last.l, "error");
    assert.match(last.m, /not an initialized Engram store \(no engram\.db\)/);
    assert.ok(!/\u001b/.test(last.m));
    assert.deepEqual(setupCalls(e).map((c) => c[0]), ["list", "init"]);
  } finally { e.done(); }
});

test("panel Status shows a waiting project as 'waiting (no memories yet)'", async () => {
  const status = structuredClone(STATUS);
  status.targets[0].projects[0].last_run = { time: "2026-12-02T10:29:10+01:00", ok: true, imported: 0, updated: 0, skipped: 0, pending_remirror: false, error: null, waiting: true };
  const e = env({ status: { stdout: status } });
  try {
    const h = harness({ select: ["Status"] });
    await h.cmd.handler("tui", h.ctx);
    assert.match(h.notes[0].m, /alpha\s+waiting \(no memories yet\) 2026-12-02T10:29:10\+01:00/);
    assert.doesNotMatch(h.notes[0].m, /FAILED/);
  } finally { e.done(); }
});

test("panel add shows the engine's warning; a plain add notice is unchanged", async () => {
  const warning = "gamma has no memories in the main store yet; engram-bridge will copy it once it has some";
  const e = env({ add: { stdout: { contract: 1, ok: true, warning } } });
  try {
    const h = harness({ select: ["Add a project", "Current directory", "client-b"] });
    await h.cmd.handler("tui", h.ctx);
    assert.ok(h.notes.some((n) => n.l === "info" && n.m === `Project 'gamma' now routes to 'client-b'. Run /engram-route sync to push now.\n${warning}`));
  } finally { e.done(); }
  const e2 = env();
  try {
    const h = harness({ select: ["Add a project", "Current directory", "client-b"] });
    await h.cmd.handler("tui", h.ctx);
    assert.deepEqual(h.notes.map((n) => n.m), ["Project 'gamma' now routes to 'client-b'. Run /engram-route sync to push now."]);
  } finally { e2.done(); }
});

// S15.6: panel pull marker/counts and failed-before-waiting.
test("panel Status marks pull targets and shows pulled counts", async () => {
  const status = structuredClone(STATUS);
  status.targets[0].projects[0].last_run.pull = { imported: 2, updated: 1, skipped: 5 };
  const list = { contract: 1, targets: [{ name: "personal", server: "https://x", pull: true, projects: ["alpha", "beta"] }, { name: "client-b", server: "https://y", projects: [] }] };
  const e = env({ status: { stdout: status }, list: { stdout: list } });
  try {
    const h = harness({ select: ["Status"] });
    await h.cmd.handler("tui", h.ctx);
    assert.match(h.notes[0].m, /personal \[pull\]  alpha\s+ok 2026-12-02T10:29:10\+01:00 \(0 new, 1 upd, 11 already present\) \[pulled 2 new, 1 upd, 5 already present\]/);
    assert.match(h.notes[0].m, /personal \[pull\]  beta\s+never/);
  } finally { e.done(); }
});

test("panel Status shows ok:false with waiting:true as FAILED with its cause", async () => {
  const status = structuredClone(STATUS);
  status.targets[0].projects[0].last_run = { time: "t", ok: false, imported: 0, updated: 0, skipped: 0, pending_remirror: false, error: "pull: boom", waiting: true };
  const e = env({ status: { stdout: status } });
  try {
    const h = harness({ select: ["Status"] });
    await h.cmd.handler("tui", h.ctx);
    assert.match(h.notes[0].m, /alpha\s+FAILED t \(0 new, 0 upd, 0 already present\) — pull: boom/);
    assert.doesNotMatch(h.notes[0].m, /waiting/);
  } finally { e.done(); }
});
