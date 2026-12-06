"""The Anthropic API key: entered once, kept encrypted for this Windows user, never in plain text on disk."""

import sys

import pytest

from provenance.addin.keystore import forget_key, load_key, save_key

pytestmark = pytest.mark.skipif(sys.platform != "win32", reason="the key is kept with Windows' own encryption")


def test_key_round_trips_and_is_not_stored_in_plain_text(tmp_path):
    assert load_key(tmp_path) is None
    save_key(tmp_path, "sk-ant-test-not-real-1234")
    assert load_key(tmp_path) == "sk-ant-test-not-real-1234"
    raw = b"".join(p.read_bytes() for p in tmp_path.iterdir())
    assert b"sk-ant-test" not in raw and "sk-ant-test".encode("utf-16-le") not in raw
    forget_key(tmp_path)
    assert load_key(tmp_path) is None


def test_a_damaged_key_file_reads_as_no_key(tmp_path):
    save_key(tmp_path, "sk-ant-test-not-real-1234")
    next(tmp_path.iterdir()).write_bytes(b"garbage")
    assert load_key(tmp_path) is None
