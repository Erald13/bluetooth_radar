"""Runtime BLE permission handling for Android, with desktop fallback.

Permissions by SDK level:
  * API >= 31 (Android 12+): BLUETOOTH_SCAN, BLUETOOTH_CONNECT (runtime).
    `neverForLocation` is declared in the *manifest*, not at runtime — so it
    must be added in buildozer.spec (see notes at bottom of file).
  * API 23..30 (Android 6–11): ACCESS_FINE_LOCATION (runtime).
  * API <  23 (Android < 6): install-time only, nothing to request.

On desktop (`platform != "android"`) every check returns True so the rest
of the app can be developed without a device.
"""
from enum import Enum

from kivy.clock import Clock
from kivy.logger import Logger
from kivy.utils import platform

log = Logger.getChild(__name__)


class PermissionState(Enum):
    GRANTED = "granted"
    DENIED = "denied"
    DENIED_PERMANENTLY = "denied_permanently"
    NOT_DETERMINED = "not_determined"


# ---------------------------------------------------------------------------
# SDK probing
# ---------------------------------------------------------------------------
def _sdk_int() -> int:
    if platform != "android":
        return 0
    try:
        from jnius import autoclass
        return int(autoclass("android.os.Build$VERSION").SDK_INT)
    except Exception as e:
        log.warning(f"SDK_INT query failed: {e}")
        return 0


def required_permissions() -> list[str]:
    """Android permissions this app needs for a BLE scan at this SDK level."""
    sdk = _sdk_int()
    if sdk >= 31:
        # neverForLocation is a manifest attribute, not a runtime perm.
        return [
            "android.permission.BLUETOOTH_SCAN",
            "android.permission.BLUETOOTH_CONNECT",
        ]
    if sdk >= 23:
        return ["android.permission.ACCESS_FINE_LOCATION"]
    return []


# ---------------------------------------------------------------------------
# Status checks
# ---------------------------------------------------------------------------
def is_granted(permission: str) -> bool:
    if platform != "android":
        return True
    try:
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        ContextCompat = autoclass("androidx.core.content.ContextCompat")
        PackageManager = autoclass("android.content.pm.PackageManager")
        return (ContextCompat.checkSelfPermission(activity, permission)
                == PackageManager.PERMISSION_GRANTED)
    except Exception as e:
        log.warning(f"is_granted({permission}) failed: {e}")
        return False


def all_granted() -> bool:
    return all(is_granted(p) for p in required_permissions())


def permission_status() -> dict[str, bool]:
    """Snapshot of every required permission → granted bool. UI-friendly."""
    return {p: is_granted(p) for p in required_permissions()}


def should_show_rationale(permission: str) -> bool:
    """True iff we can re-prompt (soft denial, not 'don't ask again')."""
    if platform != "android":
        return False
    try:
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        ActivityCompat = autoclass("androidx.core.app.ActivityCompat")
        return bool(ActivityCompat.shouldShowRequestPermissionRationale(
            activity, permission))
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

    perms = required_permissions()
    if not perms or all_granted():
        _dispatch(on_result, PermissionState.GRANTED)
        return

    try:
        from android.permissions import request_permissions, Permission
    except Exception as e:
        log.exception(f"kivy android.permissions unavailable: {e}")
        _dispatch(on_result, PermissionState.DENIED)
        return

    # Map string names to kivy's Permission enum where possible; fall back
    # to raw strings for perms kivy doesn't know about yet.
    perm_args = []
    for p in perms:
        short = p.rsplit(".", 1)[-1]
        perm_args.append(getattr(Permission, short, p))

    def _cb(_requested, results):
        if results and all(results):
            _dispatch(on_result, PermissionState.GRANTED)
            return
        # Denied. Distinguish "soft deny" from "permanently denied":
        # if the user just denied, shouldShowRationale is True and we can
        # retry. If it is False for *any* denied perm, treat as permanent.
        denied = [p for p, r in zip(perms, results) if not r]
        permanent = any(not should_show_rationale(p) for p in denied)
        state = (PermissionState.DENIED_PERMANENTLY
                 if permanent else PermissionState.DENIED)
        log.info(f"BLE permission denied: {denied} permanent={permanent}")
        _dispatch(on_result, state)

    try:
        request_permissions(perm_args, _cb)
    except Exception as e:
        log.exception(f"request_permissions failed: {e}")
        _dispatch(on_result, PermissionState.DENIED)


def _dispatch(callback, state: PermissionState):
    if callback is None:
        return
    Clock.schedule_once(lambda _dt: callback(state), 0)


# ---------------------------------------------------------------------------
# Location service (Android 10+ requires it ON unless neverForLocation holds)
# ---------------------------------------------------------------------------
def is_location_service_enabled() -> bool:
    if platform != "android":
        return True
    try:
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        Context = autoclass("android.content.Context")
        LocationManager = autoclass("android.location.LocationManager")
        lm = activity.getSystemService(Context.LOCATION_SERVICE)
        if hasattr(lm, "isLocationEnabled"):          # API 28+
            return bool(lm.isLocationEnabled())
        return (lm.isProviderEnabled(LocationManager.GPS_PROVIDER)
                or lm.isProviderEnabled(LocationManager.NETWORK_PROVIDER))
    except Exception as e:
        log.warning(f"location service check failed: {e}")
        return True


# ---------------------------------------------------------------------------
# Escape hatches for the UI
# ---------------------------------------------------------------------------
def open_app_settings():
    """Open this app's Android settings page (for manual perm grant)."""
    if platform != "android":
        return
    try:
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        Intent = autoclass("android.content.Intent")
        Settings = autoclass("android.provider.Settings")
        Uri = autoclass("android.net.Uri")
        intent = Intent(Settings.ACTION_APPLICATION_DETAILS_SETTINGS)
        intent.setData(Uri.parse("package:" + activity.getPackageName()))
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        activity.startActivity(intent)
    except Exception as e:
        log.exception(f"open_app_settings failed: {e}")


def open_bluetooth_settings():
    """Open the system Bluetooth settings page."""
    if platform != "android":
        return
    try:
        from jnius import autoclass
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        Intent = autoclass("android.content.Intent")
        Settings = autoclass("android.provider.Settings")
        intent = Intent(Settings.ACTION_BLUETOOTH_SETTINGS)
        intent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK)
        activity.startActivity(intent)
    except Exception as e:
        log.exception(f"open_bluetooth_settings failed: {e}")


# ---------------------------------------------------------------------------
# buildozer.spec note — neverForLocation lives in the manifest:
#
#   android.permissions = BLUETOOTH_SCAN,BLUETOOTH_CONNECT,ACCESS_FINE_LOCATION
#   android.api = 34
#   android.minapi = 21
#
# Then patch the manifest to add the attribute (buildozer doesn't expose it
# directly). Two ways:
#
#   1) Simple: add a build hook to buildozer.spec:
#        p4a.hook = hooks.py
#      and in hooks.py:
#        def before_apk_build(toolchain):
#            manifest = toolchain.ctx.android_manifest_path
#            ... replace BLUETOOTH_SCAN line with
#                <uses-permission android:name="android.permission.BLUETOOTH_SCAN"
#                                 android:usesPermissionFlags="neverForLocation" />
#
#   2) Newer buildozer supports:
#        android.manifest.permissions.BLUETOOTH_SCAN = usesPermissionFlags=neverForLocation
#      (verify against your buildozer version).
#
# Without this attribute Android 12+ will ALSO demand ACCESS_FINE_LOCATION
# for BLE scans even after BLUETOOTH_SCAN is granted.
# ---------------------------------------------------------------------------