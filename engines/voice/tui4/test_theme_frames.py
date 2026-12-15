"""Keep graphics updates stable and theme colors legible."""
import asyncio
import base64
from types import SimpleNamespace
import zlib

import pytest

from . import lightfield, theme
from .cockpit_themes import LABELS, ALIASES, BY_NAME, MARKS


def luminance(color):
    def linear(channel):
        x = channel/255
        return x/12.92 if x <= .04045 else ((x+.055)/1.055)**2.4
    r, g, b = map(linear, bytes.fromhex(color[1:]))
    return .2126*r + .7152*g + .0722*b


def contrast(a, b):
    values = sorted((luminance(a), luminance(b)))
    return (values[1]+.05)/(values[0]+.05)


def test_themes_cover_shell_and_ink_contrast():
    assert tuple(th.name for th in theme.ALL_THEMES) == tuple(LABELS) == tuple(BY_NAME)
    assert tuple(BY_NAME)[:3] == ("moonlight", "zero-two", "pitch-black")
    assert len({(th.background, th.primary, th.secondary, th.accent)
                for th in theme.ALL_THEMES}) == len(BY_NAME) == 12
    assert not ALIASES.keys() & BY_NAME.keys()
    assert set(ALIASES.values()).issubset(BY_NAME)
    for th in theme.ALL_THEMES:
        assert th.name in LABELS
        p = theme.shell_pal(SimpleNamespace(current_theme=th))
        assert (p["bg"], p["surface"], p["panel"]) == (th.background, th.surface, th.panel)
        for key in ("text", "muted", "lav", "cyan", "pink", "mint", "amber", "rose"):
            for base in ("bg", "panel", "surface"):
                assert contrast(p[key], p[base]) >= 4.5, (th.name, key, base)
        assert contrast(p["faint"], p["surface"]) >= 4.5, th.name


def test_each_theme_changes_the_lens_even_on_a_shared_background():
    pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    centers = set()
    for th in theme.ALL_THEMES:
        p = theme.palette(th)
        frame = lightfield.PrismFrame("thinking", lightfield.Reading("Thinking"), 1., .4,
                                      False, lightfield.spectrum(p), p["signature"])
        image = lightfield.raster(frame, 152, "#0C1324", 1.25)
        centers.add(image.crop((60, 35, 130, 115)).tobytes())
    assert len(centers) == len(theme.ALL_THEMES)


def test_kitty_patches_root_frame_and_resize_recreates_placement(monkeypatch):
    pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    canvas = lightfield.KittyCanvas()
    monkeypatch.setattr(canvas, "available", lambda app: True)
    monkeypatch.setattr(lightfield, "_cell_size", lambda: (9, 18))
    output = []
    app = SimpleNamespace(_driver=SimpleNamespace(write=output.append))

    async def render():
        for w, h, state, th in (
            (52, 18, "listening", theme.STARLIGHT_NIGHT_THEME),
            (52, 18, "thinking", theme.STARLIGHT_NIGHT_THEME),
            (52, 18, "speaking", theme.STARLIGHT_DAWN_THEME),
            (36, 13, "idle", theme.STARLIGHT_DAWN_THEME),
        ):
            p = theme.palette(th)
            frame = lightfield.PrismFrame(state, lightfield.Reading(), 1., .4,
                                          False, lightfield.spectrum(p), p["signature"])
            assert canvas.render(app, w, h, frame, p["surface"])
            if canvas._job:
                await canvas._job

    asyncio.run(render())
    initial, moving, recolored, resized = output
    assert all("a=T,U=1" in msg for msg in (initial, resized))
    for data in (moving, recolored):
        assert "a=T" not in data and "a=d" not in data
        parts = [part.split(";", 1) for part in data.split("\033\\") if part]
        assert len(parts) > 1 and "r=1,X=1" in parts[0][0]
        for index, (header, payload) in enumerate(parts):
            assert header.startswith(f"\033_Ga=f,i={canvas.image_id},")
            assert header.endswith("m=1" if index+1 < len(parts) else "m=0")
            assert len(payload) <= 4096
        attrs = dict(pair.split("=") for pair in parts[0][0].split(",")[1:])
        raw = zlib.decompress(base64.b64decode("".join(payload for _, payload in parts)))
        assert len(raw) == int(attrs["s"])*int(attrs["v"])*3
    canvas.release(app)
    assert "a=d,d=I" in output[-1]


def test_choice_survives_restart_and_maps_legacy_names(tmp_path, monkeypatch):
    from . import cockpit_themes as presets

    monkeypatch.delenv("TUI4_FROZEN", raising=False)
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    path = tmp_path / "starlight/tui/theme"
    assert presets.preferred() == "starlight-night"
    for name in MARKS:
        assert presets.remember(name)
        assert presets.preferred() == name
    for old, new in ALIASES.items():
        path.write_text(old)
        assert presets.preferred() == new
    path.write_bytes(b"\xff")
    assert presets.preferred() == presets.DEFAULT
    assert not presets.remember("unknown")
    monkeypatch.setenv("TUI4_FROZEN", "1")
    assert presets.remember("zero-two")
    assert path.read_bytes() == b"\xff"


def test_special_theme_picker_only_saves_on_apply(monkeypatch):
    from . import themes, cockpit_themes
    from .app import StarlightApp
    from .test_snapshots import _patch_canned_engine
    from .persona import PERSONA

    _patch_canned_engine(monkeypatch)
    saved = []
    monkeypatch.setattr(themes, "remember", lambda k: saved.append(k) or True)
    monkeypatch.setattr(cockpit_themes, "preferred", lambda: "moonlight")

    async def exercise():
        app = StarlightApp(no_login=True)
        async with app.run_test(size=(128, 39)) as pilot:
            await pilot.pause(.1)
            voice = PERSONA.current.key
            assert app.theme == "moonlight" and app.has_class("skin-moonlight")
            await pilot.press("ctrl+t", "right", "right")
            assert app.theme == "pitch-black" and not saved
            assert app.has_class("skin-pitch-black") and not app.has_class("skin-moonlight")
            await pilot.press("escape")
            assert app.theme == "moonlight" and not saved
            await pilot.press("ctrl+t", "right", "enter")
            assert app.theme == "zero-two" and saved == ["zero-two"]
            assert app.has_class("skin-zero-two") and PERSONA.current.key == voice
            for old, new in ALIASES.items():
                app.theme = old
                assert app.theme == new
            assert saved == ["zero-two"]
    asyncio.run(exercise())


def test_special_intro_orb_spectrum_and_monochrome():
    np = pytest.importorskip("numpy")
    pytest.importorskip("PIL")
    from . import horizon, spectrum
    titles, lenses = set(), set()
    for name in MARKS:
        p = theme.palette(BY_NAME[name])
        scene = horizon.Horizon((460, 210), rose=True, signature=name)
        title = scene.frame(1.8)
        titles.add(title.tobytes())
        images = [title]
        for state in ("listening", "thinking", "speaking", "offline"):
            frame = lightfield.PrismFrame(state, lightfield.Reading(), 1.2, .4, True,
                                          lightfield.spectrum(p), p["signature"])
            lens = lightfield.raster(frame, 164, p["surface"], 1.52)
            images.append(lens)
            lenses.add(lens.tobytes())
        levels = tuple(i / 64 for i in range(64))
        data = spectrum.Frame("live", levels, levels, (levels,)*90)
        images.extend(spectrum._raster(440, 60, data, hist, p) for hist in (True, False))
        if name == "pitch-black":
            assert p["bg"] == p["surface"] == p["panel"] == "#000000"
            for image in images:
                rgb = np.asarray(image)
                assert not np.ptp(rgb, axis=2).any()
                assert rgb.min() == 0 and rgb.max() > 100
    assert len(titles) == 3
    assert len(lenses) == 12
