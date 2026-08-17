#!/usr/bin/env python3
"""
daily_system_digest.py — Smart daily system health digest.
Outputs a structured summary with trends, anomalies, and recommendations.
Zero AI tokens used — pure analysis from collected data.
"""
import json, os, subprocess, time
from pathlib import Path

HOME = os.environ.get("HOME", "/home/starlight")
CRIT_LOG = Path(f"{HOME}/.cerebrum/logs/critical_alerts.log")
GPU_HISTORY = Path("/tmp/.gpu_history.json")

def run(cmd, timeout=10):
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.stdout.strip()
    except Exception:
        return ""

def get_gpu_trend():
    """Track GPU memory trend over runs."""
    history = []
    if GPU_HISTORY.exists():
        try:
            history = json.loads(GPU_HISTORY.read_text())
        except Exception:
            pass
    
    gpu = run(["nvidia-smi", "--query-gpu=memory.used,memory.total,memory.free,temperature.gpu",
               "--format=csv,noheader,nounits"])
    if gpu:
        parts = gpu.split(",")
        used, total, free, temp = [p.strip() for p in parts]
        entry = {
            "time": time.strftime("%H:%M"),
            "used_mb": float(used),
            "total_mb": float(total),
            "pct": round(float(used)/float(total)*100, 1) if float(total)>0 else 0,
            "temp": temp,
            "free_mb": float(free),
        }
        history.append(entry)
        history = history[-24:]  # Keep last 24 entries
        GPU_HISTORY.write_text(json.dumps(history, indent=2))
    
    return history

def get_alerts_today():
    """Count today's critical alerts by type."""
    today = time.strftime("%Y-%m-%d")
    counts = {}
    if CRIT_LOG.exists():
        for line in CRIT_LOG.read_text().split("\n"):
            if today in line and "CRITICAL:" in line:
                parts = line.split("CRITICAL:")[-1].split("—")
                if len(parts) >= 2:
                    title = parts[0].strip()[:40]
                    counts[title] = counts.get(title, 0) + 1
    return counts

def get_uptime_days():
    out = run(["uptime", "-p"])
    return out

def get_cerebrum_health():
    out = run([f"{HOME}/.cerebrum/venv/bin/python3",
               f"{HOME}/.cerebrum/cerebrum.py", "--status"], timeout=30)
    if not out:
        return "Not running ❌"
    for line in out.split("\n"):
        if "Phase:" in line:
            phase = line.split("Phase:")[-1].strip()
            return f"{phase}"
    return "Running ✅"

def main():
    print("════════════════════════════════════")
    print(f"  📊 SYSTEM DIGEST  |  {time.strftime('%A, %Y-%m-%d %H:%M')}")
    print("════════════════════════════════════")
    print()
    
    # Uptime
    print(f"⏱ Uptime: {get_uptime_days()}")
    
    # GPU
    history = get_gpu_trend()
    if history:
        latest = history[-1]
        icon = "🔴" if latest["pct"] >= 90 else "🟡" if latest["pct"] >= 80 else "🟢"
        print(f"🎮 GPU: {icon} {latest['pct']}%  |  {latest['temp']}°C  |  {latest['free_mb']:.0f} MB free")
        if len(history) >= 2:
            trend = history[-1]["pct"] - history[0]["pct"]
            trend_str = f"+{trend:.1f}%" if trend > 0 else f"{trend:.1f}%"
            print(f"   Trend (24 samples): {trend_str}")
    
    # Disk
    disk = run(["df", "-hP", "/", "/run/media/starlight/Data Storage"])
    for line in disk.split("\n")[1:]:
        if line.strip():
            parts = line.split()
            for i, p in enumerate(parts):
                if p.endswith("%"):
                    pct = int(p.replace("%", ""))
                    icon = "🔴" if pct >= 90 else "🟡" if pct >= 80 else "🟢"
                    mount = " ".join(parts[i+1:])
                    print(f"💽 {mount}: {icon} {p} used ({parts[i-1]} free)")
                    break
    
    # Memory
    mem = run(["free", "-h"])
    for line in mem.split("\n")[1:3]:
        parts = line.split()
        if len(parts) >= 3:
            label = parts[0].replace(":", "")
            print(f"💾 {label}: {parts[2]} used / {parts[1]} total")
    
    # Cerebrum
    print(f"🧠 Cerebrum: {get_cerebrum_health()}")
    
    # Alerts today
    alerts = get_alerts_today()
    if alerts:
        print(f"\n⚠️ Today's Critical Alerts ({sum(alerts.values())} total):")
        for title, count in sorted(alerts.items(), key=lambda x: -x[1]):
            print(f"   ×{count}  {title}")
    else:
        print("\n✅ Today's Critical Alerts: None")
    
    # Recommendations
    print("\n💡 Recommendations:")
    disk_pct = 0
    for line in disk.split("\n"):
        if "Data Storage" in line:
            for p in line.split():
                if p.endswith("%"):
                    disk_pct = int(p.replace("%", ""))
                    break
    
    if disk_pct >= 85:
        print("   🔴 Data disk nearing capacity! Free up space soon.")
    if alerts:
        print("   🟡 Review today's alerts for potential issues.")
    print("   🟢 System health looks normal." if not alerts and disk_pct < 85 else "")
    
    print()
    print("════════════════════════════════════")

if __name__ == "__main__":
    main()
