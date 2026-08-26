"""Responsive layout — stable terminal grid with breakpoints.

Regions (full mode):
    topbar    : 1 row   — MOONLIGHT OS | MODE | STATE | FPS | GPU | VRAM | ● ONLINE
    main      : middle  — LEFT ~24% | CENTER ~52% | RIGHT ~24%
    bottom    : 4 rows  — pipeline strip / transcript / input / key hints

Breakpoints:
    >=120 cols : full three-column layout
    100-119    : left column collapses into a compact strip, center+right
    80-99      : center visual + bottom strip only (panels via focus/zoom)
    <80 rows/cols: minimal — topbar + visual + input

The center is a RESERVED viewport: the input bar never overlays it.
"""


class Region:
    __slots__ = ("x", "y", "w", "h")

    def __init__(self, x, y, w, h):
        self.x, self.y, self.w, self.h = x, y, w, h

    def __repr__(self):
        return f"Region(x={self.x},y={self.y},w={self.w},h={self.h})"


class Layout:
    """Computes all regions for a given terminal size. Pure function of
    (cols, rows) — recomputed on resize; panels read regions each frame."""

    def __init__(self, cols, rows):
        self.cols = max(60, cols)
        self.rows = max(18, rows)
        self._compute()

    def _compute(self):
        c, r = self.cols, self.rows
        self.topbar = Region(0, 0, c, 1)
        # bottom strip: pipeline(1) + transcript(2) + input(1) + hints(1)
        bottom_h = 5 if r >= 30 else 3
        self.bottom = Region(0, r - bottom_h, c, bottom_h)
        main_h = r - 1 - bottom_h
        self.main = Region(0, 1, c, max(4, main_h))

        # column split of the main area
        if c >= 120:
            self.tier = "full"
            lw = int(c * 0.24)
            rw = int(c * 0.24)
            cw = c - lw - rw
            self.left = Region(0, 1, lw, self.main.h)
            self.center = Region(lw, 1, cw, self.main.h)
            self.right = Region(lw + cw, 1, rw, self.main.h)
        elif c >= 100:
            self.tier = "medium"
            lw = 24
            rw = int(c * 0.26)
            cw = c - lw - rw
            self.left = Region(0, 1, lw, self.main.h)
            self.center = Region(lw, 1, cw, self.main.h)
            self.right = Region(lw + cw, 1, rw, self.main.h)
        else:
            self.tier = "compact"
            self.left = None
            self.right = None
            self.center = Region(0, 1, c, self.main.h)

        # sub-regions inside the bottom strip
        by = self.bottom.y
        self.pipeline = Region(0, by, c, 1)
        if bottom_h >= 5:
            self.transcript = Region(0, by + 1, c, 2)
            self.input = Region(0, by + 3, c, 1)
            self.hints = Region(0, by + 4, c, 1)
        else:
            self.transcript = None
            self.input = Region(0, by + 1, c, 1)
            self.hints = Region(0, by + 2, c, 1)

        # left column panel split (VITALS / LATENCY / SERVICES)
        if self.left:
            lh = self.left.h
            v_h = max(6, int(lh * 0.38))
            l_h = max(5, int(lh * 0.30))
            s_h = max(2, lh - v_h - l_h - 2)
            y = self.left.y
            self.vitals = Region(self.left.x, y, self.left.w, v_h)
            y += v_h + 1
            self.latency = Region(self.left.x, y, self.left.w, l_h)
            y += l_h + 1
            self.services = Region(self.left.x, y, self.left.w,
                                   max(1, self.left.y + lh - y))
        else:
            self.vitals = self.latency = self.services = None

        # right column panel split (EVENTS / PERFORMANCE / TURN)
        if self.right:
            rh = self.right.h
            e_h = max(6, int(rh * 0.44))
            p_h = max(6, int(rh * 0.34))
            t_h = max(2, rh - e_h - p_h - 2)
            y = self.right.y
            self.events = Region(self.right.x, y, self.right.w, e_h)
            y += e_h + 1
            self.performance = Region(self.right.x, y, self.right.w, p_h)
            y += p_h + 1
            self.turn = Region(self.right.x, y, self.right.w,
                               max(1, self.right.y + rh - y))
        else:
            self.events = self.performance = self.turn = None

        # the visual core viewport = center minus a 1-cell safe margin and
        # the state label row. Input NEVER enters this region.
        m = 1
        self.visual = Region(self.center.x + m, self.center.y + m,
                             max(8, self.center.w - 2 * m),
                             max(4, self.center.h - 2 * m - 1))
        # state/persona/scene label row sits under the visual, inside center
        self.corelabel = Region(self.center.x, self.center.y + self.center.h - 1,
                                self.center.w, 1)

    # focusable panel list (Tab order) — only regions that exist
    def focusable(self):
        out = ["visual"]
        for name in ("vitals", "latency", "services", "events",
                     "performance", "turn", "transcript", "input"):
            if getattr(self, name, None):
                out.append(name)
        return out

    def region(self, name):
        return getattr(self, name, None)
