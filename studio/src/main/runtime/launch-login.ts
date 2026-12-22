import { spawn } from "node:child_process";
import { mkdtemp, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join } from "node:path";

/** Starts a provider's own sign-in detached. Rejects when the executable cannot start, so the Connect dialog can say why. */
export async function launchDetached(command: string, args: readonly string[], options: { readonly windowsHide?: boolean } = {}): Promise<void> {
  const child = spawn(command, [...args], { detached: true, stdio: "ignore", windowsHide: options.windowsHide ?? true });
  await new Promise<void>((resolve, reject) => {
    child.once("error", (error: NodeJS.ErrnoException) => reject(error.code === "ENOENT" ? new Error(`${command} is not installed, or is not on your PATH`) : error));
    child.once("spawn", resolve);
  });
  child.unref();
}

/** Starts an interactive, prompt-driven sign-in in a terminal window the user can type into. */
export async function launchInTerminal(command: string, args: readonly string[]): Promise<void> {
  if (process.platform === "win32") return launchDetached(command, args, { windowsHide: false });
  const line = [command, ...args].map(shellQuote).join(" ");
  if (process.platform !== "darwin") throw new Error(`Run this in a terminal to sign in: ${line}`);
  // A detached child has no terminal on macOS. Opening a .command file starts Terminal without needing Automation permission.
  const script = join(await mkdtemp(join(tmpdir(), "firekeep-studio-login-")), "sign-in.command");
  await writeFile(script, terminalScript(line, process.env.PATH ?? ""), { mode: 0o700 });
  await launchDetached("/usr/bin/open", ["-a", "Terminal", script]);
}

/** The script removes itself first, so nothing is left behind once Terminal has started it. */
export function terminalScript(line: string, path: string): string {
  return `#!/bin/sh\nrm -f "$0"; rmdir "$(dirname "$0")" 2>/dev/null\nexport PATH=${shellQuote(path)}\ncd "$HOME"\nclear\n${line}\n`;
}

function shellQuote(value: string): string { return /^[\w@%+=:,./-]+$/.test(value) ? value : `'${value.replaceAll("'", `'\\''`)}'`; }
