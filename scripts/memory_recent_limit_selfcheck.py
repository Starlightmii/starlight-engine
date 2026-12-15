"""Self-check for the /memory/recent ?limit= fix (engines/core/engine.py).

The engine port (:8771) ships disabled, so this drives the handler directly with
a stub request/response over a throwaway vault fixture.

Run: python3 scripts/memory_recent_limit_selfcheck.py
"""
import asyncio
import importlib.util
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class _Req:
    def __init__(self, query):
        self.query = query


class _Resp:
    def __init__(self, payload, status=200):
        self.payload, self.status = payload, status


def _load_engine():
    spec = importlib.util.spec_from_file_location(
        "_engine_mod", ROOT / "engines" / "core" / "engine.py")
    assert spec and spec.loader, "cannot load engines/core/engine.py"
    mod = importlib.util.module_from_spec(spec)
    sys.modules["_engine_mod"] = mod
    spec.loader.exec_module(mod)
    return mod


def main() -> int:
    eng = _load_engine()
    made: list[_Resp] = []
    eng.web.json_response = lambda d, status=200: (made.append(_Resp(d, status)),
                                                   made[-1])[1]

    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "Wiki").mkdir()
        (Path(tmp) / "Wiki" / "log.md").write_text("".join(
            f"## [2026-09-{i:02d} 10:00] entry {i}\nsome description {i}\n\n"
            for i in range(1, 26)))
        real = eng.os.path.expanduser
        eng.os.path.expanduser = lambda p: tmp if "Starlight" in p else real(p)

        def call(query):
            made.clear()
            asyncio.run(eng.handle_memory_recent(_Req(query)))
            return made[-1]

        r = call({"limit": "3"})
        assert r.status == 200, r.payload
        assert r.payload["count"] == 3, f"limit=3 gave {r.payload['count']}"
        assert [e["title"] for e in r.payload["entries"]] == \
            ["entry 25", "entry 24", "entry 23"], "must stay newest-first"

        # no ?limit= keeps the documented default of 10
        assert call({}).payload["count"] == 10, "default must remain 10"

        # junk / out-of-range values clamp instead of exploding
        for bad, want in [("abc", 10), ("", 10), ("0", 1), ("-5", 1),
                          ("9999", 25), ("1e9", 10), ("2.9", 10),
                          (None, 10), ("50", 25)]:
            got = call({"limit": bad}).payload["count"]
            assert got == want, f"limit={bad!r} gave {got}, want {want}"

    print("memory/recent limit self-check: PASS "
          "(honors limit, clamps 1..200, default 10, newest-first)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
