"""App-wide configuration: theme, layout metrics, safe-area insets."""
from kivy.metrics import dp
from kivy.utils import platform

# ---------- App identity ----------
APP_NAME = "BT Radar"
APP_VERSION = "1.0.0"

# ---------- Theme ----------
COLOR_BG          = (0.05, 0.07, 0.10, 1)
COLOR_SURFACE     = (0.10, 0.13, 0.18, 1)
COLOR_SURFACE_ALT = (0.16, 0.20, 0.27, 1)
COLOR_PRIMARY     = (0.20, 0.85, 0.60, 1)
COLOR_ACCENT      = (0.30, 0.65, 1.00, 1)
COLOR_WARN        = (1.00, 0.75, 0.20, 1)
COLOR_DANGER      = (1.00, 0.35, 0.35, 1)
COLOR_TEXT        = (0.95, 0.97, 1.00, 1)
COLOR_TEXT_DIM    = (0.65, 0.70, 0.78, 1)

# ---------- Layout metrics (already density-scaled, i.e. pixels) ----------
# The header's real height is HEADER_CONTENT_HEIGHT + safe_top; the screen
# computes that (RadarScreen.header_height).
HEADER_CONTENT_HEIGHT  = dp(56)
HEADER_HEIGHT          = HEADER_CONTENT_HEIGHT      # backwards-compatible alias
STATUS_ROW_HEIGHT      = dp(24)
FILTER_BAR_HEIGHT      = dp(48)
LIST_COLLAPSED_HEIGHT  = dp(44)   # toggle handle only
LIST_EXPANDED_HEIGHT   = dp(240)  # handle + list body

# Fallbacks used when the OS cannot be queried (desktop / older Android).
DEFAULT_SAFE_TOP    = dp(28)   # status bar
DEFAULT_SAFE_BOTTOM = dp(20)   # gesture / navigation bar


def _query_android_insets():
    """Return (top_px, bottom_px) from Android resources, or None.

    Values are RAW PIXELS on purpose: Kivy lays everything out in pixels,
    and `dp()` also returns pixels. Returning Android dp here (as an earlier
    version did) made the insets roughly `density` times too small.
    """
    if platform != "android":
        return None
    try:
        from jnius import autoclass  # type: ignore
        activity = autoclass("org.kivy.android.PythonActivity").mActivity
        res = activity.getResources()

        top_px = 0
        sb_id = res.getIdentifier("status_bar_height", "dimen", "android")
        if sb_id > 0:
            top_px = res.getDimensionPixelSize(sb_id)

        bot_px = 0
        nb_id = res.getIdentifier("navigation_bar_height", "dimen", "android")
        if nb_id > 0:
            bot_px = res.getDimensionPixelSize(nb_id)

        return (float(top_px), float(bot_px))
    except Exception:
        return None


def compute_safe_area():
    """Return (top, bottom) insets in pixels with sane minimums."""
    queried = _query_android_insets()
    if queried is None:
        return DEFAULT_SAFE_TOP, DEFAULT_SAFE_BOTTOM
    top_px, bottom_px = queried
    # Some ROMs report 0 while a bar is still visible — enforce a floor.
    top    = max(top_px,    DEFAULT_SAFE_TOP    * 0.5)
    bottom = max(bottom_px, DEFAULT_SAFE_BOTTOM * 0.5)
    return top, bottom