"""python-for-android hook: patch AndroidManifest.xml with neverForLocation.

Enabled via buildozer.spec:
    p4a.hook = hooks.py

Android 12+ requires BLUETOOTH_SCAN (runtime perm) plus ACCESS_FINE_LOCATION
unless the manifest declares:

    <uses-permission android:name="android.permission.BLUETOOTH_SCAN"
                     android:usesPermissionFlags="neverForLocation" />

Buildozer has no direct syntax for that attribute, so we patch the
generated manifest before the APK is assembled. The hook is defensive:
if the manifest cannot be located (unusual p4a layout), it logs and
lets the build proceed unchanged.
"""
import logging
import os
import re

log = logging.getLogger("btradar.hooks")

_PERM_RE = re.compile(
    r'<uses-permission\s+android:name="android\.permission\.BLUETOOTH_SCAN"'
    r'(\s+[^>]*?)?\s*/>'
)


def _patch(xml: str) -> str:
    def repl(match):
        tag = match.group(0)
        if "usesPermissionFlags" in tag:
            return tag                       # already patched
        return (tag[:-2].rstrip()
                + ' android:usesPermissionFlags="neverForLocation" />')

    return _PERM_RE.sub(repl, xml)


def _candidate_paths(ctx):
    """Yield plausible locations of AndroidManifest.xml."""
    # Preferred: attributes exposed by p4a's Context
    for attr in ("android_manifest_path", "manifest_path"):
        p = getattr(ctx, attr, None) if ctx is not None else None
        if p:
            yield p
    # Fallback: standard p4a build tree
    yield os.path.join(
        "build", "android", "platform",
        "build", "src", "main", "AndroidManifest.xml")


def _apply(*args, **kwargs):
    ctx = args[0] if args else kwargs.get("context") or kwargs.get("ctx")
    for path in _candidate_paths(ctx):
        if path and os.path.exists(path):
            try:
                with open(path, "r", encoding="utf-8") as f:
                    original = f.read()
                patched = _patch(original)
                if patched != original:
                    with open(path, "w", encoding="utf-8") as f:
                        f.write(patched)
                    log.info(
                        "hooks: added neverForLocation to BLUETOOTH_SCAN "
                        "in %s", path)
                return
            except Exception as e:
                log.warning("hooks: manifest patch failed (%s): %s",
                            path, e)
                return
    log.warning(
        "hooks: AndroidManifest.xml not found; skipping "
        "neverForLocation patch")


# Hook entry points expected by p4a's build pipeline. Only the ones p4a
# actually invokes will fire; the rest are harmless no-ops.
def before_apk_build(*args, **kwargs):
    _apply(*args, **kwargs)


def before_aab_build(*args, **kwargs):
    _apply(*args, **kwargs)


# Some p4a versions call this instead
def before_android_build(*args, **kwargs):
    _apply(*args, **kwargs)