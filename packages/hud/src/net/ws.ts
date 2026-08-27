// WS client for /engine/ws — pre-existing engine WebSocket.
// Supports: force_persona (real TTS voice switch), stop_tts (UI stop button),
// synthetic_wake (test). Auto-reconnect with backoff; queues sends while down.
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

  ws.onmessage = (ev) => {
    try {
      const data = JSON.parse(ev.data);
      // WS events use the same shape as SSE — feed the same tolerant parser
      if (data && typeof data === "object" && data.event) {
        useHolo.getState().ingest(data.event, data);
      }
    } catch {
      /* tolerant: ignore malformed */
    }
  };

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
