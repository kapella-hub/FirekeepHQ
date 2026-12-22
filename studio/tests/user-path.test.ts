import { describe, expect, it, vi } from "vitest";
import { terminalScript } from "../src/main/runtime/launch-login.js";
import { launchDetached } from "../src/main/runtime/launch-login.js";
import { resolveUserPath } from "../src/main/user-path.js";

const finder = { PATH: "/usr/bin:/bin", SHELL: "/bin/zsh" };

describe.skipIf(process.platform === "win32")("the PATH agents are found on", () => {
  it("takes the login shell's PATH when opened from Finder, ignoring profile noise", async () => {
    const readShell = vi.fn(async () => "welcome!\n__FIREKEEP_PATH__\n/Users/a/.nvm/bin:/usr/bin\n__FIREKEEP_PATH__\nbye");
    const path = (await resolveUserPath({ platform: "darwin", env: finder, home: "/Users/a", readShell })).split(":");
    expect(readShell).toHaveBeenCalledWith("/bin/zsh");
    expect(path.slice(0, 3)).toEqual(["/Users/a/.nvm/bin", "/usr/bin", "/bin"]);
    expect(new Set(path).size).toBe(path.length);
  });

  it("falls back to the usual install locations when the shell fails", async () => {
    const path = await resolveUserPath({ platform: "darwin", env: finder, home: "/Users/a", readShell: async () => { throw new Error("broken profile"); } });
    expect(path.split(":")).toEqual(["/usr/bin", "/bin", "/Users/a/.firekeep/shims", "/Users/a/.local/bin", "/opt/homebrew/bin", "/usr/local/bin"]);
  });

  it("leaves a terminal-started or Windows PATH alone", async () => {
    const readShell = vi.fn(async () => "");
    expect(await resolveUserPath({ platform: "darwin", env: { ...finder, SHLVL: "1" }, readShell })).toBe(finder.PATH);
    expect(await resolveUserPath({ platform: "win32", env: finder, readShell })).toBe(finder.PATH);
    expect(readShell).not.toHaveBeenCalled();
  });
});

describe("provider sign-in", () => {
  it("rejects with a readable reason when the agent is not installed", async () => {
    await expect(launchDetached("firekeep-studio-missing-9c1", ["login"])).rejects.toThrow(/not installed, or is not on your PATH/);
  });
  it("quotes the PATH in the Terminal script", () => {
    expect(terminalScript("opencode auth login", "/a b:/c'd")).toContain(`export PATH='/a b:/c'\\''d'\n`);
  });
});
