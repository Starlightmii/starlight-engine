"""Extract readable text from Textual SVG screenshots into .txt files."""
import html
import os
import re
import sys

SRC = "/home/starlight/Projects/starlight/docs/report-latest/screenshots"
DST = "/home/starlight/Projects/starlight/docs/report-latest/evidence/panel-text"
os.makedirs(DST, exist_ok=True)


def render(path: str) -> str:
    svg = open(path).read()
    rows: dict[float, list[tuple[float, str]]] = {}
    for m in re.finditer(
        r'<text[^>]*x="([\d.]+)"[^>]*y="([\d.]+)"[^>]*>(.*?)</text>', svg, re.S
    ):
        x, y, t = float(m.group(1)), float(m.group(2)), html.unescape(re.sub(r"<[^>]+>", "", m.group(3)))
        rows.setdefault(round(y / 10.0), []).append((x, t))
    out = []
    for key in sorted(rows):
        line = "".join(t for _x, t in sorted(rows[key]))
        out.append(line.rstrip())
    return "\n".join(out)


for name in sorted(os.listdir(SRC)):
    if not name.endswith(".svg"):
        continue
    text = render(os.path.join(SRC, name))
    with open(os.path.join(DST, name.replace(".svg", ".txt")), "w") as f:
        f.write(text + "\n")
    print("wrote", name)
