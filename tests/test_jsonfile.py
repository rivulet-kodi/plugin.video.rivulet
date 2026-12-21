# SPDX-FileCopyrightText: 2026 M0Rf30
# SPDX-License-Identifier: MIT

"""`jsonfile.loads`: the nesting guard in front of `json.loads`."""
import json

import pytest

from lib.stremio import jsonfile


def _nested(depth, inner='1'):
    return '[' * depth + inner + ']' * depth


@pytest.mark.parametrize('cast', [str, lambda text: text.encode('utf-8')], ids=['str', 'bytes'])
def test_nesting_up_to_the_limit_parses_and_one_more_level_is_a_value_error(cast):
    assert jsonfile.loads(cast(_nested(jsonfile.MAX_DEPTH))) == json.loads(_nested(jsonfile.MAX_DEPTH))
    with pytest.raises(ValueError):
        jsonfile.loads(cast(_nested(jsonfile.MAX_DEPTH + 1)))


def test_objects_and_mixed_containers_count_toward_the_depth():
    deep = '{"a":' * jsonfile.MAX_DEPTH + '[1]' + '}' * jsonfile.MAX_DEPTH
    with pytest.raises(ValueError):
        jsonfile.loads(deep)


def test_brackets_inside_strings_and_wide_documents_are_not_nesting():
    wide = [{'k': ['[[[[' * 100, '"]}{', i]} for i in range(500)]
    assert jsonfile.loads(json.dumps(wide)) == wide
    assert jsonfile.loads(json.dumps(wide).encode('utf-8')) == wide


def test_escaped_quotes_do_not_end_a_string_early():
    tricky = [['\\"[' * 300]] * 5
    assert jsonfile.loads(json.dumps(tricky)) == tricky


def test_a_document_far_past_the_recursion_limit_is_rejected_without_recursing():
    with pytest.raises(ValueError):
        jsonfile.loads(b'[' * 200_000 + b']' * 200_000)
