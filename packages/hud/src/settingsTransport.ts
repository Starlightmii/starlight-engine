export type Obj = Record<string, unknown>;
export const object = (value: unknown): Obj => value !== null && typeof value === "object" && !Array.isArray(value) ? value as Obj : {};
export const text = (value: unknown, fallback = "") => typeof value === "string" ? value.slice(0, 500) : fallback;
export const cleanError = (value: unknown, secret = "") => {
  const raw = value instanceof Error ? value.message : String(value);
  return (secret ? raw.split(secret).join("[redacted]") : raw).slice(0, 300);
};
export async function settingsRequest(path: string, payload?: Obj, options: {signal?: AbortSignal; timeoutMs?: number} = {}): Promise<Obj> {
  const controller = new AbortController();
  const abort = () => controller.abort();
  if (options.signal?.aborted) controller.abort();
  options.signal?.addEventListener("abort", abort, {once:true});
  const timer = setTimeout(abort, options.timeoutMs ?? 30000);
  const secret = typeof payload?.api_key === "string" ? payload.api_key : "";
  try {
    const headers: Record<string, string> = {"Content-Type":"application/json"};
    if (payload) {
      const response = await fetch("/loop/permissions", {signal:controller.signal, cache:"no-store", credentials:"same-origin", redirect:"error"});
      const auth = object(await response.json());
      if (!response.ok || typeof auth.control_token !== "string" || !auth.control_token)
        throw new Error("Settings authorization is unavailable. Refresh before trying again.");
      headers["X-Starlight-Control"] = auth.control_token;
    }
    const response = await fetch("/loop"+path, {method:payload?"POST":"GET", headers,
      body:payload?JSON.stringify(payload):undefined, signal:controller.signal, cache:"no-store", credentials:"same-origin", redirect:"error"});
    let raw: Obj;
    try {raw=object(await response.json());} catch {throw new Error("The engine did not return a settings response.");}
    if (!response.ok) throw new Error(cleanError(typeof raw.error==="string"?raw.error:"Settings request failed (HTTP "+response.status+").", secret));
    return raw;
  } catch(error) {
    if(controller.signal.aborted) throw new Error("Request not confirmed. Refresh saved settings before retrying.");
    throw new Error(cleanError(error,secret));
  } finally {
    clearTimeout(timer);
    options.signal?.removeEventListener("abort",abort);
  }
}
