"""Scene graph — the shared structure every renderer draws.

    Scene
      entities[]   (position, scale, rotation, visibility, color,
                    density, speed, renderer type, form)
      effects[]    (named effect layers: glow, orbitals, pulses)
      background   (atmosphere config: particles, vignette, grid)
      camera       (rotation / zoom of the whole scene)
      rendererState (per-mode scratch the renderer owns)

CONSTRUCT mode edits this graph with full undo/redo. Save/load persists
it as JSON under ~/.hermes/starlight/cockpit_scenes/.
"""
import json
import os
import time

SCENE_DIR = os.path.expanduser("~/.hermes/starlight/cockpit_scenes")

# Entity forms the HOLO renderer understands (semantic geometry).
FORMS = ("core", "head", "face", "humanoid", "ring", "logo", "object")


class Entity:
    __slots__ = ("id", "form", "x", "y", "z", "scale", "rotation",
                 "visible", "color", "density", "speed", "renderer", "label")

    def __init__(self, form="core", **kw):
        self.id = kw.pop("id", None)
        self.form = form if form in FORMS else "core"
        self.x = kw.pop("x", 0.0)
        self.y = kw.pop("y", 0.0)
        self.z = kw.pop("z", 0.0)
        self.scale = kw.pop("scale", 1.0)
        self.rotation = kw.pop("rotation", 0.0)
        self.visible = kw.pop("visible", True)
        self.color = kw.pop("color", None)      # None = persona primary
        self.density = kw.pop("density", 1.0)
        self.speed = kw.pop("speed", 1.0)
        self.renderer = kw.pop("renderer", None)  # None = scene default
        self.label = kw.pop("label", "")

    def to_dict(self):
        return {k: getattr(self, k) for k in self.__slots__}

    @classmethod
    def from_dict(cls, d):
        return cls(**d)

    def clone(self, new_id):
        d = self.to_dict()
        d["id"] = new_id
        d["x"] += 0.15   # offset so duplicates are visible
        return Entity(**d)


class SceneGraph:
    def __init__(self):
        self.entities = []
        self.effects = ["glow", "orbitals"]
        self.background = {"particles": 0.4, "vignette": 0.5, "grid": 0.0}
        self.camera = {"rot": 0.0, "zoom": 1.0}
        self.renderer_state = {}
        self._next_id = 1
        self._undo = []
        self._redo = []
        self._dirty = True
        self._snapshot_cache = None
        # default scene: one persona core entity
        self.add(Entity("core", label="core"))

    # ── identity ───────────────────────────────────────────────────────
    def _new_id(self):
        i = self._next_id
        self._next_id += 1
        return f"e{i}"

    # ── undo/redo core ─────────────────────────────────────────────────
    def _push_undo(self):
        self._undo.append(self._serialize())
        if len(self._undo) > 50:
            self._undo.pop(0)
        self._redo.clear()
        self._dirty = True

    def _serialize(self):
        return {
            "entities": [e.to_dict() for e in self.entities],
            "effects": list(self.effects),
            "background": dict(self.background),
            "camera": dict(self.camera),
            "next_id": self._next_id,
        }

    def _restore(self, snap):
        self.entities = [Entity.from_dict(d) for d in snap["entities"]]
        self.effects = list(snap["effects"])
        self.background = dict(snap["background"])
        self.camera = dict(snap["camera"])
        self._next_id = snap["next_id"]
        self._dirty = True

    def undo(self):
        if not self._undo:
            return False
        self._redo.append(self._serialize())
        self._restore(self._undo.pop())
        return True

    def redo(self):
        if not self._redo:
            return False
        self._undo.append(self._serialize())
        self._restore(self._redo.pop())
        return True

    # ── construct operations ───────────────────────────────────────────
    def add(self, entity):
        if entity.id is None:
            entity.id = self._new_id()
        self._push_undo()
        self.entities.append(entity)
        return entity.id

    def remove(self, eid):
        for i, e in enumerate(self.entities):
            if e.id == eid:
                self._push_undo()
                self.entities.pop(i)
                return True
        return False

    def get(self, eid):
        for e in self.entities:
            if e.id == eid:
                return e
        return None

    def duplicate(self, eid):
        e = self.get(eid)
        if e is None:
            return None
        return self.add(e.clone(self._new_id()))

    def clear(self):
        self._push_undo()
        self.entities = []

    def reset_default(self):
        self._push_undo()
        self.entities = [Entity("core", id=self._new_id(), label="core")]

    # ── persistence ────────────────────────────────────────────────────
    def save(self, name):
        os.makedirs(SCENE_DIR, exist_ok=True)
        path = os.path.join(SCENE_DIR, f"{name}.json")
        with open(path, "w") as f:
            json.dump(self._serialize(), f, indent=1)
        return path

    def load(self, name):
        path = os.path.join(SCENE_DIR, f"{name}.json")
        if not os.path.exists(path):
            return False
        try:
            with open(path) as f:
                snap = json.load(f)
        except Exception:
            return False
        self._push_undo()
        self._restore(snap)
        return True

    @staticmethod
    def list_saved():
        if not os.path.isdir(SCENE_DIR):
            return []
        return sorted(f[:-5] for f in os.listdir(SCENE_DIR)
                      if f.endswith(".json"))

    # ── frame snapshot (cached until dirty) ────────────────────────────
    def visible_entities(self):
        return [e for e in self.entities if e.visible]
