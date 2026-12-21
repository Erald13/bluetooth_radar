"""Runtime BLE permission handling for Android, with desktop fallback.

Permissions by SDK level:
  * API >= 31 (Android 12+): BLUETOOTH_SCAN, BLUETOOTH_CONNECT are required.
    ACCESS_FINE_LOCATION is requested too but treated as OPTIONAL: without
    the manifest flag `neverForLocation` Android may filter scan results
    unless location is granted, so asking for it is the safe default.
  * API 23..30 (Android 6–11): ACCESS_FINE_LOCATION (runtime, required) and
    the location *service* must be switched on.
  * API <  23 (Android < 6): install-time only, nothing to request.

BLUETOOTH / BLUETOOTH_ADMIN (API <= 30) are install-time permissions
declared in buildozer.spec.

Everything uses plain framework calls (Activity.checkSelfPermission etc.),
so no androidx dependency is needed.

On desktop (`platform != "android"`) every check returns True so the rest
of the app can be developed without a device.
"""
from enum import Enum

from kivy.clock import Clock
from kivy.logger import Logger
from kivy.utils import platform

log = Logger.getChild(__name__)

PERM_SCAN = "android.permission.BLUETOOTH_SCAN"
PERM_CONNECT = "android.permission.BLUETOOTH_CONNECT"
PERM_LOCATION = "android.permission.ACCESS_FINE_LOCATION"


class PermissionState(Enum):
    GRANTED = "granted"
    DENIED = "denied"
    DENIED_PERMANENTLY = "denied_permanently"
    NOT_DETERMINED = "not_determined"


# ---------------------------------------------------------------------------
# SDK probing
# ---------------------------------------------------------------------------
_sdk_cache = None


def _sdk_int() -> int:
    """Android SDK_INT, or 0 on desktop."""
    global _sdk_cache
    if platform != "android":
        return 0
    if _sdk_cache is not None:
        return _sdk_cache
    try:
        from jnius import autoclass
        _sdk_cache = int(autoclass("android.os.Build$VERSION").SDK_INT)
    except Exception as e:
        log.warning(f"SDK_INT query failed, assuming API 31: {e}")
        _sdk_cache = 31
    return _sdk_cache


def _activity():
    from jnius import autoclass
    return autoclass("org.kivy.android.PythonActivity").mActivity


def required_permissions() -> list:
    """Permissions without which scanning cannot work at this SDK level."""
    sdk = _sdk_int()
    if sdk >= 31:
        return [PERM_SCAN, PERM_CONNECT]
    if sdk >= 23:
        return [PERM_LOCATION]
    return []


def optional_permissions() -> list:
    """Requested together with the required ones, but not mandatory."""
    if _sdk_int() >= 31:
        return [PERM_LOCATION]
    return []


# ---------------------------------------------------------------------------
# Status checks
# ---------------------------------------------------------------------------
def is_granted(permission: str) -> bool:
    if platform != "android":
        return True
    if _sdk_int() < 23:
        return True            # install-time permissions
    try:
        from jnius import autoclass
        PackageManager = autoclass("android.content.pm.PackageManager")
        return (_activity().checkSelfPermission(permission)
                == PackageManager.PERMISSION_GRANTED)
    except Exception as e:
        log.warning(f"is_granted({permission}) failed: {e}")
        return False


def all_granted() -> bool:
    return all(is_granted(p) for p in required_permissions())


def permission_status() -> dict:
    """Snapshot of every relevant permission → granted bool. UI-friendly."""
    return {p: is_granted(p)
            for p in required_permissions() + optional_permissions()}


def should_show_rationale(permission: str) -> bool:
    """True iff we can re-prompt (soft denial, not 'don't ask again')."""
    if platform != "android":
        return False
    try:
        return bool(_activity().shouldShowRequestPermissionRationale(
            permission))
    except Exception:
        return False


# ---------------------------------------------------------------------------
# Request
# ---------------------------------------------------------------------------
def request_ble_permissions(on_result=None):
    """Request BLE permissions. `on_result(PermissionState)` runs on the
    main thread. Idempotent — if already granted, fires immediately.
    """
    if platform != "android":
        _dispatch(on_result, PermissionState.GRANTED)
        return

    required = required_permissions()
    if not required or all_granted():
        _dispatch(on_result, PermissionState.GRANTED)
        return

    try:
        from android.permissions import request_permissions
    except Exception as e:
        log.exception(f"kivy android.permissions unavailable: {e}")
        _dispatch(on_result, PermissionState.DENIED)
        return

    to_request = required + [p for p in optional_permissions()
                             if p not in required]

    def _cb(_requested, _results):
        # Re-check the real state instead of trusting result ordering.
        if all_granted():
            _dispatch(on_result, PermissionState.GRANTED)
            return
        denied = [p for p in required if not is_granted(p)]
        permanent = any(not should_show_rationale(p) for p in denied)
        state = (PermissionState.DENIED_PERMANENTLY
                 if permanent else PermissionState.DENIED)
        log.info(f"BLE permission denied: {denied} permanent={permanent}")
        _dispatch(on_result, state)

    try:
        request_permissions(to_request, _cb)
    except Exception as e:
        log.exception(f"request_permissions failed: {e}")
        _dispatch(on_result, PermissionState.DENIED)


def _dispatch(callback, state: PermissionState):
    if callback is None:
        return
    Clock.schedule_once(lambda _dt: callback(state), 0)


# ---------------------------------------------------------------------------
# Location service
# ---------------------------------------------------------------------------
def needs_location_service() -> bool:
    """Scanning only needs the location *service* on API 23..30."""
    return 23 <= _sdk_int() < 31


def is_location_service_enabled() -> bool:
    if platform != "android":
        return True
    try:
        from jnius import autoclass
        Context = autoclass("android.content.Context")
        LocationManager = autoclass("android.location.LocationManager")
        lm = _activity().getSystemService(Context.LOCATION_SERVICE)
        if _sdk_int() >= 28:
            return bool(lm.isLocationEnabled())
        return (lm.isProviderEnabled(LocationManager.GPS_PROVIDER)
                or lm.isProviderEnabled(LocationManager.NETWORK_PROVIDER))
    except Exception as e:
        log.warning(f"location service check failed: {e}")
        return True


def location_service_ok() -> bool:
    """True if scanning is not blocked by the location service switch."""
    return (not needs_location_service()) or is_location_service_enabled()


# ---------------------------------------------------------------------------
# Escape hatches for the UI
# ---------------------------------------------------------------------------
def _start_settings_intent(action: str, with_package: bool = False):
    if platform != "android":
        return
    try:
        from jnius import autoclass
        activity = _activity()
        Intent = autoclass("android.content.Intent")
        intent = Intent(action)
        if with_package:
            Uri = autoclass("android.net.Uri")
            intent.setData(Uri.parse("package:" + activity.getPackageName()))
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        activity.startActivity(intent)
    except Exception as e:
        log.exception(f"opening settings ({action}) failed: {e}")


def open_app_settings():
    """Open this app's Android settings page (for manual perm grant)."""
    if platform != "android":
        return
    from jnius import autoclass
    Settings = autoclass("android.provider.Settings")
    _start_settings_intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS,
                           with_package=True)


def open_bluetooth_settings():
    """Open the system Bluetooth settings page."""
    if platform != "android":
        return
    from jnius import autoclass
    Settings = autoclass("android.provider.Settings")
    _start_settings_intent(Settings.ACTION_BLUETOOTH_SETTINGS)


def open_location_settings():
    """Open the system location settings page."""
    if platform != "android":
        return
    from jnius import autoclass
    Settings = autoclass("android.provider.Settings")
    _start_settings_intent(Settings.ACTION_LOCATION_SOURCE_SETTINGS)