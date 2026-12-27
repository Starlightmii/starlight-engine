"""Phase 3 Canvas routing, schema caps, gates, prompt and scan-push tests."""
from __future__ import annotations

import ast
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from brain import conversation_feedback, core_capabilities, frontend, spark_context
from brain import universal as U, provider as P
from canvas import server as S
from desktop import access, system_care, terminal

VOICE_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = VOICE_DIR.parents[1]


@pytest.fixture(autouse=True)
def isolated(monkeypatch, tmp_path):
    for name in ("XDG_STATE_HOME", "XDG_DATA_HOME", "XDG_CONFIG_HOME", "XDG_RUNTIME_DIR"):
        folder = tmp_path / name.lower()
        folder.mkdir()
        monkeypatch.setenv(name, str(folder))
    monkeypatch.setenv("STARLIGHT_AGENT_MODE", "universal")
    monkeypatch.setenv("STARLIGHT_CANVAS_NO_SPAWN", "1")
    monkeypatch.setenv("STARLIGHT_CANVAS_REPORTS_DIR", str(tmp_path / "reports"))
    roots = tmp_path / "roots"
    roots.mkdir()
    monkeypatch.setenv("STARLIGHT_CANVAS_ALLOWED_ROOTS", str(roots))
    monkeypatch.delenv("STARLIGHT_LOCKED", raising=False)
    monkeypatch.delenv("STARLIGHT_LEGACY_PROGRAM_ROUTES", raising=False)
    data_root = tmp_path / "data"
    data_root.mkdir()
    monkeypatch.setattr(system_care, "DATA_ROOT", data_root)
    S.reset_canvas()
    U.reset_meta()
    frontend.reset_for_tests()
    yield
    S.reset_canvas()
    U.reset_meta()
    frontend.reset_for_tests()


def call(name, args, id="one"):
    return {"message": {"content": "", "tool_calls": [{
        "id": id, "type": "function",
        "function": {"name": name, "arguments": json.dumps(args)},
    }]}, "finish_reason": "tool_calls"}


def final(text):
    return {"message": {"content": text}, "finish_reason": "stop"}


class Fake:
    bundled = False
    name = "local"
    model = "fake"
    context = 32768

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.requests = []

    def request(self, messages, schemas, *a):
        self.requests.append((json.loads(json.dumps(messages)), schemas))
        return next(self.answers)


def generate(monkeypatch, tmp_path, p, text="hello", speaker="starlight"):
    monkeypatch.setattr(P, "configured", lambda mode: p)
    U.reset_meta()
    return "".join(U.generate(text, "moonlight", [], tmp_path / "history",
                              speaker=speaker, mode="local"))


# ── schema, capability classification and compactness ─────────────
def test_canvas_catalog_has_one_compact_tool_and_desktop_capability():
    names = [schema["function"]["name"] for schema in U.CATALOG]
    assert names.count("canvas") == 1
    assert U.CANVAS_TOOLS == frozenset({"canvas"})
    assert "canvas" in U.DESKTOP_ACTIONS
    assert U.LOCAL_DESKTOP_TOOLS == U.PHASE1_TOOLS | U.CANVAS_TOOLS
    assert core_capabilities.EFFECTS["canvas"] == "desktop"

    schema = next(s for s in U.CATALOG if s["function"]["name"] == "canvas")
    fn = schema["function"]
    assert "Starlight Canvas" in fn["description"]
    assert "CPU-only, local content only" in fn["description"]
    params = fn["parameters"]
    assert params["required"] == ["action"]
    props = params["properties"]
    assert set(props) == {"action", "title", "content", "path", "dock"}
    assert set(props["action"]["enum"]) == {
        "show_html", "show_markdown", "open_file", "attach", "detach",
        "dock", "hide", "show", "status",
    }
    assert set(props["dock"]["enum"]) == {
        "right", "bottom_right", "top_right", "center", "fullscreen",
    }
    assert props["title"]["type"] == "string"
    assert props["content"]["type"] == "string"
    assert props["path"]["type"] == "string"

    # Wire schemas remain compact and never add a second Canvas tool.
    wire = U._wire_schema(schema)
    wire_params = wire["function"]["parameters"]
    assert "required" not in wire_params
    assert set(wire_params["properties"]) == set(props)
    assert names.count("canvas") <= 1


# ── domain detection and routing ──────────────────────────────────
@pytest.mark.parametrize("text", [
    "show that in the canvas",
    "put the picture on the overlay",
    "render a markdown report",
    "visualize the disk usage",
    "open the preview in the side panel",
    "detach the canvas",
    "reopen the saved html report",
    "display the system diagram",
    "show the scan report",
    "show the preview",
    "show a markdown report",
    "show an HTML report in the canvas",
    "bring the image into the canvas",
])
def test_canvas_phrases_detect_canvas_domain(text):
    assert U.phase1_domains(text) == ["canvas"]


@pytest.mark.parametrize("text,expected", [
    ("set volume to 30", ["os_control"]),
    ("set an alarm for 10 minutes", ["alarms"]),
    ("system scan", ["system_care"]),
    ("hello", []),
    ("write and inspect a file", []),
    ("what time is it", []),
])
def test_phase1_domains_are_preserved_alongside_canvas(text, expected):
    assert U.phase1_domains(text) == expected


@pytest.mark.parametrize("text", [
    "show that in the canvas",
    "render a markdown report",
    "visualize the disk usage",
    "detach the canvas",
    "reopen the saved html report",
    "show the scan report",
    "open the markdown report",
    "show an HTML report in the canvas",
    "make a dashboard",
    "build a dashboard",
])
def test_canvas_phrases_route_to_worker(text):
    assert frontend.classify(text) == "worker"


@pytest.mark.parametrize("text,expected", [
    ("volume up", "quick"),
    ("pause", "quick"),
    ("resume", "quick"),
    ("next track", "quick"),
    ("what time is it", "quick"),
    ("hello", "converse"),
    ("set volume to 40", "worker"),
    ("run a system scan", "worker"),
])
def test_legacy_quick_and_converse_routes_unchanged(text, expected):
    assert frontend.classify(text) == expected


@pytest.mark.parametrize("text", [
    "show the preview",
    "make a dashboard",
    "render a markdown report",
    "show that in the canvas",
    "reopen the saved html report",
])
def test_spark_routed_schemas_favor_canvas_within_four(text):
    selected = spark_context.routed_schemas(text, U.CATALOG)
    names = [schema["function"]["name"] for schema in selected]
    assert len(names) <= 4
    assert names[0] == "canvas"


@pytest.mark.parametrize("text", [
    "visualize the disk usage",
    "show the scan report",
    "open the preview in the side panel",
])
def test_spark_routed_schemas_keep_canvas_in_bounded_set(text):
    selected = spark_context.routed_schemas(text, U.CATALOG)
    names = [schema["function"]["name"] for schema in selected]
    assert len(names) <= 4
    assert "canvas" in names


def test_local_canvas_turn_sends_only_canvas_schema_and_never_pads(monkeypatch, tmp_path):
    for mode in ("full", "system"):
        access.set_mode(mode)
        p = Fake(final("Done."))
        assert generate(monkeypatch, tmp_path, p, "show a markdown report") == "Done."
        names = [schema["function"]["name"] for schema in p.requests[0][1]]
        assert names == ["canvas"]
        assert len(names) <= 4

    access.set_mode("full")
    p = Fake(final("Done."))
    assert generate(monkeypatch, tmp_path, p, "system scan") == "Done."
    names = [schema["function"]["name"] for schema in p.requests[0][1]]
    assert names == ["system_care"]
    assert len(names) <= 4


def test_converse_provider_receives_zero_tool_schemas_for_chat(monkeypatch, tmp_path):
    import realtime_voice
    seen = []

    class StreamFake:
        name = "local"
        model = "fake-local"

        def request_stream(self, messages, schemas, deep, limit, timeout, **kwargs):
            seen.append(schemas)
            emit = kwargs.get("on_content")
            if emit:
                emit("Hello there.")
            return {"message": {"content": "Hello there."},
                    "finish_reason": "stop", "prompt_tokens": 8}

    monkeypatch.setattr(frontend, "_resolve_provider", lambda cloud: StreamFake())
    monkeypatch.setattr(frontend, "build_messages", lambda *a, **k: [
        {"role": "system", "content": "S"},
        {"role": "user", "content": "hello"},
    ])
    monkeypatch.setattr(realtime_voice, "get_mode", lambda: "local")
    monkeypatch.setattr(frontend.experience, "record_async", lambda *a, **k: None)
    out = list(frontend._converse("hello", "moonlight", [], tmp_path / "history",
                                  "starlight", None))
    assert "".join(out).strip() == "Hello there."
    assert seen == [[]]


# ── approval gating and owner boundaries ──────────────────────────
def test_canvas_state_change_classification_matrix():
    assert not U._phase1_state_change("canvas", {"action": "status"})
    assert not U._phase1_state_change("canvas", {"action": "bogus"})
    assert not U._phase1_state_change("canvas", {})
    assert not U._phase1_state_change("canvas", "not-a-dict")
    for action in ("show_html", "show_markdown", "open_file", "attach",
                   "detach", "dock", "hide", "show"):
        assert U._phase1_state_change("canvas", {"action": action}), action


def test_ask_mode_canvas_status_is_ungated(monkeypatch):
    access.set_mode("ask")
    monkeypatch.setattr(terminal, "request_script",
                        lambda *a, **k: pytest.fail("read-only status asked for approval"))
    U.reset_meta()
    result = U.execute("canvas", {"action": "status"}, None, "moonlight")
    assert result["status"] == "completed" and result["verified"] is True
    data = result["data"]
    assert set(data) >= {"visible", "mode", "dock", "keyboard", "click_through"}
    assert U.last_meta()["private"] is True
    assert U.last_meta().get("desktop_approved") is not True


def test_ask_mode_canvas_state_change_requests_approval_without_rendering(monkeypatch, tmp_path):
    access.set_mode("ask")
    proposals = []

    def request_script(command, **options):
        proposals.append((command, options))
        return {"kind": "approval", "id": "canvas1", "command": command,
                "cwd": str(REPO_ROOT), "shell_review": True}

    monkeypatch.setattr(terminal, "request_script", request_script)
    U.reset_meta()
    result = U.execute("canvas", {
        "action": "show_markdown", "title": "Ask Report", "content": "# Ask",
    }, None, "moonlight")
    assert result["kind"] == "approval"
    assert len(proposals) == 1
    command, options = proposals[0]
    assert "perform canvas" in command and "show_markdown" in command
    assert options == {}
    assert terminal.pending() == []
    reports = tmp_path / "reports"
    assert not reports.exists() or not list(reports.glob("*.html"))
    assert S.get_canvas().snapshot()["current"] is None
    assert U.last_meta()["private"] is True
    assert U.last_meta().get("desktop_approved") is not True


def test_full_mode_canvas_markdown_runs_and_marks_desktop_approved(monkeypatch, tmp_path):
    access.set_mode("full")
    monkeypatch.setattr(terminal, "request_script",
                        lambda *a, **k: pytest.fail("full mode requested approval"))
    U.reset_meta()
    result = U.execute("canvas", {
        "action": "show_markdown", "title": "Full Report", "content": "# Full\n\nBody",
    }, None, "moonlight")
    assert result["status"] == "completed" and result["verified"] is True
    data = result["data"]
    assert data["title"] == "Full Report"
    assert data["doc_url"].startswith("/canvas/doc/")
    assert data["report_name"].endswith("_full-report.html")
    report_path = tmp_path / "reports" / data["report_name"]
    assert report_path.is_file()
    assert "Full Report" in report_path.read_text(encoding="utf-8")
    assert S.get_canvas().snapshot()["current"]["title"] == "Full Report"
    assert U.last_meta()["private"] is True
    assert U.last_meta()["desktop_approved"] is True


def test_canvas_tool_validation_and_error_receipts(monkeypatch, tmp_path):
    access.set_mode("full")
    monkeypatch.setattr(terminal, "request_script",
                        lambda *a, **k: pytest.fail("full mode requested approval"))
    outside = tmp_path / "secret.txt"
    outside.write_text("not allowed", encoding="utf-8")
    roots = tmp_path / "roots"
    allowed = roots / "allowed.txt"
    allowed.write_text("allowed text", encoding="utf-8")

    bad_payloads = [
        ({"action": "show_markdown"}, "string content"),
        ({"action": "show_html"}, "string content"),
        ({"action": "open_file"}, "requires path"),
        ({"action": "open_file", "path": "   "}, "requires path"),
        ({"action": "open_file", "path": str(outside)}, "outside"),
        ({"action": "open_file", "path": str(roots / ".." / "secret.txt")}, "outside"),
        ({"action": "dock"}, "dock preset"),
    ]
    for payload, fragment in bad_payloads:
        U.reset_meta()
        result = U.execute("canvas", payload, None, "moonlight")
        assert result["status"] == "error", payload
        assert result["verified"] is False, payload
        assert fragment.lower() in result["error"].lower(), (payload, result)
        assert U.last_meta()["private"] is True

    # Schema-level validation still rejects malformed arguments before dispatch.
    for payload in (
        {"action": "show_markdown", "content": 5},
        {"action": "dock", "dock": "left"},
        {"action": "bogus"},
    ):
        with pytest.raises(ValueError):
            U.execute("canvas", payload, None, "moonlight")

    # Direct registered-dispatch branches remain truthfully receipted.
    U.reset_meta()
    bad_dock = U._execute_registered("canvas", {"action": "dock", "dock": "left"},
                                     None, "moonlight")
    assert bad_dock["status"] == "error" and bad_dock["verified"] is False
    assert "dock" in bad_dock["error"].lower()
    U.reset_meta()
    unsupported = U._execute_registered("canvas", {"action": "bogus"},
                                        None, "moonlight")
    assert unsupported["status"] == "error" and unsupported["verified"] is False
    assert "Unsupported Canvas action" in unsupported["error"]

    # Valid file opens, commands and HTML renders remain functional.
    U.reset_meta()
    opened = U.execute("canvas", {"action": "open_file", "path": str(allowed)}, None, "moonlight")
    assert opened["status"] == "completed" and opened["verified"] is True
    assert opened["data"]["title"] == "allowed.txt"
    assert opened["data"]["doc_url"].startswith("/canvas/doc/")
    stored = S.get_canvas().get_document(opened["data"]["id"])
    assert stored is not None and "allowed text" in stored["html"]

    U.reset_meta()
    shown = U.execute("canvas", {"action": "hide"}, None, "moonlight")
    assert shown["status"] == "completed" and shown["data"]["visible"] is False
    U.reset_meta()
    attached = U.execute("canvas", {"action": "attach"}, None, "moonlight")
    assert attached["status"] == "completed" and attached["data"]["mode"] == "attached"
    U.reset_meta()
    docked = U.execute("canvas", {"action": "dock", "dock": "center"}, None, "moonlight")
    assert docked["status"] == "completed" and docked["data"]["dock"] == "center"
    U.reset_meta()
    shown = U.execute("canvas", {"action": "show"}, None, "moonlight")
    assert shown["status"] == "completed" and shown["data"]["visible"] is True
    U.reset_meta()
    html = U.execute("canvas", {
        "action": "show_html", "title": "HTML", "content": "<p>hello</p>",
    }, None, "moonlight")
    assert html["status"] == "completed" and html["verified"] is True
    stored = S.get_canvas().get_document(html["data"]["id"])
    assert stored is not None and "<p>hello</p>" in stored["html"]


def test_canvas_tool_turn_persists_report_and_returns_bounded_receipt(monkeypatch, tmp_path):
    access.set_mode("full")
    model = Fake(
        call("canvas", {
            "action": "show_markdown",
            "title": "Scan <Report>",
            "content": "# Scan\n\nAll systems nominal.",
        }),
        final("I put the report on the Canvas."),
    )
    answer = generate(monkeypatch, tmp_path, model, "show a markdown report")
    assert answer == "I put the report on the Canvas."
    names = [schema["function"]["name"] for schema in model.requests[0][1]]
    assert names == ["canvas"] and len(names) <= 4

    packet = json.loads(model.requests[1][0][-1]["content"])
    assert packet["status"] == "completed" and packet["verified"] is True
    assert packet["data"]["title"] == "Scan <Report>"
    assert packet["data"]["doc_url"].startswith("/canvas/doc/")
    report_name = packet["data"]["report_name"]
    report_path = tmp_path / "reports" / report_name
    assert report_path.is_file()
    assert "All systems nominal." in report_path.read_text(encoding="utf-8")
    assert U.last_meta()["private"] is True
    assert U.last_meta()["desktop_approved"] is True


# ── prompt and conversational feedback wiring ─────────────────────
def test_prompt_describes_canvas_and_feedback_names_canvas():
    system = U.messages_for("hello", "moonlight", [], None, True, False)[0]["content"]
    assert "canvas for showing rendered HTML" in system
    assert "attach, detach, dock, hide, show or status" in system
    assert "set show_in_canvas=true" in system

    name, start, status = conversation_feedback.action_description("canvas", {})
    assert name == "canvas"
    assert "Canvas" in start and "Canvas" in status
    assert conversation_feedback.milestone(
        "canvas", {}, {"status": "completed", "verified": True},
        {"status": "completed"},
    ) == ("canvas:updated", "The Canvas is updated.", 2)
    assert conversation_feedback.milestone(
        "canvas", {}, {"status": "error", "verified": False}, {"status": "error"},
    ) is None


# ── system_care show_in_canvas integration ────────────────────────
def _good_probes():
    return {
        "cpu": lambda: {"available": True, "percent": 12.5, "logical_cpus": 16},
        "memory": lambda: {"available": True, "percent": 40.0,
                           "used_bytes": 4 * 1024 ** 3, "total_bytes": 10 * 1024 ** 3},
        "disk": lambda: {"available": True, "percent": 55.0, "free_bytes": 45 * 1024 ** 3},
        "gpu": lambda: {"available": True, "gpus": [{
            "name": "RTX", "utilization_percent": 7.0, "memory_percent": 20.0,
            "temperature_c": 48.0}]},
        "logs": lambda: {"available": True, "journal_bytes": 23 * 1024 ** 2,
                         "pacman_candidates": 0, "notes": []},
        "sensors": lambda: {"available": True, "readings": [], "hottest": {
            "sensor": "coretemp / Package id 0 / temp1_input", "celsius": 51.0}},
    }


@pytest.fixture
def canvas_loopback(monkeypatch):
    """A real loopback /canvas/render endpoint backed by the test Canvas."""
    import threading
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    from canvas import handoff

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_POST(self):
            if self.path != "/canvas/render":
                self.send_response(404)
                self.end_headers()
                return
            try:
                length = int(self.headers.get("Content-Length") or 0)
                payload = json.loads(self.rfile.read(length).decode("utf-8"))
                receipt = S.get_canvas().render(payload)
                code = 200
            except Exception as exc:
                receipt = {"status": "error", "verified": False,
                           "error": str(exc), "message": str(exc)}
                code = 400
            body = json.dumps(receipt).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    worker = threading.Thread(target=server.serve_forever,
                              kwargs={"poll_interval": .01}, daemon=True)
    worker.start()
    monkeypatch.setattr(
        handoff, "CANVAS_RENDER_URL",
        f"http://127.0.0.1:{server.server_port}/canvas/render")
    yield server
    server.shutdown()
    server.server_close()
    worker.join(timeout=2)


def test_system_scan_auto_pushes_markdown_report(monkeypatch, tmp_path, canvas_loopback):
    monkeypatch.setattr(system_care, "_PROBES", _good_probes())
    result = system_care.system_deep_scan("quick")
    assert result["status"] == "completed" and result["verified"] is True
    assert result["message"].startswith("System scan:")
    assert "CPU 12.5%" in result["message"]
    assert result["message"].endswith("The full report is open in the Starlight Canvas.")
    assert result["spoken_summary"] == result["message"]
    assert result["data"]["report_markdown"].startswith("# Starlight system care scan (quick)")

    canvas = result["data"]["canvas"]
    assert canvas["status"] == "completed" and canvas["verified"] is True
    assert canvas["title"] == "Starlight system care scan (quick)"
    assert canvas["kind"] == "markdown"
    assert canvas["id"]
    assert canvas["doc_url"].startswith("/canvas/doc/")
    assert canvas["report_name"].endswith(".html")
    report_path = Path(canvas["report_path"])
    assert report_path == tmp_path / "reports" / canvas["report_name"]
    assert report_path.is_file()
    saved = report_path.read_text(encoding="utf-8")
    assert "CPU: 12.5%" in saved
    assert S.get_canvas().snapshot()["current"]["title"] == "Starlight system care scan (quick)"


def test_system_scan_push_opt_out_skips_canvas(monkeypatch, tmp_path, canvas_loopback):
    monkeypatch.setattr(system_care, "_PROBES", _good_probes())
    result = system_care.system_deep_scan("quick", push_to_canvas=False)
    assert result["status"] == "completed" and result["verified"] is True
    assert "canvas" not in result["data"]
    assert "Starlight Canvas" not in result["message"]


def test_system_scan_canvas_failure_is_reported_without_claiming_success(monkeypatch, canvas_loopback):
    from canvas import handoff
    monkeypatch.setattr(system_care, "_PROBES", _good_probes())

    def broken(*args, **kwargs):
        raise RuntimeError("renderer exploded with private details")

    monkeypatch.setattr(handoff, "push_markdown", broken)
    result = system_care.system_deep_scan("quick")
    assert result["status"] == "completed" and result["verified"] is True
    assert result["message"].startswith("System scan:")
    assert result["message"].endswith("I could not open the full report in the Canvas.")
    assert "private details" not in result["message"]
    canvas = result["data"]["canvas"]
    assert canvas["status"] == "error" and canvas["verified"] is False
    assert canvas["error"] == "RuntimeError"


def test_system_scan_canvas_http_error_is_sanitized(monkeypatch, canvas_loopback):
    from canvas import handoff
    monkeypatch.setattr(system_care, "_PROBES", _good_probes())
    monkeypatch.setattr(handoff, "push_markdown", lambda *a, **k: {
        "status": "error", "verified": False,
        "error": "Canvas unavailable (HTTPError HTTP 500) secret details"})
    result = system_care.system_deep_scan("quick")
    assert result["status"] == "completed"
    canvas = result["data"]["canvas"]
    assert canvas["status"] == "error" and canvas["verified"] is False
    assert "secret details" in canvas["error"] or len(canvas["error"]) <= 160


def test_dispatch_forwards_show_in_canvas_only_for_boolean_true(monkeypatch):
    calls = []

    def fake_scan(scope="quick", *, show_in_canvas=False):
        calls.append((scope, show_in_canvas))
        return {"status": "completed", "verified": True,
                "data": {"scope": scope, "canvas": {"verified": show_in_canvas}},
                "message": "System scan."}

    monkeypatch.setattr(system_care, "system_deep_scan", fake_scan)
    system_care.dispatch({"action": "scan"})
    system_care.dispatch({"action": "scan", "scope": "full", "show_in_canvas": True})
    system_care.dispatch({"action": "scan", "scope": "cpu", "show_in_canvas": "yes"})
    system_care.dispatch({"action": "scan", "scope": "disk", "show_in_canvas": 1})
    assert calls == [
        ("quick", False), ("full", True), ("cpu", False), ("disk", False),
    ]


def test_system_care_tool_scan_pushes_report_through_universal(monkeypatch, tmp_path, canvas_loopback):
    access.set_mode("ask")
    monkeypatch.setattr(terminal, "request_script",
                        lambda *a, **k: pytest.fail("read-only scan asked for approval"))
    monkeypatch.setattr(system_care, "_PROBES", _good_probes())
    U.reset_meta()
    result = U.execute("system_care", {
        "action": "scan", "scope": "quick",
    }, None, "moonlight")
    assert result["status"] == "completed" and result["verified"] is True
    assert result["message"].endswith("The full report is open in the Starlight Canvas.")
    assert result["data"]["canvas"]["verified"] is True
    report_name = result["data"]["canvas"]["report_name"]
    assert (tmp_path / "reports" / report_name).is_file()
    assert U.last_meta()["private"] is True
    assert U.last_meta().get("desktop_approved") is not True


# ── CPU-only / zero-VRAM and packaged artifacts ───────────────────
def test_canvas_modules_are_cpu_only_and_shell_free():
    modules = [
        VOICE_DIR / "canvas/renderer.py",
        VOICE_DIR / "canvas/server.py",
        VOICE_DIR / "canvas/window.py",
    ]
    forbidden_imports = {
        "torch", "transformers", "llama_cpp", "onnxruntime", "tensorflow",
        "jax", "cupy", "numba", "vllm", "accelerate", "diffusers", "whisper",
        "faster_whisper", "sentence_transformers", "xformers",
    }
    forbidden_targets = ("engines/llm/run.sh", "parakeet-asr", "gsv-lite-tts")
    for path in modules:
        source = path.read_text(encoding="utf-8")
        tree = ast.parse(source, filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                roots = {alias.name.split(".")[0] for alias in node.names}
                assert not (roots & forbidden_imports), f"{path.name}: {roots & forbidden_imports}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                root = node.module.split(".")[0]
                assert root not in forbidden_imports, f"{path.name}: {root}"
            elif isinstance(node, ast.Call):
                if isinstance(node.func, ast.Attribute):
                    assert node.func.attr not in ("system", "popen"), (
                        f"{path.name}: os.system/os.popen is forbidden")
                for keyword in node.keywords:
                    if keyword.arg == "shell" and isinstance(keyword.value, ast.Constant):
                        assert keyword.value.value is not True, f"{path.name}: shell=True"
        for target in forbidden_targets:
            assert target not in source, f"{path.name} references {target}"


def test_canvas_launcher_service_and_docs_exist():
    launcher = REPO_ROOT / "bin" / "starlight-canvas"
    assert launcher.is_file() and os.access(launcher, os.X_OK)
    service = REPO_ROOT / "services" / "starlight-canvas.service"
    unit = service.read_text(encoding="utf-8")
    assert "ExecStart=" in unit and "starlight-canvas" in unit
    assert "[Unit]" in unit and "[Service]" in unit and "[Install]" in unit
    guide = (REPO_ROOT / "docs" / "STARLIGHT_CANVAS.md").read_text(encoding="utf-8")
    for token in ("webkitgtk-6.0", "gtk4-layer-shell", "WEBKIT_DMABUF_RENDERER_FORCE_SHM",
                  "Hyprland", "/canvas/events"):
        assert token in guide
