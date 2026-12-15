"""Real host-process tests. No model, GUI, network or installed-app shortcuts."""
from pathlib import Path
from types import SimpleNamespace
import json
import os
import select
import shlex
import signal
import subprocess
import sys
import threading
import time
import pytest
from brain import host_sessions as H, task_runtime
from desktop import access

def py(code):
    return shlex.join([sys.executable, "-u", "-c", code])

@pytest.fixture
def owner(tmp_path, monkeypatch):
    (tmp_path / "state").mkdir(mode=0o700)
    monkeypatch.setattr(task_runtime, "state_path", lambda: tmp_path / "state" / "ledger.sqlite3")
    monkeypatch.setattr(access, "mode", lambda: "system")
    with task_runtime.turn("aabbcc112233", "Test a general host process", "moonlight", tmp_path / "memory.json", owner=True):
        task_runtime.bind(SimpleNamespace(name="local", model="test"))
        task_runtime.begin("process", {"action": "start", "command": "test"})
        yield tmp_path
        for job in list(H._JOBS.values()):
            if not job.done.is_set():
                job.cancel.set()
                job.done.wait(4)
        H._JOBS.clear()

def ready(result, marker="READY"):
    assert "error" not in result, result
    ident=result["job_id"]
    limit=time.monotonic()+5
    while time.monotonic()<limit:
        result=H.control("status",ident,wait_ms=50)
        if marker in result.get("output",""):
            return result
        assert result.get("running"),result
    pytest.fail("Command did not announce readiness: "+repr(result))

def test_real_host_cwd_success_and_durable_receipt(owner):
    directory=owner/"outside-agent"
    directory.mkdir()
    r=H.start(py("from pathlib import Path; Path('created.txt').write_text('real host'); print(Path.cwd())"),
              cwd=str(directory),wait_ms=2000)
    assert r["status"]=="completed" and r["returncode"]==0,r
    assert r["environment"]=="host" and str(directory) in r["output"]
    assert (directory/"created.txt").read_text()=="real host"
    saved=task_runtime.current().store.job(task_runtime.current().scope,r["job_id"])
    assert saved["environment"]=="host" and saved["returncode"]==0

def test_failure_is_not_completion(owner):
    r=H.start(py("print('failure marker'); raise SystemExit(7)"),cwd=str(owner),wait_ms=2000)
    assert r["status"]=="error" and r["returncode"]==7
    assert "failure marker" in r["output"]

def test_exact_input_and_revocation(owner,monkeypatch):
    r=ready(H.start(py("import sys; print('READY'); print('GOT:'+sys.stdin.readline()); print(sys.stdin.readline())"),
                    cwd=str(owner),wait_ms=0))
    ident=r["job_id"]
    r=H.control("input",ident,chars="first",wait_ms=100)
    assert r["input_bytes"]==5 and "GOT:" not in r["output"]
    monkeypatch.setattr(access,"mode",lambda:"ask")
    denied=H.control("input",ident,chars="REVOKED\n")
    assert "error" in denied
    assert H.control("status",ident,wait_ms=0)["running"]
    monkeypatch.setattr(access,"mode",lambda:"system")
    r=H.control("input",ident,chars="\nsecond\n",wait_ms=2000)
    assert r["status"]=="completed" and "GOT:first" in r["output"]
    assert "REVOKED" not in r["output"]

def test_stop_remains_available_in_ask_and_does_not_kill_unrelated(owner,monkeypatch):
    sentinel=subprocess.Popen([sys.executable,"-c","import time; time.sleep(30)"])
    try:
        r=ready(H.start(py("import signal,time; signal.signal(signal.SIGTERM,signal.SIG_IGN); print('READY'); time.sleep(30)"),
                        cwd=str(owner),wait_ms=0))
        monkeypatch.setattr(access,"mode",lambda:"ask")
        r=H.control("stop",r["job_id"],wait_ms=2000)
        if r["running"]:
            r=H.control("status",r["job_id"],wait_ms=2000)
        assert r["status"]=="cancelled" and not r["running"],r
        assert r["returncode"]<0 and sentinel.poll() is None
        monkeypatch.setattr(H,"_signal_live_group",lambda *a:pytest.fail("finished job was signalled"))
        assert not H.control("stop",r["job_id"],wait_ms=0)["running"]
    finally:
        sentinel.terminate()
        sentinel.wait(timeout=3)

@pytest.mark.parametrize("inherit_output", [True, False])
def test_stop_escalates_after_leader_exits_with_term_ignoring_child(owner, inherit_output):
    pid_file = owner / "term-ignoring-child.pid"
    child_code = (
        "import os,signal,time; from pathlib import Path; "
        "signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"Path({str(pid_file)!r}).write_text(str(os.getpid())); "
        "time.sleep(30)"
    )
    parent_code = (
        "import subprocess,sys,time; from pathlib import Path; "
        f"subprocess.Popen([sys.executable,'-u','-c',{child_code!r}],"
        f"stdout={'None' if inherit_output else 'subprocess.DEVNULL'},stderr=subprocess.STDOUT); "
        f"p=Path({str(pid_file)!r})\n"
        "while not p.exists() or not p.read_text(): time.sleep(.01)\n"
        "print('READY',flush=True); time.sleep(30)"
    )
    r = ready(H.start(py(parent_code), cwd=str(owner), wait_ms=0))
    child_fd = os.pidfd_open(int(pid_file.read_text()))
    try:
        r = H.control("stop", r["job_id"], wait_ms=2000)
        if r["running"]:
            r = H.control("status", r["job_id"], wait_ms=2000)
        assert r["status"] == "cancelled" and not r["running"], r
        assert r["returncode"] < 0, r
        # A readable pidfd confirms this exact child exited, including when it
        # is temporarily a zombie. The unrelated PID-reuse case is excluded.
        assert select.select([child_fd], [], [], 1)[0], r
    finally:
        try:
            signal.pidfd_send_signal(child_fd, signal.SIGKILL)
        except ProcessLookupError:
            pass
        os.close(child_fd)

def test_output_is_drained_after_result_and_log_limits(owner,monkeypatch):
    monkeypatch.setattr(H,"_MAX_LOG",8192)
    monkeypatch.setattr(H,"_MAX_RESULT",1024)
    r=H.start(py("import sys; sys.stdout.write('é'*6000); sys.stderr.write('z'*6000)"),cwd=str(owner),wait_ms=2000)
    assert r["status"]=="completed" and r["returncode"]==0,r
    assert r["output_bytes"]==18000 and r["retained_bytes"]==8192
    assert r["log_truncated"] and Path(r["output_file"]).stat().st_size==8192
    first=H.control("output",r["job_id"],cursor=0,limit=65,wait_ms=0)
    again=H.control("output",r["job_id"],cursor=0,limit=65,wait_ms=0)
    second=H.control("output",r["job_id"],cursor=first["cursor"],limit=65,wait_ms=0)
    assert first==again
    assert first["output"]=="é"*32 and first["cursor"]==64
    assert second["output"]=="é"*32 and second["cursor"]==128

def test_early_leader_exit_with_inherited_stdout_is_bounded(owner):
    code="import subprocess,sys; subprocess.Popen([sys.executable,'-c','import time; time.sleep(2.8)']); print('leader ended')"
    r=H.start(py(code),cwd=str(owner),wait_ms=0)
    deadline=time.monotonic()+5
    while r.get("running") and time.monotonic()<deadline:
        r=H.control("status",r["job_id"],wait_ms=200)
    assert not r["running"] and r["output_incomplete"],r
    assert r["status"]=="error" and r["returncode"]==0

def test_no_saved_pid_control_or_command_replay(owner,monkeypatch):
    r=H.start(py("from pathlib import Path; p=Path('counter'); p.write_text(str(int(p.read_text())+1) if p.exists() else '1')"),
              cwd=str(owner),wait_ms=2000)
    assert r["status"]=="completed"
    H._JOBS.clear()
    monkeypatch.setattr(H,"_signal_live_group",lambda *a:pytest.fail("saved PID was signalled"))
    assert "error" in H.control("stop",r["job_id"],wait_ms=0)
    saved=H.control("status",r["job_id"],wait_ms=0)
    assert saved["live_handle"] is False
    assert (owner/"counter").read_text()=="1"

def test_no_guest_or_cross_conversation_access(owner):
    r=ready(H.start(py("import time; print('READY'); time.sleep(30)"),cwd=str(owner),wait_ms=0))
    with task_runtime.turn("bbccdd223344","guest","moonlight",owner/"other.json",owner=False):
        assert "error" in H.control("status",r["job_id"],wait_ms=0)
        assert "error" in H.start("true",cwd=str(owner))
    with task_runtime.turn("ccddee334455","different","moonlight",owner/"other.json",owner=True):
        task_runtime.bind(SimpleNamespace(name="local",model="test"))
        task_runtime.begin("process",{"action":"list"})
        assert "error" in H.control("status",r["job_id"],wait_ms=0)
        assert "error" in H.control("input",r["job_id"],chars="x",wait_ms=0)
        assert "error" in H.control("stop",r["job_id"],wait_ms=0)

def test_ask_cannot_start_or_cancelled_start_execute(owner,monkeypatch):
    command=py("from pathlib import Path; Path('never').touch()")
    r=H.start(command,cwd=str(owner),cancelled=lambda:True)
    assert r["cancelled"] and not (owner/"never").exists()
    monkeypatch.setattr(access,"mode",lambda:"ask")
    assert "error" in H.start(command,cwd=str(owner))
    assert not (owner/"never").exists()

def test_parallel_cwd_does_not_change_parent_process(owner):
    before=Path.cwd()
    one=owner/"one";two=owner/"two"
    one.mkdir();two.mkdir()
    a=H.start(py("import time; from pathlib import Path; print('READY'); time.sleep(.1); print(Path.cwd())"),cwd=str(one),wait_ms=0)
    b=H.start(py("from pathlib import Path; print(Path.cwd())"),cwd=str(two),wait_ms=2000)
    a=H.control("status",a["job_id"],wait_ms=2000)
    assert str(one) in a["output"] and str(two) in b["output"]
    assert Path.cwd()==before


@pytest.mark.parametrize("failure_point", ["set_blocking", "session", "worker"])
def test_post_spawn_setup_failure_cleans_up_and_keeps_uncertain_receipt(owner, monkeypatch, failure_point):
    marker = owner / "acted-before-supervision-failure"
    created = []
    real_popen = H.subprocess.Popen
    real_set_blocking = H.os.set_blocking

    def capture(*args, **kwargs):
        process = real_popen(*args, **kwargs)
        created.append(process)
        return process

    def fail_after_action(*args, **kwargs):
        deadline = time.monotonic() + 3
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(.01)
        assert marker.exists(), "The test command did not reach its real side effect"
        raise OSError("injected post-spawn setup failure")

    monkeypatch.setattr(H.subprocess, "Popen", capture)
    if failure_point == "session":
        monkeypatch.setattr(H, "Session", fail_after_action)
    elif failure_point == "worker":
        monkeypatch.setattr(H.threading.Thread, "start", fail_after_action)
    else:
        def fail_stdin(fd, blocking):
            if created and fd == created[-1].stdin.fileno():
                return fail_after_action()
            return real_set_blocking(fd, blocking)
        monkeypatch.setattr(H.os, "set_blocking", fail_stdin)
    command = py(f"from pathlib import Path; import time; Path({str(marker)!r}).write_text('once'); time.sleep(30)")
    result = H.start(command, cwd=str(owner), wait_ms=0)
    assert result["status"] == "interrupted" and result["execution_uncertain"], result
    assert result["job_id"] and result["retry_original"] is False
    assert result["cleanup_complete"] and created[0].returncode is not None
    assert created[0].stdin.closed and created[0].stdout.closed
    saved = H.control("status", result["job_id"], wait_ms=0)
    assert saved["execution_uncertain"] and saved["status"] == "interrupted"
    assert marker.read_text() == "once" and len(created) == 1


def test_running_receipt_failure_survives_successful_final_save(owner, monkeypatch):
    store = task_runtime.current().store
    update = store.job_update
    failures = []

    def fail_first_running(ident, status, result):
        if status == "running" and not failures:
            failures.append(ident)
            raise OSError("injected running receipt failure")
        return update(ident, status, result)

    monkeypatch.setattr(store, "job_update", fail_first_running)
    result = H.start(py("import time; time.sleep(30)"), cwd=str(owner), wait_ms=2000)
    if result["running"]:
        result = H.control("status", result["job_id"], wait_ms=2000)
    assert result["status"] == "interrupted" and result["persistence_error"], result
    assert result["execution_uncertain"] and result["retry_original"] is False
    saved = store.job(task_runtime.current().scope, result["job_id"])
    assert saved["status"] == "interrupted" and saved["persistence_error"]


def test_completed_handle_ttl_starts_at_finish_and_saved_output_survives_purge(owner):
    result = H.start(py("print('durable output')"), cwd=str(owner), wait_ms=2000)
    ident = result["job_id"]
    job = H._JOBS[ident]
    job.started -= 10000
    H._purge()
    assert ident in H._JOBS
    job.finished -= 601
    H._purge()
    assert ident not in H._JOBS
    output = H.control("output", ident, wait_ms=0)
    assert output["output"] == "durable output\n" and not output["live_handle"], output
    with task_runtime.turn("eeff00112233", "other owner scope", "moonlight", owner / "other.json", owner=True):
        task_runtime.bind(SimpleNamespace(name="local", model="test"))
        task_runtime.begin("process", {"action": "output"})
        assert "error" in H.control("output", ident, wait_ms=0)


@pytest.mark.parametrize("replacement", ["symlink", "directory", "fifo", "public"])
def test_saved_output_rejects_nonprivate_or_nonregular_files(owner, replacement):
    result = H.start(py("print('retained')"), cwd=str(owner), wait_ms=2000)
    H._JOBS.clear()
    path = Path(result["output_file"])
    private = owner / "unrelated-private-data"
    private.write_text("DO_NOT_READ")
    if replacement == "public":
        path.chmod(0o644)
    else:
        path.unlink()
        if replacement == "symlink":
            path.symlink_to(private)
        elif replacement == "directory":
            path.mkdir(mode=0o700)
        else:
            os.mkfifo(path, 0o600)
    output = H.control("output", result["job_id"], wait_ms=0)
    assert "error" in output and "DO_NOT_READ" not in output.get("output", "")


def test_saved_output_does_not_follow_receipt_path(owner, monkeypatch):
    result = H.start(py("print('retained')"), cwd=str(owner), wait_ms=2000)
    H._JOBS.clear()
    other = owner / "not-a-process-log"
    other.write_text("DO_NOT_READ")
    turn = task_runtime.current()
    lookup = turn.store.job

    def altered_receipt(scope, ident):
        # Completed ledger rows are immutable. Inject the malformed receipt at
        # the read boundary, after the real lookup has checked this scope.
        saved = lookup(scope, ident)
        return {**saved, "output_file": str(other)} if saved else None

    monkeypatch.setattr(turn.store, "job", altered_receipt)
    output = H.control("output", result["job_id"], wait_ms=0)
    assert "error" in output and "DO_NOT_READ" not in output.get("output", "")


def test_output_cursor_reaches_utf8_cap_while_process_is_running(owner, monkeypatch):
    monkeypatch.setattr(H, "_MAX_LOG", 2)
    result = ready(H.start(py("import sys,time; sys.stdout.buffer.write('€'.encode()); sys.stdout.flush(); print('READY'); time.sleep(30)"),
                           cwd=str(owner), wait_ms=0))
    output = H.control("output", result["job_id"], cursor=0, limit=64, wait_ms=0)
    assert output["running"] and output["log_truncated"]
    assert output["cursor"] == 2 and output["output"] == "�", output
    assert H.control("output", result["job_id"], cursor=2, limit=64, wait_ms=0)["cursor"] == 2


def test_log_retention_skips_live_unknown_and_unrecognized_files(owner, monkeypatch):
    monkeypatch.setattr(H, "_LOG_RETENTION_BYTES", 4)
    monkeypatch.setattr(H, "_LOG_RETENTION_SECONDS", 10)
    now = time.time()

    def create(ident, data, age=None):
        path = H._log_path(ident)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as out:
            out.write(data)
        if age is not None:
            H._mark_completed_log(ident)
            marker = path.with_name(ident + ".done.json")
            payload = json.loads(marker.read_text())
            payload["finished_at"] = now - age
            marker.write_text(json.dumps(payload))
        return path

    expired = create("111111111111", b"aged", 20)
    oldest = create("222222222222", b"old!", 2)
    newest = create("333333333333", b"new!", 1)
    unknown = create("444444444444", b"unknown without proof")
    live = create("555555555555", b"live", 20)
    notes = live.with_name("owner-notes.log")
    notes.write_text("keep owner notes")
    H._JOBS["555555555555"] = SimpleNamespace(done=threading.Event())
    try:
        H._prune_logs()
        assert not expired.exists() and not oldest.exists()
        assert newest.exists() and unknown.exists() and live.exists() and notes.exists()
    finally:
        H._JOBS.pop("555555555555", None)


def test_expired_log_has_explicit_output_receipt(owner, monkeypatch):
    result = H.start(py("print('expire this finished log')"), cwd=str(owner), wait_ms=2000)
    monkeypatch.setattr(H, "_LOG_RETENTION_BYTES", 0)
    H._prune_logs()
    H._JOBS.clear()
    output = H.control("output", result["job_id"], wait_ms=0)
    assert output["output_expired"] and output["live_handle"] is False


def test_owner_context_must_open_task_before_process_control(owner):
    with task_runtime.turn("abcdef987654", "not yet opened", "moonlight", owner / "memory.json", owner=True):
        task_runtime.bind(SimpleNamespace(name="local", model="test"))
        assert not task_runtime.current().opened
        assert "error" in H.control("list", wait_ms=0)
        assert "error" in H.start("true", cwd=str(owner))

