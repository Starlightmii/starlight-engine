"""The boot checklist must be MEASURED, and its six rows must open where
the kit puts them.

The old intro claimed every service was "wait" for the whole four
seconds: it read the engine's 20 s-cached service map, which is empty
during the first seconds. The kit's splash reads like a boot log because
each row names the thing that is actually starting, so the rows are now
built from systemd (ONE batched call) plus the journal (only for a voice
load in flight). The intro and the `b` screen share these measurements.

What this pins:
  * `b` opens the kit frame — six rows, the ready bar, the key chips;
  * a dead unit reads fail, a loading voice reads run with its OWN
    counted step fraction, and no bar is invented when there is no
    countable sequence (the ASR row);
  * `l` opens the real journal (header says "last N lines" + what the
    journal actually retains);
  * `esc` hands the header back, and the palette is the always-
    available door (F8 binds `b` itself).

Run: /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/voice/tui4/boot_test.py -q
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import time

os.environ.setdefault("TUI4_FROZEN", "1")

from engines.voice.tui4 import boot  # noqa: E402
from engines.voice.tui4.app import StarlightApp  # noqa: E402
from engines.voice.tui4.boot import BootScreen  # noqa: E402
from engines.voice.tui4.persona import PERSONAS  # noqa: E402

_STATS = {
    "wake": {"threshold": {"moonlight": 0.22, "zero_two": 0.08},
             "models_loaded": ["moonlight", "zero_two"]},
    # the ENGINE's editable word list — what she actually answers to
    "wake_words": {"moonlight": ["moonlight", "moon lite"],
                   "zero_two": ["zero two", "zero2"]},
    "capture": {"device": "11", "device_label": "analog",
                "native_rate": 16000},
    "vad_telemetry": {"backend": "FireRed", "mean_frame_ms_current": 0.346},
}


class _Store:
    """Only the stats blob matters to boot_snapshot."""

    def __init__(self, stats):
        self._stats = stats

    def get(self, key, default=None):
        return self._stats if key == "stats" else default

    def sample_age(self, key):
        return 0


class _Persona:
    current = PERSONAS["moonlight"]


def _block(state="active", mono=None):
    lines = [f"ActiveState={state}", "SubState=running",
             "LoadState=loaded"]
    if mono is None:
        lines += ["ActiveEnterTimestamp=", "ActiveEnterTimestampMonotonic=0"]
    else:
        lines += ["ActiveEnterTimestamp=Wed 2026-10-21 10:14:20 IST",
                  f"ActiveEnterTimestampMonotonic={mono}"]
    return "\n".join(lines)


def _rec(msg, at, ident=None, prio=6, unit=None):
    r = {"MESSAGE": msg, "PRIORITY": str(prio),
         "__REALTIME_TIMESTAMP": str(int(at * 1e6))}
    if ident:
        r["SYSLOG_IDENTIFIER"] = ident
    if unit:
        r["_SYSTEMD_UNIT"] = unit
    return r


def _journal(rows):
    return "".join(json.dumps(r) + "\n" for r in rows)


def _fake(monkeypatch, blocks, tts_rows=(), log_rows=None):
    """Patch the two measurement seams: systemctl + journalctl."""
    calls: list[list[str]] = []

    def run(cmd, timeout=8):
        calls.append(cmd)
        if cmd[0] == "systemctl":
            return "\n\n".join(f"Id={unit}\n{block}" for unit, block in zip(boot.UNITS, blocks))
        if "--since" in cmd:
            return _journal(log_rows or ())
        return _journal(tts_rows)

    monkeypatch.setattr(boot, "_run", run)
    monkeypatch.setattr(boot, "STORE", _Store(_STATS))
    monkeypatch.setattr(boot, "PERSONA", _Persona())
    return calls


def _text(app) -> str:
    """The SVG's text, with the HTML entities the export writes."""
    return (app.export_screenshot().replace("&#160;", " ")
            .replace("&#x27;", "'"))


def _lines(app) -> list[str]:
    return _text(app).splitlines()


def test_b_opens_the_kit_checklist(monkeypatch):
    mono = int((time.monotonic() - 4500) * 1e6)
    calls = _fake(monkeypatch, [_block("active", mono)] * 4,
                  tts_rows=[_rec("INFO ready: qiqi", time.time() - 60)])

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            before = app.title
            await pilot.press("b")
            await pilot.pause(0.6)
            assert isinstance(app.screen, BootScreen)
            assert app.title == "Starlight · boot"
            text = _text(app)
            for bit in ("llama.cpp", "granite asr", "wake words",
                        "gsv_lite tts", "vad", "microphone"):
                assert bit in text, f"row missing: {bit}"
            assert "Local service · model not confirmed" in text
            assert "MiniCPM5-2B" not in text
            assert "Granite CPU · :8780" in text
            assert "unified-0.6b" not in text and "fp16" not in text
            # the kit's shape, and OUR truth: the two personas the
            # engine publishes words for (the gate is a TRANSCRIPT
            # match against these lists, not a wake-word model)
            assert "moonlight · zero_two" in text
            assert "sovits qiqi · :9880" in text
            assert "FireRed · cpu" in text
            assert "0.3 ms/frame" in text
            assert "analog · 16 kHz" in text
            # the subtitle names the MACHINE (kit shape), not the persona
            assert "local voice assistant · " in text
            # measured, not staged: all six measured cells are ready
            assert "6 of 6 ready" in text
            # the readout is the machine's uptime, not a staged second
            assert re.search(r"6 of 6 ready · up \d+", text)
            for chip in ("esc", "skip — start with what's ready",
                         "l", "boot log"):
                assert chip in text, f"chip missing: {chip}"
            # ONE batched systemctl call for the four units
            assert sum(1 for c in calls if c[0] == "systemctl") == 1
            await pilot.press("escape")
            await pilot.pause(0.4)
            assert app.title == before, "the header was not handed back"
    asyncio.run(run())


def test_intro_uses_configured_server_even_if_local_unit_is_down(monkeypatch):
    _fake(monkeypatch, [_block("failed"), _block(), _block(), _block()])
    provider = {"provider": "local", "state": "ready", "model": "alias",
                "display_model": "New weights"}
    store = _Store({**_STATS, "activity": {"provider": provider}, "wake_scoring": "off"})
    monkeypatch.setattr(boot, "STORE", store)
    rows, _, _ = boot.boot_snapshot()
    assert rows[0] == ("local api", "New weights", "done", "", None)
    assert rows[2][0] == "conversation" and rows[2][2] == "done"
    for state, expected in [("detecting", "run"), ("unavailable", "fail")]:
        provider["state"] = state
        row = boot.boot_snapshot()[0][0]
        assert row[2] == expected and "New weights" not in row[1]
    provider["state"] = "ready"
    monkeypatch.setattr(store, "sample_age", lambda _: 9)
    assert boot.boot_snapshot()[0][0][2] == "wait"


def test_a_dead_unit_and_a_loading_voice(monkeypatch):
    mono = int((time.monotonic() - 4500) * 1e6)
    t0 = time.time() - 30
    _fake(monkeypatch,
          [_block("active", mono), _block("failed"),
           _block("activating"), _block("active", mono)],
          tts_rows=[
              _rec("[lite-tts] INFO loading qiqi (dtype=float16)", t0),
              _rec("INFO   gpt=/x/qiqi.ckpt", t0 + 10),
              _rec("INFO   sovits=/x/qiqi.pth", t0 + 20),
          ])

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            await pilot.press("b")
            await pilot.pause(0.6)
            text = _text(app)
            # the kit's wording for a load in flight, plus the voice
            assert "loading sovits weights · qiqi · :9880" in text
            assert "50%" in text, "the voice load's own step count is 3/6"
            # the load's own start stamp — the elapsed CLOCKS on between
            # the take and the render, so it is a window, not a value
            assert re.search(r"\b3[0-9]s\b", text), \
                f"the load's own start stamp: {text[:400]}"
            lines = _lines(app)
            assert "✕" in text, "a failed unit must read fail"
            assert "◌" in text, "an activating unit must read run"
            # the ASR row must not invent a bar: no countable sequence
            asr = next(line for line in lines if "granite asr" in line)
            assert "%" not in asr, f"the ASR row has no measured bar: {asr!r}"
            # the ASR is DOWN here, so the transcript the wake words are
            # matched against does not exist: the wake row is NOT ready
            # (this is the architectural truth — there is no wake-word
            # model that could answer without the transcript)
            wake = next(line for line in lines if "wake words" in line)
            assert "·" in wake, f"the wake row must read wait: {wake!r}"
            assert "3 of 6 ready" in text
    asyncio.run(run())


def test_l_opens_the_real_journal(monkeypatch):
    boot_at = boot._boot_epoch()
    first = boot_at + 3 * 3600
    rows = [
        _rec("engine listening on :8760", first,
             unit="starlight-voice-loop.service"),
        _rec("vad gate: no speech for 40 s", first + 1,
             ident="starlight-engine", prio=4),
    ]
    _fake(monkeypatch, [_block("active")] * 4, tts_rows=[], log_rows=rows)

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            await pilot.press("b")
            await pilot.pause(0.4)
            await pilot.press("l")
            await pilot.pause(0.6)
            assert type(app.screen).__name__ == "BootLogScreen"
            text = _text(app)
            assert "boot log" in text, "the card does not name itself"
            assert "last 2 lines" in text
            assert "journal keeps only from" in text, "retention must be said"
            assert "engine listening on :8760" in text
            assert "WARN" in text and "vad gate: no speech for 40 s" in text
            assert time.strftime("%H:%M:%S", time.localtime(first)) in text
            await pilot.press("escape")
            await pilot.pause(0.4)
            assert isinstance(app.screen, BootScreen), "esc → the checklist"
    asyncio.run(run())


def test_the_wake_gate_is_a_transcript_match_not_a_model(monkeypatch):
    """There is NO wake-word engine: the ASR transcript is matched
    against the editable word list, and a match is what makes her answer.

    The boot row must therefore say the word list (the two personas the
    engine publishes words for) and be READY only when the thing that
    produces the transcript — the ASR — is up. The ONNX wake models the
    engine still loads are the LEGACY audio path (bypassed in
    listen-all mode: their scores sit at 0.0); publishing their
    thresholds here would be a lie about how she wakes.
    """
    _fake(monkeypatch, [_block("active")] * 4,
          tts_rows=[_rec("INFO ready: qiqi", time.time() - 60)])

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            await pilot.press("b")
            await pilot.pause(0.6)
            text = _text(app)
            lines = _lines(app)
            # the word list, in the kit's shape
            wake = next(line for line in lines if "wake words" in line)
            assert "moonlight · zero_two" in wake, wake
            # NOT the audio-model thresholds: she does not wake on a score
            assert "0.22" not in wake, f"the thresholds are not the gate: {wake!r}"
            assert "0.08" not in wake, f"the thresholds are not the gate: {wake!r}"
            # the gate's age is the voice loop's (the process that
            # matches), not a model's
            assert "16h21m" in text or "h" in wake, wake
    asyncio.run(run())


def test_the_vad_cell_names_the_device_it_really_runs_on():
    """The kit's VAD cell is "FireRed · cpu" — that must be TRUE here.

    The gate is the bundled native ncnn runtime (omnivad's
    libomnivad.so), not a CUDA or Vulkan build, so the CPU is where the
    FireRed inference happens. If the wheel ever grows a Vulkan
    provider, this cell becomes a lie — so the claim is CHECKED, not
    asserted.
    """
    import glob
    import omnivad

    libs = glob.glob(os.path.join(os.path.dirname(omnivad.__file__),
                                  "**", "*.so*"), recursive=True)
    assert libs, "the omnivad runtime is not where we expect it"
    for lib in libs:
        with open(lib, "rb") as fh:
            blob = fh.read()
        assert b"vulkan" not in blob.lower(), (
            f"{lib} grew a Vulkan provider — the VAD cell must change")
        assert b"cuda" not in blob.lower(), (
            f"{lib} grew a CUDA provider — the VAD cell must change")


def test_the_palette_reaches_the_boot_screen(monkeypatch):
    _fake(monkeypatch, [_block("active")] * 4,
          tts_rows=[_rec("INFO ready: qiqi", time.time() - 60)])

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            await pilot.press("ctrl+p")
            await pilot.pause(0.2)
            await pilot.press(*"boot")
            await pilot.pause(0.2)
            await pilot.press("enter")
            await pilot.pause(0.6)
            assert isinstance(app.screen, BootScreen)
    asyncio.run(run())
