"""Freshness metadata shared by live telemetry routes; contains no configuration secrets."""
from datetime import datetime, timezone
import itertools
import threading
import uuid

INSTANCE_ID = uuid.uuid4().hex
_SEQUENCE = itertools.count(1)
_LOCK = threading.Lock()


def stamp():
    with _LOCK:
        return {
            "instance_id": INSTANCE_ID,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "sequence": next(_SEQUENCE),
        }


def resource_age(sampled_at, *, now=None):
    import time
    current = time.time() if now is None else now
    return {
        "resource_sampled_at": datetime.fromtimestamp(sampled_at, timezone.utc).isoformat(),
        "resource_age_s": round(max(0.0, current - sampled_at), 3),
    }
