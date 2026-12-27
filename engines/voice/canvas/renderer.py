"""Render HTML, Markdown, images, structured data and code for Starlight Canvas.

Only local content is rendered. Every generated document is a standalone,
offline HTML page with a strict Content-Security-Policy (no remote scripts,
no remote connections by default). Markdown has a pure-stdlib fallback when
the optional ``markdown`` package is unavailable. Reports are persisted as
ordinary HTML under ``data/canvas_reports/<timestamp>_<slug>.html``.
"""
from __future__ import annotations

import base64
from datetime import datetime
import html
import json
import os
from pathlib import Path
import re
import secrets
import tempfile

try:  # optional, available in the project venv
    import markdown as _markdown_module
except Exception:  # pragma: no cover - stdlib fallback is exercised directly
    _markdown_module = None

try:  # optional
    import yaml as _yaml_module
except Exception:  # pragma: no cover
    _yaml_module = None

try:  # optional syntax highlighter
    from pygments import highlight as _pygments_highlight
    from pygments.formatters import HtmlFormatter as _PygmentsFormatter
    from pygments.lexers import get_lexer_by_name as _pygments_lexer
except Exception:  # pragma: no cover
    _pygments_highlight = None
    _pygments_lexer = None
    _PygmentsFormatter = None


ROOT = Path(__file__).resolve().parents[3]
DATA_ROOT = ROOT / "data"
REPORTS_DIR = DATA_ROOT / "canvas_reports"
# Tests may monkeypatch ALLOWED_ROOTS or set STARLIGHT_CANVAS_ALLOWED_ROOTS.
ALLOWED_ROOTS = None

MAX_TEXT_BYTES = 512 * 1024
MAX_IMAGE_BYTES = 8 * 1024 * 1024
MAX_REPORT_BYTES = 8 * 1024 * 1024
HISTORY_LIMIT = 100
SANDBOX = "allow-scripts allow-same-origin"

CSP_BASE = (
    "default-src 'none'; img-src data: blob:; style-src 'unsafe-inline'; "
    "font-src data:; script-src 'none'; connect-src 'none'; media-src 'none'; "
    "object-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'"
)
CSP_REMOTE_ENABLED = (
    "default-src 'none'; img-src data: blob: https:; style-src 'unsafe-inline' https:; "
    "font-src data: https:; script-src 'unsafe-inline' https:; connect-src 'none'; "
    "media-src 'none'; object-src 'none'; frame-src 'none'; base-uri 'none'; "
    "form-action 'none'"
)
CSP_SCRIPTS_ENABLED = (
    "default-src 'none'; img-src data: blob:; style-src 'unsafe-inline'; "
    "font-src data:; script-src 'unsafe-inline'; connect-src 'none'; media-src 'none'; "
    "object-src 'none'; frame-src 'none'; base-uri 'none'; form-action 'none'"
)

IMAGE_MIMES = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".svg": "image/svg+xml",
}
MARKDOWN_EXTS = {".md", ".markdown", ".mdown"}
HTML_EXTS = {".html", ".htm"}
JSON_EXTS = {".json"}
YAML_EXTS = {".yaml", ".yml"}
LANGUAGE_BY_EXT = {
    ".py": "python", ".pyw": "python", ".js": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".ts": "typescript", ".tsx": "tsx", ".jsx": "jsx",
    ".sh": "bash", ".bash": "bash", ".zsh": "bash", ".fish": "fish",
    ".c": "c", ".h": "c", ".cpp": "cpp", ".hpp": "cpp", ".cc": "cpp",
    ".rs": "rust", ".go": "go", ".java": "java", ".kt": "kotlin",
    ".rb": "ruby", ".php": "php", ".css": "css", ".scss": "scss",
    ".sql": "sql", ".toml": "toml", ".ini": "ini", ".cfg": "ini",
    ".xml": "xml", ".csv": "csv", ".tsv": "tsv", ".txt": "text",
    ".log": "text", ".yaml": "yaml", ".yml": "yaml", ".json": "json",
    ".env": "bash", ".dockerfile": "docker", ".qml": "qml",
}


class CanvasRenderError(ValueError):
    """Invalid Canvas render request (HTTP 400)."""
    status = 400


class CanvasPathError(CanvasRenderError):
    """Path is missing, not regular, or outside the allowed read roots."""
    status = 400


class CanvasFileError(CanvasRenderError):
    """File cannot be safely read or decoded."""


CSS = r"""
:root{
  color-scheme: dark;
  --bg0:#04070d; --bg1:#08131f; --glass:rgba(12,26,42,.78);
  --glass-edge:rgba(110,210,255,.22); --fg:#dceeff; --muted:#8fb4cc;
  --accent:#5fd0ff; --accent2:#8b7dff; --warn:#ffcc66; --err:#ff7b8f;
  --code-bg:rgba(2,8,15,.82); --table-line:rgba(120,200,240,.14);
}
*{box-sizing:border-box}
html,body{margin:0;padding:0;min-height:100%;background:
  radial-gradient(1100px 700px at 18% -10%,rgba(52,150,230,.16),transparent 62%),
  radial-gradient(900px 600px at 100% 0%,rgba(139,125,255,.14),transparent 58%),
  linear-gradient(160deg,var(--bg1),var(--bg0) 72%);
  color:var(--fg);font-family:"Inter","Segoe UI",system-ui,-apple-system,"Noto Sans",sans-serif;
  font-size:15px;line-height:1.62;-webkit-font-smoothing:antialiased}
body{padding:clamp(14px,3vw,34px)}
a{color:var(--accent);text-decoration:none}
a:hover{text-decoration:underline}
.shell-card{max-width:1080px;margin:0 auto;padding:clamp(16px,3vw,30px);
  background:linear-gradient(150deg,var(--glass),rgba(6,14,25,.86));
  border:1px solid var(--glass-edge);border-radius:18px;
  box-shadow:0 24px 80px rgba(0,0,0,.55),inset 0 1px 0 rgba(255,255,255,.05)}
h1,h2,h3,h4,h5,h6{line-height:1.25;letter-spacing:.01em;margin:1.35em 0 .55em;color:#eaf7ff}
h1{font-size:clamp(1.6rem,3.4vw,2.25rem);border-bottom:1px solid var(--glass-edge);padding-bottom:.35em}
h2{font-size:1.35rem;color:#bfeaff}
h3{font-size:1.12rem;color:#a9dfff}
p{margin:.7em 0}
ul,ol{padding-left:1.45em;margin:.6em 0}
li{margin:.25em 0}
li.task-item{list-style:none;margin-left:-1.25em}
li.task-item input{accent-color:var(--accent);margin-right:.5em;transform:translateY(1px)}
blockquote{margin:.9em 0;padding:.35em 1em;border-left:3px solid var(--accent);
  background:rgba(95,208,255,.07);border-radius:0 10px 10px 0;color:#b9d9ec}
hr{border:0;border-top:1px solid var(--glass-edge);margin:1.3em 0}
code,kbd,pre,samp{font-family:"JetBrains Mono","Fira Code","Cascadia Code",ui-monospace,SFMono-Regular,Menlo,monospace}
code{background:rgba(95,208,255,.10);border:1px solid rgba(95,208,255,.16);
  border-radius:6px;padding:.1em .38em;font-size:.9em;color:#9fe4ff}
pre{background:var(--code-bg);border:1px solid var(--glass-edge);border-radius:12px;
  padding:14px 16px;overflow:auto;font-size:.88em;line-height:1.55;
  box-shadow:inset 0 0 0 1px rgba(255,255,255,.02)}
pre code{background:none;border:0;padding:0;color:#d9f2ff;font-size:1em}
table{border-collapse:separate;border-spacing:0;width:100%;margin:1em 0;
  border:1px solid var(--glass-edge);border-radius:12px;overflow:hidden}
th,td{padding:9px 12px;text-align:left;border-bottom:1px solid var(--table-line)}
th{background:rgba(95,208,255,.11);color:#c9eeff;font-weight:600}
tr:last-child td{border-bottom:0}
tbody tr:nth-child(even){background:rgba(255,255,255,.018)}
img{max-width:100%;height:auto;border-radius:10px}
.meta-bar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:0 0 14px}
.chip{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:999px;
  background:rgba(95,208,255,.09);border:1px solid rgba(95,208,255,.2);
  color:#a9dbef;font-size:12px;letter-spacing:.02em}
.chip strong{color:#e4f6ff;font-weight:600}
.viewer{position:relative}
.viewer .toolbar{display:flex;flex-wrap:wrap;align-items:center;gap:10px;
  justify-content:space-between;margin-bottom:12px;padding:10px 12px;
  background:rgba(8,20,34,.72);border:1px solid var(--glass-edge);border-radius:12px}
.zoom{display:inline-flex;align-items:center;gap:4px;flex-wrap:wrap}
.zoom label{cursor:pointer;padding:4px 9px;border-radius:8px;font-size:12px;
  border:1px solid transparent;color:var(--muted);user-select:none}
.zoom label:hover{color:#e6f7ff;background:rgba(95,208,255,.08)}
.zoom-radio{position:absolute;opacity:0;pointer-events:none}
#ZZ75:checked ~ .toolbar label[for="ZZ75"],
#ZZ100:checked ~ .toolbar label[for="ZZ100"],
#ZZ125:checked ~ .toolbar label[for="ZZ125"],
#ZZ150:checked ~ .toolbar label[for="ZZ150"],
#ZZ200:checked ~ .toolbar label[for="ZZ200"]{
  color:#06141f;background:var(--accent);border-color:var(--accent);font-weight:600}
.stage{overflow:auto;max-height:calc(100vh - 150px);border-radius:14px}
.viewer .content{transform-origin:top left}
#ZZ75:checked ~ .stage .content{zoom:.75}
#ZZ100:checked ~ .stage .content{zoom:1}
#ZZ125:checked ~ .stage .content{zoom:1.25}
#ZZ150:checked ~ .stage .content{zoom:1.5}
#ZZ200:checked ~ .stage .content{zoom:2}
.stage img{display:block;margin:0 auto;background:
  repeating-conic-gradient(rgba(255,255,255,.035) 0% 25%,transparent 0% 50%) 50% / 18px 18px;
  padding:8px;max-width:100%}
pre.code-block{margin:0}
.code-frame{border:1px solid var(--glass-edge);border-radius:14px;overflow:hidden;background:var(--code-bg)}
.code-head{display:flex;align-items:center;justify-content:space-between;gap:10px;
  padding:8px 12px;background:rgba(95,208,255,.08);border-bottom:1px solid var(--glass-edge);
  font-size:12px;color:var(--muted)}
.code-head .lang{color:#bfeaff;font-weight:600;letter-spacing:.06em;text-transform:uppercase}
pre.code-block{padding:14px 16px;border:0;border-radius:0;max-height:calc(100vh - 230px);background:transparent}
.tok-kw,.tok-k{color:#8bd8ff;font-weight:600}
.tok-s,.tok-s1,.tok-s2,.tok-sd{color:#a8e6a1}
.tok-c,.tok-c1,.tok-cm,.tok-cp{color:#6e8aa0;font-style:italic}
.tok-n,.tok-m,.tok-mi,.tok-mf,.tok-mh{color:#ffc978}
.tok-o,.tok-p{color:#ff9ecb}
.tok-nc,.tok-nf,.tok-nn{color:#c1a8ff}
.tok-nt{color:#7fe3ff}
.text-frame{white-space:pre-wrap;word-break:break-word;background:var(--code-bg);
  border:1px solid var(--glass-edge);border-radius:12px;padding:14px 16px;margin:0;
  font-size:.9em;line-height:1.55}
.badge{display:inline-block;padding:2px 8px;border-radius:999px;font-size:11px;
  background:rgba(95,208,255,.12);color:#a9e4ff;border:1px solid rgba(95,208,255,.2)}
.badge.warn{background:rgba(255,204,102,.12);color:#ffd98a;border-color:rgba(255,204,102,.25)}
.badge.err{background:rgba(255,123,143,.12);color:#ff9dad;border-color:rgba(255,123,143,.25)}
.empty{color:var(--muted);text-align:center;padding:48px 20px}
@media (max-width:640px){
  body{padding:10px}.shell-card{padding:14px;border-radius:14px}
  .viewer .toolbar{align-items:flex-start}.stage{max-height:calc(100vh - 190px)}
}
"""

_MARKDOWN_FALLBACK_CSS = CSS


class _MarkdownFallback:
    """Small safe Markdown renderer supporting tables, fenced code and tasks."""

    _FENCE = re.compile(r"^\s*```+\s*([\w+#.-]*)\s*$")
    _HEADING = re.compile(r"^(#{1,6})\s+(.*?)\s*#*\s*$")
    _HR = re.compile(r"^\s*(?:-\s*){3,}$|^\s*(?:\*\s*){3,}$|^\s*(?:_\s*){3,}$")
    _UL = re.compile(r"^(\s*)[-+*]\s+(.*)$")
    _OL = re.compile(r"^(\s*)\d+[.)]\s+(.*)$")
    _TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{2,}:?\s*(?:\|\s*:?-{2,}:?\s*)+\|?\s*$")

    def __init__(self):
        self.out = []
        self.paragraph = []
        self.list_stack = []
        self.quote = []
        self.code_lang = None
        self.code_lines = []

    @staticmethod
    def _inline(text):
        placeholders = []

        def stash(value):
            placeholders.append(value)
            return f"\x00{len(placeholders) - 1}\x00"

        def code_span(match):
            return stash("<code>" + html.escape(match.group(1)) + "</code>")

        text = re.sub(r"`([^`\n]+)`", code_span, text)
        text = html.escape(text, quote=False)

        def link(match):
            label = _MarkdownFallback._inline_basic(match.group(1))
            url = match.group(2).strip()
            if not re.match(r"^(?:https?://|mailto:|#)", url, re.I):
                url = "#"
            return stash(f'<a href="{html.escape(url, quote=True)}" rel="noopener noreferrer">{label}</a>')

        text = re.sub(r"\[([^\]\n]+)\]\(([^)\n]+)\)", link, text)
        text = _MarkdownFallback._inline_basic(text)
        for index, value in enumerate(placeholders):
            text = text.replace(f"\x00{index}\x00", value)
        return text

    @staticmethod
    def _inline_basic(text):
        text = re.sub(r"\*\*([^*\n]+)\*\*", r"<strong>\1</strong>", text)
        text = re.sub(r"__([^_\n]+)__", r"<strong>\1</strong>", text)
        text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"<em>\1</em>", text)
        text = re.sub(r"(?<!_)_([^_\n]+)_(?!_)", r"<em>\1</em>", text)
        text = re.sub(r"~~([^~\n]+)~~", r"<del>\1</del>", text)
        return text

    def _flush_paragraph(self):
        if self.paragraph:
            joined = " ".join(part.strip() for part in self.paragraph if part.strip())
            if joined:
                self.out.append(f"<p>{self._inline(joined)}</p>")
            self.paragraph = []

    def _flush_quote(self):
        if self.quote:
            self.out.append("<blockquote><p>" + self._inline(" ".join(self.quote)) + "</p></blockquote>")
            self.quote = []

    def _flush_list(self):
        while self.list_stack:
            self.out.append(f"</{self.list_stack.pop()[0]}>")

    def _close_blocks(self):
        self._flush_paragraph()
        self._flush_quote()
        self._flush_list()

    @staticmethod
    def _split_row(line):
        value = line.strip()
        if value.startswith("|"):
            value = value[1:]
        if value.endswith("|"):
            value = value[:-1]
        return [cell.strip() for cell in value.split("|")]

    def feed(self, text):
        self._lines = [line.expandtabs(4) for line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n")]
        index = 0
        while index < len(self._lines):
            line = self._lines[index]
            if self.code_lang is not None:
                if self._FENCE.match(line):
                    code = "\n".join(self.code_lines)
                    cls = f' class="language-{html.escape(self.code_lang, quote=True)}"' if self.code_lang else ""
                    self.out.append(f"<pre><code{cls}>{html.escape(code)}</code></pre>")
                    self.code_lang = None
                    self.code_lines = []
                else:
                    self.code_lines.append(line)
                index += 1
                continue
            fence = self._FENCE.match(line)
            if fence:
                self._close_blocks()
                self.code_lang = fence.group(1) or ""
                self.code_lines = []
                index += 1
                continue
            if not line.strip():
                self._close_blocks()
                index += 1
                continue
            heading = self._HEADING.match(line)
            if heading:
                self._close_blocks()
                level = len(heading.group(1))
                self.out.append(f"<h{level}>{self._inline(heading.group(2))}</h{level}>")
                index += 1
                continue
            if self._HR.match(line):
                self._close_blocks()
                self.out.append("<hr>")
                index += 1
                continue
            # Tables: header line + separator line, followed by rows.
            if ("|" in line and index + 1 < len(self._lines)
                    and self._TABLE_SEP.match(self._lines[index + 1])):
                self._close_blocks()
                headers = self._split_row(line)
                rows = []
                index += 2
                while index < len(self._lines) and self._lines[index].strip() and "|" in self._lines[index]:
                    rows.append(self._split_row(self._lines[index]))
                    index += 1
                parts = ["<table><thead><tr>"]
                parts.extend(f"<th>{self._inline(cell)}</th>" for cell in headers)
                parts.append("</tr></thead><tbody>")
                for row in rows:
                    cells = (row + [""] * len(headers))[:len(headers)]
                    parts.append("<tr>" + "".join(f"<td>{self._inline(cell)}</td>" for cell in cells) + "</tr>")
                parts.append("</tbody></table>")
                self.out.append("".join(parts))
                continue
            quote = line.lstrip()
            if quote.startswith(">"):
                self._flush_paragraph()
                self._flush_list()
                self.quote.append(quote[1:].lstrip())
                index += 1
                continue
            self._flush_quote()
            unordered = self._UL.match(line)
            ordered = self._OL.match(line)
            if unordered or ordered:
                self._flush_paragraph()
                kind = "ul" if unordered else "ol"
                indent = len((unordered or ordered).group(1))
                content = (unordered or ordered).group(2)
                if not self.list_stack:
                    self.list_stack.append((kind, indent))
                    self.out.append(f"<{kind}>")
                elif self.list_stack[-1][1] != indent or self.list_stack[-1][0] != kind:
                    if indent > self.list_stack[-1][1]:
                        self.list_stack.append((kind, indent))
                        self.out.append(f"<{kind}>")
                    else:
                        while len(self.list_stack) > 1 and indent < self.list_stack[-1][1]:
                            self.out.append(f"</{self.list_stack.pop()[0]}>")
                        if self.list_stack[-1][0] != kind:
                            self.out.append(f"</{self.list_stack.pop()[0]}>")
                            self.list_stack.append((kind, indent))
                            self.out.append(f"<{kind}>")
                task = re.match(r"^\[([ xX])\]\s+(.*)$", content)
                if task:
                    checked = " checked" if task.group(1).lower() == "x" else ""
                    self.out.append(
                        f'<li class="task-item"><input type="checkbox" disabled{checked}> '
                        f"{self._inline(task.group(2))}</li>")
                else:
                    self.out.append(f"<li>{self._inline(content)}</li>")
                index += 1
                continue
            self._flush_quote()
            self._flush_list()
            self.paragraph.append(line)
            index += 1
        if self.code_lang is not None:
            self._close_blocks()
            code = "\n".join(self.code_lines)
            cls = f' class="language-{html.escape(self.code_lang, quote=True)}"' if self.code_lang else ""
            self.out.append(f"<pre><code{cls}>{html.escape(code)}</code></pre>")
        self._close_blocks()
        return "\n".join(self.out)


def _sanitize_generated_html(value, *, allow_scripts=False):
    """Strip active remote/dangerous markup from Markdown-produced HTML."""
    text = str(value or "")
    # Remove script/style-like active elements including their contents.
    for tag in ("script", "iframe", "object", "embed", "applet", "canvas", "form"):
        text = re.sub(rf"<\s*{tag}\b[^>]*>.*?<\s*/\s*{tag}\s*>", "", text,
                      flags=re.I | re.S)
        text = re.sub(rf"<\s*/?\s*{tag}\b[^>]*>", "", text, flags=re.I)
    if not allow_scripts:
        text = re.sub(r"\son[a-z]+\s*=\s*(?:\"[^\"]*\"|'[^']*'|[^\s>]+)", "", text, flags=re.I)
        text = re.sub(r"javascript\s*:", "", text, flags=re.I)
    return text


def _task_lists(html_text):
    pattern = re.compile(r"<li>\s*\[([ xX])\]\s*", re.I)
    def replace(match):
        checked = " checked" if match.group(1).lower() == "x" else ""
        return f'<li class="task-item"><input type="checkbox" disabled{checked}> '
    return pattern.sub(replace, html_text)


def markdown_to_html(text):
    """Convert Markdown to safe HTML. Uses optional python-markdown when present."""
    if not isinstance(text, str):
        raise CanvasRenderError("Markdown content must be text.")
    source = text.replace("\r\n", "\n").replace("\r", "\n")
    rendered = None
    if _markdown_module is not None:
        try:
            rendered = _markdown_module.markdown(
                source,
                extensions=["tables", "fenced_code", "sane_lists"],
                output_format="html5",
            )
            rendered = _task_lists(rendered)
        except Exception:
            rendered = None
    if rendered is None:
        rendered = _task_lists(_MarkdownFallback().feed(source))
    return _sanitize_generated_html(rendered, allow_scripts=False)


def _pick_csp(*, allow_scripts=False, allow_remote=False):
    if allow_remote:
        return CSP_REMOTE_ENABLED
    if allow_scripts:
        return CSP_SCRIPTS_ENABLED
    return CSP_BASE


def _csp_attr(csp):
    return (str(csp).replace("&", "&amp;").replace('"', "&quot;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def _page(title, body, *, csp, extra_head=""):
    return (
        "<!doctype html>\n<html lang=\"en\">\n<head>\n"
        "<meta charset=\"utf-8\">\n"
        "<meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">\n"
        f"<meta http-equiv=\"Content-Security-Policy\" content=\"{_csp_attr(csp)}\">\n"
        f"<title>{html.escape(str(title or 'Starlight Canvas'))}</title>\n"
        f"<style>{CSS}</style>\n{extra_head}\n</head>\n<body>\n"
        f"{body}\n</body>\n</html>\n"
    )


def _clean_title(title, default="Starlight Canvas"):
    if title is None:
        return default
    if not isinstance(title, str):
        raise CanvasRenderError("title must be a string.")
    value = re.sub(r"[\x00-\x1f\x7f\u202a-\u202e\u2066-\u2069]+", " ", title)
    value = " ".join(value.split()).strip()
    if not value:
        return default
    if len(value) > 240:
        value = value[:239].rstrip() + "…"
    return value


def _clean_slug(value):
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", str(value or "").lower()).strip("-")
    slug = re.sub(r"-{2,}", "-", slug)
    return slug[:60].strip("-") or "report"


def sanitize_slug(value):
    return _clean_slug(value)


def reports_dir():
    override = os.environ.get("STARLIGHT_CANVAS_REPORTS_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    return Path(REPORTS_DIR)


def _workspace_root():
    xdg = os.environ.get("XDG_DATA_HOME", "")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local/share"
    return (base / "starlight" / "agent-workspace").resolve(strict=False)


def allowed_roots():
    roots = []
    if ALLOWED_ROOTS is not None:
        candidates = ALLOWED_ROOTS if isinstance(ALLOWED_ROOTS, (list, tuple, set)) else [ALLOWED_ROOTS]
        roots.extend(Path(p).expanduser() for p in candidates)
    else:
        roots.extend([ROOT, DATA_ROOT, _workspace_root()])
    env = os.environ.get("STARLIGHT_CANVAS_ALLOWED_ROOTS", "")
    if env:
        roots.extend(Path(p).expanduser() for p in env.split(os.pathsep) if p.strip())
    roots.append(reports_dir())
    resolved = []
    for root in roots:
        try:
            item = Path(root).expanduser().resolve(strict=False)
        except (OSError, RuntimeError):
            continue
        if item not in resolved:
            resolved.append(item)
    return resolved


def _within(path, roots):
    for root in roots:
        if path == root or root in path.parents:
            return True
    return False


def validate_path(path, *, missing=False):
    """Resolve *path* and reject traversal, symlink escapes and non-files."""
    if not isinstance(path, str) or not path.strip() or len(path) > 4096 or "\x00" in path:
        raise CanvasPathError("Provide a nonempty file path of at most 4096 characters.")
    raw_text = path.strip()
    raw = Path(raw_text).expanduser()
    roots = allowed_roots()
    candidates = []
    if raw.is_absolute():
        candidates.append(raw)
    else:
        bases = [ROOT]
        workspace = _workspace_root()
        if workspace not in bases:
            bases.append(workspace)
        for env_root in roots:
            if env_root not in bases and env_root.is_dir():
                bases.append(env_root)
        candidates.extend(base / raw for base in bases)
    found = None
    last_error = None
    for candidate in candidates:
        try:
            resolved = candidate.resolve(strict=True)
        except FileNotFoundError as exc:
            last_error = exc
            continue
        except (OSError, RuntimeError) as exc:
            last_error = exc
            continue
        if not _within(resolved, roots):
            raise CanvasPathError("Path is outside the allowed Canvas read locations.")
        try:
            if not resolved.is_file():
                raise CanvasPathError("Canvas can only open regular files.")
        except OSError as exc:
            last_error = exc
            continue
        found = resolved
        break
    if found is None:
        if isinstance(last_error, CanvasPathError):
            raise last_error
        raise CanvasPathError(f"File not found or unreadable: {raw_text[:160]}")
    roots = allowed_roots()
    if not _within(found, roots):
        raise CanvasPathError("Path is outside the allowed Canvas read locations.")
    return found


def _read_bytes(path, limit):
    resolved = validate_path(path)
    try:
        info = resolved.stat()
        if not resolved.is_file():
            raise CanvasPathError("Canvas can only open regular files.")
        if info.st_size > limit:
            raise CanvasFileError(
                f"File is too large for Canvas ({info.st_size} bytes; limit {limit} bytes).")
        data = resolved.read_bytes()
    except CanvasPathError:
        raise
    except CanvasFileError:
        raise
    except OSError as exc:
        raise CanvasFileError(f"Could not read file: {type(exc).__name__}") from exc
    if len(data) > limit:
        raise CanvasFileError(f"File exceeds the Canvas limit of {limit} bytes.")
    return data, resolved


def _decode_text(data, what="file"):
    if b"\x00" in data[:8192]:
        raise CanvasFileError(f"The {what} looks binary and cannot be shown as text.")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CanvasFileError(f"The {what} is not valid UTF-8 text.") from exc


def save_report(doc):
    """Persist one rendered document under reports_dir()/<timestamp>_<slug>.html."""
    directory = reports_dir()
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    slug = _clean_slug(doc.get("title") or doc.get("content_kind") or doc.get("kind"))
    base_name = f"{timestamp}_{slug}"
    name = base_name + ".html"
    path = directory / name
    counter = 2
    while path.exists():
        name = f"{base_name}_{counter}.html"
        path = directory / name
        counter += 1
    data = doc["html"].encode("utf-8")
    try:
        fd, temporary = tempfile.mkstemp(prefix=".canvas-report-", dir=directory)
        try:
            os.fchmod(fd, 0o600)
            with os.fdopen(fd, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, path)
        finally:
            try:
                os.unlink(temporary)
            except FileNotFoundError:
                pass
    except OSError as exc:
        raise CanvasFileError(f"Could not save Canvas report: {type(exc).__name__}") from exc
    doc["report_path"] = str(path)
    doc["report_name"] = name
    doc["report_url"] = f"/canvas/history/{name}"
    return path


def _extract_report_title(text, fallback):
    match = re.search(r"<title[^>]*>(.*?)</title>", text, re.I | re.S)
    if match:
        value = html.unescape(re.sub(r"<[^>]+>", "", match.group(1))).strip()
        if value:
            return value
    return fallback


def _extract_meta_csp(text):
    # Generated pages use double quotes around the CSP (which itself contains
    # single quotes such as 'none'), but accept either quote style and either
    # attribute order when reading arbitrary saved reports.
    for pattern in (
        r'<meta[^>]+http-equiv=["\']Content-Security-Policy["\'][^>]*content="([^"]*)"',
        r"<meta[^>]+http-equiv=['\"]Content-Security-Policy['\"][^>]*content='([^']*)'",
        r'<meta[^>]+content="([^"]*)"[^>]*http-equiv=["\']Content-Security-Policy["\']',
        r"<meta[^>]+content='([^']*)'[^>]*http-equiv=['\"]Content-Security-Policy['\"]",
    ):
        match = re.search(pattern, text, re.I)
        if match:
            return html.unescape(match.group(1))
    return CSP_BASE


def list_history(limit=HISTORY_LIMIT):
    directory = reports_dir()
    if not directory.is_dir():
        return []
    entries = []
    try:
        files = sorted(directory.glob("*.html"), key=lambda p: p.name, reverse=True)
    except OSError:
        return []
    for path in files[:max(1, int(limit))]:
        try:
            info = path.stat()
            with path.open("rb") as stream:
                head = stream.read(8192).decode("utf-8", errors="replace")
            title = _extract_report_title(head, path.stem)
        except OSError:
            continue
        stem = path.stem
        stamp = stem[:15]
        created = stamp if re.match(r"^\d{8}_\d{6}$", stamp) else ""
        entries.append({
            "name": path.name,
            "id": path.name,
            "title": title,
            "created_at": created,
            "bytes": info.st_size,
            "url": f"/canvas/history/{path.name}",
            "path": str(path),
        })
    return entries


def _safe_history_path(name):
    if (not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,180}\.html", name)
            or "/" in name or "\\" in name or ".." in name):
        raise CanvasPathError("Invalid Canvas report name.")
    directory = reports_dir().resolve(strict=False)
    candidate = (directory / name).resolve(strict=False)
    if candidate.parent != directory or not candidate.is_file():
        raise CanvasPathError("Canvas report was not found.")
    return candidate


def read_report(name):
    """Return ``(html_text, csp, metadata)`` for a persisted report."""
    path = _safe_history_path(name)
    try:
        size = path.stat().st_size
        if size > MAX_REPORT_BYTES:
            raise CanvasFileError("Canvas report is too large to reopen.")
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CanvasFileError(f"Could not read Canvas report: {type(exc).__name__}") from exc
    title = _extract_report_title(text, path.stem)
    csp = _extract_meta_csp(text)
    meta = {
        "name": path.name,
        "id": path.name,
        "title": title,
        "bytes": size,
        "path": str(path),
        "url": f"/canvas/history/{path.name}",
    }
    return text, csp, meta


# ── content viewers ─────────────────────────────────────────────
def _zoom_toolbar(uid):
    labels = [("75", "75%"), ("100", "100%"), ("125", "125%"), ("150", "150%"), ("200", "200%")]
    anchor = uid
    radios = []
    for value, _ in labels:
        checked = " checked" if value == "100" else ""
        radios.append(f'<input class="zoom-radio" type="radio" name="zoom-{anchor}" id="ZZ{anchor}-{value}"{checked}>')
    controls = "".join(
        f'<label for="ZZ{anchor}-{value}">{text}</label>' for value, text in labels)
    return controls, "".join(radios), anchor


def _viewer_page(title, meta_items, content_html, *, uid=None, csp=None, extra="", zoom=True,
                 extra_head=""):
    if uid is None:
        uid = secrets.token_hex(4)
    chips = "".join(
        f'<span class="chip"><strong>{html.escape(str(k))}</strong> {html.escape(str(v))}</span>'
        for k, v in meta_items if v not in (None, ""))
    if zoom:
        controls, radios, anchor = _zoom_toolbar(uid)
        # Rewrite the per-document IDs in the CSS selectors via inline style block.
        selector_css = (
            f"#ZZ{anchor}-75:checked ~ .toolbar label[for=\"ZZ{anchor}-75\"],"
            f"#ZZ{anchor}-100:checked ~ .toolbar label[for=\"ZZ{anchor}-100\"],"
            f"#ZZ{anchor}-125:checked ~ .toolbar label[for=\"ZZ{anchor}-125\"],"
            f"#ZZ{anchor}-150:checked ~ .toolbar label[for=\"ZZ{anchor}-150\"],"
            f"#ZZ{anchor}-200:checked ~ .toolbar label[for=\"ZZ{anchor}-200\"]"
            "{color:#06141f;background:#5fd0ff;border-color:#5fd0ff;font-weight:600}"
            f"#ZZ{anchor}-75:checked ~ .stage .content{{zoom:.75}}"
            f"#ZZ{anchor}-100:checked ~ .stage .content{{zoom:1}}"
            f"#ZZ{anchor}-125:checked ~ .stage .content{{zoom:1.25}}"
            f"#ZZ{anchor}-150:checked ~ .stage .content{{zoom:1.5}}"
            f"#ZZ{anchor}-200:checked ~ .stage .content{{zoom:2}}"
        )
        body = (
            f'<div class="shell-card viewer">'
            f'{radios}'
            f'<div class="toolbar"><div class="meta-bar" style="margin:0">{chips}</div>'
            f'<div class="zoom">{controls}</div></div>'
            f'<div class="stage"><div class="content">{content_html}</div></div></div>'
            f'<style>{selector_css}</style>'
        )
        return _page(title, body + extra, csp=csp or CSP_BASE, extra_head=extra_head)
    body = (
        f'<div class="shell-card viewer">'
        f'<div class="meta-bar">{chips}</div>'
        f'<div class="content">{content_html}</div></div>'
        + extra
    )
    return _page(title, body, csp=csp or CSP_BASE, extra_head=extra_head)


def _highlight_code(text, language):
    if _pygments_highlight and _pygments_lexer and _PygmentsFormatter and language:
        try:
            lexer = _pygments_lexer(language)
            formatter = _PygmentsFormatter(nowrap=True)
            result = _pygments_highlight(text, lexer, formatter)
            return result, True
        except Exception:
            pass
    return html.escape(text), False


def _code_frame(text, language):
    highlighted, _used = _highlight_code(text, language or "text")
    lang = html.escape(language or "text")
    return (
        '<div class="code-frame">'
        f'<div class="code-head"><span class="lang">{lang}</span>'
        f'<span>{len(text.splitlines())} lines · {len(text)} chars</span></div>'
        f'<pre class="code-block"><code class="language-{lang}">{highlighted}</code></pre></div>'
    )


def _image_dimensions(data, mime, text_hint=None):
    try:
        if mime == "image/png" and data[:8] == b"\x89PNG\r\n\x1a\n" and len(data) >= 24:
            width = int.from_bytes(data[16:20], "big")
            height = int.from_bytes(data[20:24], "big")
            return width, height
        if mime == "image/jpeg":
            index = 2
            while index + 9 < len(data):
                if data[index] != 0xFF:
                    index += 1
                    continue
                marker = data[index + 1]
                if marker in (0xD8, 0xD9):
                    index += 2
                    continue
                if index + 4 > len(data):
                    break
                length = int.from_bytes(data[index + 2:index + 4], "big")
                if length < 2:
                    break
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7, 0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    if index + 9 <= len(data):
                        height = int.from_bytes(data[index + 5:index + 7], "big")
                        width = int.from_bytes(data[index + 7:index + 9], "big")
                        return width, height
                    break
                index += 2 + length
        if mime == "image/webp" and len(data) >= 30 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
            chunk = data[12:16]
            if chunk == b"VP8X":
                width = 1 + int.from_bytes(data[24:27], "little")
                height = 1 + int.from_bytes(data[27:30], "little")
                return width, height
            if chunk == b"VP8 " and len(data) >= 30:
                width = int.from_bytes(data[26:28], "little") & 0x3FFF
                height = int.from_bytes(data[28:30], "little") & 0x3FFF
                return width, height
        if mime == "image/svg+xml":
            head = (text_hint or data[:4096].decode("utf-8", errors="ignore"))
            width = re.search(r"\bwidth\s*=\s*[\"']\s*([0-9.]+)", head, re.I)
            height = re.search(r"\bheight\s*=\s*[\"']\s*([0-9.]+)", head, re.I)
            if width and height:
                return int(float(width.group(1))), int(float(height.group(1)))
            view = re.search(r"\bviewBox\s*=\s*[\"']\s*[-0-9.]+\s+[-0-9.]+\s+([0-9.]+)\s+([0-9.]+)", head, re.I)
            if view:
                return int(float(view.group(1))), int(float(view.group(2)))
    except Exception:
        pass
    return None, None


def render_markdown(content, title="Markdown", *, persist=False, **opts):
    if not isinstance(content, str):
        raise CanvasRenderError("content must be a string for markdown.")
    _check_content_size(content)
    title = _clean_title(title, "Markdown")
    body = markdown_to_html(content)
    csp = _pick_csp()
    page = _page(title, f'<div class="shell-card"><article class="markdown-body">{body}</article></div>',
                 csp=csp)
    doc = _make_doc("markdown", title, page, csp=csp, content_kind="markdown",
                    metadata={"lines": len(content.splitlines()), "chars": len(content),
                              "bytes": len(content.encode("utf-8")), "format": "markdown"})
    if persist:
        save_report(doc)
    return doc


def render_html(content, title="HTML", *, persist=False, allow_scripts=False,
                allow_remote=False, **opts):
    if not isinstance(content, str):
        raise CanvasRenderError("content must be a string for html.")
    _check_content_size(content)
    title = _clean_title(title, "HTML")
    csp = _pick_csp(allow_scripts=allow_scripts, allow_remote=allow_remote)
    meta_tag = f'<meta http-equiv="Content-Security-Policy" content="{_csp_attr(csp)}">'
    source = content
    grave = source.lstrip().lower()
    if "<html" in grave or "<head" in grave or "<body" in grave:
        # Inject (or replace) the CSP meta inside <head> without altering user content.
        if re.search(r"<head\b[^>]*>", source, re.I):
            source = re.sub(r"<head\b([^>]*)>", lambda m: f"<head{m.group(1)}>\n{meta_tag}", source,
                            count=1, flags=re.I)
        elif re.search(r"<html\b[^>]*>", source, re.I):
            source = re.sub(r"(<html\b[^>]*>)", r"\1\n<head>\n" + meta_tag + "\n</head>", source,
                            count=1, flags=re.I)
        else:
            source = f"<head>\n{meta_tag}\n</head>\n{source}"
        page = source
    else:
        body = f'<div class="shell-card">{source}</div>'
        page = _page(title, body, csp=csp)
    doc = _make_doc("html", title, page, csp=csp, content_kind="html",
                    metadata={"chars": len(content), "bytes": len(content.encode("utf-8")),
                              "format": "html", "scripts_enabled": bool(allow_scripts or allow_remote)})
    if persist:
        save_report(doc)
    return doc


def render_text(content, title="Text", *, persist=False, **opts):
    if not isinstance(content, str):
        raise CanvasRenderError("content must be a string for text.")
    _check_content_size(content)
    title = _clean_title(title, "Text")
    csp = _pick_csp()
    frame = f'<pre class="text-frame">{html.escape(content)}</pre>'
    page = _viewer_page(
        title,
        [("Kind", "text"), ("Lines", len(content.splitlines())),
         ("Size", f"{len(content.encode('utf-8'))} B")],
        frame, csp=csp, zoom=True)
    doc = _make_doc("text", title, page, csp=csp, content_kind="text",
                    metadata={"lines": len(content.splitlines()),
                              "bytes": len(content.encode("utf-8")), "format": "text"})
    if persist:
        save_report(doc)
    return doc


def render_json(content, title="JSON", *, persist=False, **opts):
    if isinstance(content, (dict, list, int, float, bool)) or content is None:
        try:
            source = json.dumps(content, indent=2, ensure_ascii=False, sort_keys=False)
        except (TypeError, ValueError) as exc:
            raise CanvasRenderError("JSON content is not serializable.") from exc
        valid = True
        note = ""
    elif isinstance(content, str):
        _check_content_size(content)
        try:
            parsed = json.loads(content)
            source = json.dumps(parsed, indent=2, ensure_ascii=False, sort_keys=False)
            valid = True
            note = ""
        except (ValueError, TypeError):
            source = content
            valid = False
            note = "Invalid JSON; showing raw source"
    else:
        raise CanvasRenderError("content must be JSON text or a JSON value.")
    title = _clean_title(title, "JSON")
    csp = _pick_csp()
    frame = _code_frame(source, "json")
    meta = [("Kind", "JSON"), ("Lines", len(source.splitlines())),
            ("Size", f"{len(source.encode('utf-8'))} B")]
    if not valid:
        meta.append(("Status", note))
    page = _viewer_page(title, meta, frame, csp=csp, zoom=True)
    doc = _make_doc("json", title, page, csp=csp, content_kind="json",
                    metadata={"lines": len(source.splitlines()),
                              "bytes": len(source.encode("utf-8")), "format": "json",
                              "valid": valid})
    if persist:
        save_report(doc)
    return doc


def _render_yaml(source, title, filename=None, *, persist=False):
    parsed = None
    parse_note = ""
    if _yaml_module is not None:
        try:
            parsed = _yaml_module.safe_load(source)
            parse_note = "parsed"
        except Exception as exc:
            parse_note = f"parse error: {type(exc).__name__}"
    else:
        parse_note = "viewer only (PyYAML unavailable)"
    csp = _pick_csp()
    frame = _code_frame(source, "yaml")
    meta = [("Kind", "YAML"), ("Lines", len(source.splitlines())),
            ("Size", f"{len(source.encode('utf-8'))} B"), ("Status", parse_note)]
    if filename:
        meta.append(("File", filename))
    page = _viewer_page(title, meta, frame, csp=csp, zoom=True)
    doc = _make_doc("file", title, page, csp=csp, content_kind="yaml",
                    metadata={"lines": len(source.splitlines()),
                              "bytes": len(source.encode("utf-8")), "format": "yaml",
                              "parsed": parsed is not None, "filename": filename})
    doc["filename"] = filename
    if persist:
        save_report(doc)
    return doc


def _render_image(data, mime, title, filename=None, *, persist=False):
    encoded = base64.b64encode(data).decode("ascii")
    data_uri = f"data:{mime};base64,{encoded}"
    width, height = _image_dimensions(data, mime)
    csp = _pick_csp()
    image = f'<img src="{data_uri}" alt="{html.escape(str(filename or title), quote=True)}">'
    meta = [("Kind", mime.split("/")[-1].upper()), ("Size", f"{len(data)} B")]
    if filename:
        meta.append(("File", filename))
    if width and height:
        meta.append(("Dimensions", f"{width} × {height}"))
    page = _viewer_page(title, meta, image, csp=csp, zoom=True)
    doc = _make_doc("file", title, page, csp=csp, content_kind="image",
                    metadata={"mime": mime, "bytes": len(data), "format": "image",
                              "filename": filename, "width": width, "height": height})
    doc["filename"] = filename
    if persist:
        save_report(doc)
    return doc


def _render_code(source, title, filename, language, *, persist=False, extra_meta=None):
    csp = _pick_csp()
    frame = _code_frame(source, language)
    meta = [("Kind", language.replace("bash", "shell").title() if language else "Code"),
            ("Lines", len(source.splitlines())), ("Size", f"{len(source.encode('utf-8'))} B")]
    if filename:
        meta.append(("File", filename))
    if extra_meta:
        meta.extend(extra_meta)
    page = _viewer_page(title, meta, frame, csp=csp, zoom=True)
    doc = _make_doc("file", title, page, csp=csp, content_kind="code",
                    metadata={"lines": len(source.splitlines()),
                              "bytes": len(source.encode("utf-8")), "format": "code",
                              "language": language, "filename": filename})
    doc["filename"] = filename
    if persist:
        save_report(doc)
    return doc


def render_file(path, title=None, *, persist=False, allow_scripts=False,
                allow_remote=False, **opts):
    resolved = validate_path(path)
    filename = resolved.name
    ext = resolved.suffix.lower()
    title = _clean_title(title, filename)
    if ext in IMAGE_MIMES:
        data, resolved = _read_bytes(str(resolved), MAX_IMAGE_BYTES)
        mime = IMAGE_MIMES[ext]
        text_hint = None
        if mime == "image/svg+xml":
            text_hint = data[:4096].decode("utf-8", errors="ignore")
        return _render_image(data, mime, title, filename, persist=persist)
    if ext in MARKDOWN_EXTS:
        data, resolved = _read_bytes(str(resolved), MAX_TEXT_BYTES)
        source = _decode_text(data, "Markdown file")
        doc = render_markdown(source, title, persist=False)
        doc["filename"] = filename
        doc["metadata"]["filename"] = filename
        doc["content_kind"] = "markdown"
        if persist:
            save_report(doc)
        return doc
    if ext in HTML_EXTS:
        data, resolved = _read_bytes(str(resolved), MAX_TEXT_BYTES)
        source = _decode_text(data, "HTML file")
        doc = render_html(source, title, persist=False, allow_scripts=allow_scripts,
                          allow_remote=allow_remote)
        doc["filename"] = filename
        doc["metadata"]["filename"] = filename
        doc["content_kind"] = "html"
        if persist:
            save_report(doc)
        return doc
    if ext in JSON_EXTS:
        data, resolved = _read_bytes(str(resolved), MAX_TEXT_BYTES)
        source = _decode_text(data, "JSON file")
        try:
            parsed = json.loads(source)
            pretty = json.dumps(parsed, indent=2, ensure_ascii=False, sort_keys=False)
            valid = True
        except (ValueError, TypeError):
            pretty = source
            valid = False
        csp = _pick_csp()
        frame = _code_frame(pretty, "json")
        meta = [("Kind", "JSON"), ("File", filename), ("Lines", len(pretty.splitlines())),
                ("Size", f"{len(data)} B")]
        if not valid:
            meta.append(("Status", "Invalid JSON; showing source"))
        page = _viewer_page(title, meta, frame, csp=csp, zoom=True)
        doc = _make_doc("file", title, page, csp=csp, content_kind="json",
                        metadata={"lines": len(pretty.splitlines()), "bytes": len(data),
                                  "format": "json", "valid": valid, "filename": filename})
        doc["filename"] = filename
        if persist:
            save_report(doc)
        return doc
    if ext in YAML_EXTS:
        data, resolved = _read_bytes(str(resolved), MAX_TEXT_BYTES)
        source = _decode_text(data, "YAML file")
        doc = _render_yaml(source, title, filename, persist=False)
        if persist:
            save_report(doc)
        return doc
    language = LANGUAGE_BY_EXT.get(ext) or ("text" if ext in (".txt", ".log", "") else ext.lstrip(".") or "text")
    data, resolved = _read_bytes(str(resolved), MAX_TEXT_BYTES)
    source = _decode_text(data, "file")
    return _render_code(source, title, filename, language, persist=persist)


def _check_content_size(content):
    if not isinstance(content, str):
        raise CanvasRenderError("content must be a string.")
    size = len(content.encode("utf-8"))
    if size > MAX_TEXT_BYTES:
        raise CanvasRenderError(f"content exceeds the Canvas text limit of {MAX_TEXT_BYTES} bytes.")


def _validate_mode(value):
    if value is None:
        return None
    if value not in ("attached", "detached"):
        raise CanvasRenderError("mode must be attached or detached.")
    return value


def _validate_dock(value):
    if value is None:
        return None
    if value not in ("right", "bottom_right", "top_right", "center", "fullscreen"):
        raise CanvasRenderError(
            "dock must be right, bottom_right, top_right, center or fullscreen.")
    return value


def _make_doc(request_kind, title, html_text, *, csp, content_kind, metadata):
    created = datetime.now().astimezone().isoformat(timespec="seconds")
    doc = {
        "id": secrets.token_hex(8),
        "kind": request_kind,
        "content_kind": content_kind,
        "title": title,
        "html": html_text,
        "csp": csp,
        "sandbox": SANDBOX,
        "created_at": created,
        "metadata": dict(metadata or {}),
        "filename": None,
        "report_path": None,
        "report_name": None,
        "report_url": None,
    }
    return doc


def render_document(payload=None, **kwargs):
    """Render one request dict; validates all fields before any report write."""
    if payload is None:
        payload = kwargs
    if not isinstance(payload, dict):
        raise CanvasRenderError("Canvas render request must be a JSON object.")
    allowed = {
        "kind", "title", "content", "path", "mode", "dock",
        "allow_scripts", "allow_remote", "trusted", "persist",
    }
    unknown = set(payload) - allowed
    if unknown:
        raise CanvasRenderError("Unexpected Canvas render field(s): " + ", ".join(sorted(unknown)))
    kind = payload.get("kind")
    if kind not in ("html", "markdown", "file", "text", "json"):
        raise CanvasRenderError("kind must be html, markdown, file, text or json.")
    _validate_mode(payload.get("mode"))
    _validate_dock(payload.get("dock"))
    title = payload.get("title")
    if title is not None and not isinstance(title, str):
        raise CanvasRenderError("title must be a string.")
    content = payload.get("content")
    path = payload.get("path")
    for flag in ("allow_scripts", "allow_remote", "trusted", "persist"):
        if flag in payload and type(payload[flag]) is not bool:
            raise CanvasRenderError(f"{flag} must be a boolean.")
    allow_scripts = bool(payload.get("allow_scripts") or payload.get("trusted"))
    allow_remote = bool(payload.get("allow_remote"))
    persist = payload.get("persist", True)
    if kind == "file":
        if not isinstance(path, str) or not path.strip():
            raise CanvasRenderError("kind=file requires a path.")
        if content is not None:
            raise CanvasRenderError("kind=file accepts path, not content.")
        doc = render_file(path, title, persist=False, allow_scripts=allow_scripts,
                          allow_remote=allow_remote)
    elif kind == "html":
        if not isinstance(content, str):
            raise CanvasRenderError("kind=html requires string content.")
        if path is not None:
            raise CanvasRenderError("kind=html accepts content, not path.")
        doc = render_html(content, title if title is not None else "HTML", persist=False,
                          allow_scripts=allow_scripts, allow_remote=allow_remote)
    elif kind == "markdown":
        if not isinstance(content, str):
            raise CanvasRenderError("kind=markdown requires string content.")
        if path is not None:
            raise CanvasRenderError("kind=markdown accepts content, not path.")
        doc = render_markdown(content, title if title is not None else "Markdown", persist=False)
    elif kind == "text":
        if not isinstance(content, str):
            raise CanvasRenderError("kind=text requires string content.")
        if path is not None:
            raise CanvasRenderError("kind=text accepts content, not path.")
        doc = render_text(content, title if title is not None else "Text", persist=False)
    elif kind == "json":
        if content is None:
            raise CanvasRenderError("kind=json requires content.")
        if path is not None:
            raise CanvasRenderError("kind=json accepts content, not path.")
        if isinstance(content, str) and len(content.encode("utf-8")) > MAX_TEXT_BYTES:
            raise CanvasRenderError("content exceeds the Canvas text limit.")
        doc = render_json(content, title if title is not None else "JSON", persist=False)
    if persist:
        save_report(doc)
    return doc


def render(payload=None, **kwargs):
    """Alias for render_document; accepts a dict or keyword fields."""
    return render_document(payload, **kwargs)


def render_request(payload, **kwargs):
    return render_document(payload, **kwargs)
