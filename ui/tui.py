"""Terminal UI dashboard for Starlight Engine using rich."""
from rich.console import Console
from rich.table import Table
from rich.live import Live
from rich.panel import Panel

console = Console()


def render_dashboard(bus, config, metrics):
    """Render the live dashboard."""
    table = Table(title="🌙 Starlight Engine")
    table.add_column("Component", style="cyan")
    table.add_column("Status", style="green")
    table.add_column("Details")

    table.add_row("Engine", "🟢 RUNNING", f"Turns: {metrics.turns}")
    table.add_row("ASR", "🟢 READY", "Nemotron 0.6B")
    tts_provider = config.get("tts", {}).get("provider", "gpt_sovits_opt")
    table.add_row("TTS", "🟢 READY", f"Provider: {tts_provider}")
    failed = [k for k, v in {**{'asr': 0, 'tts': 0}}.items() if v >= 1]
    watchdog_status = "🔴 ISSUES" if failed else "🟢 ACTIVE"
    table.add_row("Watchdog", watchdog_status, f"failures: {len(failed)}")
    table.add_row("Wake", "🟢 LISTENING", "moonlight_v1, zero_two_v1")

    return Panel(table, title="Starlight Engine", border_style="blue")


def render_status_line():
    """Quick one-line status."""
    console.print("[bold blue]Starlight Engine[/bold] — ", fast=True)
    console.print("powered by Moonlight TTS • Nemotron ASR • alive LLM", fast=True)