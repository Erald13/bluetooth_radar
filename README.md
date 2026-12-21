# BT Radar

A Kivy app that scans for Bluetooth LE devices and shows them on a radar.
Distance is a rough estimate from signal strength (RSSI); the bearing on
the radar is cosmetic because BLE advertising carries no direction.

## Layout

```
main.py                  p4a entry point (forwards to src/main.py)
buildozer.spec           build configuration
java/org/btradar/        ScanCallback bridge (compiled by p4a)
src/main.py              App class + lifecycle
src/app_config.py        theme, metrics, safe-area insets
src/ble/                 permissions, scanner, RSSI estimator
src/ui/                  screens, radar widget, device list, KV theme
src/utils/storage.py     labels / favourites (JSON, app-private)
```

## Desktop preview

`python main.py` runs the UI with a mock scanner (needs `kivy`).

## Android build

`buildozer -v android debug`, or push to GitHub and use the
"Build APK" workflow.
