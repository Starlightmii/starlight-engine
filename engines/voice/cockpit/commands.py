"""Command system — Ctrl+P palette, / commands, history, autocomplete.

Commands:
    /mode ascii|wave|holo|construct
    /persona moonlight|zero_two|none
    /scene core|space|construct|diagnostic|custom
    /quality auto|low|medium|high|ultra
    /health /gpu /logs /debug
    /construct add|select|hide|remove|duplicate|undo|redo|clear|save|load
    /help

Ctrl+P opens the command palette (fuzzy list). Tab autocompletes.
Up/Down walk history. Enter sends. Esc closes/cancels.
"""
from .state import MODES, PERSONAS, QUALITIES, SCENES, AppState, Mode, Scene


class CommandError(Exception):
    pass


class CommandSystem:
    def __init__(self, app_state, scene_graph, hooks=None):
        self.st = app_state
        self.sg = scene_graph
        self.hooks = hooks or {}       # name -> callable(arg)
        self.history = []
        self._hindex = None

    # ── dispatch ───────────────────────────────────────────────────────
    def run(self, line):
        line = (line or "").strip()
        if not line:
            return "empty command"
        self._remember(line)
        if not line.startswith("/"):
            return f"unknown: {line} (try /help)"
        parts = line[1:].split(None, 1)
        cmd = parts[0].lower()
        arg = parts[1].strip() if len(parts) > 1 else ""
        fn = getattr(self, f"cmd_{cmd}", None)
        if fn is None:
            return f"unknown command: /{cmd} (try /help)"
        try:
            return fn(arg) or "ok"
        except CommandError as e:
            return f"error: {e}"

    def _remember(self, line):
        if not self.history or self.history[-1] != line:
            self.history.append(line)
        if len(self.history) > 100:
            self.history.pop(0)
        self._hindex = None

    # ── history navigation ─────────────────────────────────────────────
    def history_prev(self, current):
        if not self.history:
            return current
        if self._hindex is None:
            self._hindex = len(self.history) - 1
        elif self._hindex > 0:
            self._hindex -= 1
        return self.history[self._hindex]

    def history_next(self, current):
        if self._hindex is None:
            return current
        self._hindex += 1
        if self._hindex >= len(self.history):
            self._hindex = None
            return ""
        return self.history[self._hindex]

    # ── autocomplete ───────────────────────────────────────────────────
    def complete(self, text):
        """Return the completed string, or text if no unique completion."""
        if not text.startswith("/"):
            return text
        tokens = text.split()
        if len(tokens) <= 1 and not text.endswith(" "):
            # complete the command name
            prefix = tokens[0] if tokens else "/"
            names = [n[4:] for n in dir(self) if n.startswith("cmd_")]
            matches = [f"/{n}" for n in names if f"/{n}".startswith(prefix)]
            if len(matches) == 1:
                return matches[0] + " "
            if matches:
                return self._common(matches) or text
            return text
        # complete the argument of a known command
        cmd = tokens[0][1:].lower()
        argprefix = tokens[1] if len(tokens) > 1 else ""
        options = self._arg_options(cmd)
        matches = [o for o in options if o.startswith(argprefix)]
        if len(matches) == 1:
            return f"{tokens[0]} {matches[0]}"
        if matches:
            common = self._common(matches)
            if common and len(common) > len(argprefix):
                return f"{tokens[0]} {common}"
        return text

    @staticmethod
    def _common(strs):
        if not strs:
            return ""
        s1 = min(strs)
        s2 = max(strs)
        i = 0
        while i < len(s1) and i < len(s2) and s1[i] == s2[i]:
            i += 1
        return s1[:i]

    def _arg_options(self, cmd):
        return {
            "mode": [m.lower() for m in MODES],
            "persona": [p.lower() for p in PERSONAS],
            "scene": [s.lower() for s in SCENES],
            "quality": [q.lower() for q in QUALITIES],
            "construct": ["add", "select", "hide", "remove", "duplicate",
                          "undo", "redo", "clear", "save", "load"],
        }.get(cmd, [])

    # ── palette entries ────────────────────────────────────────────────
    def palette_entries(self):
        ents = []
        for m in MODES:
            ents.append((f"mode {m.lower()}", f"/mode {m.lower()}",
                         "set render mode"))
        for p in PERSONAS:
            ents.append((f"persona {p.lower()}", f"/persona {p.lower()}",
                         "set persona"))
        for s in SCENES:
            ents.append((f"scene {s.lower()}", f"/scene {s.lower()}",
                         "set scene"))
        for q in QUALITIES:
            ents.append((f"quality {q.lower()}", f"/quality {q.lower()}",
                         "set render quality"))
        for extra in ("health", "gpu", "logs", "debug", "freeze", "spectrum", "shot"):
            ents.append((extra, f"/{extra}", "system"))
        return ents

    # ── commands ───────────────────────────────────────────────────────
    def cmd_mode(self, arg):
        if not arg:
            return f"mode is {self.st.mode.value}; options: {', '.join(m.lower() for m in MODES)}"
        m = self.st.set_mode(arg)
        return f"mode → {m.value}"

    def cmd_persona(self, arg):
        if not arg:
            return f"persona is {self.st.persona.value}"
        p = self.st.set_persona(arg)
        return f"persona → {p.value}"

    def cmd_scene(self, arg):
        if not arg:
            return f"scene is {self.st.scene.value}"
        s = self.st.set_scene(arg)
        return f"scene → {s.value}"

    def cmd_quality(self, arg):
        if not arg:
            return f"quality is {self.st.quality.value}"
        q = self.st.set_quality(arg)
        return f"quality → {q.value}"

    def cmd_debug(self, arg):
        on = self.st.toggle_debug()
        return f"debug {'ON' if on else 'off'}"

    def cmd_freeze(self, arg):
        """Toggle animation OFF (frozen frame) for visual inspection."""
        fn = self.hooks.get("freeze")
        if fn:
            on = fn()
            return f"animation {'FROZEN' if on else 'running'}"
        return "freeze: n/a"

    def cmd_spectrum(self, arg):
        """Toggle the FFT spectrum feed (cava) that drives the wave dance."""
        fn = self.hooks.get("spectrum")
        if fn:
            on = fn()
            return f"spectrum {'ON' if on else 'off'}"
        return "spectrum: n/a"

    def cmd_shot(self, arg):
        """Export the current visual frame as a text file."""
        fn = self.hooks.get("shot")
        if fn:
            path = fn()
            return f"frame saved → {path}" if path else "shot: no frame yet"
        return "shot: n/a"

    def cmd_state(self, arg):
        """Force a state manually for visual testing (IDLE/LISTENING/...)."""
        if not arg:
            return f"state is {self.st.state.value}"
        s = self.st.set_state(arg)
        return f"state forced → {s.value}"

    def cmd_health(self, arg):
        fn = self.hooks.get("health")
        return fn() if fn else "health: n/a"

    def cmd_gpu(self, arg):
        fn = self.hooks.get("gpu")
        return fn() if fn else "gpu: n/a"

    def cmd_logs(self, arg):
        fn = self.hooks.get("logs")
        return fn() if fn else "logs: n/a"

    def cmd_help(self, arg):
        return ("commands: /mode /persona /scene /quality /construct "
                "/health /gpu /logs /debug /help · Ctrl+P palette · F12 debug")

    # ── construct subcommands ──────────────────────────────────────────
    def cmd_construct(self, arg):
        toks = arg.split()
        if not toks:
            n = len(self.sg.entities)
            return f"construct: {n} entities (add|select|hide|remove|duplicate|undo|redo|clear|save|load)"
        op = toks[0].lower()
        rest = toks[1] if len(toks) > 1 else ""
        sel = self.st.construct_sel
        if op == "add":
            form = rest or "core"
            eid = self.sg.add(_make_entity(form))
            self.st.construct_sel = eid
            return f"added {form} ({eid})"
        if op == "select":
            if rest:
                self.st.construct_sel = rest
                return f"selected {rest}"
            ids = [e.id for e in self.sg.entities]
            return f"entities: {', '.join(ids) or 'none'}"
        if op == "hide":
            e = self.sg.get(rest or sel)
            if e:
                e.visible = not e.visible
                return f"{e.id} {'hidden' if not e.visible else 'shown'}"
            return "nothing to hide"
        if op == "remove":
            target = rest or sel
            if self.sg.remove(target):
                if self.st.construct_sel == target:
                    self.st.construct_sel = None
                return f"removed {target}"
            return "nothing to remove"
        if op == "duplicate":
            target = rest or sel
            nid = self.sg.duplicate(target)
            if nid:
                self.st.construct_sel = nid
                return f"duplicated → {nid}"
            return "nothing to duplicate"
        if op == "undo":
            return "undone" if self.sg.undo() else "nothing to undo"
        if op == "redo":
            return "redone" if self.sg.redo() else "nothing to redo"
        if op == "clear":
            self.sg.clear()
            self.st.construct_sel = None
            return "cleared"
        if op == "save":
            name = rest or "scene1"
            path = self.sg.save(name)
            return f"saved → {path}"
        if op == "load":
            name = rest or "scene1"
            return "loaded" if self.sg.load(name) else f"no scene '{name}'"
        return f"unknown construct op: {op}"


def _make_entity(form):
    from .scene import Entity
    return Entity(form, label=form)
