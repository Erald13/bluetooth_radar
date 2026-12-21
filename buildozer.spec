[app]

# ---- App identity ----
title = BT Radar
package.name = btradar
package.domain = com.vivoy27


# Automatically accept Android SDK license agreements.
android.accept_sdk_license = True

# ---- Source ----
source.dir = .
source.include_exts = py,png,jpg,jpeg,kv,atlas,ttf,otf,json,txt,md
source.exclude_dirs = tests,doc,.github,build,.buildozer,__pycache__
source.exclude_patterns = *.pyc,*.pyo,*.log,.DS_Store

# ---- Version ----
version = 1.0.0

# ---- Dependencies ----
#   python3   — runtime
#   kivy      — UI / KV engine
#   pyjnius   — Java bridge (BluetoothLeScanner, permissions, storage)
#   android   — android.permissions + android.storage helper modules
requirements = python3,kivy,pyjnius,android

# ---- Orientation & fullscreen ----
# Portrait only; Vivo Y27 is 720x1604 physical (~360x795 dp), our layout
# is tuned for this aspect. fullscreen=0 keeps the status bar visible so
# compute_safe_area() gets non-zero insets from resources.
orientation = portrait
fullscreen = 0

# ---- Icon ----
# Used by buildozer for launcher + splash; png, 512x512 recommended.
icon.filename = %(source.dir)s/assets/icons/radar_icon.png

# ---- Android permissions ----
# Runtime-requested by src/ble/permissions.py based on SDK level:
#   API >= 31: BLUETOOTH_SCAN + BLUETOOTH_CONNECT
#   API 23-30: ACCESS_FINE_LOCATION
#
# All three are declared here so the manifest is complete regardless of
# the device's SDK level.
android.permissions = BLUETOOTH_SCAN,BLUETOOTH_CONNECT,ACCESS_FINE_LOCATION

# ---- Modern Android target ----
# API 34 is the Play Store target requirement as of Aug 2024.
# minapi 24 (Android 7) covers ~99% of devices in 2024, including the
# Vivo Y27 (Android 13 / API 33).
android.api = 34
android.minapi = 24
android.ndk_api = 24
android.archs = arm64-v8a, armeabi-v7a

# Let buildozer pick the NDK matching android.api. If your buildozer is
# old and fails, uncomment and bump as needed:
# android.ndk = 25b

# Allow Android auto-backup of the app's private label/favorites store.
android.allow_backup = True

# Splash colour matches app background (app_config.COLOR_BG).
android.presplash_color = #0d1219

# Disable the adaptive icon generator — use the supplied PNG directly.
android.adaptive_icon = False

# Prevent Android from killing the app while scanning / while a
# foreground-ish UI operation is visible. The app is not a foreground
# service (which would need a persistent notification), so we rely on
# the OS's normal pause/resume cycle handled in main.py.
android.allow_pause_on_background = True

# ---- neverForLocation attribute ----
#
# Android 12+ allows BLE scans to skip the ACCESS_FINE_LOCATION
# requirement *if* the manifest declares BLUETOOTH_SCAN with
# android:usesPermissionFlags="neverForLocation".
#
# buildozer does not have first-class syntax for manifest attributes,
# so we ship hooks.py (root) which patches AndroidManifest.xml before
# the APK is assembled. To enable it, uncomment the line below:
#
#   p4a.hook = hooks.py
#
# Without this attribute, Android 12+ will demand ACCESS_FINE_LOCATION
# *in addition to* BLUETOOTH_SCAN before startScan() succeeds. The
# permissions module handles that fallback automatically, but the
# neverForLocation path is more privacy-friendly.
p4a.hook = hooks.py

# ---- p4a build tweaks ----
# Keep the p4a build directory across builds for faster incremental
# compiles; delete build/ and .buildozer/ for a clean build.
android.release_artifact = aab
android.debug_artifact = apk

# ---- Desktop preview (harmless on Android) ----
desktop = False

[buildozer]
log_level = 2
warn_on_root = 1