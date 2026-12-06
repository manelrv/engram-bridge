import test from "node:test";
import assert from "node:assert/strict";
import { mkdtempSync, writeFileSync, readFileSync, existsSync, chmodSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import extension, { settled } from "./index.js";

// Fake engine: logs argv as one JSON line, replies from the spec file keyed by first argv word.
const FAKE = `#!/usr/bin/env node
const fs = require("node:fs");
const argv = process.argv.slice(2);
fs.appendFileSync(process.env.FAKE_LOG, JSON.stringify(argv) + "\\n");
const spec = JSON.parse(fs.readFileSync(process.env.FAKE_SPEC, "utf8"));
let r = spec[argv[0]] ?? { code: 2, stdout: "" };
if (argv[0] === "project" && !spec.project) {
  const cwd = argv[argv.indexOf("--cwd") + 1];
  const project = require("node:path").basename(cwd);
  r = { stdout: { contract: 1, project, source: "git_root", directory: cwd, target: (spec.__routes ?? {})[project] ?? null } };
}
if (r.sleep) setTimeout(() => {}, r.sleep * 1000);
else {
  process.stdout.write(typeof r.stdout === "string" ? r.stdout : JSON.stringify(r.stdout));
  process.stderr.write("SECRET-STDERR-TOKEN-abc123\\n");
  process.exit(r.code ?? 0);
}
`;

const LIST = { contract: 1, targets: [
  { name: "personal", server: "https://x", projects: ["alpha", "beta"] },
  { name: "client-b", server: "https://y", projects: [] },
] };
const STATUS = { contract: 1, targets: [{ name: "personal", projects: [
  { name: "alpha", last_run: { time: "2026-12-02T10:29:10+01:00", ok: true, imported: 0, updated: 1, skipped: 11, pending_remirror: false, error: null } },
  { name: "beta", last_run: null },
] }] };
const DOCTOR_OK = { contract: 1, ok: true, checks: [{ id: "engram.version", target: null, status: "ok", message: "fine" }] };

function env(spec) {
  const dir = mkdtempSync(join(tmpdir(), "engram-route-"));
  const bin = join(dir, "engram-bridge");
  writeFileSync(bin, FAKE.replace('#!/usr/bin/env node', `#!${process.execPath}`));
  chmodSync(bin, 0o755);
  const specFile = join(dir, "spec.json");
  const log = join(dir, "log");
  writeFileSync(specFile, JSON.stringify({ __routes: { alpha: "personal", beta: "personal" }, list: { stdout: LIST }, status: { stdout: STATUS }, doctor: { stdout: DOCTOR_OK }, ...spec }));
  writeFileSync(log, "");
  const saved = { ...process.env };
  process.env.ENGRAM_BRIDGE_BIN = bin;
  process.env.FAKE_SPEC = specFile;
  process.env.FAKE_LOG = log;
  return {
    dir,
    calls: () => readFileSync(log, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l)).filter((c) => c[0] !== "project"),
    allCalls: () => readFileSync(log, "utf8").split("\n").filter(Boolean).map((l) => JSON.parse(l)),
    done() {
      for (const k of ["ENGRAM_BRIDGE_BIN", "FAKE_SPEC", "FAKE_LOG"]) if (saved[k] === undefined) delete process.env[k]; else process.env[k] = saved[k];
      rmSync(dir, { recursive: true });
    },
  };
}

function load() {
  const commands = {}; const handlers = {};
  extension({ registerCommand: (n, o) => { commands[n] = o; }, on: (e, h) => { handlers[e] = h; } });
  const notes = [];
  const ctx = (cwd = "/home/u/work/alpha") => ({ cwd, ui: { notify: (m, l) => notes.push({ m, l }) } });
  return { cmd: commands["engram-route"], handlers, notes, ctx };
}

test("registers /engram-route and a session_start handler", () => {
  const { cmd, handlers } = load();
  assert.ok(cmd.description);
  assert.equal(typeof cmd.handler, "function");
  assert.equal(typeof cmd.getArgumentCompletions, "function");
  assert.equal(typeof handlers.session_start, "function");
});

test("no args: status+list argv, table with current project, target and last run", async () => {
  const e = env({});
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("", ctx());
    assert.deepEqual(e.allCalls().map((c) => c.join(" ")).sort(), ["list --json", "project --cwd /home/u/work/alpha --json", "status --json"]);
    assert.equal(notes.length, 1);
    const m = notes[0].m;
    assert.match(m, /project: alpha → personal/);
    assert.match(m, /personal/);
    assert.match(m, /2026-12-02T10:29/);
    assert.match(m, /beta.*never/);
    assert.equal(notes[0].l, "info");
  } finally { e.done(); }
});

test("no args: unrouted project shows 'source only'; --project overrides cwd basename", async () => {
  const e = env({});
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("", ctx("/x/gamma"));
    assert.match(notes[0].m, /project: gamma → source only/);
    await cmd.handler("--project beta", ctx("/x/gamma"));
    assert.match(notes[1].m, /project: beta → personal/);
  } finally { e.done(); }
});

test("add <target>: argv with current project", async () => {
  const e = env({ add: { stdout: { contract: 1, ok: true } } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add client-b", ctx("/x/gamma"));
    assert.deepEqual(e.calls(), [["add", "gamma", "--target", "client-b", "--json"]]);
    assert.match(notes[0].m, /gamma.*client-b/);
    assert.equal(notes[0].l, "info");
  } finally { e.done(); }
});

test("add: missing target -> usage error, engine not called", async () => {
  const e = env({});
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add", ctx());
    assert.deepEqual(e.calls(), []);
    assert.equal(notes[0].l, "error");
    assert.match(notes[0].m, /Usage/);
  } finally { e.done(); }
});

test("remove: argv, and --project override", async () => {
  const e = env({ remove: { stdout: { contract: 1, ok: true } } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("remove", ctx("/x/alpha"));
    await cmd.handler("remove --project beta", ctx("/x/alpha"));
    assert.deepEqual(e.calls(), [["remove", "alpha", "--json"], ["remove", "beta", "--json"]]);
    assert.equal(notes.length, 2);
  } finally { e.done(); }
});

test("sync: current project, and --all", async () => {
  const run = { stdout: { contract: 1, ok: true, results: [{ target: "personal", project: "alpha", ok: true, imported: 1, updated: 0, skipped: 2, remirrored: false, pending_remirror: false, error: null }] } };
  const e = env({ run });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("sync", ctx("/x/alpha"));
    await cmd.handler("sync --all", ctx("/x/alpha"));
    assert.deepEqual(e.calls(), [["run", "--project", "alpha", "--json"], ["run", "--json"]]);
    assert.match(notes[0].m, /alpha.*ok/);
    assert.equal(notes[0].l, "info");
  } finally { e.done(); }
});

test("sync exit 1: lists failed projects with JSON error, level error", async () => {
  const run = { code: 1, stdout: { contract: 1, ok: false, results: [{ target: "personal", project: "alpha", ok: false, imported: 0, updated: 0, skipped: 0, remirrored: false, pending_remirror: true, error: "engram sync exited 1: boom" }] } };
  const e = env({ run });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("sync", ctx("/x/alpha"));
    assert.equal(notes[0].l, "error");
    assert.match(notes[0].m, /alpha/);
    assert.match(notes[0].m, /engram sync exited 1: boom/);
    assert.match(notes[0].m, /pending/);
  } finally { e.done(); }
});

test("exit codes 2 and 3 map to distinct messages; stderr never shown", async () => {
  const e = env({
    add: { code: 3, stdout: { contract: 1, ok: false, error: "project already belongs to target personal" } },
    remove: { code: 2, stdout: "" },
  });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add client-b", ctx("/x/gamma"));
    assert.equal(notes[0].l, "error");
    assert.match(notes[0].m, /refus/i);
    assert.match(notes[0].m, /project already belongs to target personal/);
    await cmd.handler("remove", ctx("/x/gamma"));
    assert.equal(notes[1].l, "error");
    assert.match(notes[1].m, /usage or configuration/i);
    for (const n of notes) assert.doesNotMatch(n.m, /SECRET-STDERR/);
  } finally { e.done(); }
});

const NOT_INSTALLED_TEXT = "engram-bridge not installed (put it on PATH or set ENGRAM_BRIDGE_BIN). Install: uv tool install engram-bridge (or pipx install engram-bridge; latest from main: uv tool install git+https://github.com/manelrv/engram-bridge), then run `engram-bridge setup`";
const badBin = (p) => `ENGRAM_BRIDGE_BIN does not point to an executable file: ${p}. Unset it to use engram-bridge from PATH, or fix the path.`;

// Run `fn` with ENGRAM_BRIDGE_BIN = value (undefined = unset) and an empty PATH, so nothing resolves.
async function withBin(value, fn) {
  const saved = { bin: process.env.ENGRAM_BRIDGE_BIN, path: process.env.PATH };
  const empty = mkdtempSync(join(tmpdir(), "engram-route-path-"));
  if (value === undefined) delete process.env.ENGRAM_BRIDGE_BIN; else process.env.ENGRAM_BRIDGE_BIN = value;
  process.env.PATH = empty;
  try { await fn(); } finally {
    if (saved.bin === undefined) delete process.env.ENGRAM_BRIDGE_BIN; else process.env.ENGRAM_BRIDGE_BIN = saved.bin;
    process.env.PATH = saved.path;
    rmSync(empty, { recursive: true });
  }
}

test("engine missing, ENGRAM_BRIDGE_BIN set to a missing file: names the variable and the path", async () => {
  await withBin("/nonexistent/engram-bridge", async () => {
    const { cmd, notes, ctx } = load();
    await cmd.handler("", ctx());
    assert.deepEqual(notes, [{ l: "error", m: badBin("/nonexistent/engram-bridge") }]);
  });
});

test("ENGRAM_BRIDGE_BIN pointing to a non-executable file or a directory is reported as missing", async () => {
  const dir = mkdtempSync(join(tmpdir(), "engram-route-nx-"));
  const plain = join(dir, "plain");
  writeFileSync(plain, "x");
  chmodSync(plain, 0o644);
  try {
    for (const p of [plain, dir]) {
      await withBin(p, async () => {
        const { cmd, notes, ctx } = load();
        await cmd.handler("", ctx());
        assert.deepEqual(notes, [{ l: "error", m: badBin(p) }]);
      });
    }
  } finally { rmSync(dir, { recursive: true }); }
});

test("ENGRAM_BRIDGE_BIN path is cleaned and bounded in the notice", async () => {
  const p = `/nonexistent/${"a".repeat(400)}\nb`;
  await withBin(p, async () => {
    const { cmd, notes, ctx } = load();
    await cmd.handler("", ctx());
    const shown = notes[0].m.slice("ENGRAM_BRIDGE_BIN does not point to an executable file: ".length, -" Unset it to use engram-bridge from PATH, or fix the path.".length - 1);
    assert.equal(shown, p.replace(/\n/g, " ").slice(0, 300));
    assert.ok(!notes[0].m.includes("\n"));
  });
});

test("engine missing, ENGRAM_BRIDGE_BIN unset or empty: the generic not-installed text", async () => {
  for (const v of [undefined, ""]) {
    await withBin(v, async () => {
      const { cmd, notes, ctx } = load();
      await cmd.handler("", ctx());
      assert.deepEqual(notes, [{ l: "error", m: NOT_INSTALLED_TEXT }]);
    });
  }
});

test("flags must belong to the subcommand and cannot be repeated", async () => {
  const e = env({});
  try {
    const { cmd, notes, ctx } = load();
    const args = ["--all", "add personal --all", "remove --all", "sync --all --all",
      "add personal --project alpha --project beta"];
    for (const arg of args) await cmd.handler(arg, ctx());
    assert.deepEqual(e.allCalls(), []);
    assert.deepEqual(notes.map(({ l }) => l), args.map(() => "error"));
    for (const { m } of notes) assert.match(m, /Usage:/);
  } finally { e.done(); }
});

test("an unsupported project contract never dispatches a mutation", async () => {
  for (const contract of [99, "1", undefined]) {
    const e = env({ project: { stdout: { contract, project: "alpha", target: "personal" } } });
    try {
      const { cmd, notes, ctx } = load();
      for (const arg of ["add personal", "remove", "sync"]) await cmd.handler(arg, ctx());
      assert.deepEqual(e.allCalls(), Array.from({ length: 3 }, () => ["project", "--cwd", "/home/u/work/alpha", "--json"]));
      assert.deepEqual(notes.map(({ l }) => l), ["error", "error", "error"]);
      for (const { m } of notes) assert.match(m, /unsupported JSON contract/);
    } finally { e.done(); }
  }
});

test("project exit 2 keeps the --project hint without trusting incompatible JSON", async () => {
  const e = env({ project: { code: 2, stdout: { contract: 99, error: "untrusted detail" } } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add personal", ctx());
    assert.deepEqual(e.allCalls(), [["project", "--cwd", "/home/u/work/alpha", "--json"]]);
    assert.deepEqual(notes, [{ l: "error", m: "Engram cannot resolve a project for this directory. Use --project <name>." }]);
  } finally { e.done(); }
});

test("exit 0 without a verifiable reply never confirms a mutation", async () => {
  for (const stdout of ["", "not json", { ok: true }]) {
    const e = env({ add: { stdout }, remove: { stdout } });
    try {
      const { cmd, notes, ctx } = load();
      await cmd.handler("add personal --project alpha", ctx());
      await cmd.handler("remove --project alpha", ctx());
      assert.deepEqual(e.allCalls(), [["add", "alpha", "--target", "personal", "--json"], ["remove", "alpha", "--json"]]);
      assert.deepEqual(notes.map(({ l }) => l), ["error", "error"]);
      for (const { m } of notes) assert.match(m, /no verifiable result/);
    } finally { e.done(); }
  }
});

test("a mutation is confirmed only by exit 0 and ok === true", async () => {
  for (const stdout of [{ contract: 1 }, { contract: 1, ok: false }, { contract: 1, ok: "true" }]) {
    const e = env({ add: { stdout }, remove: { stdout } });
    try {
      const { cmd, notes, ctx } = load();
      await cmd.handler("add personal --project alpha", ctx());
      await cmd.handler("remove --project alpha", ctx());
      assert.deepEqual(notes.map(({ l }) => l), ["error", "error"]);
      for (const { m } of notes) assert.match(m, /no verifiable result/);
    } finally { e.done(); }
  }
  const e = env({ add: { stdout: { contract: 1, ok: true } } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add personal --project alpha", ctx());
    assert.equal(notes[0].l, "info");
  } finally { e.done(); }
});

test("list and status replies whose targets is not an array are an error notice, never a throw", async () => {
  for (const bad of [{}, "x", null, 3]) {
    for (const which of ["list", "status"]) {
      const e = env({ [which]: { stdout: { contract: 1, targets: bad } } });
      try {
        const { cmd, notes, ctx } = load();
        await cmd.handler("", ctx());
        assert.equal(notes.length, 1);
        assert.equal(notes[0].l, "error");
        assert.match(notes[0].m, new RegExp(`${which} returned an unexpected result`));
      } finally { e.done(); }
    }
  }
});

test("nested v1 data is validated: one error notice, never a throw, never 'source only'", async () => {
  const bad = [
    [{ list: { stdout: { contract: 1, targets: [{ name: 23, projects: ["alpha"] }] } } }, "list"],
    [{ list: { stdout: { contract: 1, targets: [{ name: "personal", projects: {} }] } } }, "list"],
    [{ list: { stdout: { contract: 1, targets: [{ name: "personal", projects: ["bad name"] }] } } }, "list"],
    [{ status: { stdout: { contract: 1, targets: [{ name: "personal", projects: [{ name: 5 }] }] } } }, "status"],
    [{ status: { stdout: { contract: 1, targets: [null] } } }, "status"],
  ];
  for (const [spec, what] of bad) {
    const e = env(spec);
    try {
      const { cmd, notes, ctx } = load();
      await cmd.handler("", ctx());
      assert.equal(notes.length, 1);
      assert.equal(notes[0].l, "error");
      assert.match(notes[0].m, new RegExp(`${what} returned an unexpected result`));
      assert.doesNotMatch(notes[0].m, /source only/);
    } finally { e.done(); }
  }
  for (const results of [[null], ["x"], [{ target: 1, project: "a", ok: true }], [{ target: "personal", project: {}, ok: true }]]) {
    const e = env({ run: { stdout: { contract: 1, ok: true, results } } });
    try {
      const { cmd, notes, ctx } = load();
      await cmd.handler("sync --project alpha", ctx());
      assert.equal(notes.length, 1);
      assert.equal(notes[0].l, "error");
      assert.match(notes[0].m, /sync returned an unexpected result/);
    } finally { e.done(); }
  }
});

test("unverified replies keep the exit-code meaning without showing their text", async () => {
  const e = env({ add: { code: 3, stdout: { contract: 99, error: "untrusted detail" } } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add personal --project alpha", ctx());
    assert.deepEqual(notes, [{ l: "error", m: "engram-bridge refused add (a safety check stopped it before the next write) (unsupported JSON contract, expected v1; result not verified)" }]);
  } finally { e.done(); }
});

test("unsupported contracts are not rendered as trusted data or mutation success", async () => {
  const incompatible = { contract: 99, ok: true, targets: LIST.targets };
  const e = env({ list: { stdout: incompatible }, add: { stdout: incompatible } });
  try {
    const { cmd, notes, ctx } = load();
    assert.equal(await cmd.getArgumentCompletions("add "), null);
    await cmd.handler("--project alpha", ctx());
    await cmd.handler("add personal --project alpha", ctx());
    assert.deepEqual(e.allCalls().map(([verb]) => verb).sort(), ["add", "list", "list", "status"]);
    assert.deepEqual(notes.map(({ l }) => l), ["error", "error"]);
    for (const { m } of notes) assert.match(m, /unsupported JSON contract/);
  } finally { e.done(); }
});

test("unknown subcommand -> usage, no engine call", async () => {
  const e = env({});
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("frobnicate", ctx());
    assert.deepEqual(e.calls(), []);
    assert.match(notes[0].m, /Usage/);
  } finally { e.done(); }
});

test("weird project names: never reach the engine, no shell side effects", async () => {
  const e = env({ add: { stdout: { contract: 1, ok: true } }, remove: { stdout: { contract: 1, ok: true } } });
  const marker = join(e.dir, "pwned");
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler(`add personal --project x;touch${"$"}{IFS}${marker}`, ctx());
    await cmd.handler("remove --project --target", ctx());
    await cmd.handler("remove", ctx("/x/my proj;touch pwned"));
    await cmd.handler("remove", ctx("/x/$(touch pwned)"));
    assert.deepEqual(e.calls(), []);
    assert.equal(existsSync(marker), false);
    assert.equal(notes.length, 4);
    for (const n of notes) assert.equal(n.l, "error");
  } finally { e.done(); }
});

test("weird target names rejected before spawning", async () => {
  const e = env({});
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add ;reboot", ctx());
    await cmd.handler("add -x", ctx());
    assert.deepEqual(e.calls(), []);
    assert.equal(notes.length, 2);
  } finally { e.done(); }
});

test("completions: subcommands, then targets from list --json", async () => {
  const e = env({});
  try {
    const { cmd } = load();
    assert.deepEqual((await cmd.getArgumentCompletions("")).map((i) => i.value), ["add", "remove", "sync", "tui", "setup"]);
    assert.deepEqual((await cmd.getArgumentCompletions("sy")).map((i) => i.value), ["sync"]);
    assert.deepEqual((await cmd.getArgumentCompletions("add ")).map((i) => i.value), ["add personal", "add client-b"]);
    assert.deepEqual((await cmd.getArgumentCompletions("add cl")).map((i) => i.value), ["add client-b"]);
    assert.equal(await cmd.getArgumentCompletions("add zzz"), null);
    assert.equal(await cmd.getArgumentCompletions("remove "), null);
    assert.ok(e.calls().every((c) => c.join(" ") === "list --json"));
  } finally { e.done(); }
});

test("completions: engine missing -> null, no throw", async () => {
  const saved = process.env.ENGRAM_BRIDGE_BIN;
  process.env.ENGRAM_BRIDGE_BIN = "/nonexistent/engram-bridge";
  try {
    const { cmd } = load();
    assert.equal(await cmd.getArgumentCompletions("add "), null);
  } finally { if (saved === undefined) delete process.env.ENGRAM_BRIDGE_BIN; else process.env.ENGRAM_BRIDGE_BIN = saved; }
});

async function startup(spec, expectCalls) {
  const e = env(spec);
  try {
    const { handlers, notes, ctx } = load();
    await handlers.session_start({ reason: "startup" }, ctx());
    await settled();
    return { notes, calls: e.calls() };
  } finally { e.done(); }
}

test("session_start: all ok -> silent; runs status and doctor with --json", async () => {
  const { notes, calls } = await startup({});
  assert.deepEqual(notes, []);
  assert.deepEqual(calls.map((c) => c.join(" ")).sort(), ["doctor --json", "status --json"]);
});

test("session_start: failed last run -> one actionable notice", async () => {
  const bad = { contract: 1, targets: [{ name: "personal", projects: [
    { name: "alpha", last_run: { time: "t", ok: false, imported: 0, updated: 0, skipped: 0, pending_remirror: false, error: "token expired" } },
  ] }] };
  const { notes } = await startup({ status: { code: 0, stdout: bad } });
  assert.equal(notes.length, 1);
  assert.equal(notes[0].l, "warning");
  assert.match(notes[0].m, /alpha/);
  assert.match(notes[0].m, /engram-bridge doctor/);
  assert.match(notes[0].m, /\/engram-route sync/);
});

test("session_start: pending_remirror -> notice", async () => {
  const bad = { contract: 1, targets: [{ name: "p", projects: [
    { name: "alpha", last_run: { time: "t", ok: true, imported: 0, updated: 0, skipped: 0, pending_remirror: true, error: null } },
  ] }] };
  const { notes } = await startup({ status: { stdout: bad } });
  assert.equal(notes.length, 1);
  assert.match(notes[0].m, /alpha/);
});

test("session_start: doctor fail -> one combined notice naming the check", async () => {
  const doc = { contract: 1, ok: false, checks: [
    { id: "target.token", target: "personal", status: "fail", message: "token source keychain:x not found" },
    { id: "schedule.installed", target: null, status: "warn", message: "no schedule" },
  ] };
  const { notes } = await startup({ doctor: { code: 1, stdout: doc } });
  assert.equal(notes.length, 1);
  assert.match(notes[0].m, /target\.token/);
  assert.match(notes[0].m, /personal/);
  assert.doesNotMatch(notes[0].m, /schedule/);
});

test("session_start: engine missing, bad JSON or timeout -> silent, never throws", async () => {
  const saved = process.env.ENGRAM_BRIDGE_BIN;
  process.env.ENGRAM_BRIDGE_BIN = "/nonexistent/engram-bridge";
  try {
    const { handlers, notes, ctx } = load();
    await handlers.session_start({ reason: "startup" }, ctx());
    await settled();
    assert.deepEqual(notes, []);
  } finally { if (saved === undefined) delete process.env.ENGRAM_BRIDGE_BIN; else process.env.ENGRAM_BRIDGE_BIN = saved; }
  const { notes } = await startup({ status: { code: 0, stdout: "not json" }, doctor: { code: 2, stdout: "" } });
  assert.deepEqual(notes, []);
});

test("session_start: handler returns without waiting for the engine (non-blocking)", async () => {
  const e = env({ status: { sleep: 2 }, doctor: { sleep: 2 } });
  process.env.ENGRAM_ROUTE_STARTUP_TIMEOUT_MS = "300";
  try {
    const { handlers, notes, ctx } = load();
    const t0 = Date.now();
    await handlers.session_start({ reason: "startup" }, ctx());
    assert.ok(Date.now() - t0 < 200, "handler must not wait");
    await settled();
    assert.ok(Date.now() - t0 < 1800, "timeout kills the engine");
    assert.deepEqual(notes, []);
  } finally { delete process.env.ENGRAM_ROUTE_STARTUP_TIMEOUT_MS; e.done(); }
});

test("project resolution: engine `project --cwd <cwd> --json` result is used for add/remove/sync", async () => {
  const proj = { stdout: { contract: 1, project: "from-engram", source: "git_root", directory: "/r", target: null } };
  const e = env({ project: proj, add: { stdout: { contract: 1, ok: true } }, remove: { stdout: { contract: 1, ok: true } },
    run: { stdout: { contract: 1, ok: true, results: [{ target: "personal", project: "from-engram", ok: true }] } } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add personal", ctx("/x/dirname"));
    await cmd.handler("remove", ctx("/x/dirname"));
    await cmd.handler("sync", ctx("/x/dirname"));
    assert.deepEqual(e.allCalls().map((c) => c.join(" ")), [
      "project --cwd /x/dirname --json", "add from-engram --target personal --json",
      "project --cwd /x/dirname --json", "remove from-engram --json",
      "project --cwd /x/dirname --json", "run --project from-engram --json"]);
    assert.equal(notes.length, 3);
    for (const n of notes) assert.equal(n.l, "info");
  } finally { e.done(); }
});

test("project resolution: exit 2 tells the user to use --project, nothing mutated", async () => {
  const e = env({ project: { code: 2, stdout: { contract: 1, ok: false, error: "engram could not resolve a project (source: unknown)" } },
    add: { stdout: { contract: 1, ok: true } }, run: { stdout: { contract: 1, ok: true, results: [] } } });
  try {
    const { cmd, notes, ctx } = load();
    for (const a of ["add personal", "remove", "sync"]) await cmd.handler(a, ctx("/tmp/nowhere"));
    assert.equal(notes.length, 3);
    for (const n of notes) { assert.equal(n.l, "error"); assert.match(n.m, /--project <name>/); }
    assert.deepEqual(e.calls(), []);
    await cmd.handler("", ctx("/tmp/nowhere"));
    assert.match(notes[3].m, /--project <name>/);
  } finally { e.done(); }
});

test("project resolution: --project override never calls `project`", async () => {
  const e = env({ add: { stdout: { contract: 1, ok: true } } });
  try {
    const { cmd, ctx } = load();
    await cmd.handler("add personal --project manual", ctx("/x/dirname"));
    await cmd.handler("--project beta", ctx("/x/dirname"));
    assert.equal(e.allCalls().some((c) => c[0] === "project"), false);
  } finally { e.done(); }
});

test("project resolution: status table uses `target` from the project JSON; invalid output rejected", async () => {
  const e = env({ project: { stdout: { contract: 1, project: "alpha", source: "git_root", directory: "/r", target: "client-b" } } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("", ctx("/x/dirname"));
    assert.match(notes[0].m, /project: alpha → client-b/);
  } finally { e.done(); }
  const bad = env({ project: { stdout: { contract: 1, project: "x;reboot", source: "git_root", directory: "/r", target: null } }, add: { stdout: { contract: 1, ok: true } } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add personal", ctx("/x/dirname"));
    assert.equal(notes[0].l, "error");
    assert.deepEqual(bad.calls(), []);
  } finally { bad.done(); }
});

test("root package.json is a valid Pi package manifest", () => {
  const root = new URL("../../../", import.meta.url);
  const pkg = JSON.parse(readFileSync(new URL("package.json", root), "utf8"));
  assert.equal(pkg.name, "engram-route");
  assert.equal(pkg.private, false);
  assert.deepEqual(pkg.keywords, ["pi-package"]);
  assert.equal(pkg.type, "module");
  assert.deepEqual(pkg.pi.extensions, ["./gentle-shell/extensions/engram-route/index.js"]);
  assert.equal(pkg.peerDependencies["@earendil-works/pi-coding-agent"], "*");
  assert.match(pkg.scripts.test, /node --test/);
  assert.ok(Array.isArray(pkg.files) && pkg.files.every((f) => f.startsWith("gentle-shell/")));
  assert.equal(pkg.dependencies, undefined);
  assert.ok(existsSync(new URL(pkg.pi.extensions[0], root)));
});

test("rejects a numeric v1 status timestamp and non-boolean sync outcome", async () => {
  const cases = [
    ["--project alpha", "status", {
      targets: [{ name: "personal", projects: [
        { ...STATUS.targets[0].projects[0], last_run: {
          ...STATUS.targets[0].projects[0].last_run, time: 7,
        } },
      ] }],
    }],
    ["sync --project alpha", "sync", {
      ok: true, results: [{ target: "personal", project: "alpha", ok: 1,
        imported: 1, updated: 0, skipped: 0, remirrored: false,
        pending_remirror: false, error: null }],
    }],
  ];
  for (const [args, what, reply] of cases) {
    const e = env({ [what === "sync" ? "run" : what]: {
      stdout: { contract: 1, ...reply },
    } });
    try {
      const { cmd, notes, ctx } = load();
      await cmd.handler(args, ctx());
      assert.deepEqual(notes, [
        { l: "error", m: `engram-bridge ${what} returned an unexpected result` },
      ]);
    } finally { e.done(); }
  }
});

test("legacy add keeps its notice for an exit-zero non-JSON project reply", async () => {
  const e = env({ project: { code: 0, stdout: "not json" } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add archive", ctx());
    assert.deepEqual(e.allCalls(), [
      ["project", "--cwd", "/home/u/work/alpha", "--json"],
    ]);
    assert.deepEqual(notes, [{
      l: "error",
      m: "engram-bridge project returned an unexpected result. Use --project <name>.",
    }]);
  } finally { e.done(); }
});

test("plain status of a failed last run with an error is byte-identical to the base rendering (no error suffix)", async () => {
  const status = structuredClone(STATUS);
  Object.assign(status.targets[0].projects[0].last_run, { ok: false, pending_remirror: true, error: "fixture safety refusal" });
  const e = env({ status: { stdout: status } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("", ctx());
    await cmd.handler("--project alpha", ctx("/x/gamma"));
    const rows = [
      "TARGET    PROJECT  LAST RUN",
      "personal  * alpha  FAILED 2026-12-02T10:29:10+01:00 (0 new, 1 upd, 11 already present) pending-remirror",
      "personal  beta     never",
    ].join("\n");
    assert.deepEqual(notes.map((n) => n.m), [
      `engram-route — project: alpha → personal\n${rows}`,
      `engram-route — project: alpha → personal\n${rows}`,
    ]);
  } finally { e.done(); }
});

// S14: projects without memories yet (waiting) and the add warning.
const WAITING_RUN = { time: "2026-12-02T10:29:10+01:00", ok: true, imported: 0, updated: 0, skipped: 0, pending_remirror: false, error: null, waiting: true };

test("status shows a waiting project as 'waiting (no memories yet)', not failed or never", async () => {
  const status = structuredClone(STATUS);
  status.targets[0].projects[0].last_run = WAITING_RUN;
  const e = env({ status: { stdout: status } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("", ctx());
    assert.match(notes[0].m, /personal  \* alpha  waiting \(no memories yet\) 2026-12-02T10:29:10\+01:00/);
    assert.doesNotMatch(notes[0].m, /FAILED/);
    assert.equal(notes[0].l, "info");
  } finally { e.done(); }
});

test("sync reports a waiting project and stays a success", async () => {
  const run = { stdout: { contract: 1, ok: true, results: [{ target: "personal", project: "alpha", ok: true, waiting: true, imported: 0, updated: 0, skipped: 0, remirrored: false, pending_remirror: false, error: null }] } };
  const e = env({ run });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("sync", ctx("/x/alpha"));
    assert.deepEqual(notes, [{ l: "info", m: "Sync ok\npersonal/alpha: waiting (no memories yet)" }]);
  } finally { e.done(); }
});

test("session_start: a waiting project is not a problem", async () => {
  const status = structuredClone(STATUS);
  status.targets[0].projects[0].last_run = WAITING_RUN;
  const e = env({ status: { stdout: status } });
  try {
    const { handlers, notes, ctx } = load();
    handlers.session_start({}, ctx());
    await settled();
    assert.deepEqual(notes, []);
  } finally { e.done(); }
});

test("waiting must be a boolean and warning a string, otherwise the reply is rejected", async () => {
  const bad = structuredClone(STATUS);
  bad.targets[0].projects[0].last_run = { ...WAITING_RUN, waiting: "yes" };
  const e = env({
    status: { stdout: bad },
    run: { stdout: { contract: 1, ok: true, results: [{ target: "personal", project: "alpha", ok: true, waiting: 1, imported: 0, updated: 0, skipped: 0, error: null }] } },
    add: { stdout: { contract: 1, ok: true, warning: 7 } },
  });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("--project alpha", ctx());
    await cmd.handler("sync --project alpha", ctx());
    await cmd.handler("add client-b --project gamma", ctx());
    assert.deepEqual(notes.map((n) => [n.l, n.m]), [
      ["error", "engram-bridge status returned an unexpected result"],
      ["error", "engram-bridge sync returned an unexpected result"],
      ["error", "engram-bridge add returned no verifiable result"],
    ]);
  } finally { e.done(); }
});

test("add shows the engine's warning after the confirmation; without one the notice is byte-identical", async () => {
  const warning = "gamma has no memories in the main store yet; engram-bridge will copy it once it has some";
  const e = env({ add: { stdout: { contract: 1, ok: true, warning } } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add client-b --project gamma", ctx());
    assert.deepEqual(notes, [{ l: "info", m: `Project 'gamma' now routes to 'client-b'. Run /engram-route sync to push now.\n${warning}` }]);
  } finally { e.done(); }
  const e2 = env({ add: { stdout: { contract: 1, ok: true } }, run: { stdout: { contract: 1, ok: true, results: [{ target: "personal", project: "alpha", ok: true, imported: 1, updated: 0, skipped: 2, remirrored: false, pending_remirror: false, error: null }] } } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("add client-b --project gamma", ctx());
    await cmd.handler("sync --project alpha", ctx());
    assert.deepEqual(notes, [
      { l: "info", m: "Project 'gamma' now routes to 'client-b'. Run /engram-route sync to push now." },
      { l: "info", m: "Sync ok\npersonal/alpha: ok (1 new, 0 upd, 2 already present)" },
    ]);
  } finally { e2.done(); }
});

// S17.6: projects in no cloud
const UNROUTED_TAIL = "route with /engram-route add <target>, or keep local with 'engram-bridge keep-local <project>'";
const withUnrouted = (unrouted) => ({ ...structuredClone(STATUS), unrouted });
const FOOTER = "\nRun /engram-route sync, or 'engram-bridge doctor' for details.";

test("session_start: unrouted alone triggers the notice with exact text (many)", async () => {
  const { notes } = await startup({ status: { stdout: withUnrouted(["a", "b"]) } });
  assert.deepEqual(notes, [{ l: "warning", m: `engram-route: 1 problem(s)\n2 projects in no cloud: a, b — ${UNROUTED_TAIL}${FOOTER}` }]);
});

test("session_start: unrouted singular for one project", async () => {
  const { notes } = await startup({ status: { stdout: withUnrouted(["solo"]) } });
  assert.equal(notes[0].m, `engram-route: 1 problem(s)\n1 project in no cloud: solo — ${UNROUTED_TAIL}${FOOTER}`);
});

test("session_start: exactly 3 unrouted names have no ellipsis", async () => {
  const { notes } = await startup({ status: { stdout: withUnrouted(["a", "b", "c"]) } });
  assert.equal(notes[0].m, `engram-route: 1 problem(s)\n3 projects in no cloud: a, b, c — ${UNROUTED_TAIL}${FOOTER}`);
});

test("session_start: more than 3 unrouted names are truncated with an ellipsis", async () => {
  const { notes } = await startup({ status: { stdout: withUnrouted(["a", "b", "c", "d", "e"]) } });
  assert.equal(notes[0].m, `engram-route: 1 problem(s)\n5 projects in no cloud: a, b, c, … — ${UNROUTED_TAIL}${FOOTER}`);
});

test("session_start: exactly 3 unrouted names have no ellipsis", async () => {
  const { notes } = await startup({ status: { stdout: withUnrouted(["a", "b", "c"]) } });
  assert.equal(notes[0].m, `engram-route: 1 problem(s)\n3 projects in no cloud: a, b, c — ${UNROUTED_TAIL}${FOOTER}`);
});

test("session_start: unrouted joins other problems", async () => {
  const bad = withUnrouted(["z"]);
  bad.targets[0].projects[0].last_run = { time: "t", ok: false, imported: 0, updated: 0, skipped: 0, pending_remirror: false, error: "boom" };
  const { notes } = await startup({ status: { stdout: bad } });
  assert.equal(notes[0].m, `engram-route: 2 problem(s)\npersonal/alpha: last sync failed (boom)\n1 project in no cloud: z — ${UNROUTED_TAIL}${FOOTER}`);
});

test("session_start: empty, absent or invalid unrouted adds no line", async () => {
  for (const u of [[], undefined, "a", null, {}, ["ok", 3], ["bad name"], ["-x"]]) {
    const { notes } = await startup({ status: { stdout: u === undefined ? STATUS : withUnrouted(u) } });
    assert.deepEqual(notes, [], JSON.stringify(u));
  }
});

test("session_start: invalid unrouted leaves existing problems unchanged", async () => {
  const bad = withUnrouted(["bad name"]);
  bad.targets[0].projects[0].last_run = { time: "t", ok: true, imported: 0, updated: 0, skipped: 0, pending_remirror: true, error: null };
  const { notes } = await startup({ status: { stdout: bad } });
  assert.equal(notes[0].m, `engram-route: 1 problem(s)\npersonal/alpha: remirror pending${FOOTER}`);
});

test("session_start: preserves the entire valid unrouted project name", async () => {
  const name = "customer-support-integration-regression-tests";
  const { notes } = await startup({ status: { stdout: withUnrouted([name]) } });
  assert.deepEqual(notes, [{
    l: "warning",
    m: `engram-route: 1 problem(s)\n1 project in no cloud: ${name} — ${UNROUTED_TAIL}${FOOTER}`,
  }]);
});

// S15.6: pull-back marker and pulled counts; failed always wins over waiting.
const PULL_LIST = { contract: 1, targets: [
  { name: "personal", server: "https://x", pull: true, projects: ["alpha", "beta"] },
  { name: "client-b", server: "https://y", pull: false, projects: [] },
] };
const withPull = (pull) => {
  const s = structuredClone(STATUS);
  s.targets[0].projects[0].last_run.pull = pull;
  return s;
};

test("status marks a pull target and shows the pulled counts of last_run.pull", async () => {
  const e = env({ list: { stdout: PULL_LIST }, status: { stdout: withPull({ imported: 2, updated: 1, skipped: 5 }) } });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("", ctx());
    assert.match(notes[0].m, /personal \[pull\]  \* alpha  ok 2026-12-02T10:29:10\+01:00 \(0 new, 1 upd, 11 already present\) \[pulled 2 new, 1 upd, 5 already present\]/);
    assert.match(notes[0].m, /personal \[pull\]  beta\s+never/);
    assert.equal(notes[0].l, "info");
  } finally { e.done(); }
});

test("status without pull fields (older engine) is unchanged; invalid pull values are ignored", async () => {
  const e = env({});
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("", ctx());
    assert.doesNotMatch(notes[0].m, /pull/);
  } finally { e.done(); }
  for (const bad of [{ imported: -1, updated: 0, skipped: 0 }, { imported: 1.5, updated: 0, skipped: 0 }, { imported: "2", updated: 0, skipped: 0 }, { imported: 1, updated: 0 }, [1, 2, 3], "x", 7]) {
    const list = structuredClone(PULL_LIST); list.targets[1].pull = "yes";
    const e2 = env({ list: { stdout: list }, status: { stdout: withPull(bad) } });
    try {
      const { cmd, notes, ctx } = load();
      await cmd.handler("", ctx());
      assert.equal(notes[0].l, "info");
      assert.doesNotMatch(notes[0].m, /pulled/);
      assert.match(notes[0].m, /personal \[pull\]  \* alpha  ok /);
    } finally { e2.done(); }
  }
});

test("sync result lines show pulled counts; waiting keeps its text plus the counts", async () => {
  const base = { target: "personal", ok: true, imported: 0, updated: 0, skipped: 0, remirrored: false, pending_remirror: false, error: null };
  const run = { stdout: { contract: 1, ok: true, results: [
    { ...base, project: "alpha", imported: 3, pull: { imported: 2, updated: 1, skipped: 4 } },
    { ...base, project: "beta", waiting: true, pull: { imported: 5, updated: 0, skipped: 0 } },
    { ...base, project: "gamma", pull: { imported: -1, updated: 0, skipped: 0 } },
  ] } };
  const e = env({ run });
  try {
    const { cmd, notes, ctx } = load();
    await cmd.handler("sync --all", ctx());
    assert.deepEqual(notes, [{ l: "info", m: "Sync ok\npersonal/alpha: ok (3 new, 0 upd, 0 already present), pulled 2 new, 1 upd, 4 already present\npersonal/beta: waiting (no memories yet); pulled 5 new, 0 upd, 0 already present\npersonal/gamma: ok (0 new, 0 upd, 0 already present)" }]);
  } finally { e.done(); }
});

test("ok:false with waiting:true is FAILED in status, sync and the session notice", async () => {
  const status = structuredClone(STATUS);
  status.targets[0].projects[0].last_run = { ...WAITING_RUN, ok: false, error: "pull: boom" };
  const e = env({ status: { stdout: status }, run: { code: 1, stdout: { contract: 1, ok: false, results: [{ target: "personal", project: "alpha", ok: false, waiting: true, imported: 0, updated: 0, skipped: 0, pending_remirror: false, error: "pull: boom" }] } } });
  try {
    const { cmd, notes, ctx, handlers } = load();
    await cmd.handler("", ctx());
    assert.match(notes[0].m, /personal  \* alpha  FAILED 2026-12-02T10:29:10\+01:00 \(0 new, 0 upd, 0 already present\)/);
    assert.doesNotMatch(notes[0].m, /waiting/);
    await cmd.handler("sync", ctx());
    assert.deepEqual(notes[1], { l: "error", m: "Sync finished with failures\npersonal/alpha: FAILED — pull: boom" });
    handlers.session_start({}, ctx());
    await settled();
    assert.equal(notes[2].l, "warning");
    assert.match(notes[2].m, /personal\/alpha: last sync failed \(pull: boom\)/);
  } finally { e.done(); }
});
