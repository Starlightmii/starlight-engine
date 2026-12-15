#!/usr/bin/env python3
"""tui_shoot — screenshot harness for the Starlight TUI (design loop's eyes).

Headless-captures the login screen and every F1-F8 page of engines/voice/tui4
and writes, per panel:
  <tag>.svg   Textual's own vector render (source of truth)
  <tag>.png   rasterised via rsvg-convert (for the vision agent)
  <tag>.txt   text rebuilt from the SVG's positioned <text> nodes, each line
              annotated with the fill colours used — lets a non-vision model
              read layout + colour emphasis without seeing pixels

Usage:  python3 scripts/tui_shoot.py [out_dir]
        default out_dir: ~/.cache/starlight/tui_shots/round_live
Deps:   repo venv python + textual + rsvg-convert.  Never touches live services.
"""
import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "engines" / "voice"))
sys.path.insert(0, str(ROOT))

PANELS = [  # (binding, page shown in tab bar)
    ("f1", "DASH"), ("f2", "CHAT"), ("f3", "WORKERS"), ("f4", "MICLAB"),
    ("f5", "SETTINGS"), ("f6", "DOCTOR"), ("f7", "MEMORY"), ("f8", "STT"),
]
DEFAULT_OUT = Path.home() / ".cache" / "starlight" / "tui_shots" / "round_live"

_TEXT_RE = re.compile(r"<text((?:\s+[\w:-]+=\"[^\"]*\")*)>(.*?)</text>", re.S)
_RECT_RE = re.compile(r"<rect((?:\s+[\w:-]+=\"[^\"]*\")*)\s*/?>")
_TSPAN_RE = re.compile(r"<tspan((?:\s+[\w:-]+=\"[^\"]*\")*)>(.*?)</tspan>", re.S)
_ATTR_RE = re.compile(r"\b([\w:-]+)=\"([^\"]*)\"")
# Textual's SVG gives every cell its own <text> carrying clip-path="url(#...-line-N)".
# Using that line id (not the y coord) keeps 24fps animation frames from bleeding
# into one visual row when the dump is rebuilt.
_CLIP_RE = re.compile(r'clip-path="url\(#.*?-line-(\d+)\)"')


# Textual's SVG geometry: line pitch 24.4px; a text baseline sits at
# y = TEXT_BASE + LINE_H*n and a cell rect's top at y = RECT_TOP + LINE_H*n.
# Both origins must be subtracted before dividing, or text and rects resolve to
# adjacent rows and every chip colour bleeds one row up/down.
LINE_H = 24.4
TEXT_BASE = 20.0
RECT_TOP = 1.5

_NUM_RE = re.compile(r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?")


def _num(raw: str | None, default: float = 0.0) -> float:
    """Leading numeric value of an SVG coord — absent, or suffixed with a unit
    (px/em/pt/%), still parses; anything non-numeric falls back to default."""
    m = _NUM_RE.search(raw or "")
    if not m:
        return default
    try:
        return float(m.group())
    except ValueError:
        return default


def _row_of(y: float, origin: float) -> int:
    return int(round((y - origin) / LINE_H))


def _attrs(chunk: str) -> dict[str, str]:
    return dict(_ATTR_RE.findall(chunk))


def _row_index(digit: str | None, y_raw: str | None) -> int:
    """Textual's line id when present, else derive the row from y."""
    if digit is not None:
        try:
            return int(digit)
        except ValueError:
            pass
    return _row_of(_num(y_raw, TEXT_BASE), TEXT_BASE)


def _clean(fragment: str) -> str:
    """Un-escape an SVG text run WITHOUT stripping spaces — the topbar joins
    its tokens with literal '  ', so trimming them invents run-on text."""
    txt = re.sub(r"<[^>]*>", "", fragment)
    txt = (txt.replace("&amp;", "&").replace("&lt;", "<")
           .replace("&gt;", ">").replace("&quot;", '"')
           .replace("&nbsp;", " ").replace("&#160;", " ")
           .replace("&#27;", ""))
    return txt.rstrip("\n")


def svg_to_grid(svg: Path) -> str:
    """Rebuild the actual terminal screen as a plain cell grid from the SVG.

    Textual emits one <text> per cell run with x/y on a fixed char grid, so
    mapping x/char_w -> column and y/line_h -> row reproduces exactly what a
    human sees. This replaces the earlier concatenation dump, which lied in
    two ways: same-cell overlays (wordmark spark, 24fps animation) doubled
    their text, and colour-only tagging made background-separated chips look
    run-on. Overlays lose to the last-drawn run, as on a real screen.

    The SVG is generated locally by our own app inside this run (not
    untrusted input); the regex pre-pass means no external entity ever
    reaches a parser, and every malformed node is skipped rather fatal.
    """
    try:
        src = svg.read_text(encoding="utf-8")
    except OSError:
        return "<unreadable screenshot>"
    cells: dict[tuple[int, int], str] = {}
    runs: list[tuple[int, float, str]] = []
    for m in _TEXT_RE.finditer(src):
        attrs = m.group(1)
        t_el = _attrs(attrs)
        clip = _CLIP_RE.search(attrs.replace(" ", ""))
        row = _row_index(clip.group(1) if clip else None, t_el.get("y"))
        for raw_attrs, raw_txt in ([(s.group(1), s.group(2))
                                    for s in _TSPAN_RE.finditer(m.group(2))]
                                   or [(attrs, m.group(2))]):
            txt = _clean(raw_txt)
            if not txt:
                continue
            x = _num(_attrs(raw_attrs).get("x"), _num(t_el.get("x")))
            runs.append((row, x, txt))
    cw = _char_width(runs) or 12.2
    for row, x, txt in runs:  # later draws win, matching painter order
        try:
            col = int(round(x / cw))
        except (ZeroDivisionError, OverflowError, ValueError):
            continue
        for i, ch in enumerate(txt):
            cells[(row, col + i)] = ch
    rows = sorted({r for r, _c in cells})
    if not rows:
        return "<empty screen>"
    out = []
    for row in range(min(rows), max(rows) + 1):
        cols = [c for r, c in cells if r == row]
        if not cols:
            out.append("")
            continue
        width = max(cols) + 1
        out.append("".join(cells.get((row, c), " ") for c in range(width))
                   .rstrip())
    return "\n".join(out)


def svg_to_text(svg: Path) -> str:
    """Colour-tagged companion to svg_to_grid (which colours, not just glyphs)."""
    try:
        src = svg.read_text(encoding="utf-8")
    except OSError:
        return "<unreadable screenshot>"
    texts: list[tuple[int, float, float, str, str]] = []  # row,x0,x1,txt,fwd
    for m in _TEXT_RE.finditer(src):
        attrs = m.group(1)
        t_el = _attrs(attrs)
        clip = _CLIP_RE.search(attrs.replace(" ", ""))
        row = _row_index(clip.group(1) if clip else None, t_el.get("y"))
        base_x = _num(t_el.get("x"))
        base_fill = t_el.get("fill", "")
        width = _num(t_el.get("textLength"))
        inner = m.group(2)
        spans = list(_TSPAN_RE.finditer(inner))
        runs = ([(s.group(1), s.group(2)) for s in spans] or [(attrs, inner)])
        for raw_attrs, raw_txt in runs:
            el = _attrs(raw_attrs)
            txt = _clean(raw_txt)
            if not txt:
                continue
            x0 = _num(el.get("x"), base_x)
            w = _num(el.get("textLength"), width) or len(txt) * 12.2
            texts.append((row, x0, x0 + w, txt, el.get("fill", base_fill)))
    bgs = _bg_rects(src)
    cw = _char_width([(r, x, t) for r, _x1, x, t, _f in texts]) or 12.2
    by_row: dict[int, list[tuple[float, float, str, str]]] = {}
    for row, x0, x1, txt, fwd in texts:
        by_row.setdefault(row, []).append((x0, x1, txt, fwd))
    out: list[str] = []
    for row in sorted(by_row):
        out.append(_fmt_row(_merge(sorted(by_row[row], key=lambda c: c[0]), cw),
                            bgs.get(row, []), cw))
    return "\n".join(out)


def _char_width(texts) -> float:
    xs = sorted({round(t[1], 2) for t in texts})
    gaps = [round(b - a, 2) for a, b in zip(xs, xs[1:], strict=False)
            if 1.0 < b - a < 40]
    if not gaps:
        return 12.2
    g = gaps[0]
    for cand in sorted(set(gaps)):
        if all(abs((r / cand) - round(r / cand)) < 0.08 for r in gaps):
            g = cand
            break
    return g


def _merge(sorted_runs, cw):
    """Collapse runs sharing cells; later (top-drawn) run wins per overlap."""
    placed: list[list] = []  # [x0, x1, txt, fwd]
    for x0, x1, txt, fwd in sorted_runs:
        placed.append([x0, x1, txt, fwd])
    out: list[list] = []
    for cur in placed:
        clash = [p for p in out if p[0] < cur[1] - 0.5 and cur[0] < p[1] - 0.5]
        if not clash:
            out.append(cur)
            continue
        # overlay draws on top of what it covers; keep the rest intact
        for p in clash:
            if p[0] < cur[0] - 0.5:
                out.append([p[0], cur[0], p[2], p[3]])
            if p[1] > cur[1] + 0.5:
                out.append([cur[1], p[1], p[2], p[3]])
            out.remove(p)
        out.append(cur)
    return sorted(out, key=lambda p: p[0])


def _bg_rects(src: str) -> dict[int, list[tuple[float, float, str]]]:
    """row -> [(x0, x1, colour)] of painted cell backgrounds (the chip fills)."""
    rows: dict[int, list[tuple[float, float, str]]] = {}
    for m in _RECT_RE.finditer(src):
        el = _attrs(m.group(1))
        colour = el.get("fill", "")
        y = el.get("y")
        if not colour or colour.lower() in ("none", "#000000") or y is None:
            continue
        x0 = _num(el.get("x"))
        row = _row_of(_num(y, RECT_TOP), RECT_TOP)
        rows.setdefault(row, []).append((x0, x0 + _num(el.get("width")), colour))
    return rows


def _fmt_row(runs, bg_runs, cw) -> str:
    parts: list[str] = []
    prev_end = 0.0
    for x0, x1, txt, fwd in runs:
        try:
            gap = int(round((x0 - prev_end) / cw))
        except (ZeroDivisionError, OverflowError, ValueError):
            gap = 0
        if gap > 0:
            parts.append(" " * min(gap, 40))
        bg = next((c for bx0, bx1, c in bg_runs
                   if bx0 <= x0 + 0.5 < bx1), "")
        tags = "/".join(t for t in (fwd, bg) if t)
        parts.append(f"{txt}‹{tags}›" if tags else txt)
        prev_end = max(prev_end, x1)
    return "".join(parts).rstrip()





def main() -> int:
    import asyncio

    from tui4.app import StarlightApp

    out = Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_OUT
    out.mkdir(parents=True, exist_ok=True)

    async def run() -> None:
        app = StarlightApp()
        async with app.run_test(size=(160, 46)) as pilot:
            await pilot.pause(0.6)
            app.save_screenshot(str(out / "login.svg"))
            for ch in "starlight":
                await pilot.press(ch)
            await pilot.press("enter")
            for _ in range(35):
                await pilot.pause(0.12)
            for key, label in PANELS:
                await pilot.press(key)
                for _ in range(8):
                    await pilot.pause(0.15)
                app.save_screenshot(str(out / f"{key.upper()}.svg"))
                print(f"shot {key.upper():4s} {label}")

    try:
        asyncio.run(run())
    except Exception as exc:  # report, don't traceback-dump into the loop log
        print(f"CAPTURE FAILED: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    ok = True
    for svg in sorted(out.glob("*.svg")):
        png = svg.with_suffix(".png")
        png.unlink(missing_ok=True)   # out/ persists across runs: never let a
                                      # stale PNG stand in for one we failed to write
        if shutil.which("rsvg-convert"):
            rc = subprocess.run(["rsvg-convert", "-w", "1600", str(svg),
                                 "-o", str(png)], check=False).returncode
            if rc != 0 or not png.exists():
                print(f"rsvg-convert FAILED for {svg.name} (rc={rc}); "
                      f"no PNG written", file=sys.stderr)
                ok = False
        else:
            print("rsvg-convert missing; PNG step skipped", file=sys.stderr)
            ok = False
        svg.with_suffix(".screen").write_text(svg_to_grid(svg) + "\n")
        svg.with_suffix(".txt").write_text(svg_to_text(svg))
        print(f"wrote {svg.stem}.png/.screen/.txt" if png.exists()
              else f"wrote {svg.stem}.screen/.txt (PNG MISSING)")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
