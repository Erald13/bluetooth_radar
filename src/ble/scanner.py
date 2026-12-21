"""BLE device scanner for Android (pyjnius) with a desktop mock fallback.

Public API
----------
    scanner = create_scanner(on_device=..., on_scan_state=...)
    scanner.start()
    scanner.stop()
    scanner.devices              # list[BleDevice]
    scanner.is_scanning          # bool
    scanner.prune_stale(max_age) # drop devices not seen recently
    scanner.shutdown()

Callback contract
-----------------
    on_device(BleDevice)         — fired from the main thread, at most once
                                   per device per DRAIN_INTERVAL, with the
                                   latest rssi + history
    on_scan_state(bool, str)     — fired when scanning starts/stops/fails;
                                   str is a short human-readable reason
                                   (see the MSG_* constants)

Android bridge
--------------
`android.bluetooth.le.ScanCallback` is an abstract *class*, which pyjnius
cannot subclass. java/org/btradar/BleScanCallback.java (compiled through
`android.add_src` in buildozer.spec) is a concrete subclass that forwards to
the small `org.btradar.BleListener` *interface*, which Python implements.
"""
from __future__ import annotations

import random
import time
from collections import deque
from dataclasses import dataclass, field
from threading import Lock
from typing import Callable, Optional

from kivy.clock import Clock
from kivy.logger import Logger
from kivy.utils import platform

from src.ble import permissions

log = Logger.getChild(__name__)

HISTORY_MAXLEN = 30
DRAIN_INTERVAL = 0.2                    # seconds between UI-thread updates
TX_POWER_MIN, TX_POWER_MAX = -127, 20   # valid Bluetooth Tx-power range
# Sentinels Android's ScanRecord.getTxPowerLevel() can return when the
# field is absent.
_TX_POWER_SENTINELS = (-2147483648, 127)

# State messages the UI reacts to.
MSG_REQUESTING = "requesting permissions…"
MSG_PERM_DENIED = "permissions denied"
MSG_PERM_PERMANENT = "permissions permanently denied"
MSG_LOCATION_OFF = "location services disabled"
MSG_BT_OFF = "Bluetooth is off"

_SCAN_ERRORS = {
    1: "scan already started",
    2: "scan registration failed",
    3: "internal BLE error",
    4: "BLE scan not supported",
    5: "out of BLE hardware resources",
    6: "scanning too frequently, wait 30 s",
}


# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------
@dataclass
class BleDevice:
    address: str
    name: str = "Unknown"
    rssi: int = -100
    tx_power: Optional[int] = None
    last_seen: float = field(default_factory=time.time)
    history: deque = field(default_factory=lambda: deque(maxlen=HISTORY_MAXLEN))

    def update(self, name: Optional[str], rssi: int,
               tx_power: Optional[int]) -> None:
        now = time.time()
        self.rssi = int(rssi)
        if name and name != "Unknown":
            self.name = name
        if tx_power is not None:
            self.tx_power = int(tx_power)
        self.last_seen = now
        self.history.append((now, self.rssi))

    def samples_since(self, ts: float) -> list:
        """(timestamp, rssi) samples newer than `ts`, oldest first."""
        return [s for s in list(self.history) if s[0] > ts]

    def __repr__(self) -> str:
        return (f"BleDevice(address={self.address!r}, name={self.name!r}, "
                f"rssi={self.rssi}, tx={self.tx_power})")


# ---------------------------------------------------------------------------
# Base class
# ---------------------------------------------------------------------------
class _BaseScanner:
    def __init__(self,
                 on_device: Optional[Callable[[BleDevice], None]] = None,
                 on_scan_state: Optional[Callable[[bool, str], None]] = None,
                 loop_interval: float = 1.0):
        self.on_device = on_device
        self.on_scan_state = on_scan_state
        self.loop_interval = loop_interval
        self._devices: dict = {}
        self._dirty: set = set()
        self._lock = Lock()
        self._scanning = False
        self._drain_event = None

    # ---- read-only views ----
    @property
    def devices(self) -> list:
        with self._lock:
            return list(self._devices.values())

    @property
    def is_scanning(self) -> bool:
        return self._scanning

    # ---- housekeeping ----
    def prune_stale(self, max_age: float = 20.0) -> list:
        """Forget devices not seen for `max_age` s; return their addresses."""
        cutoff = time.time() - max_age
        with self._lock:
            stale = [a for a, d in self._devices.items()
                     if d.last_seen < cutoff]
            for a in stale:
                del self._devices[a]
                self._dirty.discard(a)
        return stale

    def clear(self) -> None:
        with self._lock:
            self._devices.clear()
            self._dirty.clear()

    # ---- internals ----
    def _upsert(self, address: str, name: Optional[str],
                rssi: int, tx_power: Optional[int]) -> None:
        """Thread-safe. Android callbacks arrive on binder threads."""
        with self._lock:
            dev = self._devices.get(address)
            if dev is None:
                dev = BleDevice(address=address,
                                name=name or "Unknown",
                                rssi=int(rssi),
                                tx_power=tx_power)
                dev.history.append((time.time(), int(rssi)))
                self._devices[address] = dev
            else:
                dev.update(name, rssi, tx_power)
            self._dirty.add(address)

    def _drain(self, _dt) -> None:
        """Main thread: deliver at most one callback per changed device."""
        with self._lock:
            addrs = list(self._dirty)
            self._dirty.clear()
            devs = [self._devices[a] for a in addrs if a in self._devices]
        if self.on_device:
            for dev in devs:
                self._safe_on_device(dev)

    def _start_drain(self) -> None:
        if self._drain_event is None:
            self._drain_event = Clock.schedule_interval(
                self._drain, DRAIN_INTERVAL)

    def _stop_drain(self) -> None:
        if self._drain_event is not None:
            self._drain_event.cancel()
            self._drain_event = None
        with self._lock:
            self._dirty.clear()

    def _safe_on_device(self, dev):
        try:
            self.on_device(dev)
        except Exception:
            log.exception("on_device callback failed")

    def _emit_state(self, scanning: bool, message: str = "") -> None:
        self._scanning = scanning
        if self.on_scan_state:
            Clock.schedule_once(
                lambda _dt, s=scanning, m=message:
                    self._safe_on_state(s, m), 0)

    def _safe_on_state(self, scanning, message):
        try:
            self.on_scan_state(scanning, message)
        except Exception:
            log.exception("on_scan_state callback failed")

    # ---- lifecycle (override in subclasses) ----
    def start(self):      raise NotImplementedError
    def stop(self):       raise NotImplementedError
    def shutdown(self):   self.stop()


# ---------------------------------------------------------------------------
# Desktop mock
# ---------------------------------------------------------------------------
class MockScanner(_BaseScanner):
    """Simulates a handful of BLE devices for local UI development."""

    _SEEDS = [
        ("Vivo Band 3",   -52, -4),
        ("BT Speaker",    -68, -8),
        ("Heart Monitor", -80, -12),
        ("Smart Watch",   -60, -6),
        ("Wireless Buds", -74, -10),
        ("Mi Band 7",     -58, -5),
    ]

    def __init__(self, **kw):
        super().__init__(**kw)
        self._fakes: dict = {}
        self._event = None

    def _seed(self):
        for i, (name, base, tx) in enumerate(self._SEEDS):
            addr = "AA:BB:CC:%02X:%02X:%02X" % (
                random.randint(0, 255),
                random.randint(0, 255),
                i + 1,
            )
            self._fakes[addr] = (name, base, tx)

    def start(self):
        if self._scanning:
            return
        if not self._fakes:
            self._seed()
        self._emit_state(True, "mock scan")
        self._start_drain()
        self._event = Clock.schedule_interval(self._tick, self.loop_interval)

    def _tick(self, _dt):
        for addr, (name, base, tx) in list(self._fakes.items()):
            if random.random() < 0.15:        # some devices go quiet
                continue
            rssi = base + random.randint(-6, 6)
            self._upsert(addr, name, rssi, tx)

    def stop(self):
        if self._event is not None:
            self._event.cancel()
            self._event = None
        self._stop_drain()
        self._emit_state(False, "mock scan stopped")


# ---------------------------------------------------------------------------
# Android / pyjnius
# ---------------------------------------------------------------------------
def _try(fn, default=None):
    """Call a Java getter, returning `default` on any (Java) exception."""
    try:
        return fn()
    except Exception:
        return default


class AndroidScanner(_BaseScanner):
    """Real BLE scanner backed by android.bluetooth.le.BluetoothLeScanner."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self._adapter = None
        self._le_scanner = None
        self._callback = None     # org.btradar.BleScanCallback (Java)
        self._listener = None     # Python BleListener — keep a reference!

    # ---- adapter ----
    def _ensure_adapter(self):
        if self._adapter is not None:
            return self._adapter
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        Context = autoclass("android.content.Context")
        mgr = activity.getSystemService(Context.BLUETOOTH_SERVICE)
        self._adapter = mgr.getAdapter()
        return self._adapter

    # ---- result handling (runs on a Java binder thread) ----
    def _handle_result(self, result) -> None:
        try:
            dev = result.getDevice()
            address = dev.getAddress()
            rssi = int(result.getRssi())
            record = result.getScanRecord()

            name = None
            tx = None
            if record is not None:
                name = _try(record.getDeviceName)
                raw = _try(lambda: int(record.getTxPowerLevel()))
                if (raw is not None
                        and raw not in _TX_POWER_SENTINELS
                        and TX_POWER_MIN <= raw <= TX_POWER_MAX):
                    tx = raw

            if not name:
                name = _try(dev.getName)
            if not name:
                name = _try(dev.getAlias)

            self._upsert(address, name or "Unknown", rssi, tx)
        except Exception:
            log.exception("scan result handler failed")

    def _handle_failure(self, error_code: int) -> None:
        log.error(f"BLE scan failed: error_code={error_code}")
        self._stop_drain_threadsafe()
        self._emit_state(
            False, _SCAN_ERRORS.get(int(error_code),
                                    f"scan failed (code {error_code})"))

    def _stop_drain_threadsafe(self) -> None:
        # Clock events must be cancelled on the main thread.
        Clock.schedule_once(lambda _dt: self._stop_drain(), 0)

    # ---- callback factory ----
    def _build_callback(self):
        from jnius import autoclass, PythonJavaClass, java_method
        outer = self

        class _Listener(PythonJavaClass):
            __javainterfaces__ = ["org/btradar/BleListener"]
            __javacontext__ = "app"

            @java_method("(Landroid/bluetooth/le/ScanResult;)V")
            def onResult(self, result):
                outer._handle_result(result)

            @java_method("(I)V")
            def onFailed(self, error_code):
                outer._handle_failure(error_code)

        listener = _Listener()
        BleScanCallback = autoclass("org.btradar.BleScanCallback")
        return BleScanCallback(listener), listener

    # ---- lifecycle ----
    def start(self):
        if self._scanning:
            return
        if not permissions.all_granted():
            self._emit_state(False, MSG_REQUESTING)
            permissions.request_ble_permissions(self._on_perm)
            return
        if not permissions.location_service_ok():
            self._emit_state(False, MSG_LOCATION_OFF)
            return
        self._do_start()

    def _on_perm(self, state):
        if state == permissions.PermissionState.GRANTED:
            if permissions.location_service_ok():
                self._do_start()
            else:
                self._emit_state(False, MSG_LOCATION_OFF)
        elif state == permissions.PermissionState.DENIED_PERMANENTLY:
            self._emit_state(False, MSG_PERM_PERMANENT)
        else:
            self._emit_state(False, MSG_PERM_DENIED)

    def _do_start(self):
        if self._scanning:
            return
        try:
            adapter = self._ensure_adapter()
            if adapter is None or not adapter.isEnabled():
                self._emit_state(False, MSG_BT_OFF)
                return
            self._le_scanner = adapter.getBluetoothLeScanner()
            if self._le_scanner is None:
                self._emit_state(False, "BLE scanner unavailable")
                return

            from jnius import autoclass
            ScanSettings = autoclass("android.bluetooth.le.ScanSettings")
            # pyjnius does not expose nested classes as attributes, so
            # ScanSettings.Builder fails; load it with its $ name.
            ScanSettingsBuilder = autoclass(
                "android.bluetooth.le.ScanSettings$Builder")
            builder = ScanSettingsBuilder()
            builder.setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
            try:
                builder.setCallbackType(ScanSettings.CALLBACK_TYPE_ALL_MATCHES)
                builder.setMatchMode(ScanSettings.MATCH_MODE_AGGRESSIVE)
                builder.setNumOfMatches(
                    ScanSettings.MATCH_NUM_MAX_ADVERTISEMENT)
            except Exception:
                pass
            settings = builder.build()

            self._callback, self._listener = self._build_callback()
            # filters = None → receive every advertisement
            self._le_scanner.startScan(None, settings, self._callback)
            self._start_drain()
            self._emit_state(True, "scanning")
        except Exception as e:
            log.exception("startScan failed")
            self._stop_drain()
            self._emit_state(False, f"scan error: {e}")
            self._le_scanner = None
            self._callback = None
            self._listener = None

    def stop(self):
        try:
            if self._le_scanner is not None and self._callback is not None:
                self._le_scanner.stopScan(self._callback)
        except Exception as e:
            log.warning(f"stopScan failed: {e}")
        finally:
            self._le_scanner = None
            self._callback = None
            self._listener = None
            self._stop_drain()
            self._emit_state(False, "stopped")


# ---------------------------------------------------------------------------
# Factory
# ---------------------------------------------------------------------------
def create_scanner(on_device=None, on_scan_state=None, loop_interval=1.0):
    kwargs = dict(on_device=on_device,
                  on_scan_state=on_scan_state,
                  loop_interval=loop_interval)
    if platform == "android":
        return AndroidScanner(**kwargs)
    return MockScanner(**kwargs)