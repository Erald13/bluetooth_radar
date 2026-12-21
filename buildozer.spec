[app]

# ---- App identity ----
title = BT Radar
package.name = btradar
package.domain = com.vivoy27


# Automatically accept Android SDK license agreements.
android.accept_sdk_license = True

# ---- Source ----
# main.py at the repo root forwards to src/main.py (p4a needs it here).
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

# ---- Java sources ----
# java/org/btradar/BleScanCallback.java (+ BleListener.java) is a concrete
# ScanCallback subclass. pyjnius cannot subclass the abstract ScanCallback
# directly, so Python implements the small BleListener interface instead.
android.add_src = java

# ---- Orientation & fullscreen ----
orientation = portrait
fullscreen = 0

# ---- Icon ----
# png, 512x512 recommended.
icon.filename = %(source.dir)s/assets/icons/radar_icon.png

# ---- Android permissions ----
# Runtime-requested by src/ble/permissions.py based on SDK level:
#   API >= 31: BLUETOOTH_SCAN + BLUETOOTH_CONNECT (+ ACCESS_FINE_LOCATION,
#              requested as optional so scan results are never filtered)
#   API 23-30: ACCESS_FINE_LOCATION
#   API <= 30: BLUETOOTH + BLUETOOTH_ADMIN are install-time permissions
#              that BLE scanning needs on those versions.
android.permissions = android.permission.BLUETOOTH_SCAN,android.permission.BLUETOOTH_CONNECT,android.permission.ACCESS_FINE_LOCATION,(name=android.permission.BLUETOOTH;maxSdkVersion=30),(name=android.permission.BLUETOOTH_ADMIN;maxSdkVersion=30)

# ---- Modern Android target ----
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

# ---- Artifacts ----
android.release_artifact = aab
android.debug_artifact = apk

[buildozer]
log_level = 2
warn_on_root = 1
