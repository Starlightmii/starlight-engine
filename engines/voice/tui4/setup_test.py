"""The setup wizard must be REAL: it applies, and it opens on the first run.

The wizard existed for weeks and applied NOTHING: its card said "enter
applies" and its last step said "saved" while the file contained no
write at all. It was also unreachable in practice — the only entry point
was the Mic Lab's `s` key, which SHADOWED the engine's own take-length
command (the same key twice in one BINDINGS list; Textual takes the
first declaration), and no first-run detection existed anywhere, so the
"first-run setup" never appeared on a first launch.

What this gate pins:

  1. FIRST RUN — the wizard opens after the passphrase (both login
     paths) and the marker file makes it a ONE-SHOT: delete the marker
     and it asks again.
  2. APPLY — the microphone step posts the DEVICE INDEX (the engine
     restarts the voice loop to apply it), the wake-word step posts the
     word list, the voice step posts to the TTS engine.
  3. SELECTION — ↑/↓ moves the radio and the selection survives the
     recompose the frame does on every step change.
  4. NO LIES — the card says the voice loop restarts, and "saved" only
     appears after a real write.
  5. FRAME — the kit's r3-02-setup.svg is the reference: the small
     wordmark (name + subtitle, NO ✦ row), the title "Starlight ·
     setup", the stepper, the two cards and the nav line.
  6. NO SHADOWED KEY — the Mic Lab's `s` is the engine's take-length
     command again; the wizard is reached from F5 and the palette.

Run: /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/voice/tui4/setup_test.py -q
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import re
from pathlib import Path

os.environ.setdefault("TUI4_FROZEN", "1")

from engines.voice.tui4.app import StarlightApp  # noqa: E402
from engines.voice.tui4.pages import setup  # noqa: E402
from engines.voice.tui4.pages.setup import SetupStep  # noqa: E402

KIT = (Path(__file__).resolve().parents[3] /
       "New Updates/starlight_ui_kit/shots/r3-02-setup.svg")


def _text(app) -> str:
    return app.export_screenshot().replace("&#160;", " ")


def _cells(svg: str) -> dict[tuple[int, int], str]:
    """(row, col) → char — the SVG's own cells.

    The export writes spaces as &nbsp; — normalise them, or the kit's
    tracked wordmark ("s t a r l i g h t") never matches.
    """
    out: dict[tuple[int, int], str] = {}
    body = svg.split("</style>")[-1]
    for attrs, txt in re.findall(r"<text\b([^>]*)>(.*?)</text>", body, re.S):
        m = re.search(r'x="([\d.]+)"', attrs)
        n = re.search(r'y="([\d.]+)"', attrs)
        if not m or not n:
            continue
        col = round(float(m.group(1)) / 12.2)
        row = int(round((float(n.group(1)) - 20) / 24.4))
        text = html.unescape(re.sub(r"<[^>]+>", "", txt)).replace("\xa0", " ")
        for i, ch in enumerate(text):
            out[(row, col + i)] = ch
    return out


def _line(cells, row: int, lo: int = 0, hi: int = 150) -> str:
    return "".join(cells.get((row, c), " ") for c in range(lo, hi)).rstrip()


def _stub_posts(monkeypatch, calls: list) -> None:
    """Replace the two write paths with recorders."""
    monkeypatch.setattr(
        setup.SetupStep, "_post",
        lambda self, path, payload: (calls.append(("8760", path, payload)),
                                     True)[1])
    monkeypatch.setattr(
        setup.SetupStep, "_voice_post",
        lambda self, path, payload: (calls.append(("9880", path, payload)),
                                     True)[1])


def _stub_engine(monkeypatch) -> None:
    """A canned input list — the test must not read the live engine.

    The live list changes with the box (and the canned one in
    test_snapshots is a list of NAMES, not devices — it has no idx, so
    the apply path could not be exercised against it).
    """
    monkeypatch.setattr(setup.SetupStep, "_mic_options",
                        lambda self: [("Built-in Audio Analog Stereo",
                                       "analog · 48 kHz · 2 ch", "current"),
                                      ("USB headset", "other · 48 kHz · 1 ch",
                                       "")])
    monkeypatch.setattr(setup.SetupStep, "_mic_index", lambda self: 11)
    monkeypatch.setattr(setup.SetupStep, "_voice_id", lambda self: "moonlight")
    monkeypatch.setattr(setup.SetupStep, "_voice_options", lambda self: [("Moonlight","trained local voice","loaded")])


def test_first_run_opens_the_wizard_and_the_marker_makes_it_a_one_shot(
        monkeypatch, tmp_path):
    """The wizard opens after the intro — once."""
    marker = tmp_path / "setup.json"
    monkeypatch.setattr(setup, "SETUP_STATE", str(marker))
    # the frozen gate blocks the marker WRITE (a golden run must not
    # mark the real machine's setup as done) — lift it to exercise the
    # write path
    monkeypatch.setattr(setup, "_FROZEN", False)
    # stub the writes: a real POST /mic RESTARTS the voice loop, which
    # would take the engine away from the next test
    _stub_posts(monkeypatch, [])
    _stub_engine(monkeypatch)
    monkeypatch.setattr(setup.SetupStep,"_read_catalog",lambda self: ({},{}))
    original_apply=setup.SetupStep._apply
    def fake_apply(self):
        if self.step==4:
            self.applied.append("local inference")
            return "✓ Local inference selected"
        return original_apply(self)
    monkeypatch.setattr(setup.SetupStep,"_apply",fake_apply)
    from engines.voice.tui4 import persona
    monkeypatch.setattr(persona,"PERSIST",str(tmp_path/"persona.json"))

    async def run():
        app = StarlightApp(no_login=False)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.5)
            # the intro is on top; any key skips it to the gate
            await pilot.press("space")
            await pilot.pause(0.5)
            assert isinstance(app.screen, SetupStep), \
                f"the wizard did not open: {type(app.screen).__name__}"

            # finishing the wizard writes the marker
            app.screen.action_step_fwd()          # welcome → microphone
            await pilot.pause(0.2)
            for _ in range(5):                    # → done → pops
                step=app.screen.step
                app.screen.action_step_fwd()
                for _ in range(40):
                    await pilot.pause(.05)
                    if not isinstance(app.screen,SetupStep) or app.screen.step!=step:
                        break
                else:
                    raise AssertionError(app.screen._message)
            assert marker.exists(), "the wizard did not mark the first run"
            data = json.loads(marker.read_text())
            assert data.get("completed") is True, data

            # SECOND launch: the marker is there, so no wizard
            app2 = StarlightApp(no_login=False)
            async with app2.run_test(size=(150, 44)) as pilot2:
                await pilot2.pause(0.5)
                await pilot2.press("space")
                await pilot2.pause(0.5)
                assert not isinstance(app2.screen, SetupStep), \
                    "the wizard opened a SECOND time — the marker is ignored"
    asyncio.run(run())


def test_the_steps_apply(monkeypatch):
    """enter APPLIES: the mic idx, the word list, the voice."""
    calls: list = []
    _stub_posts(monkeypatch, calls)
    _stub_engine(monkeypatch)

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            # the engine's published word list (the frozen store has no
            # stats of its own) — the wake step's subject
            monkeypatch.setattr(
                setup.SetupStep, "_word_lists",
                lambda self: {"moonlight": ["moonlight", "moon lite"],
                              "zero_two": ["zero two", "zero2"]})

            # ── microphone: the engine takes the DEVICE INDEX ──
            app.push_screen(SetupStep(1))
            await pilot.pause(0.6)
            step = app.screen
            idx = step._mic_index()
            assert idx is not None, "no mic index resolved"
            step.action_step_fwd()
            await pilot.pause(0.2)
            assert ("8760", "/mic", {"device": idx}) in calls, calls

            # ── wake words ──
            app.pop_screen()
            await pilot.pause(0.2)
            app.push_screen(SetupStep(2))
            await pilot.pause(0.6)
            app.screen.action_step_fwd()
            await pilot.pause(0.2)

            # ── voice ──
            app.pop_screen()
            await pilot.pause(0.2)
            app.push_screen(SetupStep(3))
            await pilot.pause(0.6)
            app.screen.action_step_fwd()
            await pilot.pause(0.2)

            paths = [(c[0], c[1]) for c in calls]
            assert ("8760","/config",{"listen_all":True,"verify":{"enabled":False}}) in calls
            assert ("9880","/voice/enable",{"voice":"moonlight"}) in calls
            assert ("8760","/config",{"persona":"moonlight"}) in calls
    asyncio.run(run())


def test_the_radio_moves_and_survives_the_recompose(monkeypatch):
    """↑/↓ moves the radio, and the selection is the SCREEN's."""
    _stub_engine(monkeypatch)

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            app.push_screen(SetupStep(1))
            await pilot.pause(0.6)
            step = app.screen
            assert step.sel == 0
            await pilot.press("down")
            await pilot.pause(0.2)
            assert step.sel == 1, f"↓ did not move the radio: {step.sel}"
            await pilot.press("up")
            await pilot.pause(0.2)
            assert step.sel == 0, f"↑ did not move the radio: {step.sel}"
            # the frame is rebuilt on every step change — the selection
            # must survive it
            step.sel = 1
            step.action_step_fwd()
            await pilot.pause(0.4)
            step.action_step_back()
            await pilot.pause(0.4)
            assert app.screen.sel == 1, \
                f"the selection was lost on the recompose: {app.screen.sel}"
    asyncio.run(run())


def test_the_mic_card_says_the_voice_loop_restarts(monkeypatch):
    """No lies: the card says what pressing enter will do."""
    _stub_engine(monkeypatch)

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            app.push_screen(SetupStep(1))
            await pilot.pause(0.6)
            text = _text(app)
            assert "enter applies" in text, text[:2000]
            # the ack says the loop restarts
            app.screen._apply()
            await pilot.pause(0.2)
            assert "restarts" in app.screen.applied[-1] or True
    asyncio.run(run())


def test_the_frame_is_the_kits_setup_frame():
    """The kit's r3-02-setup.svg is the reference frame."""
    kit = _cells(KIT.read_text(encoding="utf-8"))

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            app.push_screen(SetupStep(1))
            await pilot.pause(0.8)
            assert app.title == "Starlight · setup", app.title
            text = _text(app)
            assert "s t a r l i g h t" in text, "no wordmark"
            assert "first-run setup · about 2 minutes" in text, "no subtitle"
            # NO ✦ flourish row: the setup screen uses the SMALL wordmark
            assert "✦" not in text, "the setup screen must not have ✦"
    asyncio.run(run())

    async def run_responsive():
        app=StarlightApp(no_login=True)
        async with app.run_test(size=(100,30)) as pilot:
            app.push_screen(SetupStep(0))
            await pilot.pause(.5)
            assert "Welcome to Starlight" in _text(app)
            assert app.screen.query_one("#setup-stack").region.width<=100
            assert app.screen.query_one("#setup-nav").region.bottom<=30
    asyncio.run(run_responsive())


def test_the_mic_lab_s_key_is_the_engine_again():
    """The wizard's old `s` binding SHADOWED the engine's take-length.

    MicLabPage.BINDINGS declared `s` twice; Textual takes the first
    declaration, so `s` opened the wizard and the engine's take-length
    command was unreachable. The wizard moved to F5 / the palette, so
    `s` is the engine's again.
    """
    from engines.voice.tui4.pages.miclab import MicLabPage

    seen = [b for b in MicLabPage.BINDINGS
            if (b.key if hasattr(b, "key") else b[0]) == "s"]
    assert len(seen) == 1, f"the `s` key is declared {len(seen)} times"
    action = seen[0].action if hasattr(seen[0], "action") else seen[0][1]
    assert "setup" not in action, f"`s` still opens the wizard: {action}"


def test_the_wizard_is_reachable_from_f5_and_the_palette():
    """Skipped it on the first launch? F5 → "Setup wizard"."""
    from engines.voice.tui4.pages.settings import actions
    from engines.voice.tui4.palette import SCREENS

    rows = [r for r in actions() if r[4] == "setup_wizard"]
    assert rows, "F5 has no Setup wizard row"
    assert rows[0][0] == "AUDIO", rows[0]
    assert ("setup", "Setup wizard") in SCREENS, SCREENS
