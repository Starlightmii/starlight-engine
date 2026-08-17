#!/usr/bin/env python3
"""
Starlight Discovery Beacon — UDP broadcast on :8773
===================================================
Periodically broadcasts engine presence so other Starlight clients
(phones, laptops, dashboard) can discover the engine without config.

Beacons contain:
  - service name + version
  - HTTP / WS / SSE endpoints
  - list of available personas
  - timestamp

Run: python3 /home/starlight/Projects/starlight/engines/core/discovery_beacon.py
"""
import json
import os
import socket
import time
import logging

logging.basicConfig(level=logging.INFO,
                    format="%(asctime)s [beacon] %(levelname)s: %(message)s")
log = logging.getLogger("starlight.beacon")

ENGINE_PORT = int(os.environ.get("ENGINE_PORT", "8771"))
PERSONAS = os.environ.get("PERSONAS", "moonlight,zero_two").split(",")
BEACON_PORT = 8773


def build_packet():
    return json.dumps({
        "service": "starlight-engine",
        "version": "0.4",
        "host": socket.gethostname(),
        "endpoints": {
            "http": f"http://127.0.0.1:{ENGINE_PORT}",
            "ws":   f"ws://127.0.0.1:{ENGINE_PORT}/ws",
            "sse":  f"http://127.0.0.1:{ENGINE_PORT}/events",
        },
        "personas": PERSONAS,
        "ts": time.time(),
    }).encode()


def main():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)

    # Also listen for incoming discovery queries
    try:
        sock.bind(("", BEACON_PORT))
        sock.settimeout(1.0)
        log.info(f"Discovery beacon broadcasting on UDP :{BEACON_PORT}")
    except OSError:
        log.warning(f"Port {BEACON_PORT} busy — broadcast-only mode")

    packet = build_packet()
    count = 0
    try:
        while True:
            try:
                sock.sendto(packet, ("255.255.255.255", BEACON_PORT))
                sock.sendto(packet, ("127.0.0.1", BEACON_PORT))
                count += 1
            except Exception as e:
                log.debug(f"send failed: {e}")
            # Respond to any incoming queries
            try:
                data, addr = sock.recvfrom(4096)
                if data == b"WHO_IS_STARLIGHT":
                    sock.sendto(packet, addr)
            except socket.timeout:
                pass
            except Exception:
                pass
            time.sleep(5)
    except KeyboardInterrupt:
        log.info(f"Beacon stopped (sent {count} packets)")
    finally:
        sock.close()


if __name__ == "__main__":
    main()
