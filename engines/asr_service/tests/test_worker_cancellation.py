import threading
from concurrent.futures import CancelledError

import pytest

from asr_service.worker import GPUWorker


@pytest.mark.parametrize("raises",[False,True])
def test_interrupting_client_does_not_kill_running_worker(raises):
    worker=GPUWorker()
    worker.start()
    entered=threading.Event()
    release=threading.Event()
    def job():
        entered.set()
        assert release.wait(2)
        if raises:
            raise ValueError("decode failed")
        return "decoded"
    try:
        running=worker.submit_stream(job)
        assert entered.wait(2)
        assert running.cancel() is False
        queued=worker.submit_file(lambda: pytest.fail("Cancelled job was processed"))
        assert queued.cancel()
        after=worker.submit_stream(lambda: "next turn")
        release.set()
        if raises:
            with pytest.raises(ValueError,match="decode failed"):
                running.result(2)
        else:
            assert running.result(2)=="decoded"
        assert after.result(2)=="next turn"
        with pytest.raises(CancelledError):
            queued.result(2)
        assert worker.alive and worker.file_queue_depth==0
    finally:
        release.set()
        worker.stop()


def test_ready_fails_if_engine_ready_but_worker_dead(monkeypatch):
    import json
    from asr_service import server as S
    monkeypatch.setattr(S.ENGINE,"health_state",lambda: "ready")
    monkeypatch.setattr(S,"WORKER",GPUWorker())
    ready=S.health_ready()
    payload=json.loads(ready.body)
    assert ready.status_code==503
    assert payload["state"]=="error" and not payload["worker_alive"]
    assert "not running" in payload["last_error"]
