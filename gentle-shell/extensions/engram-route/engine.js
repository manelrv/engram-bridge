// Thin wrapper around the engram-bridge CLI. Consumes only docs/CONTRACT.md:
// argv (never a shell), --json on stdout, exit codes 0/1/2/3.
import { execFile } from "node:child_process";
import { accessSync, statSync, constants } from "node:fs";

export const SUPPORTED_CONTRACT = 1;
export const PROJECT_RE = /^[A-Za-z0-9][A-Za-z0-9._-]*$/;
export const TARGET_RE = /^[a-z0-9][a-z0-9_-]{0,31}$/;

export function engineBin() {
  return process.env.ENGRAM_BRIDGE_BIN || "engram-bridge";
}

/**
 * The ENGRAM_BRIDGE_BIN value when it is set (non-empty) but is not an existing executable file, else null.
 * Unset or empty means "use engram-bridge from PATH", which is not a configuration error.
 */
export function badBinPath() {
  const p = process.env.ENGRAM_BRIDGE_BIN;
  if (!p) return null;
  try {
    if (statSync(p).isFile()) { accessSync(p, constants.X_OK); return null; }
  } catch { /* missing or not executable */ }
  return p;
}

/**
 * Run the engine. Never rejects.
 * @returns {Promise<{missing:boolean, timedOut:boolean, code:number|null, json:any, unsupportedContract:boolean}>}
 * `json` is the parsed contract v1 document or null. stderr is deliberately dropped.
 * `input`, when given, is written to the engine's stdin (never argv) and stdin is closed.
 */
export function runEngine(args, timeoutMs, input) {
  return new Promise((resolve) => {
    const child = execFile(engineBin(), args, { timeout: timeoutMs, maxBuffer: 4 * 1024 * 1024, windowsHide: true }, (err, stdout) => {
      let json = null;
      let unsupportedContract = false;
      try {
        const doc = JSON.parse(stdout);
        if (doc?.contract === SUPPORTED_CONTRACT) json = doc;
        else unsupportedContract = true;
      } catch { /* not JSON */ }
      const missing = !!err && (err.code === "ENOENT" || err.code === "EACCES");
      const timedOut = !!err && err.killed === true;
      const code = !err ? 0 : typeof err.code === "number" ? err.code : null;
      resolve({ missing, timedOut, code, json, unsupportedContract });
    });
    if (input !== undefined) {
      child.stdin.on("error", () => {}); // engine exited before reading (e.g. missing binary)
      child.stdin.end(input);
    }
  });
}
