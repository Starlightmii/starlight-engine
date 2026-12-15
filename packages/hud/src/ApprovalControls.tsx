import { useEffect, useRef, useState } from "react";

type RecordValue = Record<string, unknown>;
type Permission = { mode: string; label: string; control_token: string };
type Proposal = RecordValue & { id: string; command: string; cwd: string; expires?: number };

function record(value: unknown): RecordValue {
  return value !== null && typeof value === "object" && !Array.isArray(value) ? value as RecordValue : {};
}

async function request(url: string, signal: AbortSignal, init: RequestInit = {}): Promise<RecordValue> {
  const response = await fetch(url, { ...init, signal, credentials: "same-origin", cache: "no-store" });
  const body = response.headers.get("content-type")?.includes("application/json")
    ? record(await response.json()) : {};
  if (!response.ok) throw new Error(typeof body.error === "string" ? body.error : "The engine could not confirm this request.");
  return body;
}

function permission(value: RecordValue): Permission {
  if (typeof value.mode !== "string" || typeof value.label !== "string" ||
      typeof value.control_token !== "string" || value.control_token.length < 16) {
    throw new Error("Approval settings are not available from this engine.");
  }
  return { mode: value.mode, label: value.label, control_token: value.control_token };
}

function proposals(value: unknown): Proposal[] {
  if (!Array.isArray(value)) throw new Error("The engine did not return pending commands.");
  return value.map((item) => {
    const row = record(item);
    if (typeof row.id !== "string" || !/^[a-f0-9]{12}$/.test(row.id) ||
        typeof row.command !== "string" || typeof row.cwd !== "string") {
      throw new Error("A pending command could not be verified. Refresh review.");
    }
    // Keep the exact displayed record. The server compares it before execution.
    return row as Proposal;
  });
}

export default function ApprovalControls({ online, pendingCount }: { online: boolean; pendingCount: number | null }) {
  const [policy, setPolicy] = useState<Permission>();
  const [items, setItems] = useState<Proposal[] | null>(null);
  const [notice, setNotice] = useState("");
  const [busy, setBusy] = useState(false);
  const [available, setAvailable] = useState(false);
  const mutation = useRef<AbortController>();
  const reading = useRef(false);
  const policyVersion = useRef(0);
  const mounted = useRef(true);

  const refreshPolicy = async () => {
    if (reading.current) return undefined;
    reading.current = true;
    const version = policyVersion.current;
    const controller = new AbortController();
    const deadline = window.setTimeout(() => controller.abort(), 4000);
    try {
      const next = permission(await request("/loop/permissions", controller.signal));
      if (mounted.current && policyVersion.current === version) { setPolicy(next); setAvailable(true); }
      return next;
    } catch {
      if (mounted.current && policyVersion.current === version) setAvailable(false);
      return undefined;
    } finally {
      reading.current = false;
      window.clearTimeout(deadline);
    }
  };

  useEffect(() => {
    mounted.current = true;
    void refreshPolicy();
    const timer = window.setInterval(() => {
      if (!document.hidden && !mutation.current) void refreshPolicy();
    }, 5000);
    return () => { mounted.current = false; window.clearInterval(timer); mutation.current?.abort(); };
  }, []);

  const act = async (work: (token: string, signal: AbortSignal) => Promise<void>, progress: string) => {
    if (mutation.current || !policy || !online || !available) return;
    const controller = new AbortController();
    mutation.current = controller;
    policyVersion.current += 1;
    setBusy(true);
    setNotice(progress);
    const deadline = window.setTimeout(() => controller.abort(), 35000);
    try {
      const current = permission(await request("/loop/permissions", controller.signal));
      await work(current.control_token, controller.signal);
    } catch (error) {
      setNotice((error instanceof Error && error.name !== "AbortError" ? error.message :
        "The result was not confirmed.") + " Check the current state before trying again.");
      // Reads may refresh a stale token. Never automatically repeat a write.
      await refreshPolicy();
    } finally {
      window.clearTimeout(deadline);
      mutation.current = undefined;
      if (mounted.current) setBusy(false);
    }
  };

  const headers = (token: string) => ({ "Content-Type": "application/json", "X-Starlight-Control": token });

  const choose = (mode: "ask" | "system") => void act(async (token, signal) => {
    const result = await request("/loop/config", signal, { method: "POST", headers: headers(token),
      body: JSON.stringify({ execution_access: mode }) });
    const current = permission(await request("/loop/permissions", signal));
    setPolicy(current);
    setAvailable(true);
    if (result.ok !== true || result.status !== "ok" || result.persisted !== true ||
        record(result.changed).execution_access !== mode || current.mode !== mode) {
      throw new Error("Could not confirm the selected mode was saved.");
    }
    setNotice("Saved: " + current.label + ". Existing pending commands keep their own review.");
  }, "Saving approval mode…");

  const review = () => void act(async (token, signal) => {
    const result = await request("/loop/approvals", signal, { headers: headers(token) });
    const next = proposals(result.pending);
    setItems(next);
    setNotice(next.length ? "Review the exact command and working directory before choosing." : "No commands are waiting for approval.");
  }, "Loading pending commands…");

  const decide = (item: Proposal, approve: boolean) => void act(async (token, signal) => {
    const result = await request("/loop/approvals/decision", signal, {
      method: "POST", headers: headers(token), body: JSON.stringify({ item, approve }),
    });
    const receipt = record(result.receipt);
    if (result.ok !== true || receipt.id !== item.id || typeof receipt.status !== "string") {
      throw new Error("Execution was not confirmed.");
    }
    setItems((previous) => previous?.filter((entry) => entry.id !== item.id) ?? null);
    const exit = typeof receipt.returncode === "number" ? " · exit " + receipt.returncode : "";
    if (receipt.status === "completed" && receipt.returncode === 0) {
      setNotice(item.id + " · executed successfully" + exit + ".");
    } else if (receipt.status === "cancelled") {
      setNotice(item.id + " · rejected; command was not executed.");
    } else {
      setNotice(item.id + " · " + receipt.status.replace(/_/g, " ") + exit + ".");
    }
  }, approve ? "Waiting for the execution receipt…" : "Rejecting the command…");

  const disabled = busy || !online || !available || !policy;
  return <section className="mission-system mission-approvals" aria-labelledby="mission-review">
    <h2 id="mission-review">Approval settings</h2>
    <p>{policy?.label ?? "Reading current mode…"}</p>
    {!available && <span role="status">Approval controls are unavailable. {policy ? "The last confirmed setting is shown." : "Waiting for the local engine."}</span>}
    <div className="mission-access-options" role="group" aria-label="Approval mode">
      <button className="mission-outline" type="button" disabled={disabled} aria-pressed={policy?.mode === "ask"} onClick={() => choose("ask")}>Ask</button>
      <button className="mission-outline" type="button" disabled={disabled} aria-pressed={policy?.mode === "system"} onClick={() => choose("system")}>Full system access · all approved</button>
    </div>
    <span>Ask lets you approve or reject host actions. Full system access runs requested tools on this computer using your Linux account permissions. Your choice is saved.</span>
    <div className="mission-access-options">
      <button className="mission-outline" type="button" disabled={disabled} onClick={review}>
        Review pending{pendingCount !== null ? " (" + pendingCount + ")" : ""}
      </button>
    </div>
    <p className="mission-approval-notice" role="status">{notice}</p>
    {items !== null && <ul className="mission-review-list">{items.map((item) => <li key={item.id}>
      <div className="mission-chat-meta"><b>{item.id}</b><span>{typeof item.expires === "number" ? "Expires " + new Date(item.expires * 1000).toLocaleTimeString() : ""}</span></div>
      <p>Working directory</p><code>{item.cwd}</code>
      <p>Exact host command</p><pre>{item.command}</pre>
      <div className="mission-access-options">
        <button className="mission-outline" type="button" disabled={disabled} onClick={() => decide(item, false)}>Reject</button>
        <button className="mission-outline" type="button" disabled={disabled} onClick={() => decide(item, true)}>Approve and run</button>
      </div>
    </li>)}</ul>}
  </section>;
}
