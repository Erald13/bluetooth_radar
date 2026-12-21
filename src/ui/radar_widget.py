"""Radar canvas: concentric rings, rotating sweep, proximity blips.

Bearing is cosmetic — BLE advertising carries no direction. Each device is
placed at a stable, hash-derived angle so it always lands in the same
visual spot across runs, and its *radius* is driven by the estimated
distance from `rssi_estimator.py`. Blips are hard-clamped inside the
outer ring so nothing can escape the circle.

Only the *selected* device shows a text label (a pill overlaid at the top
of the card). Everything else is drawn as a dot to avoid the overlapping
text problem common on radar canvases.
"""
from __future__ import annotations

import hashlib
import math
from typing import Optional

from kivy.clock import Clock
from kivy.core.text import Label as CoreLabel
from kivy.graphics import (
    Color, Ellipse, InstructionGroup, Line, Rectangle, RoundedRectangle,
)
from kivy.logger import Logger
from kivy.metrics import dp, sp
from kivy.properties import BooleanProperty, StringProperty
from kivy.uix.widget import Widget

from src import app_config

log = Logger.getChild(__name__)

# Distances beyond this are all drawn on the outer ring (still inside the
# circle). BLE range rarely exceeds 10–15 m outdoors and less indoors, so
# this keeps the mid-range legible.
MAX_RANGE_M = 10.0

# Blips are clamped to this fraction of the outer radius minus the blip
# radius, guaranteeing they never touch or cross the ring line.
BLIP_CLAMP_FRAC = 0.92
BLIP_RADIUS_DP = 6
MIN_BLIP_RADIUS_DP = 8     # floor so a 0 m reading doesn't land on center

SWEEP_FPS = 30
SWEEP_DEG_PER_SEC = 90.0


def _stable_angle(address: str) -> float:
    """Stable angle in [0, 360) for a MAC address. Cosmetic only."""
    h = int(hashlib.md5(address.encode("ascii", errors="ignore"))
            .hexdigest()[:8], 16)
    return float(h % 360)


def _rssi_color(rssi: float):
    if rssi >= -60:
        return app_config.COLOR_PRIMARY                # green
    if rssi >= -75:
        return app_config.COLOR_WARN                   # amber
    if rssi >= -90:
        return (1.0, 0.55, 0.20, 1.0)                  # orange
    return app_config.COLOR_DANGER                     # red


class RadarWidget(Widget):
    """Self-contained radar display.

    Feed updates through `update_device()` / `remove_device()`; pick a
    device via `selected_address`. The sweep runs while the widget is
    mounted unless `paused=True`.
    """

    selected_address = StringProperty("")
    paused = BooleanProperty(False)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._devices: dict[str, dict] = {}
        self._sweep_angle = 0.0
        self._tick_event: Optional[object] = None

        # Pill texture cache: re-render only when the *text* changes.
        self._pill_tex_text = ""
        self._pill_tex = None
        self._pill_tex_size = (0, 0)

        # ---- static canvas ----
        with self.canvas:
            Color(*app_config.COLOR_BG)
            self._bg = Rectangle(pos=self.pos, size=self.size)

            # Rings (alpha increases outward)
            Color(*app_config.COLOR_PRIMARY[:3], 0.14)
            self._ring1 = Line(circle=(0, 0, 0), width=dp(1))
            Color(*app_config.COLOR_PRIMARY[:3], 0.22)
            self._ring2 = Line(circle=(0, 0, 0), width=dp(1))
            Color(*app_config.COLOR_PRIMARY[:3], 0.40)
            self._ring3 = Line(circle=(0, 0, 0), width=dp(2))

            # Crosshairs
            Color(*app_config.COLOR_PRIMARY[:3], 0.10)
            self._cross_h = Line(points=[0, 0, 0, 0], width=dp(1))
            self._cross_v = Line(points=[0, 0, 0, 0], width=dp(1))

            # Sweep line (updated every tick)
            Color(*app_config.COLOR_PRIMARY[:3], 0.90)
            self._sweep = Line(points=[0, 0, 0, 0], width=dp(2))

        # Dynamic groups — added after static instructions so they draw
        # on top of the rings.
        self._blips_group = InstructionGroup()
        self.canvas.add(self._blips_group)

        self._pill_group = InstructionGroup()
        self.canvas.add(self._pill_group)

        self.bind(
            size=self._on_layout_change,
            pos=self._on_layout_change,
            selected_address=self._on_selection_change,
        )
        self._redraw_static()
        self._redraw_sweep()
        self._redraw_blips()
        self._redraw_pill()

    # ---- lifecycle ----
    def on_parent(self, _widget, parent):
        if parent is None:
            self._stop_sweep()
        else:
            self._start_sweep()

    def _start_sweep(self):
        if self._tick_event is None:
            self._tick_event = Clock.schedule_interval(
                self._tick, 1.0 / SWEEP_FPS)

    def _stop_sweep(self):
        if self._tick_event is not None:
            self._tick_event.cancel()
            self._tick_event = None

    def _tick(self, dt):
        if self.paused:
            return
        self._sweep_angle = (
            self._sweep_angle + SWEEP_DEG_PER_SEC * dt) % 360.0
        self._redraw_sweep()

    # ---- geometry ----
    def _center_and_radius(self):
        cx = self.x + self.width / 2.0
        cy = self.y + self.height / 2.0
        r = max(0.0, min(self.width, self.height) / 2.0 - dp(16))
        return cx, cy, r

    def _on_layout_change(self, *args):
        self._redraw_static()
        self._redraw_sweep()
        self._redraw_blips()
        self._redraw_pill()

    # ---- public data API ----
    def update_device(self, address: str, name: str, rssi: float,
                      distance_m: float, trend: str = "→",
                      confidence: str = "low") -> None:
        self._devices[address] = {
            "name": name or "Unknown",
            "rssi": float(rssi),
            "distance_m": float(distance_m),
            "trend": trend,
            "confidence": confidence,
        }
        self._redraw_blips()
        if address == self.selected_address:
            self._redraw_pill()

    def remove_device(self, address: str) -> None:
        if address in self._devices:
            del self._devices[address]
            self._redraw_blips()
            if address == self.selected_address:
                self.selected_address = ""

    def clear_devices(self) -> None:
        self._devices.clear()
        self._redraw_blips()
        self.selected_address = ""

    # ---- static drawing ----
    def _redraw_static(self):
        cx, cy, r = self._center_and_radius()
        self._bg.pos = self.pos
        self._bg.size = self.size
        self._ring1.circle = (cx, cy, r * 0.33)
        self._ring2.circle = (cx, cy, r * 0.66)
        self._ring3.circle = (cx, cy, r)
        self._cross_h.points = [cx - r, cy, cx + r, cy]
        self._cross_v.points = [cx, cy - r, cx, cy + r]

    def _redraw_sweep(self):
        cx, cy, r = self._center_and_radius()
        ang = math.radians(self._sweep_angle)
        ex = cx + r * math.cos(ang)
        ey = cy + r * math.sin(ang)
        self._sweep.points = [cx, cy, ex, ey]

    # ---- blips ----
    def _redraw_blips(self):
        self._blips_group.clear()
        if not self._devices:
            return
        cx, cy, r = self._center_and_radius()
        if r <= dp(24):
            return   # too small to draw anything meaningful

        # Draw selected last (top of z-order) and stronger RSSI on top of
        # weaker ones.
        ordered = sorted(
            self._devices.items(),
            key=lambda kv: (
                kv[0] == self.selected_address,
                kv[1]["rssi"],
            ),
        )
        for address, data in ordered:
            self._draw_one_blip(
                cx, cy, r, address, data,
                selected=(address == self.selected_address),
            )

    def _draw_one_blip(self, cx, cy, r, address, data, selected):
        blip_r = dp(BLIP_RADIUS_DP)
        max_r = max(0.0, r - blip_r - dp(2))

        dist = max(0.0, float(data["distance_m"]))
        norm = min(dist, MAX_RANGE_M) / MAX_RANGE_M
        radius = norm * max_r * BLIP_CLAMP_FRAC
        radius = max(dp(MIN_BLIP_RADIUS_DP), radius)
        radius = min(radius, max_r)          # hard clamp

        ang = math.radians(_stable_angle(address))
        bx = cx + radius * math.cos(ang)
        by = cy + radius * math.sin(ang)

        col = _rssi_color(data["rssi"])

        if selected:
            halo = blip_r * 2.0
            self._blips_group.add(Color(col[0], col[1], col[2], 0.28))
            self._blips_group.add(Ellipse(
                pos=(bx - halo, by - halo),
                size=(halo * 2, halo * 2),
            ))
            # White ring, coloured core
            self._blips_group.add(Color(1, 1, 1, 1))
            self._blips_group.add(Ellipse(
                pos=(bx - blip_r, by - blip_r),
                size=(blip_r * 2, blip_r * 2),
            ))
            inner = blip_r * 0.55
            self._blips_group.add(Color(*col))
            self._blips_group.add(Ellipse(
                pos=(bx - inner, by - inner),
                size=(inner * 2, inner * 2),
            ))
        else:
            self._blips_group.add(Color(*col))
            self._blips_group.add(Ellipse(
                pos=(bx - blip_r, by - blip_r),
                size=(blip_r * 2, blip_r * 2),
            ))

    # ---- pill ----
    def _on_selection_change(self, *args):
        self._redraw_blips()
        self._redraw_pill()

    def _build_pill_text(self) -> str:
        if not self.selected_address:
            return ""
        d = self._devices.get(self.selected_address)
        if not d:
            return ""
        name = d["name"]
        if len(name) > 22:
            name = name[:21] + "…"
        return (f"{name}  ·  {int(round(d['rssi']))} dBm  ·  "
                f"~{d['distance_m']:.1f} m  {d['trend']}")

    def _redraw_pill(self):
        self._pill_group.clear()
        text = self._build_pill_text()
        if not text:
            return

        # Re-render texture only when the text content changes.
        if text != self._pill_tex_text:
            lbl = CoreLabel(
                text=text,
                font_size=sp(13),
                color=app_config.COLOR_TEXT,
                bold=True,
            )
            lbl.refresh()
            self._pill_tex = lbl.texture
            self._pill_tex_size = lbl.texture.size
            self._pill_tex_text = text

        tex = self._pill_tex
        tw, th = self._pill_tex_size
        pad_x, pad_y = dp(12), dp(8)
        pill_w = min(self.width - dp(16), tw + pad_x * 2)
        pill_h = th + pad_y * 2
        px = self.x + (self.width - pill_w) / 2.0
        py = self.y + self.height - pill_h - dp(8)

        # Background
        self._pill_group.add(Color(0.10, 0.14, 0.20, 0.92))
        self._pill_group.add(RoundedRectangle(
            pos=(px, py),
            size=(pill_w, pill_h),
            radius=[pill_h / 2.0] * 4,
        ))
        # Border
        self._pill_group.add(Color(*app_config.COLOR_PRIMARY[:3], 0.55))
        self._pill_group.add(Line(
            rounded_rectangle=(px, py, pill_w, pill_h, pill_h / 2.0),
            width=dp(1),
        ))
        # Centred text
        self._pill_group.add(Color(1, 1, 1, 1))
        self._pill_group.add(Rectangle(
            texture=tex,
            pos=(px + (pill_w - tw) / 2.0, py + (pill_h - th) / 2.0),
            size=(tw, th),
        ))