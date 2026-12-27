"""Phase 4 zero-VRAM screen vision: privacy, capture, OCR and cloud VLM tests."""
from __future__ import annotations

import io
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain import universal as U
from desktop import screen_vision as SV

VOICE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = VOICE_DIR.parents[1]


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME"):
        folder = tmp_path / name.lower()
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    monkeypatch.delenv("STARLIGHT_LOCKED", raising=False)
    monkeypatch.setattr(SV, "_run", lambda *a, **k: None)
    U.reset_meta()
    yield
    U.reset_meta()


WINDOW = {
    "class": "firefox",
    "title": "Documentation - Firefox",
    "address": "0xabc",
    "at": [0, 0],
    "size": [800, 600],
    "workspace": {"id": 1, "name": "1"},
}


def test_privacy_guard_blocks_locked_and_sensitive_windows(monkeypatch):
    monkeypatch.setattr(SV, "_screen_locked", lambda window=None: (True, "Hyprland screen is locked."))
    assert "locked" in SV.privacy_guard(WINDOW)
    # An explicit override never bypasses a locked screen.
    assert "locked" in SV.privacy_guard(WINDOW, allow_sensitive=True)

    monkeypatch.setattr(SV, "_screen_locked", lambda window=None: (False, None))
    for window in (
        {"class": "pinentry", "title": "GPG key"},
        {"class": "KeePassXC", "title": "Passwords"},
        {"class": "bitwarden", "title": "Vault"},
        {"class": "1password", "title": "Unlock"},
        {"class": "firefox", "title": "Sign in to GitHub"},
        {"class": "org.gnome.Terminal", "title": "sudo systemctl restart"},
        {"class": "polkit-gnome-authentication-agent-1", "title": "Authentication Required"},
    ):
        refusal = SV.privacy_guard(window)
        assert refusal and "Sensitive window blocked" in refusal
    assert SV.privacy_guard({"class": "firefox", "title": "Sign in"}, allow_sensitive=True) is None
    assert SV.privacy_guard(WINDOW) is None


def test_desktop_context_batches_hyprctl_and_cleans_output(monkeypatch):
    calls = []

    def fake_hyprctl(command, *args, timeout=3.0):
        calls.append((command, args, timeout))
        if command == "activewindow":
            return {"class": "kitty", "title": "\x1b[31mShell\x1b[0m", "at": [1, 2],
                    "size": [900, 700], "workspace": {"id": 1}, "pid": 42}
        if command == "workspaces":
            return [{"id": 1, "name": "one", "windows": 2, "monitor": "DP-1"}]
        if command == "clients":
            return [{"class": "foot", "title": "term", "at": [0, 0], "size": [500, 300]}]
        return None

    monkeypatch.setattr(SV, "_hyprctl_json", fake_hyprctl)
    monkeypatch.setattr(SV, "_a11y_context", lambda timeout=1.2: {"available": False, "backend": None})
    result = SV.desktop_context()
    assert result["status"] == "completed" and result["verified"] is True
    assert result["untrusted_content"] is True
    assert {call[0] for call in calls} == {"activewindow", "workspaces", "clients"}
    assert result["active_window"]["class"] == "kitty"
    assert result["active_window"]["title"] == "Shell"
    assert result["workspaces"][0]["name"] == "one"
    assert result["clients"][0]["class"] == "foot"
    assert result["accessibility"]["available"] is False

    monkeypatch.setattr(SV, "_hyprctl_json", lambda *a, **k: None)
    failed = SV.desktop_context(include_a11y=False)
    assert failed["status"] == "error" and failed["verified"] is False
    assert failed["untrusted_content"] is True
    assert "error" in failed


def test_capture_uses_grim_jpeg_and_deletes_tempfile(monkeypatch, tmp_path):
    seen = []

    def fake_run(argv, **kwargs):
        seen.append(list(argv))
        assert kwargs.get("capture_output") is True
        assert kwargs.get("timeout") == SV.CAPTURE_TIMEOUT
        out = Path(argv[-1])
        out.write_bytes(b"\xff\xd8\xff\xe0fakejpeg")
        return SimpleNamespace(returncode=0, stdout="", stderr="")

    monkeypatch.setattr(SV.shutil, "which", lambda name: "/usr/bin/grim" if name == "grim" else None)
    monkeypatch.setattr(SV.subprocess, "run", fake_run)

    data = SV._capture_jpeg("active_window", window={"at": [10, 20], "size": [640, 480]})
    assert data == b"\xff\xd8\xff\xe0fakejpeg"
    argv = seen[0]
    assert argv[0] == "/usr/bin/grim"
    assert argv[1:3] == ["-g", "10,20 640x480"]
    assert argv[3:7] == ["-t", "jpeg", "-q", "90"]
    temp_path = Path(argv[-1])
    assert temp_path.name.startswith("starlight-screen-")
    assert not temp_path.exists()

    # Region geometry is validated and passed through exactly.
    SV._capture_jpeg("region", region="30,40 200x100")
    assert seen[1][1:3] == ["-g", "30,40 200x100"]
    assert not Path(seen[1][-1]).exists()

    with pytest.raises(ValueError):
        SV._capture_jpeg("region", region="not-a-region")


def test_capture_failure_and_missing_geometry_delete_tempfile(monkeypatch, tmp_path):
    created = []

    def fake_run(argv, **kwargs):
        path = Path(argv[-1])
        created.append(path)
        return SimpleNamespace(returncode=1, stdout="", stderr="grim: compositor unavailable")

    monkeypatch.setattr(SV.shutil, "which", lambda name: "/usr/bin/grim")
    monkeypatch.setattr(SV.subprocess, "run", fake_run)
    with pytest.raises(RuntimeError, match="Screen capture failed"):
        SV._capture_jpeg("full")
    assert created and not created[0].exists()

    with pytest.raises(ValueError, match="geometry"):
        SV._capture_jpeg("active_window", window={"class": "x", "title": "y"})


def test_downscale_jpeg_limits_width():
    Image = pytest.importorskip("PIL.Image")
    raw = io.BytesIO()
    Image.new("RGB", (2000, 1000), (20, 30, 40)).save(raw, format="JPEG", quality=90)
    reduced = SV._downscale_jpeg(raw.getvalue(), max_width=1600)
    with Image.open(io.BytesIO(reduced)) as image:
        assert image.width == 1600
        assert image.height == 800
    small = io.BytesIO()
    Image.new("RGB", (800, 600), (1, 2, 3)).save(small, format="JPEG")
    assert SV._downscale_jpeg(small.getvalue()) == small.getvalue()


def test_ocr_bytes_prefers_rapidocr_then_tesseract(monkeypatch):
    class FakeRapidOCR:
        def __call__(self, data):
            return ([[[[0, 0], [10, 0], [10, 5], [0, 5]], "Hello", 0.99],
                     [[[0, 1], [10, 1], [10, 6], [0, 6]], "screen", 0.97]],
                    0.0)

    monkeypatch.setattr(SV.importlib.util, "find_spec",
                        lambda name: object() if name == "rapidocr_onnxruntime" else None)
    monkeypatch.setattr(SV.importlib, "import_module",
                        lambda name: SimpleNamespace(RapidOCR=FakeRapidOCR))
    assert SV._ocr_bytes(b"jpeg") == ("Hello screen", None)

    monkeypatch.setattr(SV.importlib.util, "find_spec", lambda name: None)
    monkeypatch.setattr(SV.shutil, "which", lambda name: "/usr/bin/tesseract" if name == "tesseract" else None)
    monkeypatch.setattr(SV.subprocess, "run", lambda argv, **kwargs: SimpleNamespace(
        returncode=0, stdout=b"Tesseract output\n", stderr=b""))
    assert SV._ocr_bytes(b"jpeg") == ("Tesseract output", None)

    monkeypatch.setattr(SV.shutil, "which", lambda name: None)
    text, error = SV._ocr_bytes(b"jpeg")
    assert text is None and "unavailable" in error


def test_read_screen_text_privacy_ocr_and_untrusted(monkeypatch):
    captured = []

    def fake_capture(*a, **k):
        captured.append(True)
        return b"jpegdata"

    monkeypatch.setattr(SV, "active_window", lambda: WINDOW)
    monkeypatch.setattr(SV, "_screen_locked", lambda window=None: (False, None))
    monkeypatch.setattr(SV, "_capture_jpeg", fake_capture)
    monkeypatch.setattr(SV, "_ocr_bytes", lambda data: ("invoice total 42", None))
    result = SV.read_screen_text("active_window")
    assert result["status"] == "completed" and result["verified"] is True
    assert result["text"] == "invoice total 42"
    assert result["untrusted_content"] is True
    assert result["target"] == "active_window"
    assert result["active_window"]["class"] == "firefox"
    assert captured

    # A sensitive active window refuses before any capture.
    captured.clear()
    monkeypatch.setattr(SV, "active_window", lambda: {"class": "pinentry", "title": "Passphrase"})
    blocked = SV.read_screen_text("active_window")
    assert blocked["status"] == "blocked" and blocked["privacy_blocked"] is True
    assert blocked["untrusted_content"] is True
    assert captured == []

    # OCR unavailable is an explicit error, not an empty success.
    monkeypatch.setattr(SV, "active_window", lambda: WINDOW)
    monkeypatch.setattr(SV, "_ocr_bytes", lambda data: (None, "CPU OCR is unavailable"))
    missing = SV.read_screen_text("active_window")
    assert missing["status"] == "error" and missing["verified"] is False
    assert "OCR" in missing["error"]


def test_inspect_screen_cloud_vlm_retry_and_failure(monkeypatch):
    import vision
    captured = []
    downsized = []
    prompts = []
    monkeypatch.setattr(SV, "active_window", lambda: WINDOW)
    monkeypatch.setattr(SV, "_screen_locked", lambda window=None: (False, None))
    monkeypatch.setattr(SV, "_capture_jpeg", lambda *a, **k: captured.append(True) or b"jpeg")
    monkeypatch.setattr(SV, "_downscale_jpeg", lambda data: downsized.append(data) or b"small")
    monkeypatch.setattr(vision, "VISION_MODELS", ("vision-a", "vision-b"))
    monkeypatch.setattr(vision, "INFER_TIMEOUT", 9)
    calls = []

    def ok_stream(model, image_b64, question, timeout):
        calls.append((model, question, timeout))
        return "A terminal showing a prompt."

    monkeypatch.setattr(vision, "_stream_vision", ok_stream)
    result = SV.inspect_screen("What is shown?", "active_window")
    assert result["status"] == "completed" and result["verified"] is True
    assert result["description"] == "A terminal showing a prompt."
    assert result["untrusted_content"] is True
    assert captured and downsized == [b"jpeg"]
    assert calls[0][0] == "vision-a" and calls[0][2] == 9
    assert "What is shown?" in calls[0][1]

    # Vision model retry order uses the existing cloud VLM backend.
    retry_calls = []

    def retry_stream(model, image_b64, question, timeout):
        retry_calls.append((model, question))
        if len(retry_calls) == 1:
            raise RuntimeError("first model down")
        return "Second model description"

    monkeypatch.setattr(vision, "_stream_vision", retry_stream)
    assert SV.describe_image_bytes("Describe", b"jpeg") == "Second model description"
    assert [call[0] for call in retry_calls] == ["vision-a", "vision-b"]

    monkeypatch.setattr(vision, "_stream_vision", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("down")))
    failed = SV.inspect_screen("What is shown?", "full")
    assert failed["status"] == "error" and failed["verified"] is False
    assert "Cloud vision is unavailable" in failed["description"]
    assert failed["untrusted_content"] is True


def test_screen_vision_dispatch_canonicalizes_and_validates(monkeypatch):
    monkeypatch.setattr(SV, "desktop_context", lambda *a, **k: {
        "status": "completed", "verified": True, "untrusted_content": True,
        "active_window": None, "workspaces": [], "clients": []})
    monkeypatch.setattr(SV, "read_screen_text", lambda target="active_window", **k: {
        "status": "completed", "verified": True, "untrusted_content": True,
        "text": "hi", "target": target, "active_window": None, "_kwargs": k})
    monkeypatch.setattr(SV, "inspect_screen", lambda prompt, target="active_window", **k: {
        "status": "completed", "verified": True, "untrusted_content": True,
        "description": prompt, "target": target, "_kwargs": k})

    assert SV.canonical_action("context") == "context"
    assert SV.canonical_action("desktop_context") == "context"
    assert SV.canonical_action("read_screen_text") == "read_text"
    assert SV.canonical_action("inspect-screen") == "inspect"
    with pytest.raises(ValueError, match="Unsupported screen_vision action"):
        SV.canonical_action("delete_everything")

    assert SV.dispatch({"action": "desktop_context"})["status"] == "completed"
    assert SV.dispatch({"action": "context"})["status"] == "completed"
    read = SV.dispatch({"action": "ocr", "target": "full", "allow_sensitive": True})
    assert read["target"] == "full" and read["_kwargs"]["allow_sensitive"] is True
    inspected = SV.dispatch({"action": "inspect", "prompt": "describe", "region": "0,0 10x10"})
    assert inspected["description"] == "describe"
    missing_prompt = SV.dispatch({"action": "inspect"})
    assert missing_prompt["status"] == "error" and "prompt" in missing_prompt["error"]
    assert SV.dispatch({"action": "nope"})["status"] == "error"
    assert SV.dispatch(["not", "a", "dict"])["status"] == "error"

    # Runtime validation keeps the bounded action enum and boolean guard flags.
    checked = U.validate("screen_vision", {"action": "desktop_context"})
    assert checked == {"action": "desktop_context"}
    with pytest.raises(ValueError, match="Unsupported tool action"):
        U.validate("screen_vision", {"action": "delete_everything"})
    with pytest.raises(ValueError, match="true or false"):
        U.validate("screen_vision", {"action": "inspect", "prompt": "x", "allow_sensitive": "yes"})
    assert not U._phase1_state_change("screen_vision", {"action": "desktop_context"})
    assert U._phase1_state_change("screen_vision", {"action": "read_text"})
    assert U._phase1_state_change("screen_vision", {"action": "inspect"})
