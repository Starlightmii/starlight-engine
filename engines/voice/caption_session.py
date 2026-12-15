"""An expiring, fenced local-caption session, separate from the mic mute lease."""
from __future__ import annotations

import secrets
import threading
from mic_lease import boot_clock

OWNER="tui4:stt"


class CaptionSession:
    def __init__(self,ttl_s=8.0,clock=boot_clock):
        self.ttl_s=ttl_s
        self._clock=clock
        self._lock=threading.Lock()
        self._token=None
        self._until=0.0

    def _current(self):
        if self._clock()>=self._until:self._token=None
        return self._token

    def token(self):
        with self._lock:return self._current()

    def status(self):
        with self._lock:
            live=self._current() is not None
            return {"active":live,"owner":OWNER if live else None,"ttl_s":self.ttl_s}

    def request(self,action,owner,token=None,*,busy=False):
        if owner!=OWNER or action not in ("acquire","renew","release"):
            return 400,{"status":"error","error":"Invalid STT session action or owner."}
        with self._lock:
            live=self._current()
            if action=="acquire":
                if busy or live is not None:
                    return 409,{"status":"busy","error":"The microphone or another captions session is busy."}
                live=self._token=secrets.token_hex(16)
                self._until=self._clock()+self.ttl_s
                return 200,{"status":"ok","owner":OWNER,"token":live,"ttl_s":self.ttl_s}
            if not isinstance(token,str) or live is None or not secrets.compare_digest(token,live):
                return 409,{"status":"stale","error":"The captions session expired or changed."}
            if action=="release":
                self._token=None
            else:
                self._until=self._clock()+self.ttl_s
            return 200,{"status":"ok","owner":OWNER,"ttl_s":self.ttl_s}


CAPTIONS=CaptionSession()
