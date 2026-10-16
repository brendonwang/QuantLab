import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import test from "node:test";
import { settingsCommands, shellQuote } from "./settings-command.ts";

test("shellQuote preserves paths with spaces, quotes, and shell syntax", () => {
  const path = "/Users/Paul's files/$private; data";
  const quoted = shellQuote(path);
  assert.equal(quoted, "'/Users/Paul'\\''s files/$private; data'");
  assert.equal(execFileSync("/bin/sh", ["-c", `printf %s ${quoted}`], { encoding: "utf8" }), path);
});

test("settings commands stay unavailable until a nonempty active data directory is known", () => {
  assert.equal(settingsCommands(), null);
  assert.equal(settingsCommands(""), null);
  assert.match(settingsCommands("/custom/data").reset, /QUANTLAB_DATA_DIR='\/custom\/data'/);
});
