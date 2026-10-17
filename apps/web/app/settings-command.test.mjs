import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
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
  const commands = settingsCommands("/custom/data");
  for (const command of Object.values(commands)) assert.match(command, /stop &&/);
  assert.match(commands.reset, /QUANTLAB_DATA_DIR='\/custom\/data'/);
});

test("failed restore does not start the destination", () => {
  const home = mkdtempSync(join(tmpdir(), "quantlab-settings-command-"));
  try {
    const cli = join(home, "Library/Application Support/QuantLab/app/scripts/quantlab");
    mkdirSync(join(home, "Library/Application Support/QuantLab/app/scripts"), { recursive: true });
    writeFileSync(
      cli,
      [
        "#!/bin/sh",
        'printf "%s:%s\\n" "$1" "${QUANTLAB_DATA_DIR-<unset>}" >> "$HOME/calls"',
        '[ "$1" != restore ] || exit 42',
        "",
      ].join("\n"),
    );
    chmodSync(cli, 0o755);

    assert.throws(
      () => execFileSync("/bin/sh", ["-c", settingsCommands("/custom/data").restore], {
        env: { ...process.env, HOME: home },
        encoding: "utf8",
      }),
      (error) => error.status === 42,
    );
    assert.deepEqual(readFileSync(join(home, "calls"), "utf8").trim().split("\n"), [
      "stop:/custom/data",
      "restore:/custom/data",
    ]);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});
