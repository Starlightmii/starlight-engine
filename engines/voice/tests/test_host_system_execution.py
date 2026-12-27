"""Actual host dispatch, interactive launch evidence and owner authority."""
import json
import shlex
import subprocess
from pathlib import Path

import pytest

from brain import universal as U, task_runtime, workspace as W
from desktop import access, programs, terminal
from test_universal_agent import Fake, call, final, generate, isolated


def test_full_terminal_runs_on_real_host_outside_agent_folder(monkeypatch, tmp_path):
    access.set_mode("system")
    outside = tmp_path / "owner-host-output.txt"
    monkeypatch.setattr(W, "shell", lambda *a, **kw: pytest.fail("sandbox used in Full mode"))
    command = "printf 'host proof' > " + shlex.quote(str(outside)) + "; cat " + shlex.quote(str(outside))
    model = Fake(call("terminal", {"command": command}), final("Verified host proof."))
    assert generate(monkeypatch, tmp_path, model, "write and check this host file") == "Verified host proof."
    packet = json.loads(model.requests[1][0][-1]["content"])
    assert packet["environment"] == "host"
    assert packet["cwd"] == str(W.root())
    assert packet["output"] == "host proof" and packet["returncode"] == 0
    assert outside.read_text() == "host proof"
    assert not terminal.pending()


def test_full_terminal_accepts_real_absolute_working_directory(monkeypatch, tmp_path):
    access.set_mode("system")
    directory = tmp_path / "ordinary-project"
    directory.mkdir()
    model = Fake(call("terminal", {"command": "pwd", "cwd": str(directory)}), final("Checked."))
    generate(monkeypatch, tmp_path, model, "check this project directory")
    packet = json.loads(model.requests[1][0][-1]["content"])
    assert packet["cwd"] == str(directory) and packet["output"].strip() == str(directory)


def test_full_owner_host_permission_is_independent_of_model_provider(monkeypatch, tmp_path):
    access.set_mode("system")
    model = Fake(call("terminal", {"command": "printf cloud-owner-proof"}), final("Checked."))
    model.name = "cloud"
    assert generate(monkeypatch, tmp_path, model, "print cloud-owner-proof on my PC") == "Checked."
    packet = json.loads(model.requests[1][0][-1]["content"])
    assert packet["stdout"] == "cloud-owner-proof" and packet["verified"]
    store = task_runtime.Store()
    rows = store.recent(task_runtime.scope_key(tmp_path / "history"), 1)
    assert rows and rows[0]["status"] == "completed"


def test_unbound_full_terminal_does_not_gain_owner_authority(monkeypatch):
    access.set_mode("system")
    monkeypatch.setattr(terminal, "run_host", lambda *a, **kw: pytest.fail("unbound execution"))
    assert "error" in U.execute("terminal", {"command": "echo no"}, None, "moonlight")
    assert "error" in U.execute("open_terminal", {"command": "echo no"}, None, "moonlight")


def test_ask_explicit_host_command_waits_without_execution(monkeypatch, tmp_path):
    access.set_mode("ask")
    monkeypatch.setattr(terminal, "run_host", lambda *a, **kw: pytest.fail("unapproved execution"))
    model = Fake(call("host_command", {"command": "printf waiting"}))
    answer = generate(monkeypatch, tmp_path, model, "print waiting on my real PC")
    assert U.last_meta()["outcome"] == "approval"
    assert "F9" in answer
    assert len(terminal.pending()) == 1


def test_cancelled_host_command_never_writes(tmp_path):
    access.set_mode("system")
    target = tmp_path / "cancelled.txt"
    result = programs.shell("touch " + shlex.quote(str(target)), owner=True, cancelled=lambda: True)
    assert result["cancelled"] and not target.exists()


def test_visible_terminal_uses_exact_custom_command(monkeypatch, tmp_path):
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    access.set_mode("system")
    calls = []
    class Process:
        pid = 4567
        def __init__(self, argv, **kw):
            calls.append((argv, kw))
        def wait(self):
            return 0
        def poll(self):
            return None
    monkeypatch.setattr(programs.shutil, "which", lambda name: "/usr/bin/kitty")
    monkeypatch.setattr(programs.subprocess, "Popen", Process)
    monkeypatch.setattr(programs,"_observe_child",lambda path:("started",None))
    monkeypatch.setattr(programs,"STARTUP_GRACE_SECONDS",0)
    def windows():
        argv = calls[-1][0]
        return [{"mapped": True, "class": argv[argv.index("--class") + 1], "address": "0x123"}]
    monkeypatch.setattr(programs.applications, "_windows", windows)
    command = "python3 fresh_clock.py"
    result = programs.launch(command, owner=True, cwd=str(tmp_path), title="Fresh Python Clock")
    argv, options = calls[0]
    assert argv[-1] == command and "tty-clock" not in argv
    assert result["window_verified"] and result["environment"] == "host"
    assert result["command_finished"] is False
    assert options["cwd"] == tmp_path
    assert "BASH_ENV" not in options["env"]


def test_ask_visible_terminal_keeps_exact_command_and_cwd(monkeypatch, tmp_path):
    access.set_mode("ask")
    monkeypatch.setattr(programs.shutil, "which", lambda name: "/usr/bin/kitty")
    monkeypatch.setattr(programs.subprocess, "Popen", lambda *a, **kw: pytest.fail("unapproved launch"))
    result = programs.launch("python3 fresh_clock.py", owner=True, cwd=str(tmp_path))
    assert result["kind"] == "approval"
    proposal, = terminal.pending()
    assert "python3 fresh_clock.py" in proposal["command"]
    assert proposal["cwd"] == str(tmp_path)


def test_browser_and_window_claims_require_evidence():
    assert U._record_result("browser", {"action": "open"}, {})["status"] == "error"
    assert U._record_result("open_web", {}, {"artifact": True, "verified": False})["status"] == "observed"
    assert U._record_result("open_terminal", {}, {"status": "launch_unconfirmed"})["status"] == "observed"
    receipt = U._record_result("open_web", {}, {"artifact": True, "verified": True,
                                               "window_verified": True, "page_title_verified": True})
    assert receipt["status"] == "completed" and receipt["page_title_verified"]


def test_model_is_told_real_paths_and_local_html_tool(tmp_path):
    access.set_mode("system")
    system = U.messages_for("create an HTML clock and open it in Chrome", "moonlight",
                            [], tmp_path / "history", True, False)[0]["content"]
    assert "Full system access is active" in system
    assert str(W.root()) in system
    assert all(tool in system for tool in ("terminal", "open_terminal", "open_web"))
    assert "source" in system.lower() or "script" in system.lower()


def test_full_model_loop_reads_and_edits_absolute_host_file(monkeypatch, tmp_path):
    import hashlib
    access.set_mode("system")
    target=tmp_path/"ordinary-project"/"notes.txt"
    assert not target.is_relative_to(W.root())
    before="Owner file: café"
    after="Owner file: verified"
    digest=hashlib.sha256(before.encode("utf-8")).hexdigest()
    for method in ("write","read","edit"):
        monkeypatch.setattr(W,method,lambda *a,**kw:pytest.fail("workspace helper used for a host path"))
    model=Fake(call("write_file",{"path":str(target),"content":before},"create"),
               call("read_file",{"path":str(target)},"read-before"),
               call("edit_file",{"path":str(target),"old":"café","new":"verified",
                                  "expected_sha256":digest},"edit"),
               call("read_file",{"path":str(target)},"read-after"),
               final("Updated and verified the owner file."))
    assert generate(monkeypatch,tmp_path,model,"Create, read, edit and verify this host text file.")=="Updated and verified the owner file."
    packets=[json.loads(model.requests[i][0][-1]["content"]) for i in range(1,5)]
    assert all(packet["path"]==str(target) and packet["environment"]=="host"
               and packet["verified"] for packet in packets)
    assert packets[1]["sha256"]==digest and packets[1]["content"]==before
    assert packets[2]["edited"] and packets[3]["content"]==after
    assert packets[3]["sha256"]==hashlib.sha256(after.encode("utf-8")).hexdigest()
    assert target.read_text()==after and U.last_meta()["outcome"]=="completed"


def test_ask_generic_terminal_queues_exact_host_command_and_cwd(monkeypatch,tmp_path):
    access.set_mode("ask")
    directory=tmp_path/"reviewed-project"
    directory.mkdir()
    command="printf 'waiting for owner'"
    monkeypatch.setattr(W,"shell",lambda *a,**kw:pytest.fail("isolated shell used for Ask host request"))
    monkeypatch.setattr(terminal,"run_host",lambda *a,**kw:pytest.fail("unapproved host command ran"))
    model=Fake(call("terminal",{"command":command,"cwd":str(directory)}))
    answer=generate(monkeypatch,tmp_path,model,"Run this command in my project after approval.")
    proposal,=terminal.pending()
    assert proposal["command"]==command and proposal["cwd"]==str(directory)
    assert "F9" in answer and U.last_meta()["outcome"]=="approval"
    assert len(model.requests)==1


def test_registered_process_dispatch_preserves_owner_and_exact_arguments(monkeypatch,tmp_path):
    from brain import host_sessions as H
    access.set_mode("system")
    directory=tmp_path/"process-project"
    directory.mkdir()
    command="python3 -u -c "+shlex.quote("print('registered process proof')")
    actual=H.start
    seen=[]
    def start(command,cwd=".",timeout=0,wait_ms=1000,cancelled=lambda:False):
        current=task_runtime.current()
        assert current is not None and current.opened
        assert not cancelled()
        seen.append({"command":command,"cwd":cwd,"timeout":timeout,"wait_ms":wait_ms})
        return actual(command,cwd=cwd,timeout=timeout,wait_ms=wait_ms,cancelled=cancelled)
    monkeypatch.setattr(H,"start",start)
    args={"command":command,"cwd":str(directory),"timeout":6,"wait_ms":2000}
    model=Fake(call("process",{"action":"start",**args}),final("Verified process completion."))
    assert generate(monkeypatch,tmp_path,model,"Run and verify this host process.")=="Verified process completion."
    assert seen==[args]
    packet=json.loads(model.requests[1][0][-1]["content"])
    assert packet["environment"]=="host" and packet["cwd"]==str(directory)
    assert packet["returncode"]==0 and packet["status"]=="completed" and packet["running"] is False
    assert "registered process proof" in packet["output"]
    assert U.last_meta()["outcome"]=="completed"


def test_limited_foreground_command_cannot_be_reported_done(monkeypatch,tmp_path):
    access.set_mode("system")
    command="python3 -u -c "+shlex.quote("import time; time.sleep(999)")
    attempts=[]
    def limited(script,**options):
        attempts.append(script)
        assert script==command and options["local_owner"] is True
        return {"stdout":"first update\n","stderr":"","returncode":-9,
                "limited":True,"verified":False}
    monkeypatch.setattr(terminal,"owner_script",limited)
    model=Fake(call("terminal",{"command":command}),
               final("Done."),final("Done."),final("Done."))
    answer=generate(monkeypatch,tmp_path,model,"Create a live status program and open its terminal.")
    failed=json.loads(model.requests[1][0][-1]["content"])
    assert failed["limited"] and failed["returncode"]==-9
    assert failed["environment"]=="host" and "time limit" in failed["error"]
    assert U.last_meta()["outcome"] in ("error","partial")
    assert answer!="Done." and any(word in answer.lower() for word in ("time limit","stopped","failed"))
    assert attempts==[command]
    assert len(model.requests)==4  # One failed operation and at most two repair opportunities.


def test_limited_foreground_attempt_can_recover_to_new_verified_program(monkeypatch,tmp_path):
    from brain import terminal_python
    access.set_mode("system")
    monkeypatch.setenv("STARLIGHT_LEGACY_PROGRAM_ROUTES","1")
    for name in ("intent","run","validate_source"):
        monkeypatch.setattr(terminal_python,name,
                            lambda *a,**kw:pytest.fail("special program route used"))
    source="import time\nwhile True:\n    print(time.time(), flush=True)\n    time.sleep(1)\n"
    initial="python3 -u -c "+shlex.quote(source)
    filename="live_status.py"
    check="python3 -m py_compile "+filename
    opened="python3 "+filename
    original=terminal.owner_script
    attempts=[]
    def run(script,**options):
        attempts.append(script)
        if script==initial:
            return {"stdout":"first update\n","stderr":"","returncode":-9,
                    "limited":True,"verified":False}
        assert script==check
        return original(script,**options)
    monkeypatch.setattr(terminal,"owner_script",run)
    launches=[]
    def launch(command,**options):
        launches.append((command,options))
        assert options["owner"] and command==opened
        assert (W.root()/filename).read_text()==source
        return {"status":"opened","environment":"host","cwd":str(W.root()),
                "verified":True,"window_verified":True,"command_finished":False}
    monkeypatch.setattr(programs,"launch",launch)
    model=Fake(call("terminal",{"command":initial},"foreground"),
               final("Done."),
               call("write_file",{"path":filename,"content":source},"write"),
               call("terminal",{"command":check},"finite-check"),
               call("open_terminal",{"command":opened,"cwd":str(W.root())},"visible"),
               final("Saved and syntax-checked live_status.py; its terminal window is verified."))
    answer=generate(monkeypatch,tmp_path,model,"Write a new live Python status display and open it in a visible terminal.")
    assert answer=="Saved and syntax-checked live_status.py; its terminal window is verified."
    assert U.last_meta()["outcome"]=="completed" and U.last_meta()["tool_errors"]==1
    assert attempts==[initial,check] and len(launches)==1
    failed=json.loads(model.requests[1][0][-1]["content"])
    checked=json.loads(model.requests[4][0][-1]["content"])
    window=json.loads(model.requests[5][0][-1]["content"])
    assert failed["limited"] and failed["returncode"]==-9
    assert checked["returncode"]==0 and not checked.get("limited")
    assert window["window_verified"] and window["command_finished"] is False
    assert "last tool FAILED" in model.requests[2][0][0]["content"]
    for _,schemas in model.requests:
        names=[schema["function"]["name"] for schema in schemas]
        assert len(names)==len(U.GENERIC_HOST_TOOLS) and set(names[:4])=={"list_files","read_file","write_file","edit_file"}
        assert set(names)==set(U.GENERIC_HOST_TOOLS)


def test_ordinary_failed_check_is_not_erased_by_unrelated_success(monkeypatch,tmp_path):
    access.set_mode("system")
    source=("from pathlib import Path\np=Path('check-attempts.txt')\n"
            "p.write_text(str(int(p.read_text())+1) if p.exists() else '1')\n"
            "raise SystemExit(7)\n")
    model=Fake(call("write_file",{"path":"check.py","content":source},"write"),
               call("terminal",{"command":"python3 check.py"},"required-check"),
               call("terminal",{"command":"printf 'unrelated command passed'"},"unrelated"),
               final("Done."),final("Done."),final("Done."))
    answer=generate(monkeypatch,tmp_path,model,"Write and run check.py, then verify that its test passes.")
    failed=json.loads(model.requests[2][0][-1]["content"])
    unrelated=json.loads(model.requests[3][0][-1]["content"])
    assert failed["returncode"]==7 and not failed.get("limited")
    assert unrelated["returncode"]==0 and unrelated["output"]=="unrelated command passed"
    assert U.last_meta()["outcome"]=="partial" and U.last_meta()["tool_errors"]>=1
    assert answer!="Done." and "did not pass" in answer.lower()
    assert (W.root()/"check-attempts.txt").read_text()=="1"



def _record_host_writes(monkeypatch):
    """Keep real filesystem behavior while counting attempted mutations."""
    from desktop import host_files
    actual = host_files.write
    attempts = []

    def write(name, text, expected_sha256=None):
        attempts.append({"path": name, "content": text,
                         "expected_sha256": expected_sha256})
        return actual(name, text, expected_sha256=expected_sha256)

    monkeypatch.setattr(host_files, "write", write)
    return attempts


@pytest.mark.parametrize("before", ["<html>Earlier owner content</html>", ""],
                         ids=["existing-text", "empty-file"])
def test_existing_host_write_read_retry_replaces_and_opens_once(monkeypatch, tmp_path, before):
    import hashlib
    from desktop import host_files, native
    access.set_mode("system")
    filename = "new-page.html"
    target = W.root() / filename
    target.write_text(before)
    after = "<!doctype html><html><title>New page</title><body>New café source</body></html>"
    writes = _record_host_writes(monkeypatch)
    opened = []

    def open_web(action, value, browser=""):
        assert action == "open" and browser == "chrome"
        assert host_files.path(value) == target
        assert target.read_text() == after
        opened.append((action, value, browser))
        return {"status": "opened", "artifact": True, "path": str(target),
                "verified": True, "window_verified": True,
                "page_title_verified": True, "browser": "chrome"}

    monkeypatch.setattr(native, "open_web", open_web)
    args = {"path": filename, "content": after}
    model = Fake(call("write_file", args, "write-before-read"),
                 call("read_file", {"path": filename}, "observe-existing"),
                 call("write_file", args, "same-write-after-read"),
                 call("open_web", {"action": "open", "value": filename,
                                   "browser": "chrome"}, "open-replacement"),
                 final("Created the new page and verified its Chrome window."))
    answer = generate(monkeypatch, tmp_path, model,
                      "Create new HTML source in new-page.html and open it in Chrome.")
    failed, observed, replaced, launched = [
        json.loads(model.requests[i][0][-1]["content"]) for i in range(1, 5)]
    assert "already exists" in failed["error"]
    assert observed["content"] == before and not observed["truncated"]
    assert replaced["verified"] and replaced["replaced"]
    assert replaced["sha256"] == hashlib.sha256(after.encode()).hexdigest()
    assert launched["verified"] and launched["window_verified"]
    assert target.read_text() == after and len(opened) == 1
    assert [row["expected_sha256"] for row in writes] == [
        None, hashlib.sha256(before.encode()).hexdigest()]
    assert U.last_meta()["reused_results"] == 0
    assert U.last_meta()["outcome"] == "completed"
    assert answer == "Created the new page and verified its Chrome window."


def test_existing_host_write_without_new_read_stays_deduplicated(monkeypatch, tmp_path):
    from desktop import native
    access.set_mode("system")
    target = W.root() / "unchanged.html"
    before = "Original owner source"
    target.write_text(before)
    writes = _record_host_writes(monkeypatch)
    monkeypatch.setattr(native, "open_web", lambda *a, **kw: pytest.fail("unwritten page opened"))
    args = {"path": target.name, "content": "Unreviewed replacement"}
    model = Fake(call("write_file", args, "first-attempt"),
                 call("write_file", args, "same-attempt"),
                 final("The existing file was preserved."))
    generate(monkeypatch, tmp_path, model, "Replace this HTML file with new source.")
    assert target.read_text() == before
    assert len(writes) == 1 and writes[0]["expected_sha256"] is None
    assert U.last_meta()["tool_calls"] == 1
    assert U.last_meta()["reused_results"] == 1
    assert U.last_meta()["outcome"] == "error"
    assert "already exists" in json.loads(model.requests[1][0][-1]["content"])["error"]


def test_host_rewrite_rejects_external_change_after_remembered_read(monkeypatch, tmp_path):
    import hashlib
    access.set_mode("system")
    target = W.root() / "concurrent.txt"
    before, external = "Version observed by the model", "New content from another writer"
    target.write_text(before)
    writes = _record_host_writes(monkeypatch)

    class ConcurrentWriter(Fake):
        def request(self, messages, schemas, *options):
            if len(self.requests) == 1:
                packet = json.loads(messages[-1]["content"])
                assert packet["content"] == before and packet["verified"]
                target.write_text(external)
            return super().request(messages, schemas, *options)

    model = ConcurrentWriter(
        call("read_file", {"path": target.name}, "read-version"),
        call("write_file", {"path": target.name, "content": "Model replacement"}, "rewrite"),
        *[final("The file was not replaced.") for _ in range(3)])
    generate(monkeypatch, tmp_path, model, "Read this file, then replace its content.")
    failure = json.loads(model.requests[2][0][-1]["content"])
    assert failure["exception_type"] == "FileConflict"
    assert "source hash" in failure["error"]
    assert target.read_text() == external
    assert len(writes) == 1
    assert writes[0]["expected_sha256"] == hashlib.sha256(before.encode()).hexdigest()
    assert U.last_meta()["outcome"] in ("error", "partial")


def test_fresh_turn_cannot_reuse_host_read_as_rewrite_permission(monkeypatch, tmp_path):
    access.set_mode("system")
    target = W.root() / "previous-turn.txt"
    before = "Read in a previous request"
    target.write_text(before)
    first = Fake(call("read_file", {"path": target.name}, "old-turn-read"),
                 final("Read the current version."))
    generate(monkeypatch, tmp_path, first, "Read previous-turn.txt.")
    assert json.loads(first.requests[1][0][-1]["content"])["content"] == before
    writes = _record_host_writes(monkeypatch)
    second = Fake(call("write_file", {"path": target.name, "content": "Later replacement"},
                       "new-turn-write"),
                  *[final("The file was not replaced.") for _ in range(3)])
    generate(monkeypatch, tmp_path, second, "Replace previous-turn.txt with new text.")
    failure = json.loads(second.requests[1][0][-1]["content"])
    assert "already exists" in failure["error"]
    assert target.read_text() == before
    assert len(writes) == 1 and writes[0]["expected_sha256"] is None
    assert U.last_meta()["outcome"] in ("error", "partial")


def test_absolute_read_allows_relative_write_of_same_host_file(monkeypatch, tmp_path):
    import hashlib
    access.set_mode("system")
    relative = "alias-project/index.html"
    target = W.root() / relative
    target.parent.mkdir()
    before, after = "Old page source", "New original page source"
    target.write_text(before)
    writes = _record_host_writes(monkeypatch)
    model = Fake(call("read_file", {"path": str(target)}, "absolute-read"),
                 call("write_file", {"path": relative, "content": after}, "relative-write"),
                 final("Replaced the same file."))
    generate(monkeypatch, tmp_path, model, "Read this absolute path and replace the same project file.")
    read_packet = json.loads(model.requests[1][0][-1]["content"])
    write_packet = json.loads(model.requests[2][0][-1]["content"])
    assert read_packet["path"] == write_packet["path"] == str(target)
    assert write_packet["verified"] and write_packet["replaced"]
    assert target.read_text() == after
    assert len(writes) == 1
    assert writes[0]["expected_sha256"] == hashlib.sha256(before.encode()).hexdigest()
    assert U.last_meta()["outcome"] == "completed"


@pytest.mark.parametrize("truncation", ["host-read", "model-result"])
def test_truncated_host_read_does_not_authorize_full_rewrite(monkeypatch, tmp_path, truncation):
    from desktop import host_files
    access.set_mode("system")
    target = W.root() / "large-source.txt"
    # Newlines fit within the host content limit but double in JSON, so the
    # model-result case independently exercises the larger wire budget.
    before = "x" * (host_files.MAX_RESULT + 80) if truncation == "host-read" else "\n" * 8080
    if truncation == "model-result":
        assert len(before) < host_files.MAX_RESULT
        assert len(json.dumps({"content": before})) > U.MAX_FILE_RESULT
    target.write_text(before)
    writes = _record_host_writes(monkeypatch)
    model = Fake(call("read_file", {"path": target.name}, "truncated-read"),
                 call("write_file", {"path": target.name, "content": "Incomplete rewrite"}, "rewrite"),
                 *[final("The file was not replaced.") for _ in range(3)])
    generate(monkeypatch, tmp_path, model, "Read the existing source before replacing it.")
    visible_read = json.loads(model.requests[1][0][-1]["content"])
    failure = json.loads(model.requests[2][0][-1]["content"])
    assert visible_read["truncated"] is True
    assert "already exists" in failure["error"]
    assert target.read_text() == before
    assert len(writes) == 1 and writes[0]["expected_sha256"] is None
    assert U.last_meta()["outcome"] in ("error", "partial")



def test_complete_four_kib_host_read_allows_whole_file_rewrite(monkeypatch, tmp_path):
    import hashlib
    access.set_mode("system")
    target = W.root() / "complete-large-source.txt"
    before = "Existing source\n" * 256
    assert len(before.encode()) == 4096
    after = "A complete new version of the observed source\n"
    target.write_text(before)
    writes = _record_host_writes(monkeypatch)
    model = Fake(call("read_file", {"path": target.name}, "complete-source-read"),
                 call("write_file", {"path": target.name, "content": after}, "whole-rewrite"),
                 final("Replaced the complete observed source."))
    generate(monkeypatch, tmp_path, model, "Read the complete existing source and replace its contents.")
    visible_read = json.loads(model.requests[1][0][-1]["content"])
    replacement = json.loads(model.requests[2][0][-1]["content"])
    assert visible_read["verified"] and not visible_read["truncated"]
    assert visible_read["content"] == before
    assert visible_read["environment"] == "host"
    assert replacement["verified"] and replacement["replaced"]
    assert target.read_text() == after and len(writes) == 1
    assert writes[0]["expected_sha256"] == hashlib.sha256(before.encode()).hexdigest()
    assert U.last_meta()["outcome"] == "completed"



@pytest.fixture
def virtual_program_desktop(monkeypatch):
    """One inert Kitty process and a virtual observation clock."""
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-test")
    access.set_mode("system")
    clock, spawns = [0.0], []
    monkeypatch.setattr(programs.shutil, "which", lambda name: "/usr/bin/kitty")
    monkeypatch.setattr(programs.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(programs.time, "sleep",
                        lambda seconds: clock.__setitem__(0, clock[0] + seconds))

    class Process:
        pid = 4567
        returncode = None
        terminated = False

        def wait(self):
            return 0

        def poll(self):
            return None

        def terminate(self):
            self.terminated = True

    process = Process()

    def spawn(argv, **options):
        spawns.append((argv, options))
        return process

    monkeypatch.setattr(programs.subprocess, "Popen", spawn)
    monkeypatch.setattr(programs,"_observe_child",lambda path:("started",None))
    monkeypatch.setattr(programs,"STARTUP_GRACE_SECONDS",0)
    return {"clock": clock, "spawns": spawns, "process": process}


def _program_window(desktop, *, matching=True):
    argv = desktop["spawns"][0][0]
    tag = argv[argv.index("--class") + 1]
    return {"mapped": True, "class": tag if matching else "unrelated-kitty",
            "address": "0x4567" if matching else "0xother", "pid": 4567}


def test_visible_program_retries_transient_missing_window_snapshot(
        monkeypatch, tmp_path, virtual_program_desktop):
    desktop = virtual_program_desktop
    observations = []

    def windows():
        observations.append(desktop["clock"][0])
        if len(observations) < 3:
            return None
        return [_program_window(desktop, matching=False), _program_window(desktop)]

    monkeypatch.setattr(programs.applications, "_windows", windows)
    result = programs.launch("python3 custom_program.py", cwd=str(tmp_path), owner=True)
    assert result["status"] == "opened" and result["verified"]
    assert result["window_verified"] and result["window_address"] == "0x4567"
    assert result["command_finished"] is False
    assert len(observations) == 3 and observations[-1] > 0
    assert len(desktop["spawns"]) == 1 and not desktop["process"].terminated


def test_visible_program_waits_twelve_seconds_without_second_spawn(
        monkeypatch, tmp_path, virtual_program_desktop):
    desktop = virtual_program_desktop

    def windows():
        if desktop["clock"][0] < 12.0:
            return [_program_window(desktop, matching=False)]
        return [_program_window(desktop)]

    monkeypatch.setattr(programs.applications, "_windows", windows)
    result = programs.launch("python3 custom_program.py", cwd=str(tmp_path), owner=True)
    assert result["status"] == "opened" and result["window_verified"]
    assert result["window_address"] == "0x4567" and result["pid"] == 4567
    assert 12.0 <= desktop["clock"][0] < programs.WINDOW_WAIT_SECONDS
    assert len(desktop["spawns"]) == 1 and not desktop["process"].terminated


def test_visible_program_after_deadline_remains_unconfirmed(
        monkeypatch, tmp_path, virtual_program_desktop):
    desktop = virtual_program_desktop
    observations = []

    def windows():
        elapsed = desktop["clock"][0]
        observations.append(elapsed)
        return [_program_window(desktop)] if elapsed > programs.WINDOW_WAIT_SECONDS else []

    monkeypatch.setattr(programs.applications, "_windows", windows)
    result = programs.launch("python3 custom_program.py", cwd=str(tmp_path), owner=True)
    assert result["status"] == "launch_unconfirmed" and result["launched"]
    assert not result["verified"] and not result["window_verified"]
    assert result["command_finished"] is False
    assert "duplicate" in result["message"].lower()
    assert observations[-1] < programs.WINDOW_WAIT_SECONDS <= desktop["clock"][0]
    assert len(desktop["spawns"]) == 1 and not desktop["process"].terminated


def test_visible_program_unknown_post_spawn_observation_error_propagates(
        monkeypatch, tmp_path, virtual_program_desktop):
    desktop = virtual_program_desktop
    observations = []

    def windows():
        observations.append(True)
        if len(observations) == 1:
            return None
        raise RuntimeError("unexpected observer failure after Kitty spawn")

    monkeypatch.setattr(programs.applications, "_windows", windows)
    with pytest.raises(RuntimeError, match="observer failure after Kitty spawn"):
        programs.launch("python3 custom_program.py", cwd=str(tmp_path), owner=True)
    assert len(observations) == 2
    assert len(desktop["spawns"]) == 1 and not desktop["process"].terminated



def test_failed_authoring_cannot_be_hidden_by_read_and_verified_launch(monkeypatch, tmp_path):
    access.set_mode("system")
    target = W.root() / "clock.py"
    before, after = "print('Existing owner source')\n", "print('New original source')\n"
    target.write_text(before)
    writes = _record_host_writes(monkeypatch)
    launches = []

    def launch(command, **options):
        assert command == "python3 clock.py" and options["owner"]
        assert target.read_text() == before
        launches.append(command)
        return {"status": "opened", "environment": "host", "cwd": str(W.root()),
                "verified": True, "window_verified": True, "command_finished": False}

    monkeypatch.setattr(programs, "launch", launch)
    false_claim = "I created clock.py and opened it in a terminal."
    model = Fake(call("write_file", {"path": target.name, "content": after}, "failed-create"),
                 call("read_file", {"path": target.name}, "read-existing"),
                 call("open_terminal", {"command": "python3 clock.py"}, "open-existing"),
                 *[final(false_claim) for _ in range(3)])
    answer = generate(monkeypatch, tmp_path, model,
                      "Create new Python source in clock.py and open it in a terminal.")
    failure = json.loads(model.requests[1][0][-1]["content"])
    opened = json.loads(model.requests[3][0][-1]["content"])
    assert "already exists" in failure["error"]
    assert opened["window_verified"] and opened["verified"]
    assert target.read_text() == before
    assert len(writes) == 1 and launches == ["python3 clock.py"]
    assert U.last_meta()["tool_calls"] == 3
    assert U.last_meta()["outcome"] in ("error", "partial")
    assert answer and answer != false_claim and "i created" not in answer.casefold()


def test_failed_authoring_can_recover_after_read_and_launch_without_reopening(monkeypatch, tmp_path):
    import hashlib
    access.set_mode("system")
    target = W.root() / "clock.py"
    before, after = "print('Existing owner source')\n", "print('New original source')\n"
    target.write_text(before)
    writes = _record_host_writes(monkeypatch)
    launches = []

    def launch(command, **options):
        assert command == "python3 clock.py" and options["owner"]
        assert target.read_text() == before
        launches.append(command)
        return {"status": "opened", "environment": "host", "cwd": str(W.root()),
                "verified": True, "window_verified": True, "command_finished": False}

    monkeypatch.setattr(programs, "launch", launch)
    args = {"path": target.name, "content": after}
    truthful_reply = ("Saved the new source in clock.py. The existing terminal window "
                      "was opened before this rewrite.")
    model = Fake(call("write_file", args, "failed-create"),
                 call("read_file", {"path": target.name}, "read-existing"),
                 call("open_terminal", {"command": "python3 clock.py"}, "open-existing"),
                 final("I created clock.py and opened it in a terminal."),
                 call("write_file", args, "corrected-write"),
                 final(truthful_reply))
    answer = generate(monkeypatch, tmp_path, model,
                      "Create new Python source in clock.py and open it in a terminal.")
    replacement = json.loads(model.requests[5][0][-1]["content"])
    assert replacement["verified"] and replacement["replaced"]
    assert replacement["sha256"] == hashlib.sha256(after.encode()).hexdigest()
    assert target.read_text() == after
    assert [item["expected_sha256"] for item in writes] == [
        None, hashlib.sha256(before.encode()).hexdigest()]
    assert launches == ["python3 clock.py"]
    assert U.last_meta()["tool_calls"] == 4
    assert U.last_meta()["outcome"] == "completed"
    assert answer == truthful_reply



def _capture_browser_policy(monkeypatch):
    from desktop import browser
    seen = []

    def execute_result(verb, arg="", *, full_system=False, cwd=None):
        turn = task_runtime.current()
        seen.append({"verb": verb, "arg": arg, "full_system": full_system,
                     "cwd": cwd, "bound_owner": turn is not None and turn.opened})
        return {"status": "completed", "verified": True,
                "environment": "host" if full_system else "public",
                "result": {"title": "Fixture page"}}

    monkeypatch.setattr(browser, "execute_result", execute_result)
    return seen


@pytest.mark.parametrize("provider_name", ["local", "cloud"])
def test_full_browser_policy_comes_from_bound_owner_not_model(monkeypatch, tmp_path, provider_name):
    access.set_mode("system")
    seen = _capture_browser_policy(monkeypatch)
    expression = "() => ({title: document.title})"
    model = Fake(call("browser", {"action": "evaluate", "value": expression}, "evaluate-page"),
                 final("Inspected the page title."))
    model.name = provider_name
    generate(monkeypatch, tmp_path, model, "Inspect the actual page title with JavaScript.")
    assert seen == [{"verb": "evaluate", "arg": expression, "full_system": True,
                     "cwd": str(W.root()), "bound_owner": True}]
    packet = json.loads(model.requests[1][0][-1]["content"])
    assert packet["verified"] and packet["result"] == {"title": "Fixture page"}
    assert U.last_meta()["outcome"] == "completed"


@pytest.mark.parametrize("mode", ["ask", "full"], ids=["ask-approved", "legacy-public"])
def test_approved_public_browser_request_cannot_gain_full_policy(monkeypatch, tmp_path, mode):
    access.set_mode(mode)
    seen = _capture_browser_policy(monkeypatch)
    args = {"action": "status"}
    with task_runtime.turn("b" * 12, "Inspect browser status", "moonlight", tmp_path / "history"):
        task_runtime.bind(Fake())
        operation = task_runtime.begin("browser", args, read_only=True)
        result = U.execute("browser", args, tmp_path / "history", "moonlight", approved=True)
        task_runtime.finish(operation, "completed", result)
        task_runtime.complete("completed")
    assert seen == [{"verb": "status", "arg": "", "full_system": False,
                     "cwd": None, "bound_owner": True}]


def test_unbound_browser_request_cannot_gain_full_policy(monkeypatch):
    access.set_mode("system")
    seen = _capture_browser_policy(monkeypatch)
    U.execute("browser", {"action": "status"}, None, "moonlight", approved=True)
    assert seen == [{"verb": "status", "arg": "", "full_system": False,
                     "cwd": None, "bound_owner": False}]
    with pytest.raises(ValueError):
        U.execute("browser", {"action": "evaluate", "value": "1 + 1"},
                  None, "moonlight", approved=True)
    assert len(seen) == 1


def test_full_browser_schema_does_not_leak_into_public_catalog(monkeypatch, tmp_path):
    public = next(s for s in U.CATALOG if s["function"]["name"] == "browser")
    baseline = json.dumps(public, sort_keys=True)
    for mode in ("system", "ask", "full", "conversation"):
        access.set_mode(mode)
        model = Fake(final("Ready."))
        generate(monkeypatch, tmp_path, model, "Hello.")
        schemas = {s["function"]["name"]: s["function"]["parameters"]
                   for s in model.requests[0][1]}
        browser_schema = schemas["browser"]
        assert ("evaluate" in browser_schema["properties"]["action"]["enum"]) is (mode == "system")
        if mode == "system":
            assert set(browser_schema["properties"]) == {"action", "value"}
        else:
            # The public catalog exposes the expanded interactive contract,
            # but never the host-only evaluate verb or its value bound.
            assert {"action", "value"} <= set(browser_schema["properties"])
            assert "ref" in browser_schema["properties"]
        if mode == "system":
            assert browser_schema["properties"]["value"]["maxLength"] == 8000
            assert "browser" in schemas["open_web"]["required"]
            assert "default" in schemas["open_web"]["properties"]["browser"]["enum"]
        else:
            assert "browser" not in schemas["open_web"]["required"]
        assert json.dumps(public, sort_keys=True) == baseline
        assert "evaluate" not in U.BY_NAME["browser"]["properties"]["action"]["enum"]


@pytest.mark.parametrize("extra", [{"full_system": True}, {"cwd": "/untrusted/model/path"}])
def test_browser_model_cannot_supply_trusted_policy_fields(monkeypatch, tmp_path, extra):
    access.set_mode("system")
    seen = _capture_browser_policy(monkeypatch)
    with task_runtime.turn("c" * 12, "Read browser status", "moonlight", tmp_path / "history"):
        with pytest.raises(ValueError, match="Incorrect tool arguments"):
            U.execute("browser", {"action": "status", **extra},
                      tmp_path / "history", "moonlight", approved=True)
    assert seen == []



def test_unknown_browser_evaluation_outcome_stops_without_replay(monkeypatch, tmp_path):
    from desktop import browser
    access.set_mode("system")
    attempts = []
    expression = "() => { window.probeCount = (window.probeCount || 0) + 1; return window.probeCount; }"

    def lost_outcome(verb, arg="", *, full_system=False, cwd=None):
        assert verb == "evaluate" and arg == expression
        assert full_system and cwd == str(W.root())
        attempts.append(arg)
        raise browser.BrowserExecutionUncertain(
            "CDP response was lost after evaluation may have run", stage="evaluation")

    monkeypatch.setattr(browser, "execute_result", lost_outcome)
    args = {"action": "evaluate", "value": expression}
    model = Fake(call("browser", args, "uncertain-evaluation"),
                 call("browser", args, "must-not-replay"),
                 final("Done."))
    answer = generate(monkeypatch, tmp_path, model, "Increment the page counter exactly once.")
    assert attempts == [expression] and len(model.requests) == 1
    assert "uncertain" in answer.casefold() and answer != "Done."
    assert U.last_meta()["outcome"] == "partial"
    assert U.last_meta()["last_tool_error"]["uncertain"] is True
    task, = task_runtime.Store().recent(task_runtime.scope_key(tmp_path / "history"), 1)
    assert task["status"] == "interrupted"
    operation, = task["operations"]
    assert operation["tool"] == "browser" and operation["status"] == "uncertain"
    assert operation["receipt"]["execution_started"] is True
    assert operation["receipt"]["stage"] == "evaluation"
    assert operation["receipt"]["error_code"] == "browser_outcome_uncertain"



def _browser_cache_progress_case(monkeypatch, tmp_path, first_result, intervening=None):
    from desktop import browser
    access.set_mode("system")
    seen = []
    state = {"evaluation_attempts": 0, "evaluation_effects": 0}
    expression = "() => { window.counter = (window.counter || 0) + 1; return window.counter; }"

    def execute_result(verb, arg="", *, full_system=False, cwd=None):
        assert full_system and cwd == str(W.root())
        seen.append(verb)
        if verb == "evaluate":
            assert arg == expression
            state["evaluation_attempts"] += 1
            if state["evaluation_attempts"] == 1:
                if first_result.get("execution_started") is not False:
                    state["evaluation_effects"] += 1
                return dict(first_result)
            state["evaluation_effects"] += 1
            return {"status": "completed", "verified": True, "execution_started": True,
                    "result": {"counter": state["evaluation_effects"]}}
        assert verb == "open" and arg == "fixture-page.html" and intervening is not None
        return dict(intervening)

    monkeypatch.setattr(browser, "execute_result", execute_result)
    args = {"action": "evaluate", "value": expression}
    choices = [call("browser", args, "first-evaluation")]
    if intervening is not None:
        choices.append(call("browser", {"action": "open", "value": "fixture-page.html"}, "open-page"))
    choices.append(call("browser", args, "same-evaluation-request"))
    choices.extend(final("Reported the actual browser result.") for _ in range(3))
    model = Fake(*choices)
    answer = generate(monkeypatch, tmp_path, model,
                      "Open the saved page when needed and increment its counter exactly once.")
    return model, answer, seen, state


def _browser_no_page():
    return {"error": "No page is open", "error_code": "page_missing",
            "stage": "preflight", "execution_started": False, "verified": False}


def _browser_opened():
    return {"status": "opened", "verified": True, "execution_started": True,
            "result": {"url": "file:///fixture-page.html"}}


def test_known_browser_preflight_can_retry_after_successful_open(monkeypatch, tmp_path):
    model, answer, seen, state = _browser_cache_progress_case(
        monkeypatch, tmp_path, _browser_no_page(), _browser_opened())
    assert seen == ["evaluate", "open", "evaluate"]
    assert state == {"evaluation_attempts": 2, "evaluation_effects": 1}
    observed = json.loads(model.requests[3][0][-1]["content"])
    assert observed["verified"] and observed["result"] == {"counter": 1}
    assert U.last_meta()["tool_calls"] == 3 and U.last_meta()["reused_results"] == 0
    assert U.last_meta()["outcome"] == "completed"
    assert answer == "Reported the actual browser result."


def test_known_browser_preflight_without_progress_remains_deduplicated(monkeypatch, tmp_path):
    _, _, seen, state = _browser_cache_progress_case(monkeypatch, tmp_path, _browser_no_page())
    assert seen == ["evaluate"]
    assert state == {"evaluation_attempts": 1, "evaluation_effects": 0}
    assert U.last_meta()["tool_calls"] == 1 and U.last_meta()["reused_results"] == 1
    assert U.last_meta()["outcome"] in ("partial", "error")


def test_failed_browser_open_does_not_unlock_preflight_retry(monkeypatch, tmp_path):
    failed_open = {"error": "Saved page was not found", "error_code": "file_not_found",
                   "stage": "preflight", "execution_started": False, "verified": False}
    _, _, seen, state = _browser_cache_progress_case(
        monkeypatch, tmp_path, _browser_no_page(), failed_open)
    assert seen == ["evaluate", "open"]
    assert state == {"evaluation_attempts": 1, "evaluation_effects": 0}
    assert U.last_meta()["tool_calls"] == 2 and U.last_meta()["reused_results"] == 1
    assert U.last_meta()["outcome"] in ("partial", "error")


def test_started_browser_error_remains_deduplicated_after_progress(monkeypatch, tmp_path):
    started_error = {"error": "The expression threw after changing page state",
                     "error_code": "javascript_exception", "stage": "evaluation",
                     "execution_started": True, "verified": False}
    _, _, seen, state = _browser_cache_progress_case(
        monkeypatch, tmp_path, started_error, _browser_opened())
    assert seen == ["evaluate", "open"]
    assert state == {"evaluation_attempts": 1, "evaluation_effects": 1}
    assert U.last_meta()["tool_calls"] == 2 and U.last_meta()["reused_results"] == 1
    assert U.last_meta()["outcome"] in ("partial", "error")


def test_successful_browser_effect_remains_deduplicated_after_progress(monkeypatch, tmp_path):
    first_success = {"status": "completed", "verified": True, "execution_started": True,
                     "result": {"counter": 1}}
    _, _, seen, state = _browser_cache_progress_case(
        monkeypatch, tmp_path, first_success, _browser_opened())
    assert seen == ["evaluate", "open"]
    assert state == {"evaluation_attempts": 1, "evaluation_effects": 1}
    assert U.last_meta()["tool_calls"] == 2 and U.last_meta()["reused_results"] == 1


def test_host_stdout_assertion_ignores_separate_stderr(tmp_path):
    result=terminal.run_host(["/usr/bin/bash","-c","printf ready; printf warning >&2"],tmp_path)
    result["environment"]="host"
    checked=U._verify_terminal_output(result,"ready")
    assert result["stdout"]=="ready" and result["stderr"]=="warning"
    assert result["returncode"]==0 and checked["verification_state"]=="passed"
    assert checked["output_check"]["matched"] and "error" not in checked


def test_host_large_output_does_not_kill_successful_command(tmp_path):
    result=terminal.run_host(["/usr/bin/python3","-c","print('x'*100000); print('done')"],tmp_path)
    result["environment"]="host"
    assert result["returncode"]==0 and result["execution_state"]=="exited"
    assert not result["limited"] and result["output_incomplete"]
    assert not result["stdout_complete"] and result["stdout_bytes"]>100000
    assert len(result["stdout"].encode())<=12000
    checked=U._verify_terminal_output(result,result["stdout"])
    assert checked["verification_state"]=="inconclusive" and not checked["output_check"]["matched"]


def test_host_mismatched_assertion_records_execution_and_verification_separately(tmp_path):
    result=terminal.run_host(["/usr/bin/bash","-c","printf actual"],tmp_path)
    result["environment"]="host"
    checked=U._verify_terminal_output(result,"expected")
    assert checked["returncode"]==0 and checked["execution_state"]=="exited"
    assert checked["verification_state"]=="failed" and checked["retry_original"] is False
    assert checked["error_code"]=="output_verification_failed"
    receipt=task_runtime._receipt(checked)
    assert receipt["execution_state"]=="exited" and receipt["verification_state"]=="failed"
    assert receipt["output_check"]=={"matched":False}
    assert "stdout" not in receipt and "stderr" not in receipt


def test_host_approval_is_not_failed_output_verification():
    result={"kind":"approval","id":"test"}
    assert U._verify_terminal_output(result,"expected")==result


def test_cloud_failed_assertion_followed_by_unrelated_success_gets_review(monkeypatch,tmp_path):
    access.set_mode("system")
    p=Fake(call("terminal",{"command":"printf actual","expected_output":"expected"},"a"),
           call("terminal",{"command":"printf unrelated"},"b"),
           final("Done."),final("The earlier assertion remains unmet."))
    p.name="cloud"
    answer=generate(monkeypatch,tmp_path,p,"Run and verify the exact first result.")
    assert U.last_meta()["outcome"]=="partial"
    assert "did not pass" in answer.lower()
    assert "earlier command exited successfully" in p.requests[-1][0][0]["content"]
    assert U.last_meta()["tool_calls"]==2


def test_cloud_task_request_recovered_from_ledger(monkeypatch,tmp_path):
    from brain import memory
    access.set_mode("system")
    history=tmp_path/"history"
    p=Fake(call("terminal",{"command":"printf proof"}),final("Checked."))
    p.name="cloud"
    generate(monkeypatch,tmp_path,p,"Check this unique cloud task.")
    rows=memory.recent_requests(history,limit=1)
    assert rows and rows[0]["user"]=="Check this unique cloud task."


def test_cloud_timeout_after_read_has_no_third_model_request(monkeypatch,tmp_path):
    from brain import provider
    access.set_mode("system")
    p=Fake()
    p.name="cloud"
    requests=[]
    def request(messages,schemas,*args):
        requests.append((messages,schemas))
        if len(requests)==1:
            return call("list_files",{"path":"."},"list")
        raise provider.ProviderError("Provider request failed (TimeoutError)")
    monkeypatch.setattr(p,"request",request)
    answer=generate(monkeypatch,tmp_path,p,"Create a new file after inspecting the folder.")
    assert len(requests)==3  # Initial successful read, two failed inference attempts.
    assert U.last_meta()["outcome"]=="partial"
    assert U.last_meta()["provider_exhausted"] is True
    assert U.last_meta()["tool_calls"]==1
    assert "list files completed" in answer and "TimeoutError" in answer


def test_combined_fallback_after_read_preserves_task_and_file_version(monkeypatch,tmp_path):
    import hashlib
    from brain import provider
    access.set_mode("system")
    target=W.root()/"existing.py"
    target.write_text("old")
    cloud=Fake()
    cloud.name="cloud"; cloud.model="cloud-primary"
    local=Fake(call("write_file",{"path":"existing.py","content":"new"},"write"),
               final("Updated."))
    local.name="local"; local.model="local-fallback"; local.native_tools=True
    seen=[]
    def cloud_request(messages,schemas,*args):
        seen.append(1)
        if len(seen)==1:
            return call("read_file",{"path":"existing.py"},"read")
        raise provider.ProviderError("Provider request failed (TimeoutError)")
    monkeypatch.setattr(cloud,"request",cloud_request)
    monkeypatch.setattr(provider,"configured",lambda mode:local if mode=="local" else cloud)
    history=tmp_path/"history"
    answer="".join(U.generate("Replace existing.py with new","moonlight",[],history,mode="both"))
    assert answer=="Updated." and target.read_text()=="new"
    assert len(seen)==2 and len(local.requests)==2
    assert U.last_meta()["provider"]=="local"
    assert U.last_meta()["provider_handoff"]["from_model"]=="cloud-primary"
    assert U.last_meta()["tool_calls"]==2
    assert json.loads(local.requests[0][0][-1]["content"])["content"]=="old"
    row=task_runtime.Store().recent(task_runtime.scope_key(history),1)[0]
    assert row["model"]=="cloud-primary" and row["status"]=="completed"
    assert [op["tool"] for op in row["operations"]]==["read_file","write_file"]
    assert row["operations"][1]["receipt"]["inference_model"]=="local-fallback"
    assert row["operations"][1]["receipt"]["sha256"]==hashlib.sha256(b"new").hexdigest()


@pytest.mark.parametrize("mode,tool,args", [
    ("omni","list_files",{"path":"."}),
    ("both","write_file",{"path":"one.txt","content":"one"}),
    ("both","terminal",{"command":"printf one > one.txt"}),
])
def test_provider_handoff_never_crosses_cloud_only_or_attempted_effect(monkeypatch,tmp_path,mode,tool,args):
    from brain import provider
    access.set_mode("system")
    cloud=Fake(); cloud.name="cloud"; cloud.model="primary"
    seen=[]
    def cloud_request(messages,schemas,*unused):
        seen.append(1)
        if len(seen)==1:return call(tool,args,"first")
        raise provider.ProviderError("Provider request failed (TimeoutError)")
    monkeypatch.setattr(cloud,"request",cloud_request)
    def configured(route):
        assert route!="local", "Unsafe cross-provider replay"
        return cloud
    monkeypatch.setattr(provider,"configured",configured)
    answer="".join(U.generate("Complete the requested work","moonlight",[],tmp_path/"history",mode=mode))
    assert "TimeoutError" in answer and len(seen)==3
    assert U.last_meta()["outcome"]=="partial"
    assert U.last_meta()["tool_calls"]==1
    assert "provider_handoff" not in U.last_meta()
    if tool in ("write_file","terminal"):assert (W.root()/"one.txt").read_text()=="one"


def test_combined_fallback_rejects_local_without_native_tools(monkeypatch,tmp_path):
    from brain import provider
    access.set_mode("system")
    cloud=Fake(); cloud.name="cloud"
    local=Fake(); local.native_tools=False
    seen=[]
    def req(messages,schemas,*unused):
        seen.append(1)
        if len(seen)==1:return call("list_files",{"path":"."})
        raise provider.ProviderError("Provider request failed (TimeoutError)")
    monkeypatch.setattr(cloud,"request",req)
    monkeypatch.setattr(provider,"configured",lambda route:local if route=="local" else cloud)
    answer="".join(U.generate("Inspect and create","moonlight",[],tmp_path/"history",mode="both"))
    assert "TimeoutError" in answer and len(seen)==3
    assert U.last_meta()["fallback_unavailable"]=="ProviderError"
    assert not local.requests



def test_admin_proposal_never_executes_even_in_full_mode(monkeypatch,tmp_path):
    access.set_mode("system")
    monkeypatch.setattr(terminal,"run_host",lambda *a,**k:pytest.fail("Admin executed by engine"))
    model=Fake(call("admin_command",{"action":"request","operation":"service_restart","target":"example.service"}))
    answer=generate(monkeypatch,tmp_path,model,"Prepare a system service restart for my approval.")
    assert U.last_meta()["outcome"]=="approval"
    item,=terminal.pending()
    assert item["admin_review"] and item["argv"]==["/usr/bin/sudo","--","/usr/bin/systemctl","restart","example.service"]
    assert item["id"] in answer and "normal sudo" in answer
    with pytest.raises(ValueError,match="interactive terminal"):
        terminal.decide(item,True)
    assert terminal.result_status(item["id"])["status"]=="awaiting_approval"
    assert terminal.decide(item,False)["status"]=="cancelled"


@pytest.mark.parametrize("operation,target",[
    ("service_restart","--help"),("service_stop","name.service; id"),
    ("package_install","https://example.com/package"),("package_remove","-Rdd"),
    ("run_shell","bash"),
])
def test_admin_rejects_untyped_targets(operation,target):
    with pytest.raises(ValueError):terminal.admin_argv(operation,target)


def test_admin_requires_owner_and_host_mode(monkeypatch,tmp_path):
    access.set_mode("system")
    result=U.execute("admin_command",{"action":"request","operation":"package_install","target":"example"},None,"moonlight")
    assert "error" in result and not terminal.pending()


def test_admin_confirmation_respects_kernel_guard_and_sudo_policy(monkeypatch,tmp_path):
    from types import SimpleNamespace
    r=terminal.request_admin("package_install","example")
    ident=r["id"]
    monkeypatch.setattr(terminal.sys.stdin,"isatty",lambda:True)
    monkeypatch.setattr(terminal.sys.stdout,"isatty",lambda:True)
    monkeypatch.setattr(terminal,"_can_use_admin_tty",lambda:False)
    monkeypatch.setattr(terminal.subprocess,"run",lambda *a,**k:pytest.fail("Guarded shell escalated"))
    assert terminal.cli(["approve",ident])==2
    assert terminal.result_status(ident)["status"]=="awaiting_approval"
    monkeypatch.setattr(terminal,"_can_use_admin_tty",lambda:True)
    monkeypatch.setattr("builtins.input",lambda _: "RUN "+ident)
    assert terminal.cli(["approve",ident])==1
    assert terminal.result_status(ident)["status"]=="awaiting_approval"
    monkeypatch.setattr("builtins.input",lambda _: "ADMIN "+ident)
    seen=[]
    def mocked(argv,**kw):
        assert terminal.result_status(ident)["status"]=="running"
        seen.append((argv,kw))
        return SimpleNamespace(returncode=1)
    monkeypatch.setattr(terminal.subprocess,"run",mocked)
    assert terminal.cli(["approve",ident])==1
    assert seen[0][0]==["/usr/bin/sudo","--","/usr/bin/pacman","-S","--needed","example"]
    assert "input" not in seen[0][1] and "stdin" not in seen[0][1]
    assert terminal.result_status(ident)["status"]=="failed"
    assert not terminal.pending()


def test_combined_initial_timeout_uses_local_without_second_cloud_request(monkeypatch,tmp_path):
    from brain import provider
    access.set_mode("system")
    cloud=Fake(); cloud.name="cloud"; cloud.model="cloud-primary"
    local=Fake(call("write_file",{"path":"new.txt","content":"new"}),final("Written."))
    local.name="local"; local.model="local-fallback"; local.native_tools=True
    waits=[]
    def timeout(messages,schemas,thinking,budget,deadline):
        waits.append(deadline)
        raise provider.ProviderError("Provider request failed (TimeoutError)")
    monkeypatch.setattr(cloud,"request",timeout)
    monkeypatch.setattr(provider,"configured",lambda route:local if route=="local" else cloud)
    answer="".join(U.generate("Write new.txt","moonlight",[],tmp_path/"history",mode="both"))
    assert answer=="Written." and (W.root()/"new.txt").read_text()=="new"
    assert waits==[20] and U.last_meta()["provider_handoff"]["reason"]=="provider_failed_before_tools"


def test_two_foreground_timeouts_stop_unproductive_tool_loop(monkeypatch,tmp_path):
    access.set_mode("system")
    seen=[]
    def run(command,**kw):
        seen.append(command)
        return {"stdout":"sample","returncode":-9,"limited":True,"verified":False}
    monkeypatch.setattr(terminal,"owner_script",run)
    p=Fake(call("terminal",{"command":"python3 a.py"},"a"),
           call("terminal",{"command":"python3 -u a.py"},"b"))
    answer=generate(monkeypatch,tmp_path,p,"Verify a live program.")
    assert len(seen)==2 and U.last_meta()["foreground_timeouts"]==2
    assert U.last_meta()["outcome"]=="partial" and "Two foreground commands timed out" in answer
    assert U.last_meta()["tool_calls"]==2


def test_read_only_observation_cannot_support_mutation_claim(monkeypatch,tmp_path):
    access.set_mode("system")
    p=Fake(call("list_files",{"path":"."},"read"),
           final("I created a new file."),final("I created a new file."))
    answer=generate(monkeypatch,tmp_path,p,"Create a new file.")
    assert U.last_meta()["outcome"]=="partial"
    assert U.last_meta()["tool_calls"]==1
    assert "Only observations were verified" in answer


def test_invalid_process_fields_are_repairable_without_uncertain_execution(monkeypatch,tmp_path):
    from brain import host_sessions
    access.set_mode("system")
    monkeypatch.setattr(host_sessions,"control",lambda *a,**kw:pytest.fail("Invalid process call dispatched"))
    p=Fake(call("process",{"action":"list","path":"unused.py"},"invalid"),
           call("terminal",{"command":"printf ready","expected_output":"ready"},"valid"),
           final("Verified."))
    answer=generate(monkeypatch,tmp_path,p,"Run and verify a short command.")
    assert U.last_meta()["tool_calls"]==2
    assert U.last_meta()["last_tool_error"]["uncertain"] is False
    assert U.last_meta()["last_tool_error"]["error_code"]=="invalid_process_arguments"
    assert U.last_meta()["last_tool_error"]["stage"]=="validation"
    assert "outcome is uncertain" not in answer


@pytest.mark.parametrize("name,args",[
    ("process",{"action":"start"}),
    ("process",{"action":"status","command":"echo"}),
    ("process",{"action":"input","job_id":"example"}),
    ("workspace_process",{"action":"stop"}),
])
def test_process_action_fields_are_validated_before_dispatch(name,args):
    with pytest.raises(U.ProcessArgumentError) as error:
        U.validate(name,args)
    assert error.value.execution_started is False and error.value.stage=="validation"


def test_admin_exact_executable_proposal_uses_human_review_only(monkeypatch,tmp_path):
    access.set_mode("system")
    monkeypatch.setattr(terminal,"run_host",lambda *a,**k:pytest.fail("Admin executed by engine"))
    r=terminal.request_admin("exec","/usr/bin/id -u")
    item,=terminal.pending()
    assert item["id"]==r["id"] and item["argv"]==["/usr/bin/sudo","--","/usr/bin/id","-u"]
    with pytest.raises(ValueError,match="interactive terminal"):
        terminal.decide(item,True)
    assert terminal.decide(item,False)["status"]=="cancelled"
    for command in ("sudo id","../id","/tmp/id","", "id\nwhoami"):
        with pytest.raises((ValueError,OSError)):
            terminal.admin_argv("exec",command)


def test_visible_window_is_not_success_if_child_failed(monkeypatch,tmp_path,virtual_program_desktop):
    desktop=virtual_program_desktop
    monkeypatch.setattr(programs.applications,"_windows",lambda:[_program_window(desktop)])
    monkeypatch.setattr(programs,"_observe_child",lambda path:("exited",1))
    result=programs.launch("python3 missing_dependency.py",owner=True,cwd=str(tmp_path))
    assert result["window_verified"] and not result["verified"]
    assert result["returncode"]==1 and result["child_state"]=="exited"
    assert result["error_code"]=="child_command_failed"
    assert U._record_result("open_terminal",{},result)["status"]=="error"


def test_child_observer_records_real_command_exit(tmp_path):
    status=tmp_path/"child-status"
    args=[*terminal.script_argv(programs._CHILD_OBSERVER),"observer",str(status),
          *terminal.script_argv("exit 7")]
    proc=subprocess.run(args,capture_output=True,timeout=3)
    assert proc.returncode==7 and programs._observe_child(status)==("exited",7)


def test_verified_launch_checkpoint_stops_excessive_followup_checks(monkeypatch,tmp_path):
    access.set_mode("system")
    monkeypatch.setattr(programs,"launch",lambda *a,**kw:{
        "status":"opened","verified":True,"window_verified":True,
        "child_state":"started","command_finished":False})
    p=Fake(call("open_terminal",{"command":"printf launched"},"launch"),
           call("terminal",{"command":"printf check1"},"a"),
           call("terminal",{"command":"printf check2"},"b"),
           call("terminal",{"command":"printf check3"},"c"),
           call("terminal",{"command":"touch never-run"},"d"))
    answer=generate(monkeypatch,tmp_path,p,"open my terminal and check the result")
    assert len(p.requests)==4 and U.last_meta()["tool_calls"]==4
    assert U.last_meta()["outcome"]=="partial"
    assert U.last_meta()["launch_checkpoint"] is True
    assert "observed the command start" in answer
    assert not (W.root()/"never-run").exists()


def test_launch_checkpoint_allows_new_work_and_natural_finish(monkeypatch,tmp_path):
    access.set_mode("system")
    monkeypatch.setattr(programs,"launch",lambda *a,**kw:{
        "status":"opened","verified":True,"window_verified":True,
        "child_state":"started","command_finished":False})
    p=Fake(call("open_terminal",{"command":"printf launched"},"launch"),
           call("write_file",{"path":"next.txt","content":"next"},"next"),
           final("The terminal is open, and I saved the file."))
    answer=generate(monkeypatch,tmp_path,p,"Open a terminal and then save next.txt.")
    assert answer=="The terminal is open, and I saved the file."
    assert (W.root()/"next.txt").read_text()=="next"
    assert U.last_meta()["outcome"]=="completed"


def test_fallback_receipt_preserves_launch_before_many_checks():
    rows=[{"tool":"write_file","status":"completed","path":"/tmp/example.py"},
          {"tool":"open_terminal","status":"completed","verified":True,
           "window_verified":True,"child_state":"started"}]
    rows.extend({"tool":"terminal","status":"completed"} for _ in range(7))
    answer=U._receipt(rows,"Provider timeout")
    assert "example.py" in answer and "observed the command start" in answer
    assert "haven't confirmed every" in answer
