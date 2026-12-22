import { homedir } from "node:os";
import { delimiter, join } from "node:path";
import { runProcess } from "./runtime/process.js";

const MARK = "__FIREKEEP_PATH__";

export interface UserPathOptions {
  readonly platform?: NodeJS.Platform;
  readonly env?: NodeJS.ProcessEnv;
  readonly home?: string;
  /** Prints the login shell's PATH; injectable for tests. */
  readonly readShell?: (shell: string) => Promise<string>;
}

/**
 * An app opened from Finder or the Dock gets launchd's PATH (`/usr/bin:/bin:/usr/sbin:/sbin`), not the
 * user's, so agents installed with Homebrew, npm or nvm look uninstalled. This returns the PATH the user's
 * own login shell has. Started from a terminal (SHLVL is set), the inherited PATH is already right.
 */
export async function resolveUserPath(options: UserPathOptions = {}): Promise<string> {
  const env = options.env ?? process.env;
  const inherited = env.PATH ?? "";
  if ((options.platform ?? process.platform) === "win32" || env.SHLVL) return inherited;
  const home = options.home ?? homedir();
  let shellPath = "";
  try {
    const output = await (options.readShell ?? readLoginShell)(env.SHELL || "/bin/zsh");
    // Shell startup files may print anything; only the text between the marks is the PATH.
    shellPath = output.split(MARK)[1]?.trim() ?? "";
  } catch { /* A broken or slow shell profile must not stop Studio; the usual locations below still apply. */ }
  const usual = [join(home, ".firekeep", "shims"), join(home, ".local", "bin"), "/opt/homebrew/bin", "/usr/local/bin"];
  return [...new Set([...shellPath.split(delimiter), ...inherited.split(delimiter), ...usual].filter(Boolean))].join(delimiter);
}

async function readLoginShell(shell: string): Promise<string> {
  // `env` rather than "$PATH": fish expands $PATH as a space-separated list.
  const result = await runProcess(shell, ["-ilc", `echo ${MARK}; /usr/bin/env | /usr/bin/sed -n 's/^PATH=//p'; echo ${MARK}`], { timeoutMs: 4_000, killTree: true });
  return result.stdout;
}
