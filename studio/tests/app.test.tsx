// @vitest-environment jsdom

import "@testing-library/jest-dom/vitest";
import React from "react";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { MissionSnapshot } from "../src/core/mission.js";
import type { StudioSnapshot } from "../src/core/studio-service.js";
import type { StudioSessionSummary } from "../src/core/session-store.js";
import type { RuntimeDescriptor, RuntimeEvent, RuntimeModel } from "../src/core/runtime.js";
import { App } from "../src/renderer/src/App.js";
import { isMacPlatform } from "../src/renderer/src/util.js";
import type { StudioAction, StudioActionResult, StudioBridge, StudioPushEvent, StudioUpdateState } from "../src/shared/ipc.js";
import type { DecisionBoardDocument } from "../src/shared/decision-board.js";
import type { KeepHighlights, KeepItem, KeepStatus } from "../src/shared/keep.js";

const runtimes: RuntimeDescriptor[] = [
  { id: "alpha", displayName: "Alpha", description: "Test agent", transport: "test-rpc", capabilities: ["chat", "review", "models", "reasoning", "tools", "firekeep-memory", "firekeep-hooks"], loginMethods: ["browser"], accent: "#ff7a2f" },
  { id: "beta", displayName: "Beta", description: "Test reviewer", transport: "test-acp", capabilities: ["chat", "review"], loginMethods: ["device"], accent: "#8f83ff" },
];

function state(primaryRuntimeId: string | null = null): StudioSnapshot {
  return {
    version: 1,
    activeSessionId: "session-1",
    workspacePath: null,
    primaryRuntimeId,
    reviewerRuntimeIds: [],
    reviewerMode: "off",
    selectedModels: {},
    selectedEfforts: {},
    permissionModes: {},
    nativeSessionIds: {},
    tokenBudget: null,
    theme: "system",
    recentWorkspaces: [],
    keepPanelOpen: true,
    feedbackInviteDismissed: true,
    notifications: true,
    activeRunId: null,
    eventCount: 0,
    usage: { tokens: 0, freshTokens: 0, cachedTokens: 0, costUsd: 0, runs: 0, totalRuns: 0, measuredRuns: 0, byRuntime: {} },
    mission: null,
    background: [],
  };
}

function draftMission(checks: MissionSnapshot["checks"] = []): MissionSnapshot {
  return {
    version: 1,
    id: "mission-1",
    goal: "Make the behavior demonstrably correct",
    phase: "draft",
    createdAt: "2026-08-24T00:00:00.000Z",
    updatedAt: "2026-08-24T00:00:00.000Z",
    startedAt: null,
    completedAt: null,
    workspacePath: "C:\\workspace",
    primaryRuntimeId: "alpha",
    reviewerRuntimeIds: ["beta"],
    runtimeSettings: {},
    checks,
    tokenBudget: 50_000,
    maxRepairAttempts: 1,
    attempt: 0,
    nextAction: null,
    nextReviewerIndex: 0,
    measuredTokensAtStart: 0,
    measuredTokens: 0,
    lastPrimaryText: "",
    manualRepairNote: null,
    verificationPassed: null,
    checkReceipts: [],
    reviewReceipts: [],
    outcome: null,
    blockReason: null,
    executionApprovedAt: null,
  };
}

let pushStudioEvent: ((event: StudioPushEvent) => void) | null = null;

function installBridge(options: { readonly snapshot?: StudioSnapshot; readonly sessions?: readonly StudioSessionSummary[]; readonly models?: readonly RuntimeModel[] | (() => readonly RuntimeModel[]); readonly dashboardAvailable?: boolean; readonly events?: readonly RuntimeEvent[]; readonly decisionBoard?: DecisionBoardDocument; readonly pushEvents?: readonly StudioPushEvent[]; readonly clipboardText?: string; readonly update?: StudioUpdateState; readonly updateResult?: StudioUpdateState; readonly keepStatus?: KeepStatus; readonly testCommand?: string | null; readonly changes?: import("../src/core/workspace-changes.js").WorkspaceChanges; readonly changeDiff?: string; readonly keepItems?: readonly KeepItem[]; readonly keepStatusGate?: Promise<void>; readonly keepSearch?: (query: string) => Promise<StudioActionResult>; readonly keepTeam?: string; readonly signedOutRuntimeIds?: readonly string[]; readonly readyRuntimeIds?: readonly string[]; readonly highlights?: KeepHighlights; readonly actionError?: { readonly actionType: StudioAction["type"]; readonly message: string } } = {}): ReturnType<typeof vi.fn<(action: StudioAction) => Promise<StudioActionResult>>> {
  let snapshot = options.snapshot ?? state();
  let sessions = [...(options.sessions ?? [{ id: "session-1", name: "UI test", color: "ember" as const, createdAt: "2026-08-24T00:00:00.000Z", updatedAt: "2026-08-24T00:00:00.000Z", eventCount: 0, nativeSessionIds: {} }])];
  const invoke = vi.fn(async (action: StudioAction): Promise<StudioActionResult> => {
    if (options.actionError?.actionType === action.type) return { type: "error", message: options.actionError.message };
    if (action.type === "bootstrap") return { type: "bootstrap", appName: "Firekeep Studio", version: "0.4.0", dashboardAvailable: options.dashboardAvailable ?? true, update: options.update ?? { phase: "idle", currentVersion: "0.4.0", availableVersion: null, progressPercent: null, automatic: true, detail: "Studio checks for verified updates automatically." }, snapshot, runtimes, events: options.events ?? [], sessions };
    if (action.type === "runtime.probe") return { type: "diagnostics", items: runtimes.map((runtime) => ({ runtimeId: runtime.id, connection: !options.readyRuntimeIds || options.readyRuntimeIds.includes(runtime.id) || options.signedOutRuntimeIds?.includes(runtime.id) ? { state: "ready", detail: "Ready" } : { state: "missing", detail: "Not installed" }, auth: options.signedOutRuntimeIds?.includes(runtime.id) ? { state: "disconnected", detail: "Sign in" } : { state: "connected", label: "Connected" } })) };
    if (action.type === "command.execute") return { type: "command", result: { kind: "notice", title: "Doctor", body: "Kit looks healthy", tone: "success" }, snapshot, sessions, events: [] };
    if (action.type === "keep.highlights") return { type: "keep-highlights", highlights: options.highlights ?? { online: "", bulletin: "", paused: [] } };
    if (action.type === "runtime.models") return { type: "models", runtimeId: action.runtimeId, items: typeof options.models === "function" ? options.models() : options.models ?? [] };
    if (action.type === "command.complete") return { type: "completions", items: action.input === "/" ? [{ value: "/doctor", label: "/doctor", description: "Check runtimes" }] : [] };
    if (action.type === "decision.load" && options.decisionBoard) return { type: "decision", board: options.decisionBoard };
    if (action.type === "decision.submit") return { type: "decision-submitted", url: action.url };
    if (action.type === "clipboard.read") return { type: "clipboard-read", text: options.clipboardText ?? "" };
    if (action.type === "clipboard.write") return { type: "clipboard-written" };
    if (action.type === "changes.list" || action.type === "changes.accept" || action.type === "changes.unaccept" || action.type === "changes.revert") return { type: "changes", changes: options.changes ?? { state: "no-workspace", branch: null, files: [], truncated: false } };
    if (action.type === "changes.diff") return { type: "change-diff", diff: { path: action.path, diff: options.changeDiff ?? "", binary: false, truncated: false } };
    if (action.type === "update.check" || action.type === "update.install") return { type: "update", state: options.updateResult ?? options.update ?? { phase: "current", currentVersion: "0.4.0", availableVersion: null, progressPercent: null, automatic: true, detail: "Firekeep Studio 0.4.0 is current." } };
    if (action.type === "keep.status" && options.keepStatusGate) await options.keepStatusGate;
    if (action.type === "keep.status" || action.type === "keep.retry") return { type: "keep-status", status: options.keepStatus ?? { state: "missing" } };
    if (action.type === "workspace.detectTest") return { type: "test-command", command: options.testCommand ?? null };
    if (action.type === "keep.search" && options.keepSearch) return options.keepSearch(action.query);
    if (action.type === "keep.search") return { type: "keep-items", items: options.keepItems ?? [] };
    if (action.type === "keep.team") return { type: "keep-team", markdown: options.keepTeam ?? "" };
    if (action.type === "keep.skills") return { type: "keep-items", items: options.keepItems ?? [] };
    if (action.type === "settings.keepPanel") snapshot = { ...snapshot, keepPanelOpen: action.open };
    if (action.type === "settings.notifications") snapshot = { ...snapshot, notifications: action.enabled };
    if (action.type === "feedback.open" || action.type === "feedback.dismiss") snapshot = { ...snapshot, feedbackInviteDismissed: true };
    if (action.type === "workspace.set") snapshot = { ...snapshot, workspacePath: action.path };
    if (action.type === "session.update") sessions = sessions.map((session) => session.id === action.sessionId ? { ...session, name: action.name, color: action.color } : session);
    if (action.type === "primary.set") snapshot = { ...snapshot, primaryRuntimeId: action.runtimeId };
    return { type: "state", snapshot, ...(action.type.startsWith("session.") ? { sessions } : {}) };
  });
  const bridge: StudioBridge = { invoke, subscribe: (listener) => {
    pushStudioEvent = listener;
    for (const event of options.pushEvents ?? []) queueMicrotask(() => listener(event));
    return () => { if (pushStudioEvent === listener) pushStudioEvent = null; };
  } };
  Object.defineProperty(window, "firekeepStudio", { configurable: true, value: bridge });
  Object.defineProperty(HTMLElement.prototype, "scrollTo", { configurable: true, value: vi.fn() });
  return invoke;
}

afterEach(() => {
  pushStudioEvent = null;
  delete document.documentElement.dataset.theme;
  cleanup();
});

async function openRuntimeCenter(): Promise<HTMLElement> {
  fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
  fireEvent.click(screen.getByRole("tab", { name: "Agents & accounts" }));
  return screen.getByRole("region", { name: "Agents & accounts" });
}

describe("Firekeep Studio renderer", () => {
  it("boots the runtime-neutral desk and uses the same typed action for a primary selection", async () => {
    const invoke = installBridge();
    render(<App />);

    expect(await screen.findByRole("button", { name: "Use Alpha" })).toBeInTheDocument();
    expect(document.querySelector(".start-card")).not.toBeNull();
    expect(screen.queryByText("Agents come and go.")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Open folder/i }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "workspace.choose" }));
    fireEvent.click(screen.getByRole("button", { name: "Use Alpha" }));

    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "primary.set", runtimeId: "alpha" }));
    expect(await screen.findByText(/0 fresh · 0 cached/)).toBeInTheDocument();
  });

  it("sets model and effort from the Agent chip popover", async () => {
    const invoke = installBridge({ snapshot: state("alpha"), models: [{ id: "fable", displayName: "Fable", isDefault: true, efforts: ["low", "high"] }] });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /^Agent: Alpha/ }));
    const dialog = screen.getByRole("dialog", { name: "Agent settings" });
    await waitFor(() => expect(within(dialog).getByLabelText("Reasoning").querySelectorAll("option")).toHaveLength(3));
    fireEvent.change(within(dialog).getByLabelText("Reasoning"), { target: { value: "high" } });
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "effort.set", runtimeId: "alpha", effort: "high" }));
    expect(screen.getByRole("button", { name: "Agent: Alpha · Fable" })).toBeInTheDocument();
  });

  it("shows one usage line that expands to the breakdown", async () => {
    const invoke = installBridge({ snapshot: { ...state("alpha"), usage: { tokens: 52_000, freshTokens: 12_000, cachedTokens: 40_000, costUsd: 0, runs: 1, totalRuns: 1, measuredRuns: 1, byRuntime: {} } } as never });
    render(<App />);
    expect(screen.queryByRole("button", { name: "Set guard" })).not.toBeInTheDocument();
    fireEvent.click(await screen.findByRole("button", { name: /12k fresh · 40k cached/ }));
    fireEvent.click(screen.getByRole("button", { name: "Set guard" }));
    expect(screen.getByLabelText("Message composer")).toHaveValue("/budget ");
    expect(invoke).not.toHaveBeenCalledWith(expect.objectContaining({ type: "reviewer.mode" }));
  });

  it("keeps the old Turn controls out of the Keep panel and the reviewer mode out of the Agent chip", async () => {
    installBridge({ snapshot: state("alpha") });
    render(<App />);
    await screen.findByRole("button", { name: /^Agent: Alpha/ });
    expect(screen.queryByText("Turn controls")).not.toBeInTheDocument();
    expect(screen.queryByLabelText("Permissions")).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Agent: Alpha/ }));
    expect(screen.getByLabelText("Permissions")).toBeInTheDocument();
    expect(screen.queryByLabelText("After each turn")).not.toBeInTheDocument();
  });

  it("opens Settings on Keep connection from the panel and runs doctor", async () => {
    const invoke = installBridge({ keepStatus: { state: "unreachable", detail: "401 unauthorised", retryInMs: null } });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Run doctor" }));
    const sheet = screen.getByRole("dialog", { name: "Settings" });
    expect(within(sheet).getByRole("tab", { name: "Keep connection", selected: true })).toBeInTheDocument();
    fireEvent.click(within(sheet).getByRole("button", { name: "Run doctor" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith(expect.objectContaining({ type: "command.execute", input: "/firekeep doctor" })));
    expect(await within(sheet).findByText("Kit looks healthy")).toBeInTheDocument();
    fireEvent.click(within(sheet).getByRole("button", { name: "Update kit" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "command.execute", input: "/firekeep update" }));
    expect(within(sheet).getByRole("button", { name: "Turn personal mode on" })).toBeDisabled();
    fireEvent.click(within(sheet).getByRole("button", { name: "Open dashboard" }));
    expect(invoke).toHaveBeenCalledWith({ type: "dashboard.open" });
  });

  it("updates the personal-mode row and button when the Keep pushes a flipped status", async () => {
    const connected = (personalMode: boolean): KeepStatus => ({ state: "connected", agentId: "agent-a", personalMode, kitVersion: "1.8.0" });
    const invoke = installBridge({ keepStatus: connected(false) });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
    fireEvent.click(screen.getByRole("tab", { name: "Keep connection" }));
    const sheet = screen.getByRole("dialog", { name: "Settings" });
    const toggle = await within(sheet).findByRole("button", { name: "Turn personal mode on" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    fireEvent.click(toggle);
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "command.execute", input: "/firekeep personal toggle" }));
    act(() => pushStudioEvent?.({ type: "keep-status", status: connected(true) }));
    const off = await within(sheet).findByRole("button", { name: "Turn personal mode off" });
    expect(off).toHaveAttribute("aria-pressed", "true");
    expect(within(sheet).getByText(/On — nothing from this session is shared/)).toBeInTheDocument();
  });

  it("keeps the Keep connection result card across tab switches and reopening, and shows failures as a card", async () => {
    installBridge({ keepStatus: { state: "unreachable", detail: "down", retryInMs: null } });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Run doctor" }));
    let sheet = screen.getByRole("dialog", { name: "Settings" });
    fireEvent.click(within(sheet).getByRole("button", { name: "Run doctor" }));
    expect(await within(sheet).findByText("Kit looks healthy")).toBeInTheDocument();
    fireEvent.click(within(sheet).getByRole("tab", { name: "Reviews" }));
    fireEvent.click(within(sheet).getByRole("tab", { name: "Keep connection" }));
    expect(within(sheet).getByText("Kit looks healthy")).toBeInTheDocument();
    fireEvent.click(within(sheet).getByRole("button", { name: "Close Settings" }));
    fireEvent.click(screen.getByRole("button", { name: "Settings" }));
    sheet = screen.getByRole("dialog", { name: "Settings" });
    expect(within(sheet).getByText("Kit looks healthy")).toBeInTheDocument();
    expect(document.querySelector(".transcript .command-card")).toBeNull();
  });

  it("shows a failed kit command as an error card in the sheet", async () => {
    installBridge({ keepStatus: { state: "unreachable", detail: "down", retryInMs: null }, actionError: { actionType: "command.execute", message: "kit exploded" } });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Run doctor" }));
    const sheet = screen.getByRole("dialog", { name: "Settings" });
    fireEvent.click(within(sheet).getByRole("button", { name: "Run doctor" }));
    expect(await within(sheet).findByText("kit exploded")).toBeInTheDocument();
    expect(sheet.querySelector(".command-card.danger")).not.toBeNull();
  });

  it("hides the dashboard button when the dashboard is not configured", async () => {
    installBridge({ keepStatus: { state: "missing" }, dashboardAvailable: false });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Keep not installed" }));
    const sheet = screen.getByRole("dialog", { name: "Settings" });
    expect(within(sheet).getByRole("button", { name: "Run doctor" })).toBeInTheDocument();
    expect(within(sheet).queryByRole("button", { name: "Open dashboard" })).not.toBeInTheDocument();
  });

  it("suppresses global shortcuts while Settings is open and traps Tab inside the sheet", async () => {
    const invoke = installBridge({ snapshot: state("alpha") });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
    const sheet = screen.getByRole("dialog", { name: "Settings" });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    fireEvent.keyDown(window, { key: "\\", code: "Backslash", ctrlKey: true });
    fireEvent.keyDown(window, { key: "r", ctrlKey: true, shiftKey: true });
    expect(screen.queryByRole("dialog", { name: "Command palette" })).not.toBeInTheDocument();
    expect(invoke.mock.calls.some(([action]) => action.type === "settings.keepPanel" || action.type === "review.run")).toBe(false);
    const focusable = [...sheet.querySelectorAll<HTMLElement>("button, input, select, textarea, [tabindex]")].filter((el) => el.tabIndex >= 0 && !(el as HTMLButtonElement).disabled);
    focusable.at(-1)!.focus();
    fireEvent.keyDown(focusable.at(-1)!, { key: "Tab" });
    expect(focusable[0]).toHaveFocus();
    fireEvent.keyDown(focusable[0]!, { key: "Tab", shiftKey: true });
    expect(focusable.at(-1)).toHaveFocus();
  });

  it("opens Settings on Keep connection from the rail warning row", async () => {
    installBridge({ keepStatus: { state: "missing" } });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Keep not installed" }));
    expect(within(screen.getByRole("dialog", { name: "Settings" })).getByRole("tab", { name: "Keep connection", selected: true })).toBeInTheDocument();
  });

  it("moves after-turn review to Settings > Reviews, with the default reviewer list", async () => {
    const invoke = installBridge({ snapshot: state("alpha") });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
    fireEvent.click(screen.getByRole("tab", { name: "Reviews" }));
    fireEvent.change(screen.getByLabelText("After each turn"), { target: { value: "after-turn" } });
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "reviewer.mode", mode: "after-turn" }));
    fireEvent.click(screen.getByRole("button", { name: "Add Beta as reviewer" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "reviewer.add", runtimeId: "beta" }));
  });

  it("closes Settings on Escape without cancelling the run, returns focus, and remembers the section", async () => {
    const invoke = installBridge({ snapshot: { ...state("alpha"), activeRunId: "run-1" } });
    render(<App />);
    const opener = await screen.findByRole("button", { name: "Settings" });
    opener.focus();
    fireEvent.click(opener);
    expect(screen.getByRole("dialog", { name: "Settings" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "Agents & accounts", selected: true })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("tab", { name: "Appearance" }));
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Settings" })).not.toBeInTheDocument();
    expect(opener).toHaveFocus();
    expect(invoke.mock.calls.some(([action]) => action.type === "run.cancel")).toBe(false);
    fireEvent.click(opener);
    expect(screen.getByRole("tab", { name: "Appearance", selected: true })).toBeInTheDocument();
  });

  it("shows Studio updates in Settings with a Check now action", async () => {
    const invoke = installBridge();
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Settings" }));
    fireEvent.click(screen.getByRole("tab", { name: "Studio updates" }));
    fireEvent.click(screen.getByRole("button", { name: "Check now" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "update.check" }));
  });

  it("closes the Agent popover on Escape without cancelling the active run, and returns focus", async () => {
    const invoke = installBridge({ snapshot: { ...state("alpha"), activeRunId: "run-1" } });
    render(<App />);
    const chip = await screen.findByRole("button", { name: /^Agent: Alpha/ });
    fireEvent.click(chip);
    expect(screen.getByRole("dialog", { name: "Agent settings" })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Agent settings" })).not.toBeInTheDocument();
    expect(chip).toHaveFocus();
    expect(invoke.mock.calls.some(([action]) => action.type === "run.cancel")).toBe(false);
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "run.cancel", runId: "run-1" }));
  });

  it("offers Choose an agent without a primary and closes the popover on an outside click", async () => {
    installBridge();
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Choose an agent" }));
    expect(screen.getByRole("dialog", { name: "Agent settings" })).toBeInTheDocument();
    fireEvent.pointerDown(document.body);
    expect(screen.queryByRole("dialog", { name: "Agent settings" })).not.toBeInTheDocument();
  });

  it("switches the primary from the Agent chip", async () => {
    const invoke = installBridge({ snapshot: state("alpha") });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /^Agent: Alpha/ }));
    fireEvent.change(screen.getByLabelText("Agent"), { target: { value: "beta" } });
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "primary.set", runtimeId: "beta" }));
  });

  it("applies the persisted appearance and changes it from Settings > Appearance", async () => {
    const invoke = installBridge({ snapshot: { ...state(), theme: "light" } });
    render(<App />);

    await screen.findByRole("textbox", { name: /Message/i });
    await waitFor(() => expect(document.documentElement).toHaveAttribute("data-theme", "light"));

    fireEvent.click(screen.getByRole("button", { name: "Settings" }));
    fireEvent.click(screen.getByRole("tab", { name: "Appearance" }));
    expect(screen.getByRole("radio", { name: "Light" })).toBeChecked();
    fireEvent.click(screen.getByRole("radio", { name: "System" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "theme.set", theme: "system" }));
  });

  it("shows slash completion", async () => {
    const invoke = installBridge();
    render(<App />);
    await screen.findByRole("textbox", { name: /Message/i });
    const composer = screen.getByRole("textbox");
    fireEvent.change(composer, { target: { value: "/" } });
    expect(await screen.findByRole("option", { name: /doctor/i })).toBeInTheDocument();
    expect(invoke).toHaveBeenCalledWith({ type: "command.complete", input: "/" });
  });

  it("keeps row clicks for selection and opens name and color editing from the palette", async () => {
    const invoke = installBridge({ sessions: [
      { id: "session-1", name: "UI test", color: "ember", createdAt: "2026-08-24T00:00:00.000Z", updatedAt: "2026-08-24T00:00:00.000Z", eventCount: 0, nativeSessionIds: {} },
      { id: "session-2", name: "Research", color: "slate", createdAt: "2026-08-23T00:00:00.000Z", updatedAt: "2026-08-23T00:00:00.000Z", eventCount: 3, nativeSessionIds: {} },
    ] });
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: /Research.*3 events/i }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "session.resume", sessionId: "session-2" }));
    expect(screen.queryByRole("textbox", { name: "Session name" })).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Customize Research" }));
    const name = screen.getByRole("textbox", { name: "Session name" });
    expect(name).toHaveValue("Research");
    fireEvent.change(name, { target: { value: "Release plan" } });
    fireEvent.click(screen.getByRole("radio", { name: "Ocean" }));
    fireEvent.click(screen.getByRole("button", { name: "Save session" }));

    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "session.update", sessionId: "session-2", name: "Release plan", color: "ocean" }));
    expect(await screen.findByText("Release plan")).toBeInTheDocument();
  });

  it("keeps the titlebar session label passive and edits only from its palette", async () => {
    installBridge();
    render(<App />);

    await screen.findByRole("button", { name: "Customize current session UI test" });
    const title = document.querySelector(".titlebar-center .session-title");
    expect(title).toHaveTextContent("UI test");
    expect(title.closest("button")).toBeNull();
    fireEvent.click(screen.getByRole("button", { name: "Customize current session UI test" }));
    expect(screen.getByRole("textbox", { name: "Session name" })).toHaveValue("UI test");
  });

  it("shows a quiet verified-update control and promotes it to restart when ready", async () => {
    const ready: StudioUpdateState = { phase: "ready", currentVersion: "0.4.0", availableVersion: "0.4.1", progressPercent: 100, automatic: true, detail: "Studio 0.4.1 is verified and ready." };
    const invoke = installBridge({ updateResult: ready });
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: /Check for Studio updates/i }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "update.check" }));
    fireEvent.click(await screen.findByRole("button", { name: "Restart to install Firekeep Studio 0.4.1" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "update.install" }));
  });

  it("preselects the only ready runtime and shows 'Using … · change'", async () => {
    const invoke = installBridge({ snapshot: state(null), readyRuntimeIds: ["alpha"] });
    render(<App />);
    expect(await screen.findByText(/Using Alpha/)).toBeInTheDocument();
    expect(invoke).toHaveBeenCalledWith({ type: "primary.set", runtimeId: "alpha" });
    expect(invoke.mock.calls.filter(([a]) => a.type === "primary.set")).toHaveLength(1);
  });

  it("offers one-click cards when several runtimes are ready", async () => {
    const invoke = installBridge({ snapshot: state(null) });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Use Beta" }));
    expect(invoke).toHaveBeenCalledWith({ type: "primary.set", runtimeId: "beta" });
  });

  it("offers Connect only for agents that are installed", async () => {
    installBridge({ snapshot: state(null), readyRuntimeIds: [], signedOutRuntimeIds: ["alpha"] });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Connect Alpha" }));
    expect(screen.queryByRole("button", { name: "Connect Beta" })).not.toBeInTheDocument();
    expect(screen.getAllByText("Not installed").length).toBeGreaterThan(0);
    const dialog = await screen.findByRole("dialog", { name: /Connect Alpha/ });
    // Studio stores no secrets: an API key goes to the provider's own login.
    expect(dialog).not.toHaveTextContent(/credential service|stored encrypted/i);
    expect(dialog).toHaveTextContent("Studio does not store it");
  });

  it("shows why a sign-in could not start inside the Connect dialog", async () => {
    installBridge({ snapshot: state(null), readyRuntimeIds: [], signedOutRuntimeIds: ["alpha"], actionError: { actionType: "runtime.login", message: "alpha is not installed" } });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Connect Alpha" }));
    const dialog = await screen.findByRole("dialog", { name: /Connect Alpha/ });
    fireEvent.submit(dialog);
    await waitFor(() => expect(dialog).toHaveTextContent("alpha is not installed"));
  });

  it("lets the user change the agent from the Start card and cancel back", async () => {
    const invoke = installBridge({ snapshot: state("alpha") });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "change" }));
    expect(screen.getByRole("button", { name: "Use Beta" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "cancel" }));
    expect(screen.queryByRole("button", { name: "Use Beta" })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "change" }));
    fireEvent.click(screen.getByRole("button", { name: "Use Beta" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "primary.set", runtimeId: "beta" }));
  });

  it("hides 'change' when there is no other ready runtime", async () => {
    installBridge({ snapshot: state("alpha"), readyRuntimeIds: ["alpha"] });
    render(<App />);
    await screen.findByText(/Using Alpha/);
    expect(screen.queryByRole("button", { name: "change" })).not.toBeInTheDocument();
  });

  it("marks the current workspace chip and switches recent workspaces", async () => {
    const invoke = installBridge({ snapshot: { ...state("alpha"), recentWorkspaces: ["C:\\work\\firekeep", "C:\\work\\site"], workspacePath: "C:\\work\\firekeep" } });
    render(<App />);
    const card = await waitFor(() => { const el = document.querySelector(".start-card") as HTMLElement; expect(el).not.toBeNull(); return el; });
    expect(within(card).getByRole("button", { name: "firekeep" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(within(card).getByRole("button", { name: "site" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "workspace.set", path: "C:\\work\\site" }));
  });

  it("invites setup feedback once the Keep first connects, and retires the invite when answered", async () => {
    const connected: KeepStatus = { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" };
    const invoke = installBridge({ snapshot: { ...state("alpha"), feedbackInviteDismissed: false }, keepStatus: connected });
    render(<App />);
    const invite = await screen.findByRole("region", { name: "How did setup go?" });
    fireEvent.click(within(invite).getByRole("button", { name: "Share what worked" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "feedback.open", target: "discussion" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "How did setup go?" })).toBeNull());
  });

  it("offers a problem report and a dismiss on the invite, and never shows it before the Keep connects", async () => {
    const invoke = installBridge({ snapshot: { ...state("alpha"), feedbackInviteDismissed: false }, keepStatus: { state: "missing" } });
    const { unmount } = render(<App />);
    await screen.findByText("Connect Studio to your team's Keep");
    expect(screen.queryByRole("region", { name: "How did setup go?" })).toBeNull();
    unmount();

    expect(invoke).not.toHaveBeenCalledWith(expect.objectContaining({ type: "feedback.open" }));

    const connectedInvoke = installBridge({ snapshot: { ...state("alpha"), feedbackInviteDismissed: false }, keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" } });
    render(<App />);
    const invite = await screen.findByRole("region", { name: "How did setup go?" });
    expect(within(invite).getByRole("button", { name: "Report a problem" })).toBeInTheDocument();
    fireEvent.click(within(invite).getByRole("button", { name: "Dismiss setup feedback invite" }));
    await waitFor(() => expect(connectedInvoke).toHaveBeenCalledWith({ type: "feedback.dismiss" }));
    await waitFor(() => expect(screen.queryByRole("region", { name: "How did setup go?" })).toBeNull());
    expect(connectedInvoke).not.toHaveBeenCalledWith(expect.objectContaining({ type: "feedback.open" }));
  });

  it("shows Keep highlights only when connected", async () => {
    installBridge({ snapshot: state("alpha"), keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" }, highlights: { online: "codex@laptop — release notes", bulletin: "Deployed v2.3", paused: [{ sessionId: "k1", goal: "Fix recall timeout" }] } });
    render(<App />);
    expect(await screen.findByText("Online now")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Fix recall timeout/ }));
    expect(screen.getByRole("textbox", { name: /Message/i })).toHaveValue("Continue: Fix recall timeout");
  });

  it("a failed highlights read leaves the Start card bare and raises no global banner", async () => {
    installBridge({ snapshot: state("alpha"), keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" }, actionError: { actionType: "keep.highlights", message: "Keep not connected" } });
    const { container } = render(<App />);
    await screen.findByRole("textbox", { name: /Message/i });
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(container.querySelector(".error-banner")).toBeNull();
    expect(screen.queryByText("Keep not connected")).not.toBeInTheDocument();
  });

  it("the composer hint names Ctrl+K off macOS", async () => {
    installBridge({ snapshot: state("alpha") });
    render(<App />);
    await screen.findByRole("textbox", { name: /Message/i });
    expect(screen.getByText("Ctrl+K")).toBeInTheDocument();
    expect(screen.queryByText("⌘K")).not.toBeInTheDocument();
  });

  it("isMacPlatform reads the platform from the user agent", () => {
    expect(isMacPlatform("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Electron/37")).toBe(true);
    expect(isMacPlatform("Mozilla/5.0 (Windows NT 10.0; Win64; x64) Electron/37")).toBe(false);
  });

  it("hides Keep highlights when the Keep is not connected", async () => {
    installBridge({ snapshot: state("alpha"), highlights: { online: "x", bulletin: "y", paused: [{ sessionId: "k1", goal: "Fix recall timeout" }] } });
    render(<App />);
    await screen.findByRole("textbox", { name: /Message/i });
    expect(screen.queryByText("Online now")).not.toBeInTheDocument();
    expect(screen.queryByText("Pick up where you left off")).not.toBeInTheDocument();
  });

  it("makes the mission harness discoverable without exposing a process bridge", async () => {
    installBridge();
    render(<App />);

    await screen.findByRole("textbox", { name: /Message/i });

    expect(screen.queryByRole("button", { name: "/mission" })).not.toBeInTheDocument();
  });

  it("blocks invalid mission and review actions with actionable setup affordances", async () => {
    const invoke = installBridge({
      snapshot: {
        ...state("alpha"),
        workspacePath: "C:\\workspace",
        reviewerRuntimeIds: ["beta"],
        mission: draftMission(),
      },
    });
    render(<App />);

    const missionRun = await screen.findByRole("button", { name: "Run" });
    expect(missionRun).toBeDisabled();
    expect(missionRun).toHaveAttribute("title", "Add at least one deterministic check before running");
    expect(screen.getByText("Add a deterministic check before running.")).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Add check" }));
    expect(screen.getByRole("textbox")).toHaveValue("/mission check add -- ");

    expect(screen.queryByRole("button", { name: "Run now" })).not.toBeInTheDocument();
    fireEvent.keyDown(window, { key: "R", ctrlKey: true, shiftKey: true });
    expect(invoke.mock.calls.some(([action]) => action.type === "mission.run" || action.type === "review.run")).toBe(false);
  });

  it("enables mission and review actions after their prerequisites exist", async () => {
    const base = { runId: "run-1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "2026-08-24T00:00:00.000Z" };
    const invoke = installBridge({
      snapshot: {
        ...state("alpha"),
        workspacePath: "C:\\workspace",
        reviewerRuntimeIds: ["beta"],
        mission: draftMission([{ id: "check-1", name: "tests", command: "npm test", timeoutMs: 60_000 }]),
      },
      events: [{ ...base, id: "event-1", payload: { kind: "message.completed", messageId: "message-1", role: "assistant", text: "A primary answer" }, raw: null }],
    });
    render(<App />);

    const missionRun = await screen.findByRole("button", { name: "Run" });
    expect(missionRun).toBeEnabled();

    fireEvent.keyDown(window, { key: "R", ctrlKey: true, shiftKey: true });
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "review.run" }));
    fireEvent.click(missionRun);
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "mission.run" }));
  });

  it("surfaces typed action failures without an Electron handler stack", async () => {
    installBridge({
      snapshot: {
        ...state("alpha"),
        workspacePath: "C:\\workspace",
        mission: draftMission([{ id: "check-1", name: "tests", command: "npm test", timeoutMs: 60_000 }]),
      },
      actionError: { actionType: "mission.run", message: "verification runner unavailable" },
    });
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: "Run" }));

    expect(await screen.findByText("verification runner unavailable")).toBeInTheDocument();
    expect(screen.queryByText(/Error occurred in handler|Error invoking remote method/i)).not.toBeInTheDocument();
  });

  it("shows active work prominently on the Firekeep logo", async () => {
    installBridge({ snapshot: { ...state("alpha"), activeRunId: "run-1" } });

    render(<App />);

    expect(await screen.findByLabelText("Agent working")).toHaveClass("brand-icon");
  });

  it("distinguishes configured Keep integration from provider-direct runtimes", async () => {
    installBridge();
    render(<App />);

    const center = await openRuntimeCenter();
    expect(within(center).getByText("Keep memory + automatic hooks")).toBeInTheDocument();
    expect(within(center).getByText("Provider direct · no Keep memory")).toBeInTheDocument();
  });

  it("derives reasoning choices from the selected live runtime model", async () => {
    const invoke = installBridge({
      snapshot: { ...state("alpha"), selectedModels: { alpha: "live-model" } },
      models: [{ id: "live-model", displayName: "Live model", isDefault: true, efforts: ["low", "high"] }],
    });

    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: /^Agent: Alpha/ }));
    const reasoning = await screen.findByLabelText("Reasoning");
    await waitFor(() => expect(reasoning.querySelectorAll("option")).toHaveLength(3));
    expect([...reasoning.querySelectorAll("option")].map((option) => option.textContent)).toEqual(["Provider default", "low", "high"]);
    expect(screen.queryByRole("option", { name: "medium" })).not.toBeInTheDocument();

    fireEvent.change(reasoning, { target: { value: "high" } });
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "effort.set", runtimeId: "alpha", effort: "high" }));
    fireEvent.change(reasoning, { target: { value: "" } });
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "effort.set", runtimeId: "alpha", effort: null }));
  });

  it("visibly refreshes live models and replaces stale provider options", async () => {
    let reads = 0;
    const invoke = installBridge({
      snapshot: state("alpha"),
      models: () => ++reads === 1
        ? [{ id: "old", displayName: "Old model", isDefault: true, efforts: ["low"] }]
        : [{ id: "new", displayName: "New model", isDefault: true, efforts: ["high"] }, { id: "fast", displayName: "Fast model", efforts: ["low"] }],
    });
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: /^Agent: Alpha/ }));
    expect(await screen.findByRole("option", { name: "Old model" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Refresh live model options" }));

    expect(await screen.findByRole("option", { name: "New model" })).toBeInTheDocument();
    expect(screen.queryByRole("option", { name: "Old model" })).not.toBeInTheDocument();
    expect(screen.getByText("2 live models updated")).toBeInTheDocument();
    expect(invoke).toHaveBeenCalledWith({ type: "runtime.models", runtimeId: "alpha" });
  });

  it("copies responses through typed IPC and pastes at the composer caret", async () => {
    const base = { runId: "run-1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "2026-08-24T00:00:00.000Z" };
    const invoke = installBridge({
      snapshot: state("alpha"),
      clipboardText: "clipboard text",
      events: [{ ...base, id: "event-1", payload: { kind: "message.completed", messageId: "message-1", role: "assistant", text: "A useful answer" }, raw: null }],
    });
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: "Copy response" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "clipboard.write", text: "A useful answer" }));

    const composer = screen.getByRole("textbox");
    fireEvent.change(composer, { target: { value: "Before after", selectionStart: 7, selectionEnd: 7 } });
    composer.focus();
    composer.setSelectionRange(7, 7);
    fireEvent.click(screen.getByRole("button", { name: "Paste from clipboard" }));

    await waitFor(() => expect(composer).toHaveValue("Before clipboard textafter"));
    expect(invoke).toHaveBeenCalledWith({ type: "clipboard.read" });
  });

  it("does not yank a reader during streaming and offers a smooth jump to latest", async () => {
    const base = { runId: "run-1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "2026-08-24T00:00:00.000Z" };
    installBridge({ snapshot: state("alpha"), events: [{ ...base, id: "event-1", payload: { kind: "message.completed", messageId: "message-1", role: "assistant", text: "First answer" }, raw: null }] });
    render(<App />);
    await screen.findByText("First answer");

    const transcript = document.querySelector(".transcript") as HTMLDivElement;
    Object.defineProperties(transcript, {
      clientHeight: { configurable: true, value: 400 },
      scrollHeight: { configurable: true, value: 1_200 },
      scrollTop: { configurable: true, writable: true, value: 200 },
    });
    const scrollTo = vi.mocked(transcript.scrollTo);
    fireEvent.scroll(transcript);
    await screen.findByRole("button", { name: "Jump to latest response" });
    scrollTo.mockClear();

    act(() => pushStudioEvent?.({ type: "runtime.event", event: { ...base, id: "event-2", payload: { kind: "message.delta", messageId: "message-2", role: "assistant", text: "Streaming" }, raw: null } }));
    await screen.findByText("Streaming");
    expect(scrollTo).not.toHaveBeenCalled();

    fireEvent.click(screen.getByRole("button", { name: "Jump to latest response" }));
    expect(scrollTo).toHaveBeenCalledWith({ top: 1_200, behavior: "smooth" });
  });

  it("renders three columns with the Keep panel and toggles it with Ctrl+\\", async () => {
    const invoke = installBridge();
    render(<App />);
    expect(await screen.findByRole("complementary", { name: "The Keep" })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "\\", code: "Backslash", ctrlKey: true });
    await waitFor(() => expect(screen.queryByRole("complementary", { name: "The Keep" })).not.toBeInTheDocument());
    expect(invoke).toHaveBeenCalledWith({ type: "settings.keepPanel", open: false });
  });

  it("shows no usage card, workspace card or marketing lines in the rail", async () => {
    installBridge();
    render(<App />);
    await screen.findByRole("button", { name: /Workspace:/ });
    const rail = document.querySelector(".session-rail") as HTMLElement;
    expect(within(rail).queryByText("Session usage")).not.toBeInTheDocument();
    expect(screen.queryByText("Session usage")).not.toBeInTheDocument();
    expect(screen.queryByText("Runtime-neutral core")).not.toBeInTheDocument();
    expect(within(rail).queryByText(/Agents come and go/)).not.toBeInTheDocument();
    expect(screen.queryByText("Client Kit controls ready")).not.toBeInTheDocument();
  });

  it("switches to a recent workspace from the repo picker", async () => {
    const invoke = installBridge({ snapshot: { ...state("alpha"), recentWorkspaces: ["C:\\work\\firekeep", "C:\\work\\site"], workspacePath: "C:\\work\\firekeep", keepPanelOpen: true } as never });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Workspace: firekeep" }));
    fireEvent.click(screen.getByRole("menuitem", { name: /site/ }));
    expect(invoke).toHaveBeenCalledWith({ type: "workspace.set", path: "C:\\work\\site" });
  });

  it("restores Runtime Center actions under Settings > Agents & accounts", async () => {
    const invoke = installBridge({ snapshot: state("alpha") });
    render(<App />);
    const center = await openRuntimeCenter();
    expect(within(center).getByRole("button", { name: "Alpha is in use" })).toHaveAttribute("aria-pressed", "true");
    fireEvent.click(within(center).getByRole("button", { name: "Use Beta as primary" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "primary.set", runtimeId: "beta" }));
    fireEvent.click(within(center).getByRole("button", { name: "Add Beta as reviewer" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "reviewer.add", runtimeId: "beta" }));
    fireEvent.click(within(center).getByRole("button", { name: "Disconnect Beta" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "runtime.logout", runtimeId: "beta" }));
    fireEvent.click(screen.getByRole("button", { name: "Close Settings" }));
    expect(screen.queryByRole("dialog", { name: "Settings" })).not.toBeInTheDocument();
  });

  it("closes the repo menu with Escape without cancelling the active run", async () => {
    const invoke = installBridge({ snapshot: { ...state("alpha"), activeRunId: "run-1", workspacePath: "C:\\work\\firekeep", recentWorkspaces: ["C:\\work\\firekeep"] } });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Workspace: firekeep" }));
    expect(screen.getByRole("menu", { name: "Workspaces" })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("menu", { name: "Workspaces" })).not.toBeInTheDocument());
    expect(invoke).not.toHaveBeenCalledWith({ type: "run.cancel", runId: "run-1" });
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "run.cancel", runId: "run-1" }));
  });

  it("Ctrl+K opens the palette with Search the Keep first", async () => {
    installBridge({ snapshot: state("alpha") });
    render(<App />);
    await screen.findByRole("button", { name: /^Agent:/ });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const palette = await screen.findByRole("dialog", { name: "Command palette" });
    expect(within(palette).getAllByRole("option")[0]).toHaveTextContent("Search the Keep…");
    expect(screen.getByRole("textbox", { name: "Message composer" })).toHaveValue("");
  });

  it("palette: Escape closes it without cancelling the run and returns focus", async () => {
    const invoke = installBridge({ snapshot: { ...state("alpha"), activeRunId: "run-1" } });
    render(<App />);
    const opener = await screen.findByRole("button", { name: /^Agent:/ });
    opener.focus();
    fireEvent.keyDown(window, { key: "k", metaKey: true });
    await screen.findByRole("dialog", { name: "Command palette" });
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Command palette" })).not.toBeInTheDocument());
    expect(invoke).not.toHaveBeenCalledWith({ type: "run.cancel", runId: "run-1" });
    expect(opener).toHaveFocus();
  });

  it("palette: Enter on a command fills the composer without sending", async () => {
    const invoke = installBridge({ snapshot: state("alpha") });
    render(<App />);
    await screen.findByRole("button", { name: /^Agent:/ });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const palette = await screen.findByRole("dialog", { name: "Command palette" });
    await within(palette).findByRole("option", { name: /\/doctor/ });
    const input = within(palette).getByRole("combobox");
    fireEvent.keyDown(input, { key: "ArrowDown" });
    expect(input).toHaveAttribute("aria-activedescendant", within(palette).getAllByRole("option")[1]!.id);
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Command palette" })).not.toBeInTheDocument());
    expect(screen.getByRole("textbox", { name: "Message composer" })).toHaveValue("/doctor ");
    expect(invoke).not.toHaveBeenCalledWith(expect.objectContaining({ type: "command.execute" }));
  });

  it("palette: Search the Keep fills and focuses the Keep search box and runs the search", async () => {
    const invoke = installBridge({ snapshot: state("alpha"), keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" } });
    render(<App />);
    await screen.findByRole("button", { name: /^Agent:/ });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const palette = await screen.findByRole("dialog", { name: "Command palette" });
    fireEvent.change(within(palette).getByRole("combobox"), { target: { value: "deploy notes" } });
    fireEvent.keyDown(within(palette).getByRole("combobox"), { key: "Enter" });
    const search = await screen.findByRole("searchbox", { name: "Search team memory" });
    await waitFor(() => expect(search).toHaveValue("deploy notes"));
    expect(search).toHaveFocus();
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "keep.search", query: "deploy notes", kind: "memory" }));
  });

  it("palette: Enter after typing a matching query runs the first command, not the Keep search", async () => {
    const invoke = installBridge({ snapshot: state("alpha") });
    render(<App />);
    await screen.findByRole("button", { name: /^Agent:/ });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const palette = await screen.findByRole("dialog", { name: "Command palette" });
    await within(palette).findByRole("option", { name: /\/doctor/ });
    const input = within(palette).getByRole("combobox");
    fireEvent.change(input, { target: { value: "doc" } });
    fireEvent.keyDown(input, { key: "Enter" });
    await waitFor(() => expect(screen.getByRole("textbox", { name: "Message composer" })).toHaveValue("/doctor "));
    expect(invoke).not.toHaveBeenCalledWith(expect.objectContaining({ type: "keep.search" }));
  });

  it("palette: Ctrl+K while open is a no-op and Escape still restores the original focus", async () => {
    const invoke = installBridge({ snapshot: state("alpha") });
    render(<App />);
    const opener = await screen.findByRole("button", { name: /^Agent:/ });
    opener.focus();
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    await screen.findByRole("dialog", { name: "Command palette" });
    const completeCalls = () => invoke.mock.calls.filter(([action]) => action.type === "command.complete" && action.input === "/").length;
    const before = completeCalls();
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    expect(completeCalls()).toBe(before);
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Command palette" })).not.toBeInTheDocument());
    expect(opener).toHaveFocus();
  });

  it("palette: Search the Keep while the Keep is unreachable does not queue a search for later", async () => {
    const invoke = installBridge({ snapshot: state("alpha"), keepStatus: { state: "unreachable", detail: "down", retryInMs: null } });
    render(<App />);
    await screen.findByRole("button", { name: /^Agent:/ });
    fireEvent.keyDown(window, { key: "k", ctrlKey: true });
    const palette = await screen.findByRole("dialog", { name: "Command palette" });
    fireEvent.change(within(palette).getByRole("combobox"), { target: { value: "zzzz" } });
    fireEvent.keyDown(within(palette).getByRole("combobox"), { key: "Enter" });
    await waitFor(() => expect(screen.queryByRole("dialog", { name: "Command palette" })).not.toBeInTheDocument());
    expect(screen.getByRole("complementary", { name: "The Keep" })).toBeInTheDocument();
    act(() => pushStudioEvent?.({ type: "keep-status", status: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" } }));
    await screen.findByRole("searchbox", { name: "Search team memory" });
    await new Promise((resolve) => setTimeout(resolve, 400));
    expect(invoke).not.toHaveBeenCalledWith(expect.objectContaining({ type: "keep.search" }));
  });

  it("ignores Ctrl+Alt+\ and key repeat for the Keep toggle", async () => {
    const invoke = installBridge();
    render(<App />);
    await screen.findByRole("complementary", { name: "The Keep" });
    fireEvent.keyDown(window, { key: "\\", code: "Backslash", ctrlKey: true, altKey: true });
    fireEvent.keyDown(window, { key: "\\", code: "Backslash", ctrlKey: true, repeat: true });
    expect(invoke).not.toHaveBeenCalledWith(expect.objectContaining({ type: "settings.keepPanel" }));
    expect(screen.getByRole("complementary", { name: "The Keep" })).toBeInTheDocument();
  });

  it.each([
    ["/home/me/proj", "Workspace: proj"],
    ["C:\\work\\site\\","Workspace: site"],
    [null, "Workspace: Home"],
  ])("labels the repo picker for %s", async (path, label) => {
    installBridge({ snapshot: { ...state("alpha"), workspacePath: path } });
    render(<App />);
    expect(await screen.findByRole("button", { name: label })).toBeInTheDocument();
  });

  it("shows only Loading… on the launch screen", async () => {
    Object.defineProperty(window, "firekeepStudio", { configurable: true, value: { invoke: () => new Promise(() => undefined), subscribe: () => () => undefined } });
    render(<App />);
    expect(await screen.findByText(/Loading…/)).toBeInTheDocument();
    expect(screen.queryByText("THE KEEP IS WAKING")).not.toBeInTheDocument();
    expect(screen.queryByText("One calm console for every agent you trust.")).not.toBeInTheDocument();
  });

  it("toggles the Keep panel from the top bar button", async () => {
    const invoke = installBridge();
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Hide the Keep" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "settings.keepPanel", open: false }));
    fireEvent.click(await screen.findByRole("button", { name: "Show the Keep" }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "settings.keepPanel", open: true }));
    expect(await screen.findByRole("complementary", { name: "The Keep" })).toBeInTheDocument();
  });

  it("replaces a generic completed Bash row with a concise description", async () => {
    const base = { runId: "run-1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "2026-08-24T00:00:00.000Z" };
    installBridge({ events: [
      { ...base, id: "event-1", payload: { kind: "tool.started", toolCallId: "tool-1", name: "Bash", input: { command: "npm test" } }, raw: null },
      { ...base, id: "event-2", payload: { kind: "tool.completed", toolCallId: "tool-1", name: "Bash", output: "passed" }, raw: null },
    ] });
    render(<App />);

    expect(await screen.findByText("Ran tests")).toBeInTheDocument();
    expect(screen.queryByText("completed")).not.toBeInTheDocument();
  });

  it("puts the final answer before a collapsed working log", async () => {
    const base = { runId: "run-1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "2026-08-24T00:00:00.000Z" };
    installBridge({ snapshot: state("alpha"), events: [
      { ...base, id: "event-1", payload: { kind: "tool.started", toolCallId: "tool-1", name: "Bash", input: { command: "npm test" } }, raw: null },
      { ...base, id: "event-2", payload: { kind: "tool.completed", toolCallId: "tool-1", name: "Bash", output: "passed" }, raw: null },
      { ...base, id: "event-3", payload: { kind: "message.completed", messageId: "message-1", role: "assistant", text: "Final answer" }, raw: null },
    ] });

    render(<App />);

    const answer = await screen.findByText("Final answer");
    const workLog = screen.getByText(/Work log · 1 step/i);
    expect(answer.compareDocumentPosition(workLog) & Node.DOCUMENT_POSITION_FOLLOWING).toBeTruthy();
    expect(workLog.closest("details")).not.toHaveAttribute("open");
  });

  it("opens and answers a provider Decision Board inside Studio", async () => {
    const url = "http://127.0.0.1:43123/board/board-1";
    const base = { runId: "run-1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "2026-08-24T00:00:00.000Z" };
    const invoke = installBridge({
      events: [{ ...base, id: "event-1", payload: { kind: "tool.completed", toolCallId: "tool-1", name: "firekeep-decision/decision_board", output: { status: "pending", board_url: url } }, raw: null }],
      decisionBoard: {
        url,
        spec: {
          boardId: "board-1",
          context: "Choose how to release the visual layer.",
          degraded: false,
          questions: [{ id: "q0", text: "**Ship** the native board?", knowledgeFound: true, evidence: [{ source: "team memory", snippet: "The browser handoff interrupted flow." }], suggestedAnswers: ["Ship it"], suggestedActions: ["Run package smoke"] }],
          boardEmbeds: [],
          embedsByQuestion: {},
        },
        embeds: [],
      },
    });
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: "Open board" }));
    expect(await screen.findByRole("form", { name: "Decision Board" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Ship it" }));
    fireEvent.click(screen.getByLabelText(/Run package smoke/));
    fireEvent.click(screen.getByRole("button", { name: "Send answers" }));

    await waitFor(() => expect(invoke).toHaveBeenCalledWith({
      type: "decision.submit",
      url,
      answers: { q0: { answer: "Ship it", actions_confirmed: ["Run package smoke"], skipped: false } },
    }));
    await waitFor(() => expect(screen.queryByRole("form", { name: "Decision Board" })).not.toBeInTheDocument());
  });

  it("opens an authenticated main-process Decision Board push without waiting for tool completion", async () => {
    const board: DecisionBoardDocument = {
      url: "http://127.0.0.1:43123/board/pushed-board",
      spec: { boardId: "pushed-board", degraded: false, questions: [{ id: "q0", text: "Choose now?", knowledgeFound: false, evidence: [], suggestedAnswers: [], suggestedActions: [] }], boardEmbeds: [], embedsByQuestion: {} },
      embeds: [],
    };
    const invoke = installBridge({ pushEvents: [{ type: "decision.available", board }] });

    render(<App />);

    expect(await screen.findByRole("form", { name: "Decision Board" })).toBeInTheDocument();
    expect(invoke).not.toHaveBeenCalledWith({ type: "decision.load", url: board.url });
  });

  it("keeps an unanswered Decision Board in the inbox until it is submitted", async () => {
    const board: DecisionBoardDocument = {
      url: "http://127.0.0.1:43123/board/inbox-board",
      spec: { boardId: "inbox-board", context: "Release scope", degraded: false, questions: [{ id: "q0", text: "Choose now?", knowledgeFound: false, evidence: [], suggestedAnswers: [], suggestedActions: [] }], boardEmbeds: [], embedsByQuestion: {} },
      embeds: [],
    };
    const invoke = installBridge({ pushEvents: [{ type: "decision.available", board }], decisionBoard: board });
    render(<App />);

    await screen.findByRole("form", { name: "Decision Board" });
    fireEvent.click(screen.getByRole("button", { name: "Not now" }));
    fireEvent.click(await screen.findByRole("button", { name: "Inbox: 1 waiting on you" }));
    fireEvent.click(screen.getByRole("menuitem", { name: /Decision Board/ }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "decision.load", url: board.url }));

    await screen.findByRole("form", { name: "Decision Board" });
    fireEvent.click(screen.getByRole("button", { name: "Send answers" }));
    expect(await screen.findByRole("button", { name: "Inbox: nothing is waiting on you" })).toBeInTheDocument();
  });

  it("counts changed files in the top bar and sends review comments to the agent", async () => {
    const changes = { state: "ok" as const, branch: "main", truncated: false, files: [{ path: "src/a.ts", status: "modified" as const, accepted: false, additions: 1, deletions: 1 }] };
    const invoke = installBridge({ snapshot: state("alpha"), changes, changeDiff: "--- a/src/a.ts\n+++ b/src/a.ts\n@@ -1 +1 @@\n-old\n+new\n" });
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: "Review changes: 1 changed file" }));
    fireEvent.click(await screen.findByRole("button", { name: "Comment on line 1" }));
    fireEvent.change(screen.getByRole("textbox", { name: "Comment on line 1" }), { target: { value: "Keep the old name." } });
    fireEvent.click(screen.getByRole("button", { name: "Add comment" }));
    fireEvent.click(screen.getByRole("button", { name: /Send to agent/ }));

    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "message.send", text: expect.stringContaining("- **Line 1** (`new`): Keep the old name.") }));
    expect(screen.queryByRole("dialog", { name: "Review changes" })).not.toBeInTheDocument();
  });

  it("lists a mission awaiting sign-off in the inbox and turns notifications off from Settings", async () => {
    const invoke = installBridge({ snapshot: { ...state("alpha"), mission: { ...draftMission(), phase: "awaiting-approval" } } });
    render(<App />);

    fireEvent.click(await screen.findByRole("button", { name: "Inbox: 1 waiting on you" }));
    expect(screen.getByRole("menuitem", { name: /Mission waiting for sign-off/ })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });

    fireEvent.click(screen.getByRole("button", { name: "Settings" }));
    fireEvent.click(screen.getByRole("tab", { name: "Appearance" }));
    const toggle = screen.getByRole("checkbox", { name: /Notify me when an agent needs me or finishes/ });
    expect(toggle).toBeChecked();
    fireEvent.click(toggle);
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "settings.notifications", enabled: false }));
  });

  it("renders the receipt and sends one-shot knowledge feedback", async () => {
    const receipt = { status: "measured", final: true, recalls: [{ query: "deploy vps", trigger: "prompt-hook", resultCount: 2, memoryIds: ["m1", "m2"] }], writes: [], recalledCount: 2, learnedCount: 0, keepSessionIds: ["k1"], cursorsAfter: { k1: 3 } };
    const invoke = installBridge({ snapshot: state("alpha"), events: [
      { id: "1", runId: "r1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "t", payload: { kind: "message.completed", messageId: "a", role: "assistant", text: "Done." } },
      { id: "2", runId: "r1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "t", payload: { kind: "keep.receipt", receipt } },
    ] as never });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Keep · recalled 2 · learned 0" }));
    expect(screen.getByText("deploy vps")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Knowledge was right" }));
    expect(invoke).toHaveBeenCalledWith({ type: "keep.feedback", memoryIds: ["m1", "m2"], useful: true });
    await waitFor(() => expect(screen.getByRole("button", { name: "Knowledge was right" })).toBeDisabled());
  });

  it("an unavailable receipt retries", async () => {
    const receipt = { status: "unavailable", final: true, recalls: [], writes: [], recalledCount: 0, learnedCount: 0, keepSessionIds: [], cursorsAfter: {}, detail: "timeout" };
    const invoke = installBridge({ snapshot: state("alpha"), events: [{ id: "2", runId: "r1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "t", payload: { kind: "keep.receipt", receipt } }] as never });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Keep receipt unavailable · retry" }));
    expect(invoke).toHaveBeenCalledWith({ type: "keep.receipt.retry", runId: "r1" });
  });

  it("offers retry only on the newest receipt and not while a run is active", async () => {
    const receipt = { status: "unavailable", final: true, recalls: [], writes: [], recalledCount: 0, learnedCount: 0, keepSessionIds: [], cursorsAfter: {}, detail: "timeout" };
    const ev = (id: string, runId: string) => ({ id, runId, studioSessionId: "session-1", runtimeId: "alpha", timestamp: "t", payload: { kind: "keep.receipt", receipt } });
    const invoke = installBridge({ snapshot: state("alpha"), events: [ev("1", "r1"), ev("2", "r2")] as never });
    render(<App />);
    await screen.findAllByText("Keep receipt unavailable");
    expect(screen.getAllByRole("button", { name: "Keep receipt unavailable · retry" })).toHaveLength(1);
    fireEvent.click(screen.getByRole("button", { name: "Keep receipt unavailable · retry" }));
    expect(invoke).toHaveBeenCalledWith({ type: "keep.receipt.retry", runId: "r2" });
  });

  it("asks for a second opinion on the last answer", async () => {
    const invoke = installBridge({ snapshot: state("alpha"), events: [{ id: "1", runId: "r1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "t", payload: { kind: "message.completed", messageId: "a", role: "assistant", text: "Answer" } }] as never });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Second opinion" }));
    fireEvent.change(screen.getByPlaceholderText(/Focus \(optional\)/), { target: { value: "security" } });
    fireEvent.click(screen.getByRole("button", { name: "Run" }));
    expect(invoke).toHaveBeenCalledWith({ type: "review.run", runtimeId: "beta", focus: "security" });
  });

  it("renders mission progress inline and accepts on the turn", async () => {
    const mission = { ...draftMission([{ id: "c1", name: "npm test", command: "npm test", timeoutMs: 60_000 }] as never), phase: "awaiting-approval" } as MissionSnapshot;
    const invoke = installBridge({ snapshot: { ...state("alpha"), mission } as never });
    render(<App />);
    expect(await screen.findByRole("list", { name: "Mission progress" })).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));
    expect(invoke).toHaveBeenCalledWith(expect.objectContaining({ type: "mission.complete", taskResult: "success" }));
  });

  it("Escape closes the Second opinion chooser without cancelling a run", async () => {
    const invoke = installBridge({ snapshot: state("alpha"), events: [{ id: "1", runId: "r1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "t", payload: { kind: "message.completed", messageId: "a", role: "assistant", text: "Answer" } }] as never });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Second opinion" }));
    expect(screen.getByPlaceholderText(/Focus \(optional\)/)).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByPlaceholderText(/Focus \(optional\)/)).not.toBeInTheDocument();
    expect(invoke.mock.calls.some(([action]) => action.type === "run.cancel")).toBe(false);
  });

  it("a failed knowledge feedback shows only an inline retry that resends the same ids", async () => {
    const receipt = { status: "measured", final: true, recalls: [{ query: "deploy vps", trigger: "agent", resultCount: 1, memoryIds: ["m1"] }], writes: [], recalledCount: 1, learnedCount: 0, keepSessionIds: ["k1"], cursorsAfter: {} };
    const invoke = installBridge({ snapshot: state("alpha"), events: [{ id: "2", runId: "r1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "t", payload: { kind: "keep.receipt", receipt } }] as never });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Keep · recalled 1 · learned 0" }));
    invoke.mockImplementationOnce(async () => ({ type: "error", message: "feedback down" }));
    fireEvent.click(screen.getByRole("button", { name: "Knowledge was wrong" }));
    const retry = await screen.findByRole("button", { name: "retry" });
    expect(screen.queryByText("feedback down")).not.toBeInTheDocument();
    fireEvent.click(retry);
    await waitFor(() => expect(invoke.mock.calls.filter(([action]) => action.type === "keep.feedback")).toHaveLength(2));
    expect(invoke).toHaveBeenLastCalledWith({ type: "keep.feedback", memoryIds: ["m1"], useful: false });
    await waitFor(() => expect(screen.queryByRole("button", { name: "retry" })).not.toBeInTheDocument());
    expect(screen.getByRole("button", { name: "Knowledge was right" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Knowledge was wrong" })).toBeDisabled();
  });

  it("rating one recall leaves another recall with identical memory ids rateable", async () => {
    const recalls = [{ query: "first", trigger: "agent", resultCount: 1, memoryIds: ["m1"] }, { query: "second", trigger: "agent", resultCount: 1, memoryIds: ["m1"] }];
    const receipt = { status: "measured", final: true, recalls, writes: [], recalledCount: 1, learnedCount: 0, keepSessionIds: ["k1"], cursorsAfter: {} };
    installBridge({ snapshot: state("alpha"), events: [{ id: "2", runId: "r1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "t", payload: { kind: "keep.receipt", receipt } }] as never });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Keep · recalled 1 · learned 0" }));
    const rights = screen.getAllByRole("button", { name: "Knowledge was right" });
    fireEvent.click(rights[0] as HTMLElement);
    await waitFor(() => expect(screen.getAllByRole("button", { name: "Knowledge was right" })[0]).toBeDisabled());
    expect(screen.getAllByRole("button", { name: "Knowledge was right" })[1]).toBeEnabled();
  });

  it("proposes the detected test command and sends a quick mission", async () => {
    const invoke = installBridge({ snapshot: state("alpha"), testCommand: "npm test" });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Done when…" }));
    const popover = screen.getByRole("dialog", { name: "Done when" });
    await waitFor(() => expect(within(popover).getByRole("textbox")).toHaveValue("npm test"));
    fireEvent.click(within(popover).getByRole("button", { name: "Add check" }));
    fireEvent.change(screen.getByRole("textbox", { name: /Message/i }), { target: { value: "Fix the flaky test" } });
    fireEvent.click(screen.getByRole("button", { name: /Send/i }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "mission.quick", goal: "Fix the flaky test", checks: ["npm test"] }));
    expect(invoke.mock.calls.some(([action]) => action.type === "message.send")).toBe(false);
    expect(await screen.findByRole("button", { name: "Done when…" })).toBeInTheDocument();
  });

  it("offers only what mission.quick carries: no Name or Timeout fields", async () => {
    installBridge({ snapshot: state("alpha"), testCommand: null });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Done when…" }));
    const popover = screen.getByRole("dialog", { name: "Done when" });
    expect(within(popover).queryByText("More")).not.toBeInTheDocument();
    expect(within(popover).queryByLabelText(/Timeout/)).not.toBeInTheDocument();
    expect(within(popover).queryByLabelText("Name")).not.toBeInTheDocument();
  });

  it("leaves the field empty with a hint when nothing is detected", async () => {
    installBridge({ snapshot: state("alpha"), testCommand: null });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Done when…" }));
    expect(screen.getByPlaceholderText("e.g. npm test")).toHaveValue("");
  });

  it("sends a normal chat message when no checks are confirmed", async () => {
    const invoke = installBridge({ snapshot: state("alpha"), testCommand: "npm test" });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: "Done when…" }));
    fireEvent.change(screen.getByRole("textbox", { name: /Message/i }), { target: { value: "hello" } });
    fireEvent.click(screen.getByRole("button", { name: /Send/i }));
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "message.send", text: "hello" }));
  });

  it("closes the Done when popover on Escape without cancelling the active run", async () => {
    const invoke = installBridge({ snapshot: { ...state("alpha"), activeRunId: "run-1" } });
    render(<App />);
    const chip = await screen.findByRole("button", { name: "Done when…" });
    fireEvent.click(chip);
    expect(screen.getByRole("dialog", { name: "Done when" })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "Done when" })).not.toBeInTheDocument();
    expect(chip).toHaveFocus();
    expect(invoke.mock.calls.some(([action]) => action.type === "run.cancel")).toBe(false);
    fireEvent.keyDown(window, { key: "Escape" });
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "run.cancel", runId: "run-1" }));
  });
  it("shows the connect card when the kit is missing, and retries", async () => {
    const invoke = installBridge({ keepStatus: { state: "missing" } });
    render(<App />);
    expect(await screen.findByRole("heading", { name: "Connect Studio to your team's Keep" })).toBeInTheDocument();
    expect(screen.getByText(/curl -fsSL https:\/\/firekeep.ai\/latest\/install/)).toBeInTheDocument();
    expect(screen.queryByText(/install.ps1/)).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: "I've installed it — retry" }));
    expect(invoke).toHaveBeenCalledWith({ type: "keep.retry" });
  });

  it("searches team memory after a 300 ms debounce and inserts a result", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const invoke = installBridge({ keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" }, keepItems: [{ title: "VPS is on the tailnet", body: "VPS is on the tailnet\nuse keep.example.com" }] });
    render(<App />);
    fireEvent.change(await screen.findByRole("searchbox", { name: "Search team memory" }), { target: { value: "vps" } });
    expect(invoke).not.toHaveBeenCalledWith(expect.objectContaining({ type: "keep.search" }));
    await act(async () => { vi.advanceTimersByTime(310); });
    expect(invoke).toHaveBeenCalledWith({ type: "keep.search", query: "vps", kind: "memory" });
    fireEvent.click(await screen.findByRole("button", { name: "VPS is on the tailnet" }));
    fireEvent.click(screen.getByRole("button", { name: "Insert into composer" }));
    expect(screen.getByRole("textbox", { name: /Message/i })).toHaveValue("> VPS is on the tailnet\n> use keep.example.com\n");
    vi.useRealTimers();
  });

  it("shows the personal-mode banner", async () => {
    installBridge({ keepStatus: { state: "connected", agentId: "a", personalMode: true, kitVersion: "1.8.0" } });
    render(<App />);
    expect(await screen.findByText("Personal mode — nothing from this session is shared")).toBeInTheDocument();
  });

  it("updates live from keep-status push events", async () => {
    const invoke = installBridge({ keepStatus: { state: "starting" } });
    render(<App />);
    await screen.findByRole("complementary", { name: "The Keep" });
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "keep.status" }));
    act(() => pushStudioEvent?.({ type: "keep-status", status: { state: "unreachable", detail: "cortex unreachable at 100.91.3.51", retryInMs: null } }));
    expect(await screen.findByText(/cortex unreachable/)).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Run doctor" })).toBeInTheDocument();
  });

  it("a keep-status push wins over a bootstrap reply that resolves later", async () => {
    let release: () => void = () => undefined;
    const keepStatusGate = new Promise<void>((resolve) => { release = resolve; });
    const invoke = installBridge({ keepStatus: { state: "starting" }, keepStatusGate });
    render(<App />);
    await waitFor(() => expect(invoke).toHaveBeenCalledWith({ type: "keep.status" }));
    act(() => pushStudioEvent?.({ type: "keep-status", status: { state: "unreachable", detail: "cortex unreachable at 100.91.3.51", retryInMs: null } }));
    await act(async () => { release(); await Promise.resolve(); });
    expect(await screen.findByText(/cortex unreachable/)).toBeInTheDocument();
  });

  it("ignores a stale search response that resolves after a newer search", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const resolvers: Record<string, (items: KeepItem[]) => void> = {};
    installBridge({ keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" }, keepSearch: (query) => new Promise((resolve) => { resolvers[query] = (items) => resolve({ type: "keep-items", items }); }) });
    render(<App />);
    const box = await screen.findByRole("searchbox", { name: "Search team memory" });
    fireEvent.change(box, { target: { value: "first" } });
    await act(async () => { vi.advanceTimersByTime(310); });
    fireEvent.change(box, { target: { value: "second" } });
    await act(async () => { vi.advanceTimersByTime(310); });
    await act(async () => { resolvers.second?.([{ title: "Second hit", body: "b" }]); });
    await act(async () => { resolvers.first?.([{ title: "First hit", body: "b" }]); });
    expect(screen.getByRole("button", { name: "Second hit" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "First hit" })).not.toBeInTheDocument();
    vi.useRealTimers();
  });

  it("a failed search shows the inline error, drops old results and leaves the global banner alone", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let fail = false;
    installBridge({ keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" }, keepSearch: async () => fail ? { type: "error", message: "boom" } : { type: "keep-items", items: [{ title: "Old hit", body: "b" }] } });
    const { container } = render(<App />);
    const box = await screen.findByRole("searchbox", { name: "Search team memory" });
    fireEvent.change(box, { target: { value: "one" } });
    await act(async () => { vi.advanceTimersByTime(310); });
    expect(await screen.findByRole("button", { name: "Old hit" })).toBeInTheDocument();
    fail = true;
    fireEvent.change(box, { target: { value: "two" } });
    await act(async () => { vi.advanceTimersByTime(310); });
    expect(await screen.findByText("Could not reach the Keep. Try again.")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Old hit" })).not.toBeInTheDocument();
    expect(container.querySelector(".error-banner")).toBeNull();
    vi.useRealTimers();
  });

  it("Escape closes the detail popover without cancelling the running turn", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const invoke = installBridge({ snapshot: { ...state("alpha"), activeRunId: "run-1" }, keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" }, keepItems: [{ title: "A memory", body: "text" }] });
    render(<App />);
    fireEvent.change(await screen.findByRole("searchbox", { name: "Search team memory" }), { target: { value: "a" } });
    await act(async () => { vi.advanceTimersByTime(310); });
    fireEvent.click(await screen.findByRole("button", { name: "A memory" }));
    expect(screen.getByRole("dialog", { name: "A memory" })).toBeInTheDocument();
    fireEvent.keyDown(window, { key: "Escape" });
    expect(screen.queryByRole("dialog", { name: "A memory" })).not.toBeInTheDocument();
    expect(invoke.mock.calls.some(([action]) => action.type === "run.cancel")).toBe(false);
    vi.useRealTimers();
  });

  it("clicking a recalled query fills the search box and searches once", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const receipt = { status: "measured", final: true, recalls: [{ query: "deploy vps", trigger: "agent", resultCount: 2, memoryIds: ["m1"] }], writes: [], recalledCount: 2, learnedCount: 0, keepSessionIds: ["k1"], cursorsAfter: {} };
    const invoke = installBridge({ snapshot: state("alpha"), keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" }, events: [{ id: "2", runId: "r1", studioSessionId: "session-1", runtimeId: "alpha", timestamp: "t", payload: { kind: "keep.receipt", receipt } }] as never });
    render(<App />);
    fireEvent.click(await screen.findByRole("button", { name: /deploy vps/ }));
    expect(screen.getByRole("searchbox", { name: "Search team memory" })).toHaveValue("deploy vps");
    await act(async () => { vi.advanceTimersByTime(1000); });
    expect(invoke.mock.calls.filter(([action]) => action.type === "keep.search")).toHaveLength(1);
    vi.useRealTimers();
  });

  it("shows Retrying… as a status when an unreachable Keep will retry", async () => {
    installBridge({ keepStatus: { state: "unreachable", detail: "cortex down", retryInMs: 5000 } });
    render(<App />);
    expect(await screen.findByText("Retrying…")).toHaveAttribute("role", "status");
  });

  it("renders the team markdown on the Team tab", async () => {
    window.localStorage.removeItem("firekeep.keepTab");
    installBridge({ keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" }, keepTeam: "**codex@laptop** is on release notes" });
    render(<App />);
    fireEvent.click(await screen.findByRole("tab", { name: "Team" }));
    expect(await screen.findByText("codex@laptop")).toBeInTheDocument();
    window.localStorage.removeItem("firekeep.keepTab");
  });

  it("loads skills when the tab opens and badges trial skills", async () => {
    window.localStorage.removeItem("firekeep.keepTab");
    const invoke = installBridge({ keepStatus: { state: "connected", agentId: "a", personalMode: false, kitVersion: "1.8.0" }, keepItems: [{ title: "Deploy the site", body: "[TRIAL] steps" }, { title: "Rotate keys", body: "steps" }] });
    render(<App />);
    fireEvent.click(await screen.findByRole("tab", { name: "Skills" }));
    expect(await screen.findByRole("button", { name: "Deploy the site" })).toBeInTheDocument();
    expect(invoke).toHaveBeenCalledWith({ type: "keep.skills" });
    expect(screen.getAllByText("TRIAL")).toHaveLength(1);
    expect(window.localStorage.getItem("firekeep.keepTab")).toBe("skills");
    window.localStorage.removeItem("firekeep.keepTab");
  });
});
