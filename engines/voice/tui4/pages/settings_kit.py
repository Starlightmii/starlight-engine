"""F5 Settings — the kit's 3-pane form (2026-07-20 night).

Kit frame (`New Updates/goal-05-settings.png`, kit pages.py SettingsPage):

    set-nav-col   26 cols — a filter field + the group list
    set-form      1fr     — group titles + one row per setting:
                             name (bold) + badges + description (muted)
                             + the control (Switch / Select / Nudge / Input)
    set-help      40 cols — the selected setting's card: what it does,
                             default · current · live, and the cost

Keyboard and pointer actions both go through the settings router. The
value shown is always the last reading until a change is confirmed.
"""
from __future__ import annotations

import contextlib
import time

from rich.text import Text
from textual import work
from textual.app import ComposeResult
from textual.containers import Container, Horizontal, Vertical, VerticalScroll
from textual.screen import ModalScreen
from textual.widgets import Input, OptionList, Static
from textual.widgets.option_list import Option

from ..kitwidgets import call_ui, card, pal
from ..store import STORE
from . import settings as _settings

# rows whose value is a switch (on/off) — the kit's Switch control
_SWITCH = {"toggle"}
# rows whose value is a number with a range — the kit's Nudge control
_NUMERIC = _settings.NUDGE.keys()
# rows the user types — the kit's Input control
_EDIT = {"edit"}
# a threshold row's LIVE reading is the wake score, not the threshold
_LIVE_KEY = {"wake_moon": "wake_score_moonlight",
             "wake_zt": "wake_score_zero_two"}


def _desc(key: str) -> str:
    """The row's one-liner: the first sentence of its documentation."""
    doc = _settings.DOCS.get(key)
    if not doc:
        return ""
    text = str(doc[0]).strip()
    stop = text.find(". ")
    return text if stop < 0 else text[: stop + 1]


def _default(key: str, value: str) -> str | None:
    """The documented default, when we actually have one (never invented)."""
    slider = _settings.SLIDERS.get(key)
    if slider:
        return f"{slider[3]:g}"
    return None


def _kind_of(key: str, kind: str) -> str:
    if key == "desktop_access":
        return "select"
    if kind in _SWITCH:
        return "switch"
    if kind in _EDIT:
        return "text"
    if key in _NUMERIC:
        return "number"
    if kind == "cycle" and _options(key):
        return "select"
    return "read"


def _options(key: str) -> list[str]:
    """The cycle vocabulary — the SAME list the router walks."""
    pills = _settings.PILLS.get(key)
    if pills:
        return list(pills)
    return []


class SettingRow(Horizontal):
    """One setting: name + description on the left, the control on the right."""

    def __init__(self, spec: dict, **kw) -> None:
        super().__init__(classes="setting", **kw)
        self.spec = spec

    def compose(self) -> ComposeResult:
        with Vertical(classes="setting-text"):
            self._label = Static("", classes="setting-name")
            self._desc = Static("", classes="setting-desc")
            yield self._label
            yield self._desc
        self._ctrl = Static("", classes="setting-value")
        yield self._ctrl
        self._paint()

    def _paint_value(self, p):
        spec = self.spec
        kind = spec["kind"]
        value = str(spec["value"]) if spec.get("value") not in (None, "") else "—"
        control = Text(no_wrap=True, overflow="ellipsis")
        if kind == "switch" and value.lower() in ("on", "true", "yes", "off", "false", "no"):
            on = value.lower() in ("on", "true", "yes")
            tone = p["mint" if on else "muted"]
            control.append("●  ON" if on else "○  OFF", style="bold " + tone)
        else:
            if kind == "number":
                control.append("◀   ", style=p["cyan"])
            elif kind == "select" or spec.get("operation") == "cycle":
                control.append("▾  " if spec["key"] == "desktop_access" else "↻  ", style=p["lav"])
            elif kind == "text":
                control.append("✎  ", style=p["cyan"])
            control.append(value, style=p["muted" if spec.get("operation") == "live" else "text"])
            if kind == "number":
                control.append("   ▶", style=p["cyan"])
        self._ctrl.set_class(spec.get("operation") != "live", "editable")
        self._ctrl.update(control)

    def on_click(self, event):
        if event.button != 1:
            return
        event.stop()
        page = self.screen.query_one(SettingsKitPage)
        visible = getattr(page, "_visible_specs", ())
        for index, row in enumerate(visible):
            if row["key"] == self.spec["key"]:
                page._select_row(index)
                page.focus()
                break
        else:
            return
        if event.widget is not self._ctrl or self.spec.get("operation") == "live":
            return
        if self.spec["kind"] == "number":
            dx = event.screen_x - self._ctrl.region.x
            page._nudge(-1 if dx < self._ctrl.region.width/2 else 1)
        else:
            page.action_set_apply()

    # ── the paint ─────────────────────────────────────────────────
    def _paint(self) -> None:
        """Draw the row from its spec (name, badge, description)."""
        spec = self.spec
        p = pal(self.app)
        name = Text(spec["name"], style=f"bold {p['text']}")
        badge = spec.get("badge")
        if badge == "modified":
            name.append("  ●" if self.app.has_class("narrow-form") else "  ● modified",
                        style=p["amber"])
        elif badge == "restart":
            name.append("  ↻ needs restart", style=p["pink"])
        self._label.update(name)
        self._desc.update(Text(spec.get("desc") or "", style=p["muted"]))
        self._desc.set_class(not bool(spec.get("desc")), "empty")
        self._paint_value(p)

    def set_spec(self, spec: dict) -> bool:
        self.spec = spec
        self._paint()
        return True


class SettingDetail(ModalScreen):
    """Read the full setting value and its explanation at any window size."""

    BINDINGS = [("escape,d,enter", "dismiss", "Close")]

    def __init__(self, title, text):
        super().__init__()
        self._setting_title = title
        self._detail = text.copy()

    def compose(self):
        with VerticalScroll(id="setting-detail", classes="card") as detail:
            detail.border_title = self._setting_title
            detail.border_subtitle = "Read only · ↑↓ scroll · Esc back"
            yield Static(self._detail)

    def on_mount(self):
        self.query_one("#setting-detail").focus()


class SettingsKitPage(Container):
    """F5 — the settings form."""

    can_focus = True
    DEFAULT_CSS = """
    SettingsKitPage { height: 1fr; }
    """

    BINDINGS = [
        ("escape", "set_esc", "Back"),
        ("enter", "set_apply", "Apply"),
        ("r", "set_refresh", "Refresh"),
        ("p", "set_presets", "Presets"),
        ("v", "set_conflicts", "Conflicts"),
        ("d", "set_detail", "Detail"),
        ("question_mark", "set_keymap", "Keys"),
        # the footer has advertised "↑↓ move" since the kit rebuild — but
        # nothing handled it: the selection never moved. Real now.
        ("up", "set_prev", "Up"),
        ("down", "set_next", "Down"),
        ("left", "set_nudge_left", "Nudge down"),
        ("right", "set_nudge_right", "Nudge up"),
        ("slash", "set_filter", "Filter"),
    ]

    # the kit's F5 frame (goal-05) is posed on the wake threshold: the
    # rail highlights Wake & VAD and the detail card explains that row.
    # Same default here — it is the setting a new user asks about first.
    DEFAULT_KEY = "wake_moon"

    def __init__(self, **kw) -> None:
        super().__init__(**kw)
        self._rows: list[tuple] = []
        self._specs: list[dict] = []
        self._sel = 0
        self._filter = ""
        self._sel_key = self.DEFAULT_KEY
        self._load_generation = 0
        self._writing = False

    # ── layout ──────────────────────────────────────────────────
    def compose(self) -> ComposeResult:
        with Horizontal(id="set-main"):
            with Vertical(id="set-nav-col"):
                yield Input(placeholder="/ filter settings", id="set-filter")
                yield OptionList(id="set-nav")
            with VerticalScroll(id="set-form"):
                pass
            with card("", "d detail", id="set-help"):
                yield Static("", id="help-body")

    def on_show(self) -> None:
        # a LATE on_show must not steal the focus: the Show event is
        # QUEUED, so by the time it is processed the user may have moved
        # on (settings → dash). Focusing a hidden page kills the keys of
        # the page that is actually on screen.
        if not self.display:
            return
        # the app focuses the FIRST input on a page switch — that is the
        # filter field here, and a focused Input eats ↑↓ (the text
        # cursor), so the page's own selection keys were dead on
        # arrival. The page takes the focus; "/" opens the filter.
        self.focus()
        # the readings move while you are elsewhere (the engine reloads,
        # you change a row elsewhere) — refresh them on arrival. The
        # update happens IN PLACE, so the form never blanks.
        self._reload()
        self.call_after_refresh(self._scroll_selection)

    def on_resize(self):
        if self.is_mounted and self.display:
            for row in self.query(SettingRow):
                if row.spec.get("badge") == "modified":
                    row._paint()
            self.call_after_refresh(self._scroll_selection)

    def action_set_filter(self) -> None:
        """The filter field (the kit's "/ filter" key)."""
        with contextlib.suppress(Exception):
            self.query_one("#set-filter", Input).focus()

    def on_mount(self) -> None:
        # the rows are mounted AFTER the first layout: a row's width: 1fr
        # resolves against the container's size, which is 0 at mount time
        self.call_after_refresh(self._reload)
        self.set_interval(1, self._sync_provider_settings)

    # ── data ────────────────────────────────────────────────────
    def refresh_rows(self) -> None:
        self._reload()

    def sync_local_model(self) -> None:
        """Update only model readouts from the shared stats cache."""
        if not self.display or not self._rows:
            return
        stats=STORE.get("stats") or {}
        local=((stats.get("activity") or {}).get("provider") or {}).get("local")
        if not isinstance(local,dict):
            return
        if STORE.age("stats")>6 or STORE.get("core_up") is False:
            local={"state":"unavailable","error":"Engine telemetry stale"}
        row_url=next((v for _,_,v,_,k in self._rows if k=="llm_local_url"),"")
        if local.get("base_url") and str(local["base_url"]).rstrip("/")!=str(row_url).rstrip("/"):
            # CLI changes must refresh F5 too. Reload once from /config
            # rather than overwrite an edited URL with an older stats poll.
            observed=str(local["base_url"])
            now=time.monotonic()
            if (getattr(self,"_model_reload_url",None)!=observed
                    or now-getattr(self,"_model_reload_at",0)>5):
                self._model_reload_url=observed
                self._model_reload_at=now
                self._reload()
            return
        self._model_reload_url=None
        values=_settings.local_model_values(local)
        rows=[(section,label,values.get(key,value),kind,key)
              for section,label,value,kind,key in self._rows]
        if rows!=self._rows:
            self._apply_rows(rows)

    def _sync_provider_settings(self) -> None:
        if _settings._FROZEN or not self.display or not self._rows:
            return
        snapshot = STORE.get("providers")
        readings = _settings.current_readings()
        values = {key: readings[key] for key in ("vram", "vad_gate_backend")}
        if _settings.valid_snapshot(snapshot):
            values.update(_settings.provider_row_values(snapshot))
            if STORE.providers_status() != "live":
                values["provider_effective_model"] = "Last confirmed (stale): " + values["provider_effective_model"]
                values["provider_effective"] = STORE.providers_status().title()
        self._apply_provider_values(values)

    def _apply_provider_values(self, values: dict) -> None:
        if not self.is_mounted or not self._rows:
            return
        rows = [(section, label, values.get(key, value), kind, key)
                for section, label, value, kind, key in self._rows]
        if rows != self._rows:
            self._apply_rows(rows)

    def _reload(self) -> None:
        """Refresh the rows.

        actions() talks to the engine (/config + systemctl) — it must NOT
        run on the UI thread: a slow engine would freeze the whole app
        (the old page ran it in a worker for exactly this reason).
        """
        self._load_generation += 1
        self._reload_bg(self._load_generation)

    @work(thread=True, exclusive=True, group="settings-read")
    def _reload_bg(self, generation) -> None:
        try:
            # the posed frame (the frozen golden) pins the host's readings
            rows = _settings.actions(force=True,
                                    overrides=STORE.get("settings") or None)
        except Exception:
            rows = []
        call_ui(self.app, self._accept_rows, generation, rows)

    def _accept_rows(self, generation, rows):
        if generation != self._load_generation or not self.is_mounted:
            return
        self._apply_rows(rows)
        if not rows and self.display:
            self.app.flash("Settings unavailable · R to retry")

    def _apply_rows(self, rows: list) -> None:
        previous = (getattr(self, "_form_sig", None), self._sel_key)
        self._rows = rows
        direct = bool((STORE.get("stats") or {}).get("listen_all"))
        if direct and self._sel_key == self.DEFAULT_KEY and not getattr(self, "_live_default_set", False):
            self._sel_key = "vad_gate_thr"
            self._live_default_set = True
        self._build_specs()
        # the form first: it owns the visible specs, and the rail's
        # highlight follows the selection among them
        self._render_form()
        self._select_key()
        self._render_nav()
        self._render_detail()
        if previous != (getattr(self, "_form_sig", None), self._sel_key) and self.display:
            self.call_after_refresh(self._scroll_selection)

    def _build_specs(self) -> None:
        self._specs = []
        groups = getattr(_settings, "GROUP_OF", {})
        stats = STORE.get("stats") or {}
        if STORE.get("core_up") is False or STORE.sample_age("stats") > 6:
            stats = {}
        live = _settings.current_readings()
        for i, (section, label, value, kind, key) in enumerate(self._rows):
            group = groups.get(key, section)
            if key == "ui_theme":
                from ..cockpit_themes import LABELS
                value = LABELS.get(self.app.theme, (self.app.theme, ""))[0]
            if stats.get("listen_all") and key in ("wake_moon","wake_zt","wake_sens","wake_words_ml","wake_words_zt","verify_on"):
                group = "LEGACY"
            if key in ("vram", "vad_gate_backend"):
                value = live.get(key, "—")
            self._specs.append({
                "order": i,
                "group": group, "name": label, "value": value,
                "operation": kind, "kind": _kind_of(key, kind), "options": _options(key),
                "unit": "", "key": key, "desc": _desc(key),
                "badge": self._badge(key, value),
                "live": "" if kind == "live" else live.get(_LIVE_KEY.get(key, key), ""),
            })

    def _badge(self, key: str, value: str) -> str | None:
        """`● modified` when the value differs from a KNOWN default."""
        default = _default(key, value)
        if default is None:
            return None
        try:
            if abs(float(value) - float(default)) > 1e-9:
                return "modified"
        except (TypeError, ValueError):
            pass
        return None

    # ── nav ─────────────────────────────────────────────────────
    def _render_nav(self) -> None:
        try:
            nav = self.query_one("#set-nav", OptionList)
        except Exception:
            return
        nav.clear_options()
        order = list(getattr(_settings, "GROUP_ORDER", []))
        seen: list[str] = []
        for spec in self._visible():
            g = spec["group"]
            if g not in seen:
                seen.append(g)
        # the canonical order, with any group the registry adds at the end
        ordered = [g for g in order if g in seen] + [g for g in seen
                                                  if g not in order]
        labels = getattr(_settings, "GROUP_LABEL", {})
        nav.clear_options()
        for g in ordered:
            nav.add_option(Option(labels.get(g, g.title())))
        self._nav_groups = ordered
        self._sync_nav(nav, ordered)

    def _sync_nav(self, nav=None, ordered=None) -> None:
        """The rail's highlight follows the selected row's group."""
        try:
            nav = nav or self.query_one("#set-nav", OptionList)
        except Exception:
            return
        if ordered is None:
            ordered = getattr(self, "_nav_groups", [])
        group = None
        for i, spec in enumerate(getattr(self, "_visible_specs", [])):
            if i == min(self._sel, len(self._visible_specs) - 1):
                group = spec["group"]
                break
        if group is None:
            return
        for i, g in enumerate(ordered):
            if g == group:
                nav.highlighted = i
                return

    def _select_key(self) -> None:
        """Resolve the selection index from the selected KEY.

        A key survives a refresh and a re-render; an index does not.
        """
        visible = getattr(self, "_visible_specs", [])
        if not visible:
            self._sel = 0
            return
        for i, spec in enumerate(visible):
            if spec["key"] == self._sel_key:
                self._sel = i
                return
        self._sel = 0
        self._sel_key = visible[0]["key"]

    # ── form ────────────────────────────────────────────────────
    def _visible(self) -> list[dict]:
        f = self._filter.lower()
        if not f:
            return list(self._specs)
        return [s for s in self._specs
                if f in s["name"].lower() or f in s["group"].lower()
                or f in s["key"].lower()]

    def _render_form(self) -> None:
        try:
            form = self.query_one("#set-form", VerticalScroll)
        except Exception:
            return
        visible = self._visible()
        # the form follows the NAV order (GROUP_ORDER), not the registry's
        # order — the kit's form and nav are one list. WITHIN a group the
        # registry's order stands (the engine's own order: the device
        # before the processing, the threshold before the words) — an
        # alphabetical sort would read "Clap activation" first.
        order = list(getattr(_settings, "GROUP_ORDER", []))
        visible.sort(key=lambda s: (order.index(s["group"])
                                    if s["group"] in order else len(order),
                                    s.get("order", 0)))
        if visible and self._sel >= len(visible):
            self._sel = len(visible) - 1
        # the plan: the group titles + the rows, in order
        plan: list[tuple] = []
        group = None
        for spec in visible:
            if spec["group"] != group:
                group = spec["group"]
                plan.append(("title", group))
            plan.append(("row", spec))
        sig = [(kind, payload if kind == "title" else payload["key"])
               for kind, payload in plan]
        if sig == getattr(self, "_form_sig", None):
            # the SAME shape: update the rows in place. Re-mounting the
            # whole form left a window with no rows at all — the frame
            # flickered empty and a golden could catch it.
            rows = [c for c in form.children if isinstance(c, SettingRow)]
            if visible and len(rows) == len(visible) and all(
                    row.set_spec(spec) for row, spec in zip(rows, visible)):
                self._visible_specs = visible
                return
        form.remove_children()
        if not plan:
            form.mount(Static("No settings found. Press Esc to clear the filter."
                              if self._filter else "Settings unavailable. Press R to retry.",
                              classes="settings-empty"))
        for kind, payload in plan:
            if kind == "title":
                # the kit's group title stands ALONE — no flavour line
                # under it. Ours ate a row per group and pushed every
                # setting down (the kit's frame is the reference).
                form.mount(Static(Text(payload.upper(), style="bold"),
                                  classes="group-title"))
            else:
                form.mount(SettingRow(payload))
        self._form_sig = sig
        self._visible_specs = visible

    def refresh_theme(self) -> None:
        """Re-commit the rows on the current theme.

        The rows BAKE their colours (the name, the badge and the
        description are Rich Texts with absolute hex), so a theme change
        repaints the widget but not the text: the form kept the night
        palette on the dawn theme.
        """
        with contextlib.suppress(Exception):
            if self._rows:
                self._apply_rows(self._rows)

    def _render_detail(self) -> None:
        """The detail card — the kit's shape, exactly.

        title (the border title) · one line of what it does · the
        lower/higher trade pair (numbers only) · default / current / live
        · the Tip. The kit has no "cost" and no "related" block here —
        ours carried two extra rows the reference does not have.
        """
        try:
            card_el = self.query_one("#set-help")
            body = self.query_one("#help-body", Static)
        except Exception:
            return
        visible = getattr(self, "_visible_specs", [])
        if not visible:
            card_el.border_title = "Settings"
            body.update(Text("no settings to show", style=pal(self.app)["muted"]))
            return
        spec = visible[min(self._sel, len(visible) - 1)]
        p = pal(self.app)
        doc = _settings.DOCS.get(spec["key"]) or ("", "", "", "")
        card_el.border_title = spec["name"]
        for row in self.query(SettingRow):
            row.set_class(row.spec["key"] == spec["key"], "selected")
        t = Text()
        t.append(_desc(spec["key"]) + "\n\n", style=p["text"])
        if doc[1] and spec["kind"] == "number" and spec["key"] in ("wake_moon", "wake_zt"):
            # the lower/higher trade pair belongs to a threshold
            t.append("lower  ", style=p["mint"])
            t.append("wakes easily, more false wakes\n", style=p["muted"])
            t.append("higher ", style=p["amber"])
            t.append("fewer false wakes, may ignore you\n\n", style=p["muted"])
        default = _default(spec["key"], spec["value"])
        if default is not None:
            t.append("default   ", style=p["faint"])
            t.append(f"{default}\n", style=p["text"])
        t.append("current   ", style=p["faint"])
        t.append(f"{spec['value']}", style=p["text"])
        if spec.get("badge") == "modified":
            t.append("  ● modified", style=p["amber"])
        t.append("\n")
        live = spec.get("live")
        if live:
            t.append("live      ", style=p["faint"])
            t.append(f"{live}", style=p["text"])
            if spec["key"] in ("wake_moon", "wake_zt"):
                # the kit's live row: the wake score she heard you at,
                # right now ("0.18 (you, now)")
                t.append(" (you, now)", style=p["muted"])
            t.append("\n")
        if spec["key"] in ("wake_moon", "wake_zt"):
            t.append("\nTip: Mic Lab → verify tells you the best value for "
                     "your voice.\n", style=f"italic {p['muted']}")
        else:
            t.append("\nEnter applies · ↑↓ selects · ←→ adjusts numbers.\n", style=f"italic {p['muted']}")
        body.update(t)

    # ── keys ────────────────────────────────────────────────────
    def action_set_esc(self) -> None:
        field = self.query_one("#set-filter", Input)
        if self._filter or field.has_focus:
            field.value = ""
            self.focus()
            return
        self.app.action_page("dash")

    def action_set_refresh(self) -> None:
        self._reload()
        self.app.flash("Refreshing settings…")

    def action_set_presets(self) -> None:
        self.app.push_screen(_settings.PresetScreen(self._rows), self._pick_preset)

    def _pick_preset(self, name) -> None:
        if name:
            self._apply_preset(name)

    @work(thread=True, exclusive=True, group="settings-write")
    def _apply_preset(self, name: str) -> None:
        failures = []
        for key, target, cycles in _settings.PRESET_BUNDLES.get(name, []):
            for _ in range(max(1, cycles + 1)):
                current = {k: str(v).lower() for _, _, v, _, k in _settings.actions(force=True)}
                if current.get(key) == str(target).lower():
                    break
                ack = _settings.run(key, app=self.app)
                if str(ack).startswith(("✗", _settings.CONFIRM_2VOICE)):
                    break
            current = {k: str(v).lower() for _, _, v, _, k in _settings.actions(force=True)}
            if current.get(key) != str(target).lower():
                failures.append(key)
                break
        call_ui(self.app, self._after_nudge, ("preset stopped: " + ", ".join(failures)) if failures else f"preset {name} applied")

    def action_set_conflicts(self) -> None:
        values = {key: value for _, _, value, _, key in self._rows}
        issues = []
        if values.get("llm_mode") != "local":
            issues.append("LLM routing is not local-only")
        if values.get("wake") == "gated":
            issues.append("Wake gating is enabled")
        if values.get("verify_on") == "on":
            issues.append("Speaker verification is enabled")
        if values.get("heartbeat") == "on":
            issues.append("Idle speech is enabled")
        self.app.flash(" · ".join(issues) if issues else ("No conflicts with local realtime mode" if values else "Settings not loaded"))

    def action_set_detail(self) -> None:
        self._render_detail()
        if getattr(self, "_visible_specs", None):
            title = self._visible_specs[self._sel]["name"]
            self.app.push_screen(SettingDetail(title, self.query_one("#help-body", Static).renderable))

    def action_set_apply(self) -> None:
        visible = getattr(self, "_visible_specs", [])
        if visible:
            spec = visible[min(self._sel, len(visible)-1)]
            if spec.get("operation") == "live":
                self.app.flash("Read-only · "+spec["name"])
                return
            if spec["key"] == "ui_theme":
                self.app.action_theme()
                return
            self._apply_key(spec["key"])

    def _apply_key(self, key: str) -> None:
        self._start_edit(key)

    def _start_edit(self, key, delta=None):
        if self._writing:
            self.app.flash("Still applying the previous setting")
            return
        self._writing = True
        self._load_generation += 1
        self._edit(key, delta)

    @work(thread=True, group="settings-write")
    def _edit(self, key, delta):
        try:
            ack = (_settings.run(key, app=self.app) if delta is None
                   else _settings.nudge(key, delta))
        except Exception as exc:
            ack = f"✗ Unconfirmed change · {type(exc).__name__} · check the setting"
        call_ui(self.app, self._after_nudge, str(ack))

    def on_option_list_option_selected(self, event: OptionList.OptionSelected) -> None:
        if event.option_list.id != "set-nav":
            return
        groups = getattr(self, "_nav_groups", [])
        if 0 <= event.option_index < len(groups):
            for i, spec in enumerate(getattr(self, "_visible_specs", [])):
                if spec["group"] == groups[event.option_index]:
                    self._select_row(i)
                    self._scroll_selection()
                    break
        self.focus()

    def _scroll_selection(self) -> None:
        for row in self.query(SettingRow):
            if row.spec["key"] == self._sel_key:
                row.scroll_visible(animate=False)
                break

    def action_set_next(self) -> None:
        self._move(1)

    def action_set_prev(self) -> None:
        self._move(-1)

    def action_set_nudge_left(self) -> None:
        """The kit's "←→ nudge" chip: step the selected row DOWN."""
        self._nudge(-1)

    def action_set_nudge_right(self) -> None:
        """The kit's "←→ nudge" chip: step the selected row UP."""
        self._nudge(1)

    def _nudge(self, delta: int) -> None:
        """Step the selected row's value by one step.

        The write is HTTP — it runs in a worker, never on the UI thread
        (a slow engine would freeze the whole app).
        """
        visible = getattr(self, "_visible_specs", [])
        if not visible:
            return
        spec = visible[min(self._sel, len(visible) - 1)]
        key = spec["key"]
        if key not in _settings.NUDGE:
            self.app.flash(f"{spec['name']} — not a number")
            return
        self._nudge_bg(key, delta)

    def _nudge_bg(self, key: str, delta: int) -> None:
        self._start_edit(key, delta)

    def _after_nudge(self, ack: str) -> None:
        self._writing = False
        self.app.flash(ack)
        self._reload()

    def _move(self, delta: int) -> None:
        """Move the selection — and the rail's highlight with it."""
        visible = getattr(self, "_visible_specs", [])
        if not visible:
            return
        i = max(0, min(len(visible) - 1, self._sel + delta))
        self._select_row(i)
        self._scroll_selection()
        if self.app.has_class("compact"):
            self.call_after_refresh(self._scroll_selection)

    def _select_row(self, index):
        self._sel = index
        self._sel_key = self._visible_specs[index]["key"]
        self._render_detail()
        self._sync_nav()

    def action_set_keymap(self) -> None:
        self.app.push_screen(_settings.SetKeyMapScreen())

    def on_input_changed(self, event: Input.Changed) -> None:
        if event.input.id != "set-filter":
            return
        self._filter = event.value
        self._sel = 0
        self._sel_key = ""
        self._render_form()
        self._select_key()
        self._render_nav()
        self._render_detail()
        self.query_one("#set-form").scroll_home(animate=False)

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "set-filter":
            event.stop()
            if self._visible_specs:
                self.focus()
                self._scroll_selection()
