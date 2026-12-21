"""BLE device scanner for Android (pyjnius) with a desktop mock fallback.

Public API
----------
    scanner = create_scanner(on_device=..., on_scan_state=...)
    scanner.start()
    scanner.stop()
    scanner.devices          # list[BleDevice]
    scanner.is_scanning      # bool
    scanner.shutdown()

Callback contract
-----------------
    on_device(BleDevice)         — fired from the main thread on every
                                   discovery/update (rssi + history refreshed)
    on_scan_state(bool, str)     — fired when scanning starts/stops/fails;
                                   str is a short human-readable reason

BleDevice is a dataclass carrying:
    address      : str  (e.g. "AA:BB:CC:DD:EE:FF")
    name         : str
    rssi         : int  (dBm)
    tx_power     : Optional[int]  (dBm from advertising if available)
    last_seen    : float (unix seconds)
    history      : deque[(timestamp, rssi)]  — bounded to HISTORY_MAXLEN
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
TX_POWER_MIN, TX_POWER_MAX = -127, 20   # valid Bluetooth Tx-power range
# Sentinels Android's ScanRecord.getTxPowerLevel() can return when the
# field is absent.
_TX_POWER_SENTINELS = (-2147483648, 127)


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
        self._devices: dict[str, BleDevice] = {}
        self._lock = Lock()
        self._scanning = False

    # ---- read-only views ----
    @property
    def devices(self) -> list[BleDevice]:
        with self._lock:
            return list(self._devices.values())

    @property
    def is_scanning(self) -> bool:
        return self._scanning

    # ---- internals ----
    def _upsert(self, address: str, name: Optional[str],
                rssi: int, tx_power: Optional[int]) -> None:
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
        if self.on_device:
            # Android callbacks run on binder threads; always hop to main.
            Clock.schedule_once(lambda _dt, d=dev: self._safe_on_device(d), 0)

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
        self._fakes: dict[str, tuple[str, int, int]] = {}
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
        self._emit_state(False, "mock scan stopped")


# ---------------------------------------------------------------------------
# Android / pyjnius
# ---------------------------------------------------------------------------
class AndroidScanner(_BaseScanner):
    """Real BLE scanner backed by android.bluetooth.le.BluetoothLeScanner."""

    def __init__(self, **kw):
        super().__init__(**kw)
        self._adapter = None
        self._le_scanner = None
        self._callback = None

    # ---- adapter ----
    def _ensure_adapter(self):
        if self._adapter is not None:
            return self._adapter
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        Context = autoclass("android.content.Context")
        BluetoothManager = autoclass("android.bluetooth.BluetoothManager")
        mgr = activity.getSystemService(Context.BLUETOOTH_SERVICE)
        self._adapter = mgr.getAdapter()
        return self._adapter

    # ---- ScanCallback shim ----
    def _build_callback(self):
        from jnius import autoclass, PythonJavaClass, java_method
        autoclass("android.bluetooth.le.ScanCallback")  # ensure class loaded
        outer = self

        class _PyScanCallback(PythonJavaClass):
            __javainterfaces__ = ["android/bluetooth/le/ScanCallback"]
            __javacontext__ = "app"

            @java_method("(ILandroid/bluetooth/le/ScanResult;)V")
            def onScanResult(self, callback_type, result):
                try:
                    dev = result.getDevice()
                    address = dev.getAddress()
                    rssi = result.getRssi()
                    record = result.getScanRecord()

                    name = None
                    tx = None
                    if record is not None:
                        try:
                            name = record.getDeviceName()
                        except Exception:
                            name = None
                        try:
                            raw = int(record.getTxPowerLevel())
                            if raw in _TX_POWER_SENTINELS:
                                tx = None
                            elif TX_POWER_MIN <= raw <= TX_POWER_MAX:
                                tx = raw
                            else:
                                tx = None
                        except Exception:
                            tx = None

                    if not name:
                        try:
                            name = dev.getName()
                        except Exception:
                            name = None
                    if not name:
                        try:
                            name = dev.getAlias()
                        except Exception:
                            name = None

                    outer._upsert(address, name or "Unknown",
                                  int(rssi), tx)
                except Exception:
                    log.exception("onScanResult handler failed")

            @java_method("(Ljava/util/List;)V")
            def onBatchScanResults(self, results):
                try:
                    n = results.size()
                    for i in range(n):
                        # Reuse single-result path
                        self.onScanResult(0, results.get(i))
                except Exception:
                    log.exception("onBatchScanResults failed")

            @java_method("(I)V")
            def onScanFailed(self, error_code):
                log.error(f"BLE scan failed: error_code={error_code}")
                outer._emit_state(False, f"scan failed (code {error_code})")

        return _PyScanCallback()

    # ---- lifecycle ----
    def start(self):
        if self._scanning:
            return
        if not permissions.all_granted():
            self._emit_state(False, "requesting permissions…")
            permissions.request_ble_permissions(self._on_perm)
            return
        if not permissions.is_location_service_enabled():
            self._emit_state(False, "location services disabled")
            return
        self._do_start()

    def _on_perm(self, state):
        if state == permissions.PermissionState.GRANTED:
            if permissions.is_location_service_enabled():
                self._do_start()
            else:
                self._emit_state(False, "location services disabled")
        elif state == permissions.PermissionState.DENIED_PERMANENTLY:
            self._emit_state(False, "permissions permanently denied")
        else:
            self._emit_state(False, "permissions denied")

    def _do_start(self):
        try:
            adapter = self._ensure_adapter()
            if adapter is None or not adapter.isEnabled():
                self._emit_state(False, "Bluetooth is off")
                return
            self._le_scanner = adapter.getBluetoothLeScanner()
            if self._le_scanner is None:
                self._emit_state(False, "BLE scanner unavailable")
                return

            from jnius import autoclass
            ScanSettings = autoclass("android.bluetooth.le.ScanSettings")
            builder = ScanSettings.Builder()
            builder.setScanMode(ScanSettings.SCAN_MODE_LOW_LATENCY)
            # Extra tuning is available on API 23+; safe to guard.
            try:
                builder.setCallbackType(ScanSettings.CALLBACK_TYPE_ALL_MATCHES)
                builder.setMatchMode(ScanSettings.MATCH_MODE_AGGRESSIVE)
                builder.setNumOfMatches(
                    ScanSettings.MATCH_NUM_MAX_ADVERTISEMENT)
            except Exception:
                pass
            settings = builder.build()

            self._callback = self._build_callback()
            # filters = None → receive every advertisement
            self._le_scanner.startScan(None, settings, self._callback)
            self._emit_state(True, "scanning")
        except Exception as e:
            log.exception("startScan failed")
            self._emit_state(False, f"scan error: {e}")
            self._le_scanner = None
            self._callback = None

    def stop(self):
        try:
            if self._le_scanner is not None and self._callback is not None:
                self._le_scanner.stopScan(self._callback)
        except Exception as e:
            log.warning(f"stopScan failed: {e}")
        finally:
            self._le_scanner = None
            self._callback = None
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