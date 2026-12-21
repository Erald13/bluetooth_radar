"""Screens and layout helpers.

`RadarScreen` wires everything together:

    scanner ──► RssiEstimator ──► RadarWidget (blips) + DeviceListWidget
                     │
                     └── DeviceStore (labels / favourites)

Scanner callbacks arrive at most every few hundred ms per device; display
updates are batched again here (UI_FLUSH_S) so the canvas is redrawn at a
calm rate even with dozens of devices around.

This module also re-exports DeviceRow, DeviceListWidget and RadarWidget
because radar_theme.kv imports them from `src.ui.screens`.
"""
from __future__ import annotations

from kivy.clock import Clock
from kivy.logger import Logger
from kivy.properties import BooleanProperty, NumericProperty, StringProperty
from kivy.uix.anchorlayout import AnchorLayout
from kivy.uix.screenmanager import Screen

from src import app_config
from src.ble import permissions
from src.ble import scanner as scanner_mod
from src.ble.rssi_estimator import RssiEstimator
from src.ui.device_list import DeviceListWidget, DeviceRow
from src.ui.radar_widget import RadarWidget
from src.utils.storage import get_default_store

__all__ = [
    "SquareAnchor", "RadarScreen",
    "DeviceRow", "DeviceListWidget", "RadarWidget",
]

log = Logger.getChild(__name__)

UI_FLUSH_S = 0.25          # batch display updates
PRUNE_EVERY_S = 2.0        # how often to look for vanished devices
STALE_AFTER_S = 20.0       # forget a device after this long without a packet
NEAR_MAX_M = 2.0           # filter buckets (by estimated distance)
MID_MAX_M = 6.0


class SquareAnchor(AnchorLayout):
    """AnchorLayout that forces its child to be a centred square.

    side = min(available width, available height) after padding.
    """

    def do_layout(self, *args):
        pl, pt, pr, pb = self.padding
        side = max(0.0, min(self.width - pl - pr, self.height - pt - pb))
        for child in self.children:
            child.size_hint = (None, None)
            child.size = (side, side)
        super().do_layout(*args)


class RadarScreen(Screen):
    # ---- layout state (bound from KV) ----
    safe_top = NumericProperty(0)
    safe_bottom = NumericProperty(0)
    header_height = NumericProperty(app_config.HEADER_CONTENT_HEIGHT)
    list_expanded = BooleanProperty(False)
    list_panel_height = NumericProperty(app_config.LIST_COLLAPSED_HEIGHT)

    # ---- scan / status state (bound from KV) ----
    scanning = BooleanProperty(False)
    status_text = StringProperty("Idle. Tap Scan to start.")
    action_text = StringProperty("Scan")
    device_count_text = StringProperty("0 devices")
    filter_mode = StringProperty("all")          # all | near | mid | far

    def __init__(self, **kwargs):
        # Plain attributes first (KV callbacks may fire during __init__).
        self.estimator = RssiEstimator()
        self.store = get_default_store()
        self.scanner = None
        self._view: dict = {}        # address -> display dict
        self._dirty: set = set()     # addresses with unpushed changes
        self._last_ts: dict = {}     # address -> last sample timestamp fed
        self._action = "scan"        # scan | stop | app_settings | ...
        self._prune_acc = 0.0
        self._flush_event = None
        super().__init__(**kwargs)

        top, bottom = app_config.compute_safe_area()
        self.safe_top = top
        self.safe_bottom = bottom
        self.header_height = app_config.HEADER_CONTENT_HEIGHT + top
        self.bind(list_expanded=self._update_list_height,
                  safe_bottom=self._update_list_height)
        self._update_list_height()

        lst = self._list()
        if lst is not None:
            lst.select_cb = self._on_select
            lst.favorite_cb = self._on_favorite

        self.scanner = scanner_mod.create_scanner(
            on_device=self._on_device,
            on_scan_state=self._on_scan_state,
        )
        self._flush_event = Clock.schedule_interval(self._flush, UI_FLUSH_S)

    # ------------------------------------------------------------------
    # widget lookups (tolerate missing ids)
    # ------------------------------------------------------------------
    def _radar(self):
        return self.ids.get("radar")

    def _list(self):
        return self.ids.get("device_list")

    # ------------------------------------------------------------------
    # layout actions (called from KV)
    # ------------------------------------------------------------------
    def toggle_list(self):
        self.list_expanded = not self.list_expanded

    def _update_list_height(self, *_):
        body = (app_config.LIST_EXPANDED_HEIGHT if self.list_expanded
                else app_config.LIST_COLLAPSED_HEIGHT)
        self.list_panel_height = body + self.safe_bottom

    def set_filter(self, mode: str):
        if mode == self.filter_mode:
            return
        self.filter_mode = mode
        self._apply_all()

    # ------------------------------------------------------------------
    # scanning control
    # ------------------------------------------------------------------
    def toggle_scan(self):
        """Handler of the header button; its meaning depends on state."""
        action = self._action
        if action == "stop":
            self.scanner.stop()
        elif action == "app_settings":
            permissions.open_app_settings()
        elif action == "bt_settings":
            permissions.open_bluetooth_settings()
        elif action == "location_settings":
            permissions.open_location_settings()
        else:
            self.scanner.start()

    def _on_scan_state(self, scanning: bool, message: str):
        self.scanning = scanning
        self.status_text = message or ("Scanning…" if scanning else "Idle")

        if scanning:
            self.action_text, self._action = "Stop", "stop"
        elif message == scanner_mod.MSG_PERM_PERMANENT:
            self.action_text, self._action = "Settings", "app_settings"
        elif message == scanner_mod.MSG_BT_OFF:
            self.action_text, self._action = "Bluetooth", "bt_settings"
        elif message == scanner_mod.MSG_LOCATION_OFF:
            self.action_text, self._action = "Location", "location_settings"
        else:
            self.action_text, self._action = "Scan", "scan"

    # ------------------------------------------------------------------
    # data flow: scanner -> estimator -> view model
    # ------------------------------------------------------------------
    def _on_device(self, dev):
        addr = dev.address

        # Feed every sample collected since the last call so the EMA sees
        # the full signal, not only the latest packet.
        samples = dev.samples_since(self._last_ts.get(addr, 0.0))
        if not samples:
            samples = [(dev.last_seen, dev.rssi)]
        est = None
        for _ts, rssi in samples:
            est = self.estimator.update(addr, rssi, dev.tx_power)
        self._last_ts[addr] = samples[-1][0]

        if self.store.get(addr) is not None:     # only known devices
            self.store.touch(addr)
        label = self.store.get_label(addr)

        self._view[addr] = {
            "name": label or dev.name,
            "rssi": est.smoothed_rssi,
            "distance_m": est.distance_m,
            "confidence": est.confidence,
            "trend": self._trend(dev),
            "favorite": self.store.is_favorite(addr),
        }
        self._dirty.add(addr)

    @staticmethod
    def _trend(dev) -> str:
        """↑ signal getting stronger, ↓ weaker, → steady."""
        vals = [r for _t, r in list(dev.history)]
        if len(vals) < 6:
            return "→"
        delta = sum(vals[-3:]) / 3.0 - sum(vals[-6:-3]) / 3.0
        if delta >= 3.0:
            return "↑"
        if delta <= -3.0:
            return "↓"
        return "→"

    def _passes_filter(self, distance_m: float) -> bool:
        mode = self.filter_mode
        if mode == "near":
            return distance_m < NEAR_MAX_M
        if mode == "mid":
            return NEAR_MAX_M <= distance_m < MID_MAX_M
        if mode == "far":
            return distance_m >= MID_MAX_M
        return True

    # ------------------------------------------------------------------
    # batched display updates
    # ------------------------------------------------------------------
    def _flush(self, dt):
        if self._dirty:
            addrs = list(self._dirty)
            self._dirty.clear()
            for addr in addrs:
                self._push(addr)

        self._prune_acc += dt
        if self._prune_acc >= PRUNE_EVERY_S:
            self._prune_acc = 0.0
            self._prune()

        self._update_count()

    def _push(self, addr: str):
        radar, lst = self._radar(), self._list()
        view = self._view.get(addr)
        if view is None or radar is None or lst is None:
            return
        if not self._passes_filter(view["distance_m"]):
            radar.remove_device(addr)
            lst.remove(addr)
            return
        radar.update_device(addr, view["name"], view["rssi"],
                            view["distance_m"], view["trend"],
                            view["confidence"])
        lst.upsert(addr, view["name"], view["rssi"], view["distance_m"],
                   view["confidence"], view["favorite"], view["trend"])

    def _apply_all(self):
        """Re-evaluate every known device (after a filter change)."""
        radar, lst = self._radar(), self._list()
        if radar is None or lst is None:
            return
        selected = lst.selected_address
        radar.clear_devices()
        lst.clear()
        for addr in list(self._view):
            self._push(addr)
        if selected and lst.has(selected):
            self._select(selected)

    def _prune(self):
        # Only while scanning: a paused scan must not age devices out.
        if self.scanner is None or not self.scanner.is_scanning:
            return
        radar, lst = self._radar(), self._list()
        for addr in self.scanner.prune_stale(STALE_AFTER_S):
            self._view.pop(addr, None)
            self._dirty.discard(addr)
            self._last_ts.pop(addr, None)
            self.estimator.reset(addr)
            if radar is not None:
                radar.remove_device(addr)
            if lst is not None:
                lst.remove(addr)

    def _update_count(self):
        shown = sum(1 for v in self._view.values()
                    if self._passes_filter(v["distance_m"]))
        self.device_count_text = f"{shown} device{'s' if shown != 1 else ''}"

    # ------------------------------------------------------------------
    # list / radar interaction
    # ------------------------------------------------------------------
    def _select(self, address: str):
        radar, lst = self._radar(), self._list()
        if lst is not None:
            lst.set_selected(address)
        if radar is not None:
            radar.selected_address = address

    def _on_select(self, address: str):
        lst = self._list()
        # Tapping the selected row again clears the selection.
        if lst is not None and lst.selected_address == address:
            self._select("")
        else:
            self._select(address)

    def _on_favorite(self, address: str, value: bool):
        self.store.set_favorite(address, value)
        view = self._view.get(address)
        if view is not None:
            view["favorite"] = value

    # ------------------------------------------------------------------
    # teardown
    # ------------------------------------------------------------------
    def shutdown(self):
        if self._flush_event is not None:
            self._flush_event.cancel()
            self._flush_event = None
        if self.scanner is not None:
            try:
                self.scanner.shutdown()
            except Exception:
                log.exception("scanner.shutdown failed")