"""Cyber recon — defensive security awareness (GOAL.md Workstream J).

Read-only, defensive reconnaissance of the local machine and network. No
offensive tooling — this is about knowing her own perimeter so she can warn
Starlight. All commands are safe, non-mutating queries.

  - listening ports (what's exposed)
  - firewall status
  - devices on the local network (ARP)
  - public IP + geolocation
"""
from __future__ import annotations

import logging
import subprocess

logger = logging.getLogger("cyber")


def _run(cmd: str, timeout: float = 8.0) -> str:
    try:
        r = subprocess.run(cmd, shell=True, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip()
    except Exception as e:
        logger.warning(f"cyber: {cmd[:40]} failed: {str(e)[:50]}")
        return ""


def listening_ports() -> str:
    """What ports are open/listening (the attack surface)."""
    out = _run("ss -tlnp 2>/dev/null | awk 'NR>1 {print $4}' | sort -u | head -15")
    if not out:
        return "I couldn't read the open ports."
    ports = []
    for line in out.splitlines():
        port = line.rsplit(":", 1)[-1]
        if port.isdigit():
            ports.append(port)
    ports = sorted(set(ports), key=int)
    if not ports:
        return "No listening ports found."
    return "Listening ports: " + ", ".join(ports[:12]) + "."


def firewall_status() -> str:
    """Is a firewall active?"""
    ufw = _run("sudo -n ufw status 2>/dev/null | head -1")
    if ufw and "active" in ufw.lower() and "inactive" not in ufw.lower():
        return "The firewall is active."
    nft = _run("systemctl is-active nftables firewalld 2>/dev/null")
    if "active" in nft and "inactive" not in nft:
        return "A firewall service is active."
    return "No firewall is active — the machine is relying on the router's protection."


def network_devices() -> str:
    """Devices on the local network via ARP."""
    out = _run("ip neigh show 2>/dev/null | grep -c REACHABLE")
    if out and out.isdigit():
        n = int(out)
        return f"I see {n} active device{'s' if n != 1 else ''} on the local network."
    return "I couldn't count the devices on the network."


def public_ip() -> str:
    """Public IP + where it resolves to."""
    try:
        from location import get_location
        d = get_location()
        if d:
            return f"Public IP {d.get('query','?')} in {d.get('city','?')}, {d.get('country','?')}."
    except Exception:
        pass
    return "I couldn't read the public IP."


def security_summary() -> str:
    """Spoken-ready defensive security overview."""
    parts = [firewall_status(), network_devices()]
    return " ".join(parts)


if __name__ == "__main__":
    logging.basicConfig(level=logging.WARNING)
    print("PORTS:", listening_ports())
    print("FIREWALL:", firewall_status())
    print("DEVICES:", network_devices())
    print("IP:", public_ip())
    print("\nSUMMARY:", security_summary())
