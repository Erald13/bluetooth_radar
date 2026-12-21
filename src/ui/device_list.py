"""Device list rows + scrollable container.

Each row is a two-line card showing name, full MAC address, RSSI (dBm),
estimated distance, a signal-trend arrow and a favourite toggle. Tapping
the favourite label toggles it; tapping anywhere else selects the device
(which drives the callout pill on the radar card).

`DeviceListWidget` owns a keyed map `address -> DeviceRow`, so updates
are O(1) and rows never flicker or reorder. New devices append at the
bottom; existing rows are updated in place.

The layout of both classes lives in radar_theme.kv (<DeviceRow> and
<DeviceListWidget>); the ids used here (`star`, `device_list_box`,
`empty_label`) must stay in sync with that file.
"""
from __future__ import annotations

from typing import Optional

from kivy.logger import Logger
from kivy.properties import (
    BooleanProperty, NumericProperty, ObjectProperty, StringProperty,
)
from kivy.uix.boxlayout import BoxLayout
from kivy.uix.floatlayout import FloatLayout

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
    select_cb = ObjectProperty(None, allownone=True)    # fn(address)
    favorite_cb = ObjectProperty(None, allownone=True)  # fn(address, bool)

    # Derived, KV-bindable strings/colours
    rssi_text = StringProperty("-100 dBm")
    rssi_color = ObjectProperty((0.95, 0.97, 1.0, 1.0))
    trend_color = ObjectProperty((0.65, 0.70, 0.78, 1.0))
    distance_text = StringProperty("—")
    # Plain ASCII on purpose: the default Kivy font has no star glyphs.
    star_text = StringProperty("fav")
    star_color = ObjectProperty((0.55, 0.60, 0.70, 1.0))

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        self._recompute()
        self.bind(
            rssi=self._recompute,
            trend=self._recompute,
            distance_m=self._recompute,
            confidence=self._recompute,
            favorite=self._recompute,
        )

    def _recompute(self, *args):
        self.rssi_text = f"{int(round(self.rssi))} dBm"
        self.rssi_color = _rssi_color(self.rssi)
        self.trend_color = _trend_color(self.trend)
        self.distance_text = (
            "—" if self.distance_m <= 0
            else f"~{self.distance_m:.1f} m · {self.confidence}"
        )
        self.star_text = "FAV" if self.favorite else "fav"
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
            if self.favorite_cb:
                self.favorite_cb(self.address, self.favorite)
            return True

        if self.select_cb:
            self.select_cb(self.address)
        return True


class DeviceListWidget(FloatLayout):
    """Scrollable list of DeviceRow instances.

    KV provides a ScrollView (with the `device_list_box` BoxLayout inside)
    and an `empty_label` stacked on top. This class owns the row map and
    the data API.
    """

    select_cb = ObjectProperty(None, allownone=True)    # fn(address)
    favorite_cb = ObjectProperty(None, allownone=True)  # fn(address, bool)

    selected_address = StringProperty("")

    def __init__(self, **kwargs):
        # Plain attributes are created BEFORE super().__init__ because
        # on_kv_post (which uses them) fires from inside it.
        self._rows: dict = {}
        self._list_box = None
        self._empty_label = None
        super().__init__(**kwargs)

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
            row.select_cb = self._handle_select
            row.favorite_cb = self._handle_fav
            row.selected = (address == self.selected_address)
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

    def has(self, address: str) -> bool:
        return address in self._rows

    # ---- internals ----
    def _handle_select(self, address: str):
        if self.select_cb:
            self.select_cb(address)
        else:
            self.set_selected(address)

    def _handle_fav(self, address: str, new_value: bool):
        if self.favorite_cb:
            self.favorite_cb(address, new_value)

    def _refresh_empty_state(self):
        if self._empty_label is not None:
            self._empty_label.opacity = 0.0 if self._rows else 1.0