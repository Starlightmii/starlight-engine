// Control client for /engine/ws. SSE /engine/events owns event ingestion.
// Supports stop_tts and synthetic_wake. Auto-reconnect with backoff;
// existing command queuing and connection status remain unchanged.
import { useHolo } from "../store/holo";

let ws: WebSocket | null = null;
let reconnectTimer: ReturnType<typeof setTimeout> | null = null;
let backoff = 1000;
let queue: string[] = [];
let started = false;

function url(): string {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  return `${proto}://${location.host}/engine/ws`;
}

export function sendWs(msg: Record<string, unknown>) {
  const data = JSON.stringify(msg);
  if (ws && ws.readyState === WebSocket.OPEN) {
    ws.send(data);
  } else {
    queue.push(data); // deliver on reconnect
  }
}

export function startWs() {
  if (started) return;
  started = true;
  connect();
}

function connect() {
  try {
    ws = new WebSocket(url());
  } catch {
    scheduleReconnect();
    return;
  }

  ws.onopen = () => {
    backoff = 1000;
    useHolo.setState({ wsConnected: true });
    // flush queued sends
    const q = queue;
    queue = [];
    q.forEach((d) => ws?.send(d));
  };

  // This socket receives the same EventBus frames as SSE plus _keepalive.
  // It has no separate control acknowledgements. Do not ingest a second
  // copy or replay older avatar/token frames over the authoritative feed.

  ws.onclose = () => {
    useHolo.setState({ wsConnected: false });
    scheduleReconnect();
  };

  ws.onerror = () => {
    ws?.close();
  };
}

function scheduleReconnect() {
  if (reconnectTimer) return;
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    backoff = Math.min(backoff * 2, 30000);
    connect();
  }, backoff);
}
