"""Experimental silent first-sentence preparation, outside the speech queue."""
import threading

class SpeechPreparation:
    def __init__(self,prepare,eligible,cancelled,emit=lambda *a:None):
        self._prepare=prepare
        self._eligible=eligible
        self._cancelled=cancelled
        self._emit=emit
        self._lock=threading.Lock()
        self._attempted=False
        self._closed=threading.Event()

    def offer(self,text):
        if self._closed.is_set() or self._cancelled() or not self._eligible():
            return False
        with self._lock:
            if self._attempted or self._closed.is_set():return False
            self._attempted=True
        def work():
            if self._closed.is_set() or self._cancelled() or not self._eligible():return
            try:
                receipt=self._prepare(text)
                # No candidate text, reasoning or raw response in telemetry.
                if isinstance(receipt,dict):
                    self._emit("tts_prepare",{"status":receipt.get("status"),
                               "prepared":receipt.get("prepared") is True,
                               "synth_time_s":receipt.get("synth_time_s")})
            except Exception:
                pass  # optimization failure never fails the answer
        threading.Thread(target=work,name="speech-prepare",daemon=True).start()
        return True

    def close(self):
        self._closed.set()
