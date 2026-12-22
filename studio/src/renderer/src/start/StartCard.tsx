import { ChevronRight, FolderOpen, RefreshCw } from "lucide-react";
import { useEffect, useRef, useState } from "react";
import type { RuntimeDescriptor } from "../../../core/runtime.js";
import type { RuntimeDiagnostic } from "../../../core/studio-service.js";
import type { KeepHighlights, KeepStatus } from "../../../shared/keep.js";
import { FirekeepMark } from "../FirekeepMark.js";
import { RichMarkdown } from "../RichMarkdown.js";
import { pathLeaf } from "../util.js";

export interface StartCardProps {
  readonly runtimes: readonly RuntimeDescriptor[];
  readonly diagnostics: Readonly<Record<string, RuntimeDiagnostic>>;
  readonly primaryRuntimeId: string | null;
  readonly recentWorkspaces: readonly string[];
  readonly workspacePath: string | null;
  readonly highlights: KeepHighlights | null;
  readonly keepStatus: KeepStatus | null;
  readonly onPrimary: (runtimeId: string) => void;
  readonly onConnect: (runtimeId: string) => void;
  readonly onRefresh: () => void;
  readonly onChooseFolder: () => void;
  readonly onSwitchWorkspace: (path: string) => void;
  readonly onOpenSession: (goal: string) => void;
}

function accent(runtime: RuntimeDescriptor): React.CSSProperties {
  return { "--runtime-accent": runtime.accent ?? "#df7e45" } as React.CSSProperties;
}

export function StartCard(props: StartCardProps): React.JSX.Element {
  const { runtimes, diagnostics, primaryRuntimeId, recentWorkspaces, workspacePath, highlights, keepStatus } = props;
  const [changing, setChanging] = useState(false);
  const autoRef = useRef(false);
  const chatRuntimes = runtimes.filter((runtime) => runtime.capabilities.includes("chat"));
  const probed = Object.keys(diagnostics).length > 0;
  const ready = chatRuntimes.filter((runtime) => {
    const diagnostic = diagnostics[runtime.id];
    return diagnostic?.connection.state === "ready" && diagnostic.auth.state === "connected";
  });
  const primary = runtimes.find((runtime) => runtime.id === primaryRuntimeId) ?? null;
  const soleReady = !primaryRuntimeId && ready.length === 1 ? ready[0] : undefined;

  const soleReadyId = soleReady?.id;
  const { onPrimary } = props;
  useEffect(() => {
    if (soleReadyId && !autoRef.current) {
      autoRef.current = true;
      onPrimary(soleReadyId);
    }
  }, [soleReadyId, onPrimary]);

  useEffect(() => {
    if (!changing) return;
    // Capture phase + stopImmediatePropagation: leaving the picker must not also reach App's Escape (run.cancel).
    const escape = (event: KeyboardEvent): void => {
      if (event.key === "Escape") { event.stopImmediatePropagation(); setChanging(false); }
    };
    document.addEventListener("keydown", escape, true);
    return () => document.removeEventListener("keydown", escape, true);
  }, [changing]);

  const workspaces = workspacePath && !recentWorkspaces.includes(workspacePath) ? [workspacePath, ...recentWorkspaces] : recentWorkspaces;
  const showHighlights = keepStatus?.state === "connected" && highlights;

  const useRow = (runtime: RuntimeDescriptor): React.JSX.Element => (
    <li key={runtime.id}><button type="button" className="start-agent" aria-label={`Use ${runtime.displayName}`} style={accent(runtime)} onClick={() => { setChanging(false); props.onPrimary(runtime.id); }}>
      <span className="runtime-orb">{runtime.displayName[0]}</span><strong>{runtime.displayName}</strong><small>{diagnostics[runtime.id]?.auth.label ?? "Ready"}</small><ChevronRight size={15} aria-hidden="true" />
    </button></li>
  );
  const connectRow = (runtime: RuntimeDescriptor): React.JSX.Element => {
    const diagnostic = diagnostics[runtime.id];
    // Signing in runs the agent's own command-line tool, so Connect only makes sense once that is installed.
    const missing = diagnostic?.connection.state === "missing";
    return <li key={runtime.id}><div className={`start-agent${missing ? " missing" : ""}`} style={accent(runtime)}>
      <span className="runtime-orb">{runtime.displayName[0]}</span><strong>{runtime.displayName}</strong>
      <small title={diagnostic?.connection.detail}>{missing ? "Not installed" : diagnostic?.auth.state === "connected" ? "Not reachable" : "Signed out"}</small>
      {missing ? null : <button type="button" aria-label={`Connect ${runtime.displayName}`} onClick={() => props.onConnect(runtime.id)}>Connect</button>}
    </div></li>;
  };
  const useRows = <ul className="start-agents">{ready.map(useRow)}</ul>;
  const noneInstalled = chatRuntimes.every((runtime) => diagnostics[runtime.id]?.connection.state === "missing");

  let agentRow: React.JSX.Element | null = null;
  const current = primary ?? soleReady ?? null;
  const canChange = ready.some((runtime) => runtime.id !== current?.id);
  if (current && !changing) {
    agentRow = <p className="start-using">Using {current.displayName}{canChange ? <> · <button type="button" className="link-button" onClick={() => setChanging(true)}>change</button></> : null}</p>;
  } else if (probed) {
    agentRow = ready.length > 0 ? useRows : <>
      <ul className="start-agents">{chatRuntimes.map(connectRow)}</ul>
      <p className="start-hint">{noneInstalled ? "Install an agent's command-line tool, then check again." : "Connect an agent to start."}<button type="button" onClick={props.onRefresh}><RefreshCw size={13} /> Check again</button></p>
    </>;
  }
  if (changing && ready.length > 0) agentRow = <>{useRows}<p className="start-using"><button type="button" className="link-button" onClick={() => setChanging(false)}>cancel</button></p></>;

  return <section className="start-card" aria-label="Get started">
    <header><span className="welcome-mark"><FirekeepMark size={24} /></span><h2>Start a session</h2></header>
    <div className="start-section"><h3>Agent</h3>{agentRow}</div>
    <div className="start-section"><h3>Workspace</h3>
      <div className="start-chips">
        {workspaces.map((path) => <button key={path} type="button" className="start-chip" aria-pressed={path === workspacePath} title={path} onClick={() => { if (path !== workspacePath) props.onSwitchWorkspace(path); }}>{pathLeaf(path)}</button>)}
        <button type="button" className="start-chip" onClick={props.onChooseFolder}><FolderOpen size={12} /> Open folder…</button>
      </div>
    </div>
    {showHighlights ? <div className="start-keep">
      {highlights.online ? <div className="start-section"><h3>Online now</h3><div className="markdown"><RichMarkdown>{highlights.online}</RichMarkdown></div></div> : null}
      {highlights.bulletin ? <div className="start-section"><h3>From the bulletin</h3><div className="markdown"><RichMarkdown>{highlights.bulletin}</RichMarkdown></div></div> : null}
      {highlights.paused.length > 0 ? <div className="start-section"><h3>Pick up where you left off</h3><ul className="start-paused">{highlights.paused.map((item) => <li key={item.sessionId}><button type="button" onClick={() => props.onOpenSession(item.goal)}>{item.goal}</button></li>)}</ul></div> : null}
    </div> : null}
  </section>;
}
