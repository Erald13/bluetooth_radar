"""Device list rows + scrollable container.

Each row is a two-line card showing the full MAC address, RSSI (dBm),
estimated distance and a signal-trend arrow. Tapping the star toggles
favourite; tapping anywhere else selects the device (which drives the
callout pill on the radar card).

`DeviceListWidget` owns a keyed map `address -> DeviceRow`, so updates
are O(1) and rows never flicker or reorder. New devices append at the
bottom; existing rows are updated in place.
"""
from __future__ import annotations

from typing import Callable, Optional

from kivy.logger import Logger
from kivy.properties import (
    BooleanProperty, NumericProperty, ObjectProperty, StringProperty,
)
from kivy.uix.boxlayout import BoxLayout

log = Logger.getChild(__name__)


def _rssi_color(rssi: float):
    if rssi >= -60:
        return (0.20, 0.85, 0.60, 1.0)
    if rssi >= -75:
        return (1.00, 0.75, 0.20, 1.0)
    if rssi >= -90:
        return (1.00, 0.55, 0.20, 1.0)
    return (1.00, 0.35, 0.35, 1.0)


def _trend_color(trend: str):
    if trend == "↑":
        return (0.20, 0.85, 0.60, 1.0)
    if trend == "↓":
        return (1.00, 0.35, 0.35, 1.0)
    return (0.65, 0.70, 0.78, 1.0)


class DeviceRow(BoxLayout):
    """One device entry. Layout lives in the KV rule <DeviceRow>."""

    address = StringProperty("")
    name = StringProperty("Unknown")
    rssi = NumericProperty(-100)
    distance_m = NumericProperty(0.0)
    confidence = StringProperty("low")
    trend = StringProperty("→")
    favorite = BooleanProperty(False)
    selected = BooleanProperty(False)

    # Callbacks set by DeviceListWidget
    on_select = ObjectProperty(None, allownone=True)          # fn(address)
    on_favorite_toggle = ObjectProperty(None, allownone=True)  # fn(address, bool)

    # Derived, KV-bindable strings/colours
    rssi_text = StringProperty("-100 dBm")
    rssi_color = ObjectProperty((0.95, 0.97, 1.0, 1.0))
    trend_color = ObjectProperty((0.65, 0.70, 0.78, 1.0))
    distance_text = StringProperty("—")
    star_text = StringProperty("☆")
    star_color = ObjectProperty((0.55, 0.60, 0.70, 1.0))

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._recompute()
        self.bind(
            rssi=self._recompute,
            trend=self._recompute,
            distance_m=self._recompute,
            favorite=self._recompute,
        )

    def _recompute(self, *args):
        self.rssi_text = f"{int(round(self.rssi))} dBm"
        self.rssi_color = _rssi_color(self.rssi)
        self.trend_color = _trend_color(self.trend)
        self.distance_text = (
            "—" if self.distance_m <= 0 else f"~{self.distance_m:.1f} m"
        )
        self.star_text = "★" if self.favorite else "☆"
        self.star_color = (
            (1.0, 0.85, 0.30, 1.0) if self.favorite
            else (0.55, 0.60, 0.70, 1.0)
        )

    def on_touch_down(self, touch):
        if not self.collide_point(*touch.pos):
            return False

        star = self.ids.get("star")
        if star is not None and star.collide_point(*touch.pos):
            self.favorite = not self.favorite
            if self.on_favorite_toggle:
                self.on_favorite_toggle(self.address, self.favorite)
            return True

        if self.on_select:
            self.on_select(self.address)
        return True


class DeviceListWidget(BoxLayout):
    """Scrollable, always-bounded list of DeviceRow instances.

    KV is responsible for the surrounding BoxLayout + ScrollView + empty
    placeholder. This class only owns the row map and the data API.
    """

    on_device_selected = ObjectProperty(None, allownone=True)   # fn(address)
    on_favorite_toggled = ObjectProperty(None, allownone=True)  # fn(address, bool)

    selected_address = StringProperty("")

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._rows: dict[str, DeviceRow] = {}
        self._list_box = None
        self._empty_label = None

    def on_kv_post(self, *_):
        self._list_box = self.ids.get("device_list_box")
        self._empty_label = self.ids.get("empty_label")
        self._refresh_empty_state()

    # ---- data API ----
    def upsert(self, address: str, name: str, rssi: float,
               distance_m: float, confidence: str = "low",
               favorite: bool = False, trend: str = "→") -> DeviceRow:
        """Insert or update a device row. Returns the row instance."""
        row = self._rows.get(address)
        if row is None:
            row = DeviceRow(address=address)
            row.on_select = self._handle_select
            row.on_favorite_toggle = self._handle_fav
            self._rows[address] = row
            if self._list_box is not None:
                self._list_box.add_widget(row)

        row.name = name or "Unknown"
        row.rssi = rssi
        row.distance_m = distance_m
        row.confidence = confidence
        row.favorite = favorite
        row.trend = trend
        self._refresh_empty_state()
        return row

    def remove(self, address: str) -> None:
        row = self._rows.pop(address, None)
        if row is not None and self._list_box is not None:
            self._list_box.remove_widget(row)
        if address == self.selected_address:
            self.selected_address = ""
        self._refresh_empty_state()

    def clear(self) -> None:
        if self._list_box is not None:
            self._list_box.clear_widgets()
        self._rows.clear()
        self.selected_address = ""
        self._refresh_empty_state()

    def set_selected(self, address: str) -> None:
        self.selected_address = address or ""
        for addr, row in self._rows.items():
            row.selected = (addr == self.selected_address)

    def get_row(self, address: str) -> Optional[DeviceRow]:
        return self._rows.get(address)

    # ---- internals ----
    def _handle_select(self, address: str):
        self.set_selected(address)
        if self.on_device_selected:
            self.on_device_selected(address)

    def _handle_fav(self, address: str, new_value: bool):
        if self.on_favorite_toggled:
            self.on_favorite_toggled(address, new_value)

    def _refresh_empty_state(self):
        if self._empty_label is not None:
            self._empty_label.opacity = 0.0 if self._rows else 1.0