"""BT Radar — application entry point and lifecycle management."""
from __future__ import annotations

import os

from kivy.app import App
from kivy.clock import Clock
from kivy.config import Config
from kivy.core.window import Window
from kivy.lang import Builder
from kivy.logger import Logger
from kivy.uix.screenmanager import ScreenManager

from src import app_config
from src.ble import permissions
from src.utils.storage import get_default_store

log = Logger.getChild(__name__)

# Configure the window BEFORE Kivy creates it. On Android the OS ignores
# width/height and uses the manifest's orientation, but desktop previews
# benefit from a portrait-shaped window.
Config.set("graphics", "width", "400")
Config.set("graphics", "height", "800")
Config.set("graphics", "resizable", 0)
Config.set("kivy", "exit_on_escape", 0)   # back button handled by us


def _load_kv() -> None:
    """Load the KV file. Handles both dev (cwd=repo) and APK (cwd=app)."""
    candidates = [
        os.path.join(os.path.dirname(__file__), "ui", "radar_theme.kv"),
        os.path.join("src", "ui", "radar_theme.kv"),
        "radar_theme.kv",
    ]
    for path in candidates:
        if os.path.exists(path):
            Builder.load_file(path)
            log.info(f"Loaded KV: {path}")
            return
    raise FileNotFoundError(f"radar_theme.kv not found in {candidates}")


class BTRadarApp(App):
    title = app_config.APP_NAME

    def __init__(self, **kw):
        super().__init__(**kw)
        self.screen_manager: ScreenManager | None = None
        self.radar_screen = None
        self._was_scanning_before_pause = False
        self._keyboard_bound = False
        self._perm_request_scheduled = None

    # ------------------------------------------------------------------
    # build / start
    # ------------------------------------------------------------------
    def build(self):
        _load_kv()
        from src.ui.screens import RadarScreen

        self.screen_manager = ScreenManager()
        self.radar_screen = RadarScreen(name="radar")
        self.screen_manager.add_widget(self.radar_screen)
        return self.screen_manager

    def on_start(self):
        Window.bind(on_keyboard=self._on_keyboard)
        self._keyboard_bound = True

        # Defer the permission prompt past the first frame. Showing a
        # dialog during initial layout can cause a visible jank and (on
        # some OEM ROMs) an ANR warning. 150 ms is enough for the window
        # to become interactive.
        self._perm_request_scheduled = Clock.schedule_once(
            self._request_startup_permissions, 0.15)

    def _request_startup_permissions(self, _dt):
        self._perm_request_scheduled = None
        permissions.request_ble_permissions(self._on_perm_result)

    def _on_perm_result(self, state):
        log.info(f"Startup BLE permission state: {state}")
        # Do not auto-start scanning — the user taps the scan button.
        # The scanner re-checks permissions on every start(), so a denial
        # here simply means the user gets re-prompted on scan.

    # ------------------------------------------------------------------
    # pause / resume / stop
    # ------------------------------------------------------------------
    def on_pause(self) -> bool:
        """Backgrounded. Must return True so the process is not killed."""
        log.info("on_pause: stopping BLE + rendering, flushing store")
        try:
            self._pause_ble_and_render()
        except Exception:
            log.exception("on_pause: BLE/render pause failed")
        # Persist label/favorites now — the OS may kill the process
        # without invoking on_stop.
        try:
            get_default_store().save()
        except Exception:
            log.exception("on_pause: store save failed")
        return True

    def on_resume(self):
        log.info("on_resume: restoring UI + resuming scan if needed")
        try:
            self._resume_ble_and_render()
        except Exception:
            log.exception("on_resume failed")

    def on_stop(self):
        log.info("on_stop: full teardown")
        try:
            self._shutdown_ble_and_render()
        except Exception:
            log.exception("on_stop: BLE/render shutdown failed")
        try:
            get_default_store().save()
        except Exception:
            log.exception("on_stop: store save failed")

        # Drop the keyboard binding so the callback (which holds a ref
        # to this App) cannot leak if the process outlives teardown.
        try:
            if self._keyboard_bound:
                Window.unbind(on_keyboard=self._on_keyboard)
                self._keyboard_bound = False
        except Exception:
            pass

        if self._perm_request_scheduled is not None:
            try:
                self._perm_request_scheduled.cancel()
            except Exception:
                pass
            self._perm_request_scheduled = None

    # ------------------------------------------------------------------
    # lifecycle helpers
    # ------------------------------------------------------------------
    def _pause_ble_and_render(self):
        rs = self.radar_screen
        if rs is None:
            return

        scanner = getattr(rs, "scanner", None)
        if scanner is not None and scanner.is_scanning:
            self._was_scanning_before_pause = True
            scanner.stop()
        else:
            self._was_scanning_before_pause = False

        # Pause the sweep animation so we don't draw to a hidden surface.
        radar = self._get_radar()
        if radar is not None:
            radar.paused = True

    def _resume_ble_and_render(self):
        rs = self.radar_screen
        if rs is None:
            return

        radar = self._get_radar()
        if radar is not None:
            radar.paused = False

        # Only resume if it was scanning when we paused. If the user
        # revoked permissions in the background, scanner.start() will
        # re-request and either start or emit a failure state.
        if self._was_scanning_before_pause:
            scanner = getattr(rs, "scanner", None)
            if scanner is not None:
                scanner.start()
            self._was_scanning_before_pause = False

    def _shutdown_ble_and_render(self):
        rs = self.radar_screen
        if rs is None:
            return

        scanner = getattr(rs, "scanner", None)
        if scanner is not None:
            try:
                scanner.shutdown()
            except Exception:
                log.exception("scanner.shutdown failed")

        radar = self._get_radar()
        if radar is not None:
            radar.paused = True

    def _get_radar(self):
        """Resolve the RadarWidget, tolerating missing screen/ids."""
        rs = self.radar_screen
        if rs is None or not hasattr(rs, "ids"):
            return None
        try:
            return rs.ids.get("radar")
        except Exception:
            return None

    # ------------------------------------------------------------------
    # Android hardware back button
    # ------------------------------------------------------------------
    def _on_keyboard(self, _window, key, *_args):
        # key 27 == ESC on desktop; back button on Android.
        # Delegate to screen manager: pop if we have history, else let
        # the OS handle it (minimise / exit).
        if key == 27 and self.screen_manager is not None:
            if self.screen_manager.current != "radar":
                self.screen_manager.current = "radar"
                return True
        return False


def main():
    BTRadarApp().run()


if __name__ == "__main__":
    main()