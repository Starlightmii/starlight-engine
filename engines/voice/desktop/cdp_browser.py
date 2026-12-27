"""Persistent loopback-CDP Chromium with compact, bounded ARIA snapshots.

The browser is a normal visible Chromium process using a persistent profile
at ``~/.local/share/starlight/browser-profile`` and a loopback-only DevTools
endpoint (``127.0.0.1:9222``).  A new Playwright connection attaches over CDP;
closing that connection disconnects without killing the browser window.

Page snapshots are pruned to the viewport plus a 200px margin and capped at
7,200 characters.  Refs are resolved by Playwright's ``aria-ref=eN`` locator
and validated against the snapshot cache for the current ``(page, url)``.
All page text is untrusted external content.  Optional domain allow/block and
sensitive-form confirmation rules live in
``~/.local/state/starlight/browser_guard.json``.
"""
from __future__ import annotations

import difflib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import threading
import time
from urllib.parse import urlsplit, urlunsplit
import urllib.request

MAX_SNAPSHOT_CHARS = 7200
VIEWPORT_MARGIN = 200
GET_TEXT_PAGE_CHARS = 2000
MAX_TEXT_BLOCK = 200
CDP_PORT = 9222
CDP_ENDPOINT = f"http://127.0.0.1:{CDP_PORT}"
CDP_HOST = "127.0.0.1"
DEFAULT_PROFILE = Path.home() / ".local/share/starlight/browser-profile"
_REF_RE = re.compile(r"\[(?:ref=)?(e\d+)\]")
_BOX_RE = re.compile(r"\[box=(-?\d+),(-?\d+),(-?\d+),(-?\d+)\]")
_ROLE_LINE = re.compile(r"^-\s+([A-Za-z][\w-]*)(?:\s+\"((?:[^\"\\]|\\.)*)\")?(.*)$")
_TEXT_LINE = re.compile(r"^-\s+text:\s*(.*)$")
_KEEP_ATTRS = ("level", "checked", "disabled", "expanded", "pressed",
               "selected", "required", "invalid", "multiline", "readonly")
_INTERACTIVE_ROLES = frozenset({
    "link", "button", "textbox", "searchbox", "checkbox", "radio",
    "combobox", "listbox", "option", "slider", "spinbutton", "switch",
    "tab", "menuitem", "menuitemcheckbox", "menuitemradio", "treeitem",
    "gridcell", "columnheader", "rowheader",
})
_GENERIC_ROLES = frozenset({"generic", "none", "presentation", "group", "section", "div", "span"})
_SENSITIVE_FORM_RE = re.compile(
    r"(?:checkout|check out|payment|pay now|bank(?:ing)?|delete (?:my |your )?account|"
    r"close (?:my |your )?account|transfer (?:money|funds)|place (?:an )?order|"
    r"purchase|billing|credit card|card number|\bcvv\b)",
    re.IGNORECASE,
)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")
KEY_NAMES = frozenset({
    "Enter", "Return", "Escape", "Tab", "Backspace", "Delete", "Insert",
    "Home", "End", "PageUp", "PageDown", "ArrowUp", "ArrowDown",
    "ArrowLeft", "ArrowRight", "Space",
})


def _clean(value, limit=400):
    text = _ANSI.sub("", str(value if value is not None else ""))
    text = _CONTROL.sub(" ", text)
    text = " ".join(text.split())
    if limit is not None and len(text) > limit:
        text = text[: max(0, limit - 1)].rstrip() + "…"
    return text


def validate_endpoint(endpoint):
    """Accept only the loopback CDP origin and return its canonical form.

    A remote, non-HTTP, credentialed or alternate-port endpoint would expose
    the logged-in browser profile or accept a different debugger.
    """
    message = f"CDP endpoint must be the loopback HTTP endpoint http://127.0.0.1:{CDP_PORT}."
    if not isinstance(endpoint, str) or not endpoint.strip():
        raise ValueError(message)
    try:
        parsed = urlsplit(endpoint.strip())
        port = parsed.port
    except (TypeError, ValueError):
        raise ValueError(message) from None
    if (parsed.scheme != "http" or parsed.hostname != CDP_HOST or port != CDP_PORT
            or parsed.username or parsed.password
            or parsed.path not in ("", "/") or parsed.query or parsed.fragment):
        raise ValueError(message)
    return f"http://{CDP_HOST}:{CDP_PORT}"


def _state_root(env_name, default):
    override = os.environ.get(env_name)
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_STATE_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local/state"
    return base / default


def profile_dir():
    override = os.environ.get("STARLIGHT_BROWSER_PROFILE")
    if override:
        return Path(override).expanduser()
    xdg = os.environ.get("XDG_DATA_HOME")
    base = Path(xdg) if xdg and Path(xdg).is_absolute() else Path.home() / ".local/share"
    return base / "starlight/browser-profile"


def guard_path():
    override = os.environ.get("STARLIGHT_BROWSER_GUARD")
    if override:
        return Path(override).expanduser()
    return _state_root("XDG_STATE_HOME", "starlight/browser_guard.json")


def load_guard(path=None):
    """Read optional JSON guard rules; malformed files fail safe to empty."""
    target = Path(path) if path is not None else guard_path()
    try:
        info = target.stat()
        if not target.is_file() or info.st_size > 65536:
            raise ValueError("invalid guard file")
        data = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        return {"allow": [], "block": [], "confirm": []}
    if not isinstance(data, dict):
        return {"allow": [], "block": [], "confirm": []}

    def entries(*keys):
        out = []
        for key in keys:
            value = data.get(key)
            if isinstance(value, str):
                value = [value]
            if isinstance(value, list):
                for item in value:
                    if isinstance(item, str) and item.strip():
                        out.append(item.strip())
            if len(out) >= 64:
                break
        return out[:64]

    return {
        "allow": entries("allow", "allowlist", "allowed", "allowed_domains"),
        "block": entries("block", "blocklist", "blocked", "blocked_domains"),
        "confirm": entries("confirm", "confirm_domains", "sensitive", "sensitive_domains"),
    }


def _normalize_guard_host(entry):
    value = str(entry or "").strip().lower()
    if not value:
        return ""
    if "://" in value:
        value = urlsplit(value).hostname or ""
    else:
        value = value.split("/", 1)[0]
        if value.startswith("*."):
            value = value[2:]
        if "@" in value:
            value = value.rsplit("@", 1)[-1]
        value = value.split(":", 1)[0]
    return value.rstrip(".")


def _host_matches(host, entries):
    host = str(host or "").lower().rstrip(".")
    for raw in entries or ():
        entry = _normalize_guard_host(raw)
        if not entry:
            continue
        if host == entry or host.endswith("." + entry):
            return True
    return False


def domain_of(url):
    try:
        return (urlsplit(str(url)).hostname or "").lower().rstrip(".")
    except (TypeError, ValueError):
        return ""


def normalize_url(value):
    if not isinstance(value, str):
        raise ValueError("Browser URL must be text.")
    value = value.strip()
    if not value or len(value) > 2000 or any(c.isspace() or ord(c) < 32 for c in value):
        raise ValueError("Provide one HTTP or HTTPS URL.")
    if "://" not in value:
        value = "https://" + value
    parsed = urlsplit(value)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        raise ValueError("Only HTTP(S) URLs are supported.")
    if parsed.username or parsed.password:
        raise ValueError("URLs with embedded credentials are not supported.")
    try:
        parsed.port
    except ValueError as exc:
        raise ValueError("Invalid URL port.") from exc
    return urlunsplit((parsed.scheme, parsed.netloc, parsed.path or "/",
                       parsed.query, parsed.fragment))


def guard_url(url, guard=None, *, confirm=False):
    """Validate a navigation target against the optional domain guard."""
    guard = guard if isinstance(guard, dict) else load_guard()
    host = domain_of(url)
    if not host:
        raise ValueError("Provide a valid HTTP(S) URL.")
    if _host_matches(host, guard.get("block", [])):
        raise PermissionError(f"Blocked by browser guard: {host}")
    allow = guard.get("allow", [])
    if allow and not _host_matches(host, allow):
        raise PermissionError(f"Blocked by browser guard: {host} is not in the allow list")
    return url


class StaleRefError(ValueError):
    """Raised when a ref is not in the current (page, url) snapshot cache."""


class ConfirmationRequiredError(ValueError):
    """Raised before a sensitive form action lacks explicit confirmation."""

    def __init__(self, message="Confirmation required before submitting a form on a sensitive page."):
        super().__init__(message)
        self.confirmation_required = True


# ── ARIA snapshot pruning ──────────────────────────────────────────
def _viewport_size(viewport):
    if not isinstance(viewport, dict):
        return None
    try:
        width = viewport.get("width", viewport.get("w"))
        height = viewport.get("height", viewport.get("h"))
        if width is None or height is None:
            return None
        width, height = int(width), int(height)
        return (width, height) if width > 0 and height > 0 else None
    except (TypeError, ValueError):
        return None


def _box_visible(box, viewport, margin=VIEWPORT_MARGIN):
    if box is None or viewport is None:
        return True
    x, y, w, h = box
    vw, vh = viewport
    # Boxes are kept when they intersect the viewport expanded by margin.
    right, bottom = x + max(0, w), y + max(0, h)
    if right < -margin or x > vw + margin:
        return False
    if bottom < -margin or y > vh + margin:
        return False
    return True


def _extract_attrs(rest):
    attrs = []
    for key in _KEEP_ATTRS:
        match = re.search(rf"\[{key}(?:=([^\]]+))?\]", rest)
        if not match:
            continue
        if match.group(1) is not None:
            attrs.append(f"[{key}={_clean(match.group(1), 24)}]")
        else:
            attrs.append(f"[{key}]")
    return " ".join(attrs)


def _truncate_text(text, ref, limit=MAX_TEXT_BLOCK):
    if len(text) <= limit:
        return text
    remaining = len(text) - limit
    hint = f"… (+{remaining} chars: get_text {ref})" if ref else f"… (+{remaining} chars)"
    return text[:limit].rstrip() + hint


def _raw_nodes(raw, viewport):
    """Parse ARIA snapshot lines into a small forest of visible nodes."""
    roots = []
    stack = []  # (depth, node)
    skip_depth = None
    for raw_line in str(raw or "").splitlines():
        if not raw_line.strip():
            continue
        indent = len(raw_line) - len(raw_line.lstrip(" "))
        depth = max(0, indent // 2)
        line = raw_line.strip()
        if skip_depth is not None:
            if depth > skip_depth:
                continue
            skip_depth = None
        if line.startswith("- /url:") or re.match(r"^-\s*/", line):
            continue
        box_match = _BOX_RE.search(line)
        box = tuple(int(v) for v in box_match.groups()) if box_match else None
        ref_match = _REF_RE.search(line)
        ref = ref_match.group(1) if ref_match else None
        line = _BOX_RE.sub("", line)
        line = _REF_RE.sub("", line).strip()
        if not _box_visible(box, viewport):
            # A parent outside the visible region hides its subtree.
            skip_depth = depth
            continue
        text_match = _TEXT_LINE.match(line)
        if text_match:
            text = text_match.group(1).strip()
            if not text:
                continue
            role, name, attrs = "text", text, ""
        else:
            role_match = _ROLE_LINE.match(line)
            if not role_match:
                continue
            role = role_match.group(1).lower()
            name = role_match.group(2) or ""
            rest = role_match.group(3) or ""
            attrs = _extract_attrs(rest)
            if role not in _INTERACTIVE_ROLES and not name and not ref and role not in _GENERIC_ROLES:
                # An unnamed non-interactive structural node can still carry
                # children; keep only when it has interesting descendants.
                pass
        node = {
            "role": role, "name": name, "attrs": attrs, "ref": ref,
            "box": box, "depth": depth, "children": [],
        }
        while stack and stack[-1][0] >= depth:
            stack.pop()
        if stack:
            stack[-1][1]["children"].append(node)
        else:
            roots.append(node)
        stack.append((depth, node))
    return roots


def _clean_forest(nodes):
    """Strip empty generic wrappers and empty text nodes, recursively."""
    out = []
    for node in nodes:
        children = _clean_forest(node.get("children", []))
        role = node["role"]
        if role == "text" and not node["name"].strip():
            continue
        if role in _GENERIC_ROLES and not node["name"].strip() and not node.get("ref"):
            if children:
                out.extend(children)
            continue
        if role == "link":
            # Links are collapsed inline; their /url children were removed.
            node["children"] = []
        else:
            node["children"] = children
        out.append(node)
    return out


def _render_forest(nodes, mode="a11y", *, ancestor_ref=None, indent=0):
    lines = []
    for node in nodes:
        role = node["role"]
        ref = node.get("ref") or (ancestor_ref if role == "text" else None)
        if mode == "index" and role not in _INTERACTIVE_ROLES:
            # Interactive-only mode keeps no non-interactive structural lines.
            if node.get("children"):
                lines.extend(_render_forest(node["children"], mode, ancestor_ref=ancestor_ref, indent=indent))
            continue
        pad = "  " * indent
        if role == "text":
            text = _truncate_text(node["name"], ref)
            if text:
                lines.append(pad + text)
            continue
        if role == "link":
            label = _truncate_text(node["name"], node.get("ref")) or "link"
            suffix = f" [{node['ref']}]" if node.get("ref") else ""
            lines.append(pad + label + suffix)
            continue
        label = _truncate_text(node["name"], node.get("ref")) if node["name"] else ""
        parts = [f"- {role}"]
        if label:
            parts.append(f'"{label}"')
        if node.get("attrs"):
            parts.append(node["attrs"])
        if node.get("ref"):
            parts.append(f"[{node['ref']}]")
        lines.append(pad + " ".join(parts))
        if node.get("children"):
            lines.extend(_render_forest(node["children"], mode,
                                        ancestor_ref=node.get("ref") or ancestor_ref,
                                        indent=indent + 1))
    return lines


def _cap_snapshot(text, max_chars=MAX_SNAPSHOT_CHARS):
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text
    marker = "\n… snapshot truncated; call snapshot again or get_text"
    budget = max(0, max_chars - len(marker))
    head = text[:budget]
    cut = head.rfind("\n")
    if cut >= budget // 2:
        head = head[:cut]
    return (head.rstrip() + marker)[:max_chars]


def prune_aria_snapshot(raw, *, viewport=None, mode="a11y", max_chars=MAX_SNAPSHOT_CHARS):
    """Prune a Playwright ARIA snapshot for a small bounded model prompt.

    * keeps only the viewport plus a 200px margin (when boxes exist)
    * drops empty generic div/span wrappers and unnamed noise
    * collapses links to ``Label [eN]`` and removes duplicate /url lines
    * truncates blocks over 200 chars with a ``get_text eN`` hint
    * caps the complete result at ``max_chars`` (default 7,200)
    """
    viewport = _viewport_size(viewport)
    forest = _clean_forest(_raw_nodes(raw, viewport))
    lines = _render_forest(forest, "index" if mode == "index" else "a11y")
    return _cap_snapshot("\n".join(line for line in lines if line.strip()), max_chars)


# Public alias kept descriptive for callers/tests.
prune_snapshot = prune_aria_snapshot


def refs_from_snapshot(snapshot):
    """Return ``{ref: {"line": text}}`` for refs present in a pruned snapshot."""
    refs = {}
    for line in str(snapshot or "").splitlines():
        match = _REF_RE.search(line)
        if match:
            refs.setdefault(match.group(1), {"line": line.strip()[:260]})
    return refs


def _redact_text(value, secret):
    """Replace an exact sensitive value in any nested receipt string."""
    if isinstance(value, str):
        return value.replace(secret, "[redacted]")
    if isinstance(value, list):
        return [_redact_text(item, secret) for item in value]
    if isinstance(value, dict):
        return {key: _redact_text(item, secret) for key, item in value.items()}
    return value


# ── Chromium launch / CDP connection ──────────────────────────────
def find_chromium():
    for name in ("chromium", "google-chrome", "chromium-browser", "google-chrome-stable"):
        found = shutil.which(name)
        if found:
            return found
    for candidate in (
        Path.home() / ".local/bin/google-chrome",
        Path.home() / ".local/bin/chromium",
        Path("/usr/bin/chromium"),
        Path("/usr/bin/google-chrome"),
    ):
        try:
            if candidate.is_file() and os.access(candidate, os.X_OK):
                return str(candidate)
        except OSError:
            continue
    return None


def build_launch_argv(executable=None, profile=None):
    """Build the visible loopback-only Chromium launch command."""
    exe = str(executable or find_chromium() or "chromium")
    target = Path(profile) if profile is not None else profile_dir()
    return [
        exe,
        f"--user-data-dir={target}",
        "--remote-debugging-address=127.0.0.1",
        f"--remote-debugging-port={CDP_PORT}",
        "--disable-gpu-compositing",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-dev-shm-usage",
    ]


def _browser_env():
    try:
        from .applications import _env
        return _env()
    except Exception:
        return dict(os.environ)


class CDPBrowser:
    """Persistent loopback-CDP Chromium controller."""

    def __init__(self, endpoint=CDP_ENDPOINT, profile=None, guard=None):
        self.endpoint = validate_endpoint(endpoint)
        self.profile = Path(profile) if profile is not None else profile_dir()
        self.guard = guard
        self._pw = None
        self._browser = None
        self._context = None
        self._page = None
        self._process = None
        self._lock = threading.RLock()
        self._ref_cache = {}

    # -- connection lifecycle --
    def available(self):
        if importlib.util.find_spec("playwright") is None:
            return False
        return bool(find_chromium())

    def _checked_endpoint(self):
        canonical = validate_endpoint(self.endpoint)
        self.endpoint = canonical
        return canonical

    def cdp_reachable(self, timeout=0.6):
        try:
            endpoint = self._checked_endpoint()
            with urllib.request.urlopen(
                    f"{endpoint}/json/version", timeout=timeout) as response:
                return response.status == 200
        except Exception:
            return False

    def launch(self, *, executable=None, wait_timeout=8.0):
        exe = executable or find_chromium()
        if not exe:
            raise ValueError("Chromium or Google Chrome is not installed.")
        self.profile.mkdir(parents=True, exist_ok=True)
        argv = build_launch_argv(exe, self.profile)
        self._process = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL, start_new_session=True,
            env=_browser_env(), close_fds=True,
        )
        deadline = time.monotonic() + max(0.1, float(wait_timeout))
        while time.monotonic() < deadline:
            if self.cdp_reachable():
                return self._process
            time.sleep(0.1)
        raise RuntimeError("Persistent Chromium did not open its loopback CDP port.")

    def connect(self, *, auto_launch=True):
        with self._lock:
            if self._browser is not None:
                try:
                    if self._browser.is_connected():
                        return self._browser
                except Exception:
                    pass
                self._browser = None
            endpoint = self._checked_endpoint()
            try:
                from playwright.sync_api import sync_playwright
            except Exception as exc:
                raise ValueError("Playwright is unavailable for the persistent browser.") from exc
            if self._pw is None:
                self._pw = sync_playwright().start()
            def attach():
                return self._pw.chromium.connect_over_cdp(endpoint, timeout=4000)
            try:
                self._browser = attach()
            except Exception:
                if not auto_launch:
                    raise ValueError("Persistent Chromium CDP is not running.")
                self.launch()
                self._browser = attach()
            contexts = list(getattr(self._browser, "contexts", []) or [])
            if contexts:
                self._context = contexts[0]
            else:
                self._context = self._browser.new_context()
            for setter, value in (("set_default_timeout", 5000),
                                  ("set_default_navigation_timeout", 12000)):
                method = getattr(self._context, setter, None)
                if callable(method):
                    try:
                        method(value)
                    except Exception:
                        pass
            pages = [p for p in (getattr(self._context, "pages", []) or [])
                     if not getattr(p, "is_closed", lambda: False)()]
            if pages:
                self._page = pages[0]
            else:
                self._page = self._context.new_page()
            return self._browser

    def close(self):
        """Detach Playwright from CDP without terminating the browser."""
        with self._lock:
            if self._browser is not None:
                try:
                    self._browser.close()
                except Exception:
                    pass
            if self._pw is not None:
                try:
                    self._pw.stop()
                except Exception:
                    pass
            self._pw = None
            self._browser = None
            self._context = None
            self._page = None
            self._ref_cache.clear()
        return {
            "status": "completed", "verified": True, "detached": True,
            "result": "Detached from the persistent Chromium browser. The browser window was left open.",
        }

    detach = close

    def _ensure_page(self):
        self.connect()
        if self._page is None or getattr(self._page, "is_closed", lambda: False)():
            pages = list(getattr(self._context, "pages", []) or [])
            if pages:
                self._page = pages[0]
            else:
                self._page = self._context.new_page()
        return self._page

    def _context_pages(self):
        context = self._context or getattr(self._page, "context", None)
        if context is None:
            self.connect()
            context = self._context
        pages = list(getattr(context, "pages", []) or [])
        return context, pages

    def _viewport(self, page):
        try:
            size = getattr(page, "viewport_size", None)
            if isinstance(size, dict):
                return size
        except Exception:
            pass
        try:
            result = page.evaluate("() => ({w: window.innerWidth, h: window.innerHeight})")
            if isinstance(result, dict):
                return result
        except Exception:
            pass
        return None

    def _title(self, page):
        try:
            return _clean(page.title(), 160)
        except Exception:
            return ""

    def _url(self, page):
        try:
            return str(page.url)
        except Exception:
            return ""

    def _cache_key(self, page, url):
        try:
            hash((page, url))
            return (page, url)
        except Exception:
            return (id(page), url)

    def _capture_snapshot(self, page, mode="a11y"):
        try:
            raw = page.aria_snapshot(mode="ai", boxes=True, timeout=5000)
        except TypeError:
            raw = page.aria_snapshot()
        snapshot = prune_aria_snapshot(raw, viewport=self._viewport(page),
                                       mode=mode, max_chars=MAX_SNAPSHOT_CHARS)
        refs = refs_from_snapshot(snapshot)
        url = self._url(page)
        self._ref_cache[self._cache_key(page, url)] = {
            "refs": refs, "snapshot": snapshot, "url": url, "page": page,
            "mode": mode, "at": time.monotonic(),
        }
        return snapshot, refs

    def _clear_page_cache(self, page):
        for key in list(self._ref_cache):
            if key[0] == page or (len(key) == 2 and key[0] == id(page)):
                self._ref_cache.pop(key, None)

    def _resolve_ref(self, page, ref):
        if not isinstance(ref, str):
            raise ValueError("Provide a ref from snapshot, e.g. e12.")
        value = ref.strip()
        match = re.fullmatch(r"\[?(?:ref=)?(e\d+)\]?", value)
        if not match:
            raise ValueError("Provide a ref from snapshot, e.g. e12.")
        ref_id = match.group(1)
        url = self._url(page)
        entry = self._ref_cache.get(self._cache_key(page, url))
        if not entry or ref_id not in entry.get("refs", {}):
            raise StaleRefError(f"Ref {ref_id} is stale; run snapshot again")
        return page.locator(f"aria-ref={ref_id}"), ref_id, entry

    def _guard(self):
        return self.guard if isinstance(self.guard, dict) else load_guard()

    def _sensitive_context(self, page):
        guard = self._guard()
        url = self._url(page)
        host = domain_of(url)
        if _host_matches(host, guard.get("confirm", [])):
            return True
        blob = f"{url} {self._title(page)}"
        entry = self._ref_cache.get(self._cache_key(page, url))
        if not entry:
            try:
                self._capture_snapshot(page, "a11y")
                entry = self._ref_cache.get(self._cache_key(page, url))
            except Exception:
                entry = None
        if entry:
            blob += " " + str(entry.get("snapshot", ""))
        return bool(_SENSITIVE_FORM_RE.search(blob))

    def _require_confirmation(self, page, confirm=False):
        if self._sensitive_context(page) and confirm is not True:
            raise ConfirmationRequiredError()

    def _is_password(self, locator, ref_id):
        try:
            input_type = locator.get_attribute("type", timeout=500)
            if isinstance(input_type, str) and input_type.casefold() == "password":
                return True
        except Exception:
            pass
        try:
            entry = self._ref_cache.get(self._cache_key(self._page, self._url(self._page))) if self._page else None
            line = (entry or {}).get("refs", {}).get(ref_id, {}).get("line", "")
            if re.search(r"password|passwd|passphrase", line, re.I):
                return True
        except Exception:
            pass
        return False

    def _wait_settle(self, page):
        try:
            page.wait_for_load_state("domcontentloaded", timeout=1500)
        except Exception:
            pass

    def _after_action(self, page, before_snapshot, before_url, before_pages, action, extra=None):
        self._wait_settle(page)
        current = self._page or page
        after_url = self._url(current)
        try:
            _, pages = self._context_pages()
        except Exception:
            pages = []
        navigated = (after_url != before_url) or (before_pages is not None and len(pages) != before_pages)
        self._clear_page_cache(current)
        if current is not page:
            self._clear_page_cache(page)
        if navigated:
            snapshot, refs = self._capture_snapshot(current, "a11y")
            receipt = {
                "status": "completed", "verified": True, "untrusted_content": True,
                "action": action, "navigated": True, "url": after_url,
                "title": self._title(current), "snapshot": snapshot,
                "result": f"Completed {action}; the page changed. Current page: {self._title(current) or after_url}",
            }
            if extra:
                receipt.update(extra)
            return receipt
        after_snapshot, refs = self._capture_snapshot(current, "a11y")
        before_lines = str(before_snapshot or "").splitlines()
        after_lines = str(after_snapshot or "").splitlines()
        diff_lines = []
        for line in difflib.unified_diff(before_lines, after_lines, lineterm="", n=1):
            if line.startswith(("---", "+++", "@@")):
                continue
            diff_lines.append(line)
        changed = bool(diff_lines)
        diff = "\n".join(diff_lines)
        if len(diff) > 1400:
            diff = _cap_snapshot(diff, 1400)
        receipt = {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": action, "navigated": False, "changed": changed,
            "diff": diff if changed else "No visible DOM change.",
            "url": after_url, "title": self._title(current),
            "result": f"Completed {action}." if changed else f"Completed {action}; no visible DOM change.",
        }
        if extra:
            receipt.update(extra)
        return receipt

    # -- verbs --
    def open(self, url):
        target = normalize_url(url)
        guard = self._guard()
        try:
            guard_url(target, guard)
        except PermissionError as exc:
            raise ValueError(str(exc)) from exc
        page = self._ensure_page()
        self._clear_page_cache(page)
        try:
            response = page.goto(target, wait_until="domcontentloaded", timeout=15000)
        except TypeError:
            response = page.goto(target)
        status = getattr(response, "status", None)
        if isinstance(status, int) and status >= 400:
            raise ValueError(f"Website returned HTTP {status}.")
        self._wait_settle(page)
        self._capture_snapshot(page, "a11y")
        return {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": "open", "url": self._url(page), "title": self._title(page),
            "result": f"Opened {self._title(page) or self._url(page)}.",
        }

    def snapshot(self, mode="a11y"):
        if mode not in ("a11y", "index"):
            raise ValueError("Snapshot mode must be a11y or index.")
        page = self._ensure_page()
        snapshot, refs = self._capture_snapshot(page, mode)
        return {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": "snapshot", "mode": mode, "url": self._url(page),
            "title": self._title(page), "snapshot": snapshot,
            "ref_count": len(refs), "chars": len(snapshot),
            "result": snapshot,
        }

    def _before_state(self, page):
        url = self._url(page)
        entry = self._ref_cache.get(self._cache_key(page, url))
        before = entry["snapshot"] if entry and entry.get("mode") == "a11y" else None
        if before is None:
            before, _ = self._capture_snapshot(page, "a11y")
        try:
            _, pages = self._context_pages()
            count = len(pages)
        except Exception:
            count = None
        return before, url, count

    def click(self, ref, *, confirm=False):
        page = self._ensure_page()
        locator, ref_id, _ = self._resolve_ref(page, ref)
        guard_context_page = page
        self._require_confirmation(guard_context_page, confirm)
        before, url, pages = self._before_state(page)
        locator.click(timeout=5000)
        return self._after_action(page, before, url, pages, "click",
                                  {"ref": ref_id, "password_redacted": False})

    def type(self, ref, text, submit=False, *, confirm=False):
        page = self._ensure_page()
        locator, ref_id, _ = self._resolve_ref(page, ref)
        if not isinstance(text, str):
            raise ValueError("Text to type must be text.")
        if len(text) > 4000:
            raise ValueError("Text to type is too long.")
        self._require_confirmation(page, confirm)
        password = self._is_password(locator, ref_id)
        before, url, pages = self._before_state(page)
        try:
            locator.fill(text, timeout=5000)
        except AttributeError:
            try:
                locator.type(text, timeout=5000)
            except AttributeError:
                locator.click(timeout=5000)
                page.keyboard.type(text)
        if submit:
            try:
                locator.press("Enter", timeout=5000)
            except Exception:
                page.keyboard.press("Enter")
        extra = {"ref": ref_id, "submitted": bool(submit),
                 "password_redacted": bool(password), "redacted": bool(password)}
        # Never include the typed value (especially a password) in receipts.
        receipt = self._after_action(page, before, url, pages, "type", extra)
        if password and text:
            receipt = _redact_text(receipt, text)
        return receipt

    def select(self, ref, value=None, *, label=None, confirm=False):
        page = self._ensure_page()
        locator, ref_id, _ = self._resolve_ref(page, ref)
        if value is None and label is None:
            raise ValueError("Provide an option value or label.")
        self._require_confirmation(page, confirm)
        before, url, pages = self._before_state(page)
        if value is not None:
            locator.select_option(str(value), timeout=5000)
        else:
            locator.select_option(label=str(label), timeout=5000)
        return self._after_action(page, before, url, pages, "select", {"ref": ref_id})

    def key(self, key, *, confirm=False):
        page = self._ensure_page()
        if not isinstance(key, str) or not key.strip() or len(key) > 40:
            raise ValueError("Provide a bounded key name, e.g. Enter.")
        cleaned = key.strip()
        self._require_confirmation(page, confirm)
        before, url, pages = self._before_state(page)
        page.keyboard.press(cleaned)
        return self._after_action(page, before, url, pages, "key", {"key": cleaned})

    def scroll(self, direction, ref=None):
        page = self._ensure_page()
        value = str(direction or "").strip().casefold()
        if value not in ("up", "down", "top", "bottom"):
            raise ValueError("Scroll direction must be up, down, top or bottom.")
        if ref:
            locator, ref_id, _ = self._resolve_ref(page, ref)
            locator.scroll_into_view_if_needed(timeout=3000)
            result = f"Scrolled {ref_id} into view."
        else:
            if value == "down":
                page.mouse.wheel(0, 600)
            elif value == "up":
                page.mouse.wheel(0, -600)
            elif value == "top":
                page.evaluate("() => window.scrollTo(0, 0)")
            else:
                page.evaluate("() => window.scrollTo(0, document.body.scrollHeight)")
            result = f"Scrolled {value}."
        return {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": "scroll", "url": self._url(page), "title": self._title(page),
            "result": result,
        }

    def find(self, query):
        if not isinstance(query, str) or not query.strip() or len(query) > 300:
            raise ValueError("Provide a search query from 1 to 300 characters.")
        page = self._ensure_page()
        url = self._url(page)
        entry = self._ref_cache.get(self._cache_key(page, url))
        if not entry:
            self._capture_snapshot(page, "a11y")
            entry = self._ref_cache.get(self._cache_key(page, url))
        needle = query.strip().casefold()
        matches = []
        for line in str((entry or {}).get("snapshot", "")).splitlines():
            if needle in line.casefold():
                matches.append(line.strip()[:300])
                if len(matches) >= 10:
                    break
        return {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": "find", "query": _clean(query, 120), "matches": matches,
            "count": len(matches), "url": self._url(page),
            "result": ("\n".join(matches) if matches else "No visible match on this page."),
        }

    def get_text(self, ref=None, page=1):
        if isinstance(page, bool) or not isinstance(page, int) or page < 1 or page > 1000:
            raise ValueError("Page must be a positive integer.")
        target = self._ensure_page()
        if ref:
            locator, ref_id, _ = self._resolve_ref(target, ref)
            try:
                text = locator.inner_text(timeout=5000)
            except AttributeError:
                text = locator.text_content(timeout=5000)
            label = ref_id
        else:
            text = target.locator("body").inner_text(timeout=5000)
            label = "page"
        text = str(text if text is not None else "")
        pages = max(1, (len(text) + GET_TEXT_PAGE_CHARS - 1) // GET_TEXT_PAGE_CHARS)
        if page > pages:
            raise ValueError(f"This text has only {pages} page(s).")
        start = (page - 1) * GET_TEXT_PAGE_CHARS
        chunk = text[start:start + GET_TEXT_PAGE_CHARS]
        return {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": "get_text", "ref": label, "page": page, "pages": pages,
            "has_more": page < pages, "total_chars": len(text), "text": chunk,
            "result": chunk,
        }

    def back(self):
        page = self._ensure_page()
        before, url, pages = self._before_state(page)
        self._clear_page_cache(page)
        response = page.go_back(wait_until="domcontentloaded", timeout=12000)
        if response is None and self._url(page) == url:
            raise ValueError("No back history for this tab.")
        return self._after_action(page, before, url, pages, "back")

    def forward(self):
        page = self._ensure_page()
        before, url, pages = self._before_state(page)
        self._clear_page_cache(page)
        response = page.go_forward(wait_until="domcontentloaded", timeout=12000)
        if response is None and self._url(page) == url:
            raise ValueError("No forward history for this tab.")
        return self._after_action(page, before, url, pages, "forward")

    def reload(self):
        page = self._ensure_page()
        before, url, pages = self._before_state(page)
        self._clear_page_cache(page)
        page.reload(wait_until="domcontentloaded", timeout=12000)
        return self._after_action(page, before, url, pages, "reload")

    def tabs(self):
        page = self._ensure_page()
        _, pages = self._context_pages()
        rows = []
        for index, item in enumerate(pages[:32], 1):
            rows.append({
                "index": index, "title": self._title(item),
                "url": self._url(item), "current": item is page,
            })
        return {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": "tabs", "tabs": rows, "count": len(rows),
            "result": "\n".join(
                f"{row['index']}. {row['title'] or 'Blank'}"
                + (" (current)" if row["current"] else "") for row in rows),
        }

    def tab(self, index):
        page = self._ensure_page()
        _, pages = self._context_pages()
        try:
            number = int(index)
        except (TypeError, ValueError) as exc:
            raise ValueError("Choose an existing tab number from tabs.") from exc
        if not 1 <= number <= len(pages):
            raise ValueError("Choose an existing tab number from tabs.")
        self._page = pages[number - 1]
        method = getattr(self._page, "bring_to_front", None)
        if callable(method):
            try:
                method()
            except Exception:
                pass
        return {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": "tab", "index": number, "url": self._url(self._page),
            "title": self._title(self._page),
            "result": f"Switched to tab {number}.",
        }

    def new_tab(self, url=""):
        page = self._ensure_page()
        context, _ = self._context_pages()
        if url:
            target = normalize_url(url)
            try:
                guard_url(target, self._guard())
            except PermissionError as exc:
                raise ValueError(str(exc)) from exc
        else:
            target = ""
        new_page = context.new_page()
        self._page = new_page
        if target:
            response = new_page.goto(target, wait_until="domcontentloaded", timeout=15000)
            status = getattr(response, "status", None)
            if isinstance(status, int) and status >= 400:
                raise ValueError(f"Website returned HTTP {status}.")
            self._wait_settle(new_page)
            self._capture_snapshot(new_page, "a11y")
        return {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": "new_tab", "url": self._url(new_page),
            "title": self._title(new_page),
            "result": f"Opened a new tab: {self._title(new_page) or self._url(new_page) or 'Blank'}.",
        }

    def close_tab(self, index=None):
        page = self._ensure_page()
        context, pages = self._context_pages()
        if index is None:
            target = page
        else:
            try:
                number = int(index)
            except (TypeError, ValueError) as exc:
                raise ValueError("Choose an existing tab number from tabs.") from exc
            if not 1 <= number <= len(pages):
                raise ValueError("Choose an existing tab number from tabs.")
            target = pages[number - 1]
        target.close()
        self._clear_page_cache(target)
        remaining = [p for p in (getattr(context, "pages", []) or [])
                     if not getattr(p, "is_closed", lambda: False)()]
        self._page = remaining[0] if remaining else None
        return {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": "close_tab", "remaining": len(remaining),
            "url": self._url(self._page) if self._page else "",
            "result": "Closed the tab.",
        }

    def screenshot(self, prompt=None, ref=None):
        page = self._ensure_page()
        if ref:
            locator, ref_id, _ = self._resolve_ref(page, ref)
            data = locator.screenshot(type="jpeg", quality=90, timeout=8000)
            label = ref_id
        else:
            data = page.screenshot(type="jpeg", quality=90, timeout=8000)
            label = "page"
        if data is None:
            raise ValueError("Browser screenshot failed.")
        if not isinstance(data, (bytes, bytearray)):
            raise ValueError("Browser screenshot returned no image bytes.")
        data = bytes(data)
        if prompt:
            from . import screen_vision
            try:
                from PIL import Image
                import io
                with Image.open(io.BytesIO(data)) as image:
                    if image.width > 1600:
                        ratio = 1600 / float(image.width)
                        resized = image.resize((1600, max(1, int(round(image.height * ratio)))))
                        out = io.BytesIO()
                        resized.convert("RGB").save(out, format="JPEG", quality=85)
                        data = out.getvalue()
            except Exception:
                pass
            description = screen_vision.describe_image_bytes(str(prompt), data)
            if not description:
                return {
                    "status": "error", "verified": False, "untrusted_content": True,
                    "action": "screenshot", "ref": label,
                    "error": "Cloud vision is unavailable for this screenshot.",
                }
            return {
                "status": "completed", "verified": True, "untrusted_content": True,
                "action": "screenshot", "ref": label, "description": description,
                "result": description,
            }
        return {
            "status": "completed", "verified": True, "untrusted_content": True,
            "action": "screenshot", "ref": label, "bytes": len(data),
            "mime": "image/jpeg", "result": f"Captured a JPEG screenshot ({len(data)} bytes).",
        }

    def status(self):
        connected = False
        tabs = 0
        if self._browser is not None:
            try:
                connected = bool(self._browser.is_connected())
                if connected and self._context is not None:
                    tabs = len(getattr(self._context, "pages", []) or [])
            except Exception:
                connected = False
        if not connected:
            connected = self.cdp_reachable()
        return {
            "status": "completed", "verified": True, "action": "status",
            "connected": bool(connected), "endpoint": self.endpoint,
            "profile": str(self.profile), "tabs": tabs,
            "executable": find_chromium(),
            "result": ("Persistent Chromium CDP is connected." if connected
                       else "Persistent Chromium CDP is not connected."),
        }

    def action(self, verb, **kwargs):
        name = canonical_verb(verb)
        if name == "open":
            return self.open(kwargs.get("url", kwargs.get("value", "")))
        if name == "snapshot":
            return self.snapshot(kwargs.get("mode", "a11y"))
        if name == "click":
            return self.click(kwargs.get("ref", kwargs.get("value")),
                              confirm=kwargs.get("confirm", False))
        if name == "type":
            return self.type(kwargs.get("ref", kwargs.get("value")),
                             kwargs.get("text", ""),
                             submit=bool(kwargs.get("submit")),
                             confirm=kwargs.get("confirm", False))
        if name == "select":
            return self.select(kwargs.get("ref", kwargs.get("value")),
                               kwargs.get("option", kwargs.get("text")),
                               label=kwargs.get("label"),
                               confirm=kwargs.get("confirm", False))
        if name == "key":
            return self.key(kwargs.get("key", kwargs.get("value", "")),
                            confirm=kwargs.get("confirm", False))
        if name == "scroll":
            return self.scroll(kwargs.get("direction", kwargs.get("value", "")),
                               ref=kwargs.get("ref"))
        if name == "find":
            return self.find(kwargs.get("query", kwargs.get("value", "")))
        if name == "get_text":
            return self.get_text(kwargs.get("ref"), page=kwargs.get("page", 1))
        if name == "back":
            return self.back()
        if name == "forward":
            return self.forward()
        if name == "reload":
            return self.reload()
        if name == "tabs":
            return self.tabs()
        if name == "tab":
            return self.tab(kwargs.get("index", kwargs.get("value", "")))
        if name == "new_tab":
            return self.new_tab(kwargs.get("url", kwargs.get("value", "")))
        if name == "close_tab":
            return self.close_tab(kwargs.get("index", kwargs.get("value")))
        if name == "screenshot":
            return self.screenshot(prompt=kwargs.get("prompt"), ref=kwargs.get("ref"))
        if name == "status":
            return self.status()
        raise ValueError("Unsupported persistent browser action.")


VERBS = (
    "open", "snapshot", "click", "type", "select", "key", "scroll", "find",
    "get_text", "back", "forward", "reload", "tabs", "tab", "new_tab",
    "close_tab", "screenshot", "status",
)
ALIASES = {
    "goto": "open", "go to": "open", "navigate": "open",
    "new tab": "new_tab", "close tab": "close_tab",
    "get text": "get_text", "go back": "back", "go forward": "forward",
    "refresh": "reload", "list tabs": "tabs", "switch tab": "tab",
    "switch tabs": "tab", "find text": "find", "keypress": "key",
    "press": "key", "fill": "type", "take screenshot": "screenshot",
}


def canonical_verb(value):
    if not isinstance(value, str):
        raise ValueError("Browser action must be text.")
    spaced = " ".join(re.sub(r"[\s_-]+", " ", value.strip().casefold()).split())
    if spaced in ALIASES:
        spaced = ALIASES[spaced]
    key = re.sub(r"[\s-]+", "_", spaced)
    if key not in VERBS:
        raise ValueError("Unsupported browser action")
    return key


def dispatch(args, *, browser=None):
    """Tool adapter returning a bounded receipt; page content is untrusted."""
    controller = browser if browser is not None else get_browser()
    if not isinstance(args, dict):
        return {"status": "error", "verified": False, "untrusted_content": True,
                "error": "browser expects an argument object."}
    try:
        action = canonical_verb(args.get("action", ""))
    except ValueError as exc:
        return {"status": "error", "verified": False, "untrusted_content": True,
                "error": str(exc)}
    try:
        if action == "open":
            result = controller.open(args.get("url") or args.get("value") or "")
        elif action == "snapshot":
            result = controller.snapshot(args.get("mode") or "a11y")
        elif action == "click":
            result = controller.click(args.get("ref") or args.get("value"),
                                      confirm=args.get("confirm") is True)
        elif action == "type":
            result = controller.type(args.get("ref") or args.get("value"),
                                     args.get("text", ""),
                                     submit=args.get("submit") is True,
                                     confirm=args.get("confirm") is True)
        elif action == "select":
            option = args.get("option")
            if option is None:
                option = args.get("value") if "value" in args else args.get("text")
            result = controller.select(
                args.get("ref"), option,
                label=args.get("label"),
                confirm=args.get("confirm") is True)
        elif action == "key":
            result = controller.key(args.get("key") or args.get("value") or "",
                                    confirm=args.get("confirm") is True)
        elif action == "scroll":
            result = controller.scroll(args.get("direction") or args.get("value") or "",
                                       ref=args.get("ref"))
        elif action == "find":
            result = controller.find(args.get("query") or args.get("value") or "")
        elif action == "get_text":
            page_value = args.get("page", 1)
            result = controller.get_text(args.get("ref"), page=page_value)
        elif action == "back":
            result = controller.back()
        elif action == "forward":
            result = controller.forward()
        elif action == "reload":
            result = controller.reload()
        elif action == "tabs":
            result = controller.tabs()
        elif action == "tab":
            result = controller.tab(args.get("index", args.get("value", "")))
        elif action == "new_tab":
            result = controller.new_tab(args.get("url") or args.get("value") or "")
        elif action == "close_tab":
            result = controller.close_tab(args.get("index", args.get("value")))
        elif action == "screenshot":
            result = controller.screenshot(prompt=args.get("prompt"), ref=args.get("ref"))
        else:
            result = controller.status()
        if isinstance(result, dict):
            result.setdefault("untrusted_content", action not in ("status", "tabs", "close_tab", "new_tab"))
            return result
        return {"status": "completed", "verified": True, "untrusted_content": True,
                "result": result}
    except ConfirmationRequiredError as exc:
        return {
            "status": "confirmation_required", "verified": False,
            "confirmation_required": True, "untrusted_content": True,
            "error": str(exc),
        }
    except StaleRefError as exc:
        return {"status": "error", "verified": False, "untrusted_content": True,
                "error": str(exc)}
    except (ValueError, PermissionError, OSError) as exc:
        return {"status": "error", "verified": False, "untrusted_content": True,
                "error": _clean(exc, 400)}
    except Exception as exc:
        return {"status": "error", "verified": False, "untrusted_content": True,
                "error": f"Persistent browser failed ({type(exc).__name__})."}


_CONTROLLER_LOCK = threading.Lock()
_CONTROLLER = None


def get_browser():
    global _CONTROLLER
    with _CONTROLLER_LOCK:
        if _CONTROLLER is None:
            _CONTROLLER = CDPBrowser()
        return _CONTROLLER


def reset_browser():
    global _CONTROLLER
    with _CONTROLLER_LOCK:
        old = _CONTROLLER
        _CONTROLLER = None
    if old is not None:
        try:
            old.close()
        except Exception:
            pass


def execute(verb, **kwargs):
    return dispatch({"action": verb, **kwargs})
