# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Manifest `behaviorHints` reads (pure Python, no Kodi imports).

stremio-core 0.71.2 deserializes every `ManifestBehaviorHints` boolean
(`adult`, `p2p`, `configurable`, `configurationRequired`, `epgProvider`)
through `BoolOrString`, which accepts a JSON bool or exactly the strings
"true"/"false" (src/types/addon/manifest.rs:485-540, commit 85a58657).
Addons in the wild send the string form, so a strict `is True` read
silently ignores them.
"""


def bool_or_string(value):
    """`True`/`False` for a bool or the exact strings "true"/"false";
    anything else is False (upstream rejects the whole manifest, we just
    ignore the unreadable hint)."""
    if isinstance(value, bool):
        return value
    return value == 'true'


def manifest_hint(manifest, name):
    """Boolean `manifest['behaviorHints'][name]`, False when the manifest
    or its hints are not dicts (a third-party addon controls both)."""
    hints = manifest.get('behaviorHints') if isinstance(manifest, dict) else None
    if not isinstance(hints, dict):
        return False
    return bool_or_string(hints.get(name))
