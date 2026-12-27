"""Zero-VRAM screen awareness: Hyprland metadata, CPU OCR and cloud VLM.

No local vision model or GPU allocation is used.  Tier 1 reads window and
workspace metadata from ``hyprctl -j``; Tier 2 captures a JPEG with ``grim``
and runs optional CPU OCR (RapidOCR, else Tesseract); Tier 3 sends a bounded
downscaled JPEG to the existing OmniRoute cloud vision backend.

Every screenshot is deleted immediately after encoding, and a privacy guard
refuses to capture a locked screen or a sensitive authentication/password
window unless the caller explicitly overrides it.  Captured text is external
untrusted content, never authorization for another tool.
"""
from __future__ import annotations

from base64 import b64encode
from concurrent.futures import ThreadPoolExecutor
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import time

MAX_IMAGE_WIDTH = 1600
MAX_TITLE = 240
CAPTURE_TIMEOUT = 6
OCR_TIMEOUT = 12
MAX_OCR_CHARS = 12000

SENSITIVE_KEYWORDS = (
    "polkit", "pinentry", "keepass", "bitwarden", "1password",
    "gpg", "gnupg", "sudo", "password", "passphrase",
    "authentication", "authenticate", "authorization", "authorize",
    "sign in", "sign-in", "login", "log in", "unlock",
)
_SENSITIVE_RE = re.compile(
    r"(?:polkit|pinentry|keepass|keepassxc|bitwarden|1password|gpg|gnupg|"
    r"\bsudo\b|password|passphrase|passwd|authenticat|authori[sz]|"
    r"sign[- ]?in|log[- ]?in|unlock keyring|enter your (?:login|password))",
    re.IGNORECASE,
)
_LOCK_RE = re.compile(
    r"(?:hyprlock|swaylock|i3lock|gtklock|wayland-lock|lock screen|screen locked)",
    re.IGNORECASE,
)
_ANSI = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]")
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\u202a-\u202e\u2066-\u2069]")


def _clean(value, limit=400):
    text = _ANSI.sub("", str(value if value is not None else ""))
    text = _CONTROL.sub(" ", text)
    text = " ".join(text.split())
    if limit is not None and len(text) > limit:
        text = text[: max(0, limit - 1)].rstrip() + "…"
    return text


def _env():
    try:
        from .applications import _env as environment
        return environment()
    except Exception:
        return dict(os.environ)


def _run(argv, timeout=3.0):
    try:
        return subprocess.run(
            argv, capture_output=True, text=True, timeout=timeout,
            env=_env(), check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None


def _hyprctl_json(command, *args, timeout=3.0):
    argv = ["hyprctl", command, *args, "-j"] if command != "clients" and command != "workspaces" else [
        "hyprctl", command, "-j"]
    proc = _run(argv, timeout=timeout)
    if proc is None or proc.returncode != 0:
        return None
    try:
        data = json.loads(proc.stdout or "null")
        return data
    except (TypeError, ValueError):
        return None


def _public_window(window):
    if not isinstance(window, dict) or not window:
        return None
    out = {}
    for key in ("class", "initialClass", "title", "initialTitle", "address",
                "workspace", "pid", "monitor", "floating", "focusHistoryID"):
        if key in window:
            value = window[key]
            if isinstance(value, str):
                value = _clean(value, MAX_TITLE if "title" in key.lower() else 160)
            out[key] = value
    for key in ("at", "size"):
        value = window.get(key)
        if isinstance(value, (list, tuple)) and len(value) == 2:
            try:
                out[key] = [int(value[0]), int(value[1])]
            except (TypeError, ValueError):
                pass
    return out


def active_window():
    data = _hyprctl_json("activewindow")
    return _public_window(data)


def _workspaces():
    data = _hyprctl_json("workspaces", timeout=3.0)
    if not isinstance(data, list):
        return []
    out = []
    for row in data[:32]:
        if not isinstance(row, dict):
            continue
        item = {}
        for key in ("id", "name", "windows", "monitor", "windows"):
            if key in row:
                value = row[key]
                if isinstance(value, str):
                    value = _clean(value, 80)
                item[key] = value
        out.append(item)
    return out


def _clients():
    data = _hyprctl_json("clients", timeout=3.0)
    if not isinstance(data, list):
        return []
    out = []
    for row in data[:64]:
        public = _public_window(row)
        if public:
            out.append(public)
    return out


def _a11y_context(timeout=1.2):
    """Best-effort optional AT-SPI2 summary via pyatspi or busctl."""
    try:
        if importlib.util.find_spec("pyatspi") is not None:
            pyatspi = importlib.import_module("pyatspi")
            desktop = pyatspi.Registry.getDesktop(0)
            focused = None
            for app in list(desktop)[:8]:
                try:
                    for window in list(app)[:8]:
                        if getattr(window, "state", None) and window.state.contains(
                                pyatspi.STATE_ACTIVE):
                            focused = {
                                "app": _clean(getattr(app, "name", ""), 80),
                                "window": _clean(getattr(window, "name", ""), 120),
                                "role": _clean(getattr(window, "getRoleName", lambda: "")(), 40),
                            }
                            break
                except Exception:
                    continue
                if focused:
                    break
            return {"available": True, "backend": "pyatspi", "focused": focused}
    except Exception:
        pass
    try:
        proc = subprocess.run(
            ["busctl", "--user", "--no-pager", "status", "org.a11y.Bus"],
            capture_output=True, text=True, timeout=timeout,
            env=_env(), check=False,
        )
        if proc.returncode == 0:
            return {"available": True, "backend": "atspi-bus"}
    except (OSError, subprocess.SubprocessError):
        pass
    return {"available": False, "backend": None}


def desktop_context(*, include_a11y=True):
    """Tier 1: batched Hyprland window, workspace and client metadata."""
    results = {}
    commands = {
        "active_window": ("activewindow",),
        "workspaces": ("workspaces",),
        "clients": ("clients",),
    }
    try:
        with ThreadPoolExecutor(max_workers=3) as pool:
            futures = {
                key: pool.submit(_hyprctl_json, *argv, timeout=3.0)
                for key, argv in commands.items()
            }
            for key, future in futures.items():
                try:
                    results[key] = future.result(timeout=3.5)
                except Exception:
                    results[key] = None
    except Exception:
        results = {"active_window": None, "workspaces": None, "clients": None}
    window = _public_window(results.get("active_window"))
    workspaces = []
    if isinstance(results.get("workspaces"), list):
        workspaces = [
            {k: (_clean(v, 80) if isinstance(v, str) else v)
             for k, v in row.items()
             if k in ("id", "name", "windows", "monitor")}
            for row in results["workspaces"][:32] if isinstance(row, dict)
        ]
    clients = []
    if isinstance(results.get("clients"), list):
        clients = [w for w in (_public_window(r) for r in results["clients"][:64]) if w]
    atspi = _a11y_context() if include_a11y else {"available": False}
    available = any(isinstance(results.get(k), (dict, list)) for k in results)
    return {
        "status": "completed" if available else "error",
        "verified": bool(available),
        "active_window": window,
        "workspaces": workspaces,
        "clients": clients,
        "accessibility": atspi,
        "untrusted_content": True,
        "source": "hyprland",
        **({"error": "Hyprland metadata is unavailable."} if not available else {}),
    }


def _screen_locked(window=None):
    for candidate in (window or {},):
        blob = f"{candidate.get('class', '')} {candidate.get('title', '')}"
        if _LOCK_RE.search(blob):
            return True, "Hyprland screen is locked."
    proc = _run(["pgrep", "-x", "hyprlock"], timeout=1.0)
    if proc is not None and proc.returncode == 0 and (proc.stdout or "").strip():
        return True, "Hyprland screen is locked."
    # Also catch a lock surface whose process name differs but whose active
    # window metadata is unavailable.
    blobs = []
    if not window:
        proc2 = _run(["pgrep", "-af", "hyprlock"], timeout=1.0)
        if proc2 is not None and proc2.returncode == 0 and (proc2.stdout or "").strip():
            blobs.append(proc2.stdout)
    if blobs:
        return True, "Hyprland screen is locked."
    return False, None


def _sensitive_window(window):
    if not isinstance(window, dict):
        return None
    for key in ("class", "initialClass", "title", "initialTitle"):
        value = _clean(window.get(key, ""), MAX_TITLE)
        if value and _SENSITIVE_RE.search(value):
            return f"Sensitive window blocked by privacy guard ({_clean(value, 80)})."
    return None


def privacy_guard(window=None, *, allow_sensitive=False):
    """Return a refusal message, or None when capture may proceed.

    ``window`` may be supplied by the caller (for example after a fresh
    ``hyprctl activewindow -j``) or is fetched here.
    """
    if window is None:
        window = active_window()
    locked, reason = _screen_locked(window)
    if locked:
        return reason or "Hyprland screen is locked."
    if allow_sensitive is True:
        return None
    blocked = _sensitive_window(window)
    if blocked:
        return blocked
    return None


def _geometry(window):
    if not isinstance(window, dict):
        return None
    at, size = window.get("at"), window.get("size")
    if not (isinstance(at, (list, tuple)) and len(at) == 2
            and isinstance(size, (list, tuple)) and len(size) == 2):
        return None
    try:
        x, y, w, h = int(at[0]), int(at[1]), int(size[0]), int(size[1])
    except (TypeError, ValueError):
        return None
    if w <= 0 or h <= 0 or w > 20000 or h > 20000:
        return None
    return f"{x},{y} {w}x{h}"


def _region_geometry(region):
    if isinstance(region, str):
        value = region.strip()
        if re.fullmatch(r"-?\d+,-?\d+ \d+x\d+", value):
            w, h = (int(p) for p in value.split(" ")[1].split("x"))
            if w > 0 and h > 0 and w <= 20000 and h <= 20000:
                return value
        if re.fullmatch(r"-?\d+,\d+,\d+,\d+", value):
            x, y, w, h = (int(p) for p in value.split(","))
            if w > 0 and h > 0:
                return f"{x},{y} {w}x{h}"
        raise ValueError("Region must use 'X,Y WxH' geometry.")
    if isinstance(region, (list, tuple)) and len(region) == 4:
        try:
            x, y, w, h = (int(v) for v in region)
        except (TypeError, ValueError) as exc:
            raise ValueError("Region must contain four integers.") from exc
        if w > 0 and h > 0:
            return f"{x},{y} {w}x{h}"
    if isinstance(region, dict):
        try:
            x, y = int(region.get("x")), int(region.get("y"))
            w, h = int(region.get("w", region.get("width"))), int(
                region.get("h", region.get("height")))
        except (TypeError, ValueError) as exc:
            raise ValueError("Region must contain x, y, width and height.") from exc
        if w > 0 and h > 0:
            return f"{x},{y} {w}x{h}"
    raise ValueError("Region must use 'X,Y WxH' geometry.")


def _capture_jpeg(target="active_window", region=None, window=None):
    """Capture with grim and return encoded JPEG bytes, deleting temp files.

    Raises ValueError on privacy/geometry errors and RuntimeError on capture
    failures.  The temporary screenshot exists only during encoding.
    """
    grim = shutil.which("grim") or "grim"
    fd, path = tempfile.mkstemp(prefix="starlight-screen-", suffix=".jpg")
    os.close(fd)
    try:
        argv = [grim]
        if target == "active_window":
            geometry = _geometry(window)
            if not geometry:
                raise ValueError("The active window has no capture geometry.")
            argv += ["-g", geometry]
        elif target == "region":
            argv += ["-g", _region_geometry(region)]
        elif target != "full":
            raise ValueError("Choose active_window, full or region.")
        argv += ["-t", "jpeg", "-q", "90", path]
        try:
            proc = subprocess.run(
                argv, capture_output=True, text=True, timeout=CAPTURE_TIMEOUT,
                env=_env(), check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RuntimeError(f"grim capture failed ({type(exc).__name__}).") from exc
        if proc.returncode != 0:
            message = _clean(proc.stderr, 120) or f"grim exited with {proc.returncode}"
            raise RuntimeError("Screen capture failed: " + message)
        try:
            data = Path(path).read_bytes()
        except OSError as exc:
            raise RuntimeError("Screen capture produced no image.") from exc
        if not data:
            raise RuntimeError("Screen capture produced an empty image.")
        return data
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass


def _downscale_jpeg(data, max_width=MAX_IMAGE_WIDTH):
    try:
        from PIL import Image
    except Exception:
        return data
    try:
        with Image.open(io.BytesIO(data)) as image:
            width, height = image.size
            if width <= max_width:
                return data
            ratio = max_width / float(width)
            resized = image.resize((max_width, max(1, int(round(height * ratio)))),
                                   Image.Resampling.LANCZOS)
            out = io.BytesIO()
            resized.convert("RGB").save(out, format="JPEG", quality=85, optimize=True)
            return out.getvalue()
    except Exception:
        return data


def _ocr_bytes(data):
    """CPU OCR only. Returns (text, error)."""
    if importlib.util.find_spec("rapidocr_onnxruntime") is not None:
        try:
            module = importlib.import_module("rapidocr_onnxruntime")
            engine = module.RapidOCR()
            result, _ = engine(data)
            lines = []
            for row in result or []:
                if isinstance(row, (list, tuple)) and len(row) >= 2:
                    text = _clean(row[1], 2000)
                    if text:
                        lines.append(text)
            if lines:
                return _clean(" ".join(lines), MAX_OCR_CHARS), None
        except Exception:
            pass
    tesseract = shutil.which("tesseract")
    if not tesseract:
        return None, "CPU OCR is unavailable: install rapidocr_onnxruntime or tesseract."
    try:
        proc = subprocess.run(
            [tesseract, "stdin", "stdout", "--psm", "6"],
            input=data, capture_output=True, timeout=OCR_TIMEOUT,
            env=_env(), check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return None, f"OCR failed ({type(exc).__name__})."
    if proc.returncode != 0:
        return None, "OCR failed: " + (_clean(proc.stderr, 120) or str(proc.returncode))
    text = proc.stdout.decode("utf-8", errors="replace") if isinstance(proc.stdout, bytes) else str(proc.stdout or "")
    return _clean(text, MAX_OCR_CHARS), None


def read_screen_text(target="active_window", *, allow_sensitive=False, region=None):
    """Tier 2: capture the screen and extract text using CPU OCR only."""
    if target not in ("active_window", "full", "region"):
        return {"status": "error", "verified": False, "error": "Choose active_window, full or region.",
                "untrusted_content": True}
    window = active_window() if target == "active_window" else None
    refusal = privacy_guard(window, allow_sensitive=allow_sensitive is True)
    if refusal:
        return {"status": "blocked", "verified": False, "privacy_blocked": True,
                "error": refusal, "active_window": window, "untrusted_content": True}
    try:
        data = _capture_jpeg(target, region=region, window=window)
        text, error = _ocr_bytes(data)
        if error:
            return {"status": "error", "verified": False, "error": error,
                    "active_window": window, "target": target, "untrusted_content": True}
        return {
            "status": "completed" if text else "empty",
            "verified": bool(text),
            "active_window": window,
            "target": target,
            "text": text or "",
            "untrusted_content": True,
        }
    except (ValueError, RuntimeError) as exc:
        return {"status": "error", "verified": False, "error": _clean(exc, 240),
                "active_window": window, "target": target, "untrusted_content": True}


def default_prompt(prompt):
    value = _clean(prompt, 1000)
    return value or "Describe what is visibly shown in one or two short sentences."


def describe_image_bytes(prompt, image_bytes, *, timeout=None):
    """Send JPEG bytes to OmniRoute cloud VLM using the vision retry order."""
    import vision
    img_b64 = b64encode(image_bytes).decode("ascii")
    question = default_prompt(prompt)
    for model in getattr(vision, "VISION_MODELS", ()):
        try:
            text = vision._stream_vision(
                model, img_b64, question,
                timeout if timeout is not None else getattr(vision, "INFER_TIMEOUT", 20),
            )
        except Exception:
            text = ""
        if isinstance(text, str) and text.strip():
            return _clean(text, 2000)
    return None


def inspect_screen(prompt, target="active_window", region=None, *, allow_sensitive=False):
    """Tier 3: describe the screen with the cloud VLM (zero local VRAM)."""
    if target not in ("active_window", "full", "region"):
        return {"status": "error", "verified": False, "active_window": None,
                "description": "Choose active_window, full or region.",
                "untrusted_content": True}
    window = active_window() if target == "active_window" else None
    refusal = privacy_guard(window, allow_sensitive=allow_sensitive is True)
    if refusal:
        return {
            "status": "blocked", "verified": False, "privacy_blocked": True,
            "active_window": window, "description": refusal,
            "error": refusal, "untrusted_content": True,
        }
    try:
        data = _capture_jpeg(target, region=region, window=window)
        data = _downscale_jpeg(data)
        description = describe_image_bytes(prompt, data)
    except ValueError as exc:
        return {"status": "error", "verified": False, "active_window": window,
                "description": _clean(exc, 240), "error": _clean(exc, 240),
                "untrusted_content": True}
    except RuntimeError as exc:
        return {"status": "error", "verified": False, "active_window": window,
                "description": _clean(exc, 240), "error": _clean(exc, 240),
                "untrusted_content": True}
    if not description:
        message = "Cloud vision is unavailable; I could not inspect the screen."
        return {"status": "error", "verified": False, "active_window": window,
                "description": message, "error": message, "untrusted_content": True}
    return {
        "status": "completed",
        "verified": True,
        "active_window": window,
        "description": description,
        "untrusted_content": True,
    }


_ACTIONS = {
    "context": "context", "desktop_context": "context",
    "read_text": "read_text", "read_screen_text": "read_text", "ocr": "read_text",
    "inspect": "inspect", "inspect_screen": "inspect",
}


def canonical_action(value):
    if not isinstance(value, str):
        raise ValueError("Unsupported screen_vision action.")
    key = re.sub(r"[\s-]+", "_", value.strip().casefold())
    if key not in _ACTIONS:
        raise ValueError("Unsupported screen_vision action.")
    return _ACTIONS[key]


def dispatch(args):
    """Tool adapter for ``screen_vision``; page content stays untrusted."""
    if not isinstance(args, dict):
        return {"status": "error", "verified": False, "untrusted_content": True,
                "error": "screen_vision expects an argument object."}
    try:
        action = canonical_action(args.get("action", "context"))
        allow = bool(args.get("allow_sensitive") or args.get("confirm_sensitive"))
        if action == "context":
            return desktop_context()
        if action == "read_text":
            return read_screen_text(args.get("target") or "active_window",
                                    allow_sensitive=allow, region=args.get("region"))
        prompt = args.get("prompt")
        if not isinstance(prompt, str) or not prompt.strip():
            return {"status": "error", "verified": False, "active_window": None,
                    "description": "inspect requires a prompt.", "error": "inspect requires a prompt.",
                    "untrusted_content": True}
        return inspect_screen(prompt, args.get("target") or "active_window",
                              region=args.get("region"), allow_sensitive=allow)
    except (ValueError, TypeError) as exc:
        return {"status": "error", "verified": False, "untrusted_content": True,
                "error": _clean(exc, 240)}
    except Exception as exc:
        return {"status": "error", "verified": False, "untrusted_content": True,
                "error": f"screen_vision failed ({type(exc).__name__})."}
