"""Persistent user labels/favorites in app-private storage.

On Android the file lives inside the app's private `files/` directory
(`/data/user/0/<package>/files/`), unreachable from other apps. On desktop
it falls back to the platform's standard data directory for testing.

Writes are atomic (temp file + rename) so a crash mid-save cannot corrupt
the store. All mutating methods persist immediately; `touch()` does not
(too chatty during a scan — callers call `save()` when they want).
"""
from __future__ import annotations

import json
import os
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from threading import RLock
from typing import Optional

from kivy.logger import Logger
from kivy.utils import platform

log = Logger.getChild(__name__)

SCHEMA_VERSION = 1
FILENAME = "device_labels.json"


# ---------------------------------------------------------------------------
# Path resolution
# ---------------------------------------------------------------------------
def default_storage_dir() -> str:
    """App-private directory; cross-platform for local testing."""
    if platform == "android":
        try:
            from android.storage import app_storage_path
            return app_storage_path()
        except Exception as e:
            log.warning(f"android.storage unavailable, falling back: {e}")
            from jnius import autoclass
            activity = autoclass("org.kivy.android.PythonActivity").mActivity
            return activity.getFilesDir().getAbsolutePath()

    if sys.platform == "darwin":
        return os.path.expanduser(
            "~/Library/Application Support/bt_radar_vivo_y27")
    if sys.platform.startswith("win"):
        base = os.environ.get("APPDATA") or os.path.expanduser("~")
        return os.path.join(base, "bt_radar_vivo_y27")
    # Linux / other POSIX
    base = os.environ.get("XDG_DATA_HOME") or os.path.expanduser(
        "~/.local/share")
    return os.path.join(base, "bt_radar_vivo_y27")


def default_storage_path() -> str:
    return os.path.join(default_storage_dir(), FILENAME)


def _to_float(value, default: float = 0.0) -> float:
    """float() that tolerates None / junk from a hand-edited file."""
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


# ---------------------------------------------------------------------------
# Dataclass
# ---------------------------------------------------------------------------
@dataclass
class DeviceLabel:
    address: str
    label: str = ""            # user-given friendly name
    favorite: bool = False
    notes: str = ""
    first_seen: float = 0.0
    last_seen: float = 0.0

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "DeviceLabel":
        return cls(
            address=str(d.get("address", "")),
            label=str(d.get("label", "") or ""),
            favorite=bool(d.get("favorite", False)),
            notes=str(d.get("notes", "") or ""),
            first_seen=_to_float(d.get("first_seen")),
            last_seen=_to_float(d.get("last_seen")),
        )


# ---------------------------------------------------------------------------
# Store
# ---------------------------------------------------------------------------
class DeviceStore:
    """Thread-safe JSON store for user labels/favorites.

    Example
    -------
        store = DeviceStore()
        store.set_label("AA:BB:CC:DD:EE:FF", "My Watch")
        store.set_favorite("AA:BB:CC:DD:EE:FF", True)
        # later:
        store.get_label("AA:BB:CC:DD:EE:FF")   # -> "My Watch"
        store.is_favorite("AA:BB:CC:DD:EE:FF") # -> True
    """

    def __init__(self, path: Optional[str] = None):
        self._path = path or default_storage_path()
        self._lock = RLock()
        self._labels: dict = {}
        self._load()

    # ---- properties ----
    @property
    def path(self) -> str:
        return self._path

    # ---- label / favorite API ----
    def get(self, address: str) -> Optional[DeviceLabel]:
        with self._lock:
            return self._labels.get(address)

    def get_label(self, address: str) -> str:
        with self._lock:
            dl = self._labels.get(address)
            return dl.label if dl else ""

    def set_label(self, address: str, label: str) -> None:
        with self._lock:
            self._ensure(address).label = label or ""
            self.save()

    def is_favorite(self, address: str) -> bool:
        with self._lock:
            dl = self._labels.get(address)
            return bool(dl.favorite) if dl else False

    def set_favorite(self, address: str, value: bool) -> None:
        with self._lock:
            self._ensure(address).favorite = bool(value)
            self.save()

    def toggle_favorite(self, address: str) -> bool:
        with self._lock:
            dl = self._ensure(address)
            dl.favorite = not dl.favorite
            self.save()
            return dl.favorite

    def get_notes(self, address: str) -> str:
        with self._lock:
            dl = self._labels.get(address)
            return dl.notes if dl else ""

    def set_notes(self, address: str, notes: str) -> None:
        with self._lock:
            self._ensure(address).notes = notes or ""
            self.save()

    def touch(self, address: str) -> DeviceLabel:
        """Update first_seen / last_seen; create entry if new.

        Does NOT persist — call `save()` explicitly when you want the
        change written. This avoids a disk write on every scan tick.
        """
        with self._lock:
            dl = self._ensure(address)
            now = time.time()
            if not dl.first_seen:
                dl.first_seen = now
            dl.last_seen = now
            return dl

    def remove(self, address: str) -> bool:
        with self._lock:
            existed = self._labels.pop(address, None) is not None
            if existed:
                self.save()
            return existed

    def clear(self) -> None:
        with self._lock:
            self._labels.clear()
            self.save()

    def all_labels(self) -> list:
        with self._lock:
            return list(self._labels.values())

    def favorites(self) -> list:
        with self._lock:
            return [d for d in self._labels.values() if d.favorite]

    def find_by_text(self, text: str) -> list:
        needle = (text or "").strip().lower()
        if not needle:
            return []
        with self._lock:
            return [d for d in self._labels.values()
                    if needle in d.label.lower()
                    or needle in d.notes.lower()
                    or needle in d.address.lower()]

    # ---- persistence ----
    def save(self) -> None:
        with self._lock:
            payload = {
                "version": SCHEMA_VERSION,
                "saved_at": time.time(),
                "labels": {addr: dl.to_dict()
                           for addr, dl in self._labels.items()},
            }
            try:
                _atomic_write_json(self._path, payload)
            except Exception:
                log.exception(f"Failed to save store to {self._path}")

    def _load(self) -> None:
        if not os.path.exists(self._path):
            return
        try:
            with open(self._path, "r", encoding="utf-8") as f:
                data = json.load(f)
        except Exception as e:
            log.warning(f"Store corrupt at {self._path}: {e}")
            self._backup_corrupt()
            return

        if not isinstance(data, dict):
            log.warning("Store root is not an object; ignoring")
            self._backup_corrupt()
            return

        version = _to_float(data.get("version"), 1)
        if version > SCHEMA_VERSION:
            log.warning(
                f"Store version {version} > supported {SCHEMA_VERSION}; "
                "loading best-effort")

        labels_raw = data.get("labels", {})
        if not isinstance(labels_raw, dict):
            log.warning("Malformed 'labels' section; ignoring")
            return
        for addr, raw in labels_raw.items():
            if not isinstance(raw, dict):
                continue
            dl = DeviceLabel.from_dict(raw)
            dl.address = str(addr)   # trust the map key, not body
            self._labels[dl.address] = dl

    def _backup_corrupt(self) -> None:
        try:
            backup = f"{self._path}.corrupt.{int(time.time())}"
            os.replace(self._path, backup)
            log.info(f"Moved corrupt store to {backup}")
        except Exception:
            log.exception("Could not back up corrupt store")

    # ---- internal ----
    def _ensure(self, address: str) -> DeviceLabel:
        dl = self._labels.get(address)
        if dl is None:
            dl = DeviceLabel(address=address)
            self._labels[address] = dl
        return dl


# ---------------------------------------------------------------------------
# Atomic writer
# ---------------------------------------------------------------------------
def _atomic_write_json(path: str, data: dict) -> None:
    """Write JSON atomically via temp file + fsync + rename."""
    dir_ = os.path.dirname(path) or "."
    os.makedirs(dir_, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=".tmp_", suffix=".json", dir=dir_)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                # Some Android filesystems / network mounts reject fsync.
                pass
        os.replace(tmp, path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


# ---------------------------------------------------------------------------
# Convenience singleton
# ---------------------------------------------------------------------------
_default_store: Optional[DeviceStore] = None


def get_default_store() -> DeviceStore:
    """Lazily created module-level store. Use this in app code."""
    global _default_store
    if _default_store is None:
        _default_store = DeviceStore()
    return _default_store