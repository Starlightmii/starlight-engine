"""Process entrypoint — env setup MUST happen before torch/nemo import."""
import json
import logging
import os
import sys
import time


def _setup_alloc_conf():
    conf = os.environ.get("PYTORCH_CUDA_ALLOC_CONF", "")
    if "expandable_segments" not in conf:
        conf = f"{conf},expandable_segments:True" if conf else "expandable_segments:True"
    os.environ["PYTORCH_CUDA_ALLOC_CONF"] = conf


_setup_alloc_conf()

import uvicorn  # noqa: E402

from asr_service.config import CFG  # noqa: E402


class JsonFormatter(logging.Formatter):
    def format(self, record):
        base = {
            "ts": time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(record.created)),
            "level": record.levelname,
            "logger": record.name,
        }
        msg = record.getMessage()
        try:
            obj = json.loads(msg)
            if isinstance(obj, dict):
                base.update(obj)
            else:
                base["msg"] = msg
        except Exception:
            base["msg"] = msg
        if record.exc_info:
            base["exc"] = self.formatException(record.exc_info)
        return json.dumps(base, default=str)


def main():
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(getattr(logging, CFG.log_level.upper(), logging.INFO))
    for name in ("nemo", "nemo_logger", "pytorch_lightning", "lightning", "lhotse",
                 "omegaconf", "hydra", "matplotlib", "urllib3", "asyncio"):
        logging.getLogger(name).setLevel(logging.WARNING)

    from asr_service.server import app

    # SERVER-SIDE KEEPALIVE (2026-10-18, revised after the reader/decoder split).
    #
    # Historical measurement (single-loop session): while decoding a sustained
    # stream the event loop stopped servicing protocol frames for longer than
    # uvicorn's default ws_ping_timeout of 20s. A client with a healthy socket
    # then got "1011 keepalive ping timeout" from a server that was merely
    # busy. Disabling the keepalive treated the symptom.
    #
    # FIXED at the source: the session now runs a reader task that ONLY
    # receives and enqueues (server.py _ws_reader/_ws_decoder), so the
    # transport keeps being read while the model decodes. The keepalive is
    # therefore BACK ON at uvicorn's defaults (ping 20s / pong deadline 20s).
    # We deliberately do not tune ping values to paper over stalls again: if
    # one returns, /health -> loop_lag attributes WHICH process stalled and
    # for HOW long (asr_service.server.LOOP_LAG).
    #
    # ASR_WS_PING_INTERVAL=sec still overrides; ASR_WS_PING_INTERVAL=none
    # disables the keepalive for debugging.
    _ws_kwargs: dict = {}
    _ws_ping = os.environ.get("ASR_WS_PING_INTERVAL", "").strip()
    if _ws_ping:
        try:
            _ws_kwargs["ws_ping_interval"] = float(_ws_ping)
        except ValueError:
            _ws_kwargs["ws_ping_interval"] = None  # explicit "none" disables
        else:
            _ws_kwargs["ws_ping_timeout"] = float(
                os.environ.get("ASR_WS_PING_TIMEOUT", str(float(_ws_ping) * 4)))
    logging.getLogger("asr_service.run").info("ws keepalive: %s", _ws_kwargs or "uvicorn defaults (ping 20s / pong 20s)")

    uvicorn.run(app, host=CFG.host, port=CFG.port, log_config=None,
                access_log=False, **_ws_kwargs)


if __name__ == "__main__":
    main()
