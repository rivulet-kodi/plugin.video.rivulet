# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""Manifest behaviorHints booleans: upstream `BoolOrString` (manifest.rs:485-540)."""
from lib import livetv
from lib.stremio.hints import manifest_hint


def test_epg_provider_accepts_bool_and_string_true():
    assert livetv.is_epg_provider({"behaviorHints": {"epgProvider": True}})
    assert livetv.is_epg_provider({"behaviorHints": {"epgProvider": "true"}})
    assert not livetv.is_epg_provider({"behaviorHints": {"epgProvider": "false"}})
    assert not livetv.is_epg_provider({"behaviorHints": {"epgProvider": 1}})


def test_manifest_hint_non_dict_hints_are_empty():
    for manifest in ({"behaviorHints": "x"}, {"behaviorHints": [1]}, {"behaviorHints": None}, None, "m"):
        assert manifest_hint(manifest, "configurable") is False
