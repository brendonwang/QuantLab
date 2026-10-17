import assert from "node:assert/strict";
import { execFileSync } from "node:child_process";
import { chmodSync, mkdtempSync, mkdirSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import test from "node:test";
import { settingsCommands, shellQuote } from "./settings-command.ts";

function installCli(home, { status = "running", failBackup = false, failStart = false } = {}) {
  const cli = join(home, "Library/Application Support/QuantLab/app/scripts/quantlab");
  mkdirSync(join(home, "Library/Application Support/QuantLab/app/scripts"), { recursive: true });
  writeFileSync(
    cli,
    [
      "#!/bin/sh",
      'printf "%s:%s\\n" "$1" "${QUANTLAB_DATA_DIR-<unset>}" >> "$HOME/calls"',
      'case "$1" in',
      `  backup-state) printf '%s\\n' '${status}'; ${status === "running" ? "exit 0" : status === "stopped" ? "exit 1" : "exit 2"} ;;`,
      '  stop) exit 0 ;;',
      `  backup) ${failBackup ? "exit 42" : "exit 0"} ;;`,
      `  start) ${failStart ? "exit 43" : "exit 0"} ;;`,
      '  restore) exit 42 ;;',
      "esac",
      "",
    ].join("\n"),
  );
  chmodSync(cli, 0o755);
  return { env: { ...process.env, HOME: home }, calls: join(home, "calls") };
}

function runBackup(env) {
  return execFileSync("/bin/sh", ["-c", settingsCommands("/custom/data").backup], { env, encoding: "utf8" });
}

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
  assert.match(commands.restore, /stop &&/);
  assert.match(commands.reset, /stop &&/);
  assert.match(commands.backup, /backup-state/);
  assert.match(commands.reset, /QUANTLAB_DATA_DIR='\/custom\/data'/);
});

test("backup restarts a previously running service", () => {
  const home = mkdtempSync(join(tmpdir(), "quantlab-settings-command-"));
  try {
    const fixture = installCli(home, { status: "running" });
    runBackup(fixture.env);
    assert.deepEqual(readFileSync(fixture.calls, "utf8").trim().split("\n"), [
      "backup-state:/custom/data", "stop:/custom/data", "backup:/custom/data", "start:/custom/data",
    ]);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});

test("backup leaves an originally stopped service stopped", () => {
  const home = mkdtempSync(join(tmpdir(), "quantlab-settings-command-"));
  try {
    const fixture = installCli(home, { status: "stopped" });
    runBackup(fixture.env);
    assert.deepEqual(readFileSync(fixture.calls, "utf8").trim().split("\n"), [
      "backup-state:/custom/data", "backup:/custom/data",
    ]);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});

test("backup failure still restarts a previously running service", () => {
  const home = mkdtempSync(join(tmpdir(), "quantlab-settings-command-"));
  try {
    const fixture = installCli(home, { status: "running", failBackup: true });
    assert.throws(() => runBackup(fixture.env), error => error.status === 42);
    assert.deepEqual(readFileSync(fixture.calls, "utf8").trim().split("\n"), [
      "backup-state:/custom/data", "stop:/custom/data", "backup:/custom/data", "start:/custom/data",
    ]);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});

test("ambiguous service status fails closed before backup", () => {
  const home = mkdtempSync(join(tmpdir(), "quantlab-settings-command-"));
  try {
    const fixture = installCli(home, { status: "unknown" });
    assert.throws(() => runBackup(fixture.env), error => {
      assert.equal(error.status, 1);
      assert.match(error.stderr.toString(), /backup was not started/);
      return true;
    });
    assert.deepEqual(readFileSync(fixture.calls, "utf8").trim().split("\n"), ["backup-state:/custom/data"]);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
});

test("restart failure is reported after a successful backup", () => {
  const home = mkdtempSync(join(tmpdir(), "quantlab-settings-command-"));
  try {
    const fixture = installCli(home, { status: "running", failStart: true });
    assert.throws(() => runBackup(fixture.env), error => {
      assert.equal(error.status, 43);
      assert.match(error.stderr.toString(), /Backup succeeded, but restarting QuantLab failed/);
      return true;
    });
    assert.deepEqual(readFileSync(fixture.calls, "utf8").trim().split("\n"), [
      "backup-state:/custom/data", "stop:/custom/data", "backup:/custom/data", "start:/custom/data",
    ]);
  } finally {
    rmSync(home, { recursive: true, force: true });
  }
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
