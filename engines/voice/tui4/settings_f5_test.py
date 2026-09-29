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

REPO_ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(REPO_ROOT))
os.environ.setdefault("TUI4_FROZEN", "1")     # never touch the live engine

from engines.voice.tui4.pages import settings as S  # noqa: E402


def rows():
    return S.actions(force=True)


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
    order run() steps through — otherwise the strip highlights nothing."""
    reg = {r[4]: (r[2], r[3]) for r in rows()}
    for key, opts in S.PILLS.items():
        assert key in reg, key
        assert reg[key][1] == "cycle", (key, reg[key][1])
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
