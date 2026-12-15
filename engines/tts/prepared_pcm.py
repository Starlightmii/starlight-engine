"""One short, turn-scoped PCM candidate. Never plays or writes audio."""
import hashlib
import json
import threading
import time

MAX_PREPARE_CHARS = 96
MIN_PREPARE_CHARS = 16
MAX_PCM = 1024*1024
TTL = 8.0

def eligible_text(text):
    # Conservative subset of ordinary spoken text; not a semantic classifier.
    return (isinstance(text,str) and MIN_PREPARE_CHARS<=len(text)<=MAX_PREPARE_CHARS
            and text==text.strip() and not any(c in text for c in '<>`*#{}[]\n\r')
            and any(c.isalnum() for c in text))

def fingerprint(turn,voice,text,settings):
    raw=json.dumps([str(turn),voice,text,settings],sort_keys=True,ensure_ascii=False,default=str)
    return hashlib.sha256(raw.encode()).digest()

class PreparedPCM:
    def __init__(self,*,clock=time.monotonic):
        self._clock=clock
        self._lock=threading.Lock()
        self._entry=None

    def put(self,key,pcm,rate):
        if (not isinstance(pcm,bytes) or not 0<len(pcm)<=MAX_PCM or len(pcm)%2
                or type(rate) is not int or not 8000<=rate<=96000):
            return False
        with self._lock:
            self._entry=(key,pcm,rate,self._clock()+TTL)
        return True

    def take(self,key):
        with self._lock:
            entry=self._entry
            self._entry=None
        if entry and entry[0]==key and self._clock()<entry[3]:
            return entry[1],entry[2]
        return None

    def clear(self):
        with self._lock:self._entry=None
