"""tui4 theme constants — Mono §R3.4 semantic roles + status glyph pairs.

Colors stay semantic (never decorative). Every status color ships with a
symbol so the UI survives color-blindness and monochrome degradation.
"""
STATUS_GLYPH = {
    "ok": "[green]◉[/green]",
    "err": "[red]✗[/red]",
    "warn": "[yellow]▲[/yellow]",
    "idle": "[dim]○[/dim]",
}
