"""F5 control-surface invariants — the logic the renderer depends on.

Kept deliberately small. These are the rules that, if broken, make the screen
lie: a knob vanishing from the surface entirely, two different status channels
being compared as if they were one number, or a preset re-posting values that
already match.

Run: /opt/starlight-venvs/moonlight-v2/bin/python -m pytest \
       engines/voice/tui4/settings_f5_test.py -q
"""
# Same repo-wide artifact documented at the top of pages/settings.py: this
# Pyright instance does not honour pyrightconfig.json's venvPath/extraPaths, so
# EVERY `engines.*` import is reported unresolved (test_snapshots.py shows 11
# identical findings while passing 8/8). Verified resolved at runtime instead:
#   pytest engines/voice/tui4/settings_f5_test.py -q  ->  7 passed
# pyright: reportMissingImports=false
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("TUI4_FROZEN", "1")     # never touch the live engine

from engines.voice.tui4.pages import settings as S  # noqa: E402
from engines.voice.tui4.store import STORE  # noqa: E402


@pytest.fixture(autouse=True)
def _seed_stats():
    """Deterministic /stats for the registry's live readouts.

    The F5 structural tests assert cycle rows sit on a real
    option (llm_mode in {omni,local,both}, ...). With the
    engine offline the store holds no /stats, so llm_mode
    renders n/a and the assertion fails — the test had silently
    depended on a live :8760. Seed the one field the cycle rows
    read so the suite is deterministic with the engine down too.
    """
    STORE._set("stats", {"llm_mode": "omni"}, "/stats")
    yield
    STORE._set("stats", None, "/stats")


def rows():
    return S.actions(force=True)


def rows_with_overrides(overrides):
    """The posed frame: the same rows, the host's readings pinned."""
    return S.actions(force=True, overrides=overrides)


def test_every_key_has_a_group_and_a_doc():
    """A key with no group falls out of GROUP_ORDER and vanishes from the
    whole surface — silently, because the registry still lists it."""
    keys = {r[4] for r in rows()}
    assert keys == set(S.GROUP_OF), keys ^ set(S.GROUP_OF)
    assert keys == set(S.DOCS), keys ^ set(S.DOCS)
    for g in set(S.GROUP_OF.values()):
        assert g in S.GROUP_ORDER, g
        assert g in S.GROUP_FLAVOUR, g


def test_channels_are_never_compared_across_kinds():
    """/stats 'up' (port health) vs /config 'on' (a switch) is not a mismatch.
    Treating it as one flagged 21 of 46 rows as broken on a healthy engine."""
    assert S.live_channel("on", "up") == "health"
    assert S.live_channel("on", "idle") == "state"
    assert S.live_channel("analog", "0.01") == "reading"
    assert S.live_channel("0.30", "1.00") == "value"
    assert S.disagrees("on", "up") is False            # different channel
    assert S.disagrees("0.30", "0.30") is False        # agreement
    assert S.disagrees("0.30", "1.00") is True         # real drift
    assert S.disagrees("listen-all", "0.00") is False  # mode vs a score


def test_preset_plan_only_contains_what_must_change():
    """Applying a preset twice must be a no-op, not a POST storm: every key in
    the plan has to differ from its target right now."""
    val = {r[4]: r[2] for r in rows()}
    for name, bundle in S.PRESET_BUNDLES.items():
        plan = S.bundle_plan(name, rows())
        for key, want in plan:
            cur = str(val[key]).lower()
            if want is None:
                assert cur not in ("on", "up"), (name, key, cur)
            else:
                assert cur != str(want).lower(), (name, key, cur)
        assert len(plan) <= len(bundle)


def test_preset_keys_are_real_actions():
    """A bundle naming a key the registry does not have would dead-end in
    run()'s 'unknown action' branch mid-apply."""
    keys = {r[4] for r in rows()}
    for name, bundle in S.PRESET_BUNDLES.items():
        assert name in S.PRESET_DESC
        for key, _want, _cyc in bundle:
            assert key in keys, (name, key)


def test_sliders_contain_the_registry_value():
    """A range that cannot hold the real value clips the bar to an end and
    misreports the knob's position."""
    val = {r[4]: r[2] for r in rows()}
    for key, (lo, hi, _stp, ref) in S.SLIDERS.items():
        assert key in val, key
        assert lo <= ref <= hi, (key, "reference", ref, lo, hi)
        v = S._num_or_none(val[key])
        assert v is not None, (key, val[key])
        assert lo <= v <= hi, (key, "live value", v, lo, hi)


def test_pill_options_are_the_real_cycle_order():
    """Keys listed in PILLS must actually be cycle rows, and must walk the
    order run() steps through — otherwise the strip highlights nothing.

    asr_device is the one PILLS key that can render LIVE: on the service
    backend (P1 default) it displays the watchdog-critical :8780 unit and
    is read-only — the gpu/cpu/off cycle only drives the legacy parakeet
    units, so the pill strip is absent there by design."""
    reg = {r[4]: (r[2], r[3]) for r in rows()}
    for key, opts in S.PILLS.items():
        assert key in reg, key
        kind = reg[key][1]
        if kind == "live":
            assert key == "asr_device", (key, kind)
            continue
        assert kind == "cycle", (key, kind)
        cur = str(reg[key][0]).lower().replace("-", " ")
        assert any(cur == o.lower() or cur.startswith(o.lower())
                   or o.lower().startswith(cur) for o in opts), (key, cur, opts)


def test_validate_flags_a_known_bad_combination():
    """AEC off reliably lets her interrupt her own voice — the one combination
    worth a warning even when every individual value looks fine."""
    rs = [("VOICE", "AEC", "off", "toggle", "aec")]
    assert any("echo" in m for _sev, m in S.validate(rs)), S.validate(rs)
    # severity is only ever one of the two glyphs the renderer knows
    for sev, _m in S.validate(rows()):
        assert sev in ("warn", "bad"), sev


if __name__ == "__main__":
    fails = []
    for name, fn in sorted(globals().items()):
        if name.startswith("test_") and callable(fn):
            try:
                fn()
                print(f"PASS {name}")
            except Exception as exc:
                fails.append(name)
                print(f"FAIL {name}: {exc}")
    print("ALL PASS" if not fails else f"FAILURES: {fails}")


# ── the kit's F5 frame (goal-05) ──────────────────────────────────────
def test_the_kits_five_sections_lead_the_rail():
    """The kit's taxonomy is Audio · Wake & VAD · ASR · Voice · Interface.

    Our rail leads with those five (in the kit's order) and keeps our own
    sections after them — the kit's frame reads from the top, so the top
    has to be the kit's.
    """
    order = list(S.GROUP_ORDER)
    assert order[:5] == ["AUDIO", "WAKE & VAD", "ASR", "VOICE", "INTERFACE"]
    # our extras survive, after the kit's five
    for g in ("BARGE-IN", "ASSISTANT", "BRAIN", "IDENTITY", "MEMORY"):
        assert g in order
        assert order.index(g) > 4
    # the rail's names are the kit's casing, not .title()'s
    labels = S.GROUP_LABEL
    assert labels["WAKE & VAD"] == "Wake & VAD"
    assert labels["ASR"] == "ASR"
    assert labels["VOICE"] == "Voice"


def test_the_kits_rows_are_ours_under_its_names():
    """The kit's row names, on our rows: the same facts, friendlier words."""
    names = {r[4]: r[1] for r in rows()}
    assert names["mic"] == "Input device"
    assert names["aec"] == "Echo cancel"
    assert names["wake_moon"] == "Wake threshold · moonlight"
    assert names["vad_sil"] == "End-of-turn silence"
    assert names["asr_backend"] == "Backend"
    assert names["asr_stream"] == "Live captions"
    # ours stays where the kit is vaguer — the name says what the knob is
    assert names["vad_gate_thr"] == "VAD gate threshold"


def test_overrides_pin_the_hosts_readings():
    """The posed frame (the frozen golden) pins the machine's values.

    The rows stay code-owned; only the readings that came from a config
    file, a live probe or the saved persona are pinned — otherwise the
    golden changes when the host does.
    """
    live = {r[4]: r[2] for r in rows()}
    posed = {r[4]: r[2]
             for r in rows_with_overrides({"wake_moon": "0.22",
                                          "tts_health": "ok"})}
    assert posed["wake_moon"] == "0.22"
    assert posed["tts_health"] == "ok"
    # every other row is untouched
    for key, val in live.items():
        if key not in ("wake_moon", "tts_health"):
            assert posed[key] == val, key


def test_the_wake_threshold_is_the_default_selection():
    """The kit's frame is posed on the wake threshold: the detail card
    explains that row, and the rail highlights Wake & VAD."""
    from engines.voice.tui4.pages.settings_kit import SettingsKitPage
    assert SettingsKitPage.DEFAULT_KEY == "wake_moon"
    # the key exists, is in the registry and belongs to the kit's group
    assert "wake_moon" in S.GROUP_OF
    assert S.GROUP_OF["wake_moon"] == "WAKE & VAD"


def test_the_arrow_keys_move_the_selection():
    """The footer has advertised "↑↓ move" since the kit rebuild — but
    nothing handled it, so the selection never moved and the rail's
    highlight stayed on the first section forever."""
    import asyncio

    from engines.voice.tui4.app import StarlightApp

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.3)
            # switch the page the way the app does (the boot's own
            # page-switch would otherwise land AFTER the test and hide
            # the page again — a hidden widget gets no keys)
            pilot.app.action_page("settings")
            await pilot.pause(0.3)
            page = pilot.app.query_one("#page-settings")
            page._apply_rows(S.actions(force=True))
            page.focus()          # the keys go to the focused widget
            await pilot.pause(0.1)
            assert pilot.app.focused is page, pilot.app.focused
            title = page.query_one("#set-help").border_title
            nav = page.query_one("#set-nav")
            assert title == "Wake threshold · moonlight"
            assert nav.highlighted == 1          # Wake & VAD
            await pilot.press("down")
            await pilot.pause(0.1)
            assert page.query_one("#set-help").border_title != title
            # the rail follows the selection
            assert nav.highlighted in (0, 1, 2)
            await pilot.press("up")
            await pilot.pause(0.1)
            assert page.query_one("#set-help").border_title == title
    asyncio.run(run())


# ── the kit's F5 frame, row by row (goal-05) ─────────────────────────
def test_the_kit_frame_has_no_flavour_line_and_no_legend():
    """The kit's nav card holds ONLY the group list, and a group title
    stands alone — no flavour line under it.

    Ours carried both: a one-line description under every group title
    (a row per group, pushing every setting down) and a count line under
    the rail (which wrapped and clipped)."""
    import asyncio

    from engines.voice.tui4.app import StarlightApp

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.3)
            pilot.app.action_page("settings")
            await pilot.pause(0.3)
            page = pilot.app.query_one("#page-settings")
            page._apply_rows(S.actions(force=True))
            await pilot.pause(0.2)
            form = page.query_one("#set-form")
            flavours = [c for c in form.children
                        if "group-flavour" in (c.classes or ())]
            assert not flavours, "the kit has no flavour line"
            assert not page.query("#set-legend"), "the kit's rail has no count line"
            # the group titles ARE there
            titles = [str(c.renderable) for c in form.children
                      if "group-title" in (c.classes or ())]
            assert any("AUDIO" in t for t in titles), titles
    asyncio.run(run())


def test_the_detail_card_is_the_kits_shape():
    """title · one line · lower/higher · default/current/live · Tip.

    The kit's card has no "cost" and no "related" block — ours carried
    two extra rows the reference does not have."""
    import asyncio

    from engines.voice.tui4.app import StarlightApp

    async def run():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(150, 44)) as pilot:
            await pilot.pause(0.3)
            pilot.app.action_page("settings")
            await pilot.pause(0.3)
            page = pilot.app.query_one("#page-settings")
            # read the card in the SAME synchronous block as the apply:
            # the page's own reload worker lands on its own schedule and
            # could swap the card between the apply and the read (a gate
            # that flakes 1-in-N is a liability).
            page._apply_rows(S.actions(force=True))
            body = str(page.query_one("#help-body").renderable)
            assert "default" in body and "current" in body
            assert "lower" in body and "higher" in body
            assert "Tip: Mic Lab" in body
            assert "cost" not in body and "related" not in body
    asyncio.run(run())


def test_nudge_steps_a_number_in_both_directions(monkeypatch):
    """The kit's footer promises "←→ nudge" — so the value has to move
    BOTH ways. `run()` walks a row forward; nudge() walks it back."""
    posted: list[dict] = []
    monkeypatch.setattr(S, "_post", lambda path, payload: posted.append(payload)
                        or True)
    cur = {"wake_moon": "0.22"}
    monkeypatch.setattr(S, "actions",
                        lambda force=False, overrides=None: [
                            ("VOICE", "Wake threshold · moonlight",
                             cur["wake_moon"], "cycle", "wake_moon")])
    assert S.nudge("wake_moon", +1).endswith("✓")
    assert posted and posted[-1]["wake"]["threshold"]["moonlight"] == 0.27
    cur["wake_moon"] = "0.22"
    assert S.nudge("wake_moon", -1).endswith("✓")
    assert posted[-1]["wake"]["threshold"]["moonlight"] == 0.17
    # the ends are clamps, not wraps
    cur["wake_moon"] = "0.90"
    assert "limit" in S.nudge("wake_moon", +1)
    cur["wake_moon"] = "0.10"
    assert "limit" in S.nudge("wake_moon", -1)
    # a row that is not a number refuses
    assert "not a number" in S.nudge("mic", +1)


def test_asr_device_label_names_the_service_engine(monkeypatch):
    import io
    import json as _json
    monkeypatch.setattr(S, "_FROZEN", False)
    monkeypatch.setattr(S, "_svc", lambda unit: True)
    monkeypatch.setattr(
        S.urllib.request, "urlopen",
        lambda url, timeout=1: io.BytesIO(_json.dumps({"engine": "granite"}).encode()))
    assert S._asr_device_service_label() == "service · granite · up"

    def boom(url, timeout=1):
        raise OSError("down")
    monkeypatch.setattr(S.urllib.request, "urlopen", boom)
    assert S._asr_device_service_label() == "service · up"


def test_the_footer_promises_the_nudge():
    """The chip and the key have to agree — a hint for a dead key is a
    lie the footer tells on every page."""
    from engines.voice.tui4.app import ContextBar
    assert ("←→", "nudge") in ContextBar.HINTS["settings"]
    assert "wake_moon" in S.NUDGE
    for key, (lo, hi, step, _nd) in S.NUDGE.items():
        assert lo < hi and step > 0, key
