"""The persona switcher must keep the KIT's frame and OUR facts.

The kit's r3-03-persona.svg is the reference. Its own numbers (0.72 /
0.86 / 0.35, "212 turns", the "clone a voice from a 10 s clip" tile) are
demo data and must never ship as ours:

  * the frame (card, 3-tile grid, keys row) lands on the kit's cells —
    the reference is parsed out of the kit SVG, x/12.2 = column,
    y/24.4 = row, so the comparison is against the KIT's bytes;
  * the current persona is FIRST and enter never switches away from it
    (the old screen parked the selection on moonlight even when zero_two
    was active);
  * every chip in the keys row is bound (space used to be advertised and
    dead — the setup-wizard class of lie);
  * the quote/traits/turns are the frozen fixture's measured values, not
    the kit's demo numbers;
  * space synthesises a real sample and RESTORES the active voice (the
    Lite server keeps exactly one voice resident);
  * e saves the full wake-word map through the engine and only then says
    saved; an empty list is refused before the network;
  * n opens the foundation screen — the two planned paths, nothing that
    claims a voice exists yet.

Run: /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
        engines/voice/tui4/persona_test.py -q
"""
from __future__ import annotations

import asyncio
import html
import json
import os
import re
from pathlib import Path

import pytest

os.environ.setdefault("TUI4_FROZEN", "1")

from engines.voice.tui4 import persona_screen  # noqa: E402
from engines.voice.tui4 import persona_stats  # noqa: E402
from engines.voice.tui4.app import StarlightApp  # noqa: E402
from engines.voice.tui4.persona import PERSONAS, PERSONA  # noqa: E402
from engines.voice.tui4.persona_screen import (  # noqa: E402
    PersonaEditScreen, PersonaScreen, VISION_DOC)
from engines.voice.tui4.store import STORE  # noqa: E402

KIT = (Path(__file__).resolve().parents[3] /
       "New Updates/starlight_ui_kit/shots/r3-03-persona.svg")

_WAKES = {"moonlight": ["moonlight", "moon lite"],
          "zero_two": ["zero two", "hey zero two", "darling"]}


def _cells(svg: str) -> dict[tuple[int, int], str]:
    body = svg.split("</style>")[-1]
    out: dict[tuple[int, int], str] = {}
    for attrs, txt in re.findall(r"<text\b([^>]*)>(.*?)</text>", body, re.S):
        x = re.search(r'x="([\d.]+)"', attrs)
        y = re.search(r'y="([\d.]+)"', attrs)
        if not x or not y:
            continue
        t = html.unescape(re.sub(r"<[^>]+>", "", txt)).replace("\xa0", " ")
        if not t:
            continue
        out[(round(float(y.group(1)) / 24.4 - 20 / 24.4),
             round(float(x.group(1)) / 12.2))] = t
    return out


def _find(cells: dict, needle: str, min_row: int = 0):
    for (row, col), text in sorted(cells.items()):
        if row >= min_row and needle in text:
            return row, col
    return None


def _row_text(cells: dict, row: int) -> str:
    return "".join(t for (r, _), t in sorted(cells.items()) if r == row)


def _text(app) -> str:
    return "".join(_cells(app.export_screenshot()).values())


def _seed(wakes=None) -> None:
    """Give the app the engine's wake-word map (GET /stats shape)."""
    STORE._set("stats", {"wake_words": dict(wakes or _WAKES)}, "test")


def _open(app, pilot):
    async def go():
        await pilot.press("ctrl+alt+p")
        await pilot.pause(0.8)
    return go()


# ── the pure measurement ────────────────────────────────────────────
def test_measure_is_her_own_words():
    now = 1_750_000_000.0
    recs = [
        {"ts": now - 50, "persona": "moonlight",
         "assistant": "I'm here. Take care of yourself.",
         "meta": {"spoken": True}},
        {"ts": now - 40, "persona": "moonlight",
         "assistant": "Good night, love.", "meta": {"spoken": False}},
        {"ts": now - 30, "persona": "zero_two",
         "assistant": "Hello~! Took you long enough, darling.",
         "meta": {"spoken": True}},
        {"ts": now - 20, "persona": "zero_two",
         "assistant": "Don't be silly, haha.", "meta": {"spoken": True}},
    ]
    out = persona_stats.measure(recs)
    ml = out["personas"]["moonlight"]
    zt = out["personas"]["zero_two"]
    assert ml["turns"] == 2 and zt["turns"] == 2
    assert ml["last_reply"] == "Good night, love."
    assert zt["last_reply"] == "Don't be silly, haha."
    # one count per reply: "darling" is both warmth and tease
    assert ml["warmth"] == 1.0 and ml["tease_share"] == 0.0
    assert zt["warmth"] == 0.5 and zt["tease_share"] == 1.0
    assert [n for n, _ in persona_stats.traits(ml)] == [
        "warmth", "tease", "verbosity"]


def test_tailer_reads_only_new_bytes(tmp_path, monkeypatch):
    log = tmp_path / "conversations.jsonl"
    log.write_text(json.dumps({"ts": 1, "persona": "moonlight",
                               "assistant": "love"}) + "\n")
    tail = persona_stats._Tailer(str(log))
    snap = tail.refresh()
    assert snap["personas"]["moonlight"]["turns"] == 1
    # a partial line is held, not parsed, and not lost
    with log.open("a") as f:
        f.write(json.dumps({"ts": 2, "persona": "moonlight",
                            "assistant": "care"})[:10])
    snap = tail.refresh()
    assert snap["personas"]["moonlight"]["turns"] == 1
    with log.open("a") as f:
        f.write(json.dumps({"ts": 2, "persona": "moonlight",
                            "assistant": "care"})[10:] + "\n")
    snap = tail.refresh()
    assert snap["personas"]["moonlight"]["turns"] == 2
    # rotation resets instead of double-counting
    log.write_text(json.dumps({"ts": 3, "persona": "zero_two",
                               "assistant": "haha"}) + "\n")
    snap = tail.refresh()
    assert snap["personas"]["zero_two"]["turns"] == 1
    assert snap["personas"].get("moonlight", {}).get("turns", 0) == 0


# ── the frame ───────────────────────────────────────────────────────
def test_frame_lands_on_the_kits_cells():
    if not KIT.exists():
        pytest.skip("kit reference shot not present")
    kit = _cells(KIT.read_text())
    kit_title = _find(kit, "Switch persona")
    kit_tile = _find(kit, "♛ zero_two")
    kit_keys = _find(kit, "switching takes")
    kit_sub = _find(kit, "ctrl+alt+p")
    kit_plus = _find(kit, "+", min_row=10)
    assert kit_title and kit_tile and kit_keys and kit_sub and kit_plus

    async def run():
        _seed()
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            PERSONA.current = PERSONAS["moonlight"]
            PERSONA._fade_from = None
            await _open(app, pilot)
            ours = _cells(app.export_screenshot())
            assert _find(ours, "Switch persona") == kit_title
            tile = _find(ours, "♛ MOONLIGHT")
            keys = _find(ours, "her traits are measured")
            assert tile and tile[0] == kit_tile[0] and tile[1] == kit_tile[1]
            assert keys and keys[0] == kit_keys[0] and keys[1] == kit_keys[1]
            assert _find(ours, "ctrl+alt+p") == kit_sub
            assert _find(ours, "+", min_row=10) == kit_plus
            # the keys row's chips are the kit's four
            row = _row_text(ours, kit_keys[0])
            for chip in ("←→", "pick", "space", "hear sample", "e", "edit",
                         "enter", "switch"):
                assert chip in row
            # the third tile is OURS: honest, no clone claim
            assert "new persona" in _text(app)
            assert "planned" in _text(app)
            assert "10 s clip" not in _text(app)
    asyncio.run(run())


# ── selection ───────────────────────────────────────────────────────
def test_current_persona_is_first_and_enter_never_switches_away():
    async def run():
        _seed()
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            PERSONA.current = PERSONAS["zero_two"]
            PERSONA._fade_from = None
            await _open(app, pilot)
            screen = app.screen
            assert isinstance(screen, PersonaScreen)
            assert screen._keys[0] == "zero_two"
            assert screen._sel == 0
            text = _text(app)
            assert "♛ ZERO TWO" in text
            before = PERSONA.current.key
            await pilot.press("enter")
            await pilot.pause(0.4)
            assert PERSONA.current.key == before == "zero_two"
    asyncio.run(run())


def test_tiles_show_measured_data_not_the_kits_demo():
    async def run():
        _seed()
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            PERSONA.current = PERSONAS["moonlight"]
            PERSONA._fade_from = None
            await _open(app, pilot)
            text = _text(app)
            # frozen fixture: 6 moonlight turns, 4 zero_two turns
            assert "6 turns" in text and "4 turns" in text
            assert "today" in text and "last used" in text
            assert "“Sleep well.”" in text
            assert "“Don't be silly, haha.”" in text
            # the measured bars (fixture values, computed by measure())
            # label + value share a row in the tile
            rows = {r: _row_text(_cells(app.export_screenshot()), r)
                    for r in range(44)}
            assert any("warmth" in ln and "0.33" in ln
                       for ln in rows.values()), rows
            assert any("tease" in ln and "1.00" in ln
                       for ln in rows.values()), rows
            assert any("verbosity" in ln and "0.19" in ln
                       for ln in rows.values()), rows
            # the voice identity + residency
            assert "Starlight GGML · qiqi_tts · resident" in text
            assert "Starlight GGML · mi_tts · idle" in text
            # the engine's words, not a threshold map
            assert "answers to" in text
            assert "moonlight · moon lite" in text
            assert "answers to zero two · hey zero two" in text
            assert "darling" in text
            # the kit's demo numbers never ship
            for fake in ("0.72", "0.86", "0.35", "212 turns", "1 480 turns"):
                assert fake not in text, f"kit demo value leaked: {fake}"
    asyncio.run(run())


def test_every_advertised_chip_is_bound():
    keys = {b[0] for b in PersonaScreen.BINDINGS}
    for chip in ("left", "right", "space", "e", "n", "enter", "escape"):
        assert chip in keys, f"chip not bound: {chip}"
    assert {b[0] for b in PersonaEditScreen.BINDINGS} == {"escape"}


# ── space: a real sample, then the resident voice is restored ──────
def test_space_samples_and_restores_the_active_voice(monkeypatch):
    posts: list[tuple[str, dict]] = []

    def fake_post(url, payload, timeout=8.0):
        posts.append((url, dict(payload)))
        if url.endswith("/say"):
            return True, {"synth_time_s": 0.42, "played": True}
        return True, {"ok": True}

    monkeypatch.setattr(persona_screen, "_post", fake_post)

    async def run():
        _seed()
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            PERSONA.current = PERSONAS["moonlight"]
            PERSONA._fade_from = None
            await _open(app, pilot)
            await pilot.press("right")       # zero_two (not the active one)
            await pilot.pause(0.3)
            await pilot.press("space")
            for _ in range(60):
                await pilot.pause(0.05)
                if len(posts) >= 4:
                    break
            urls = [u.rsplit("/", 1)[-1] for u, _ in posts]
            assert urls == ["enable", "say", "disable", "enable"], urls
            say = posts[1][1]
            assert say["voice"] == "zero_two" and say["play"] is True
            assert say["text"] == "Don't be silly, haha."
            # the sample evicted moonlight → it must be put back
            assert posts[2][1]["voice"] == "zero_two"
            assert posts[3][1]["voice"] == "qiqi"
    asyncio.run(run())


# ── e: the wake words go through the engine, nothing else ─────────
def test_edit_saves_the_full_wake_map(monkeypatch):
    posts: list[dict] = []

    def fake_post(url, payload, timeout=8.0):
        posts.append(dict(payload))
        return True, {"changed": {"wake_words": payload["wake_words"]}}

    monkeypatch.setattr(persona_screen, "_post", fake_post)

    async def run():
        _seed()
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            PERSONA.current = PERSONAS["moonlight"]
            PERSONA._fade_from = None
            await _open(app, pilot)
            await pilot.press("e")
            await pilot.pause(0.5)
            screen = app.screen
            assert isinstance(screen, PersonaEditScreen)
            text = _text(app)
            assert "fixed per persona" in text
            screen._save("hey star, star")
            for _ in range(40):
                await pilot.pause(0.05)
                if posts:
                    break
            assert len(posts) == 1
            words = posts[0]["wake_words"]
            # the OTHER persona's list survives the write
            assert words["zero_two"] == _WAKES["zero_two"]
            assert words["moonlight"] == ["hey star", "star"]
            await pilot.pause(0.3)
            assert type(app.screen).__name__ == "PersonaScreen", \
                "the editor must close only after a save"
            assert "hey star · star" in _text(app)
    asyncio.run(run())


def test_edit_refuses_an_empty_word_list(monkeypatch):
    posts: list[dict] = []
    monkeypatch.setattr(persona_screen, "_post",
                        lambda *a, **k: posts.append(a) or (True, {}))

    async def run():
        _seed()
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            await _open(app, pilot)
            await pilot.press("e")
            await pilot.pause(0.4)
            app.screen._save(" ,  , ")
            await pilot.pause(0.2)
            assert posts == [], "an empty list must never reach the engine"
            assert "can't be empty" in _text(app)
    asyncio.run(run())


# ── n: the foundation + the written vision ─────────────────────────
def test_new_persona_is_a_foundation_not_a_fake_feature():
    async def run():
        _seed()
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.4)
            await _open(app, pilot)
            await pilot.press("n")
            await pilot.pause(0.6)
            assert type(app.screen).__name__ == "NewPersonaScreen"
            text = _text(app)
            assert "quick voice" in text and "trained voice" in text
            assert "reference clip" in text
            assert "auto-tuned training run" in text
            assert VISION_DOC in text
            assert "planned" in text and "nothing is built yet" in text
            assert "10 s clip" not in text
            await pilot.press("escape")
            await pilot.pause(0.4)
            assert type(app.screen).__name__ == "PersonaScreen"
    asyncio.run(run())
