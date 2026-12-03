"""The one-line connection code and private-address handoff."""
from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture
def connection(monkeypatch):
    monkeypatch.syspath_prepend(
        str(Path(__file__).resolve().parents[1] / "skills/rig-remote-ops/scripts")
    )
    import setup_connection

    return setup_connection


RECORD = {
    "host": "100.64.0.42",
    "port": 8100,
    "tier": 2,
    "hostname": "DESKTOP-RIG",
    "sandbox": r"C:\Users\admin\Desktop\TestSim",
}


def test_code_round_trips_a_record(connection):
    code = connection.encode_record(RECORD)
    assert code.startswith("rig1:")
    assert connection.decode_record(code) == RECORD


def test_code_has_no_padding_or_url_unsafe_characters(connection):
    code = connection.encode_record(RECORD)
    assert "=" not in code
    assert "+" not in code
    assert "/" not in code


def test_file_and_code_are_interchangeable(connection, tmp_path):
    record_path = tmp_path / "rig-connection.json"
    import json

    record_path.write_text(json.dumps(RECORD), encoding="utf-8")
    assert connection.load_record(str(record_path)) == RECORD
    assert connection.load_record(connection.encode_record(RECORD)) == RECORD


def test_malformed_code_is_rejected(connection):
    with pytest.raises(ValueError):
        connection.decode_record("rig1:not-base64")


@pytest.mark.parametrize("host", ["100.64.0.42", "192.168.1.20", "10.0.0.5", "172.16.0.9", "127.0.0.1"])
def test_private_and_loopback_addresses_are_accepted(connection, host):
    record = dict(RECORD, host=host)
    assert str(connection.settings(record).host) == host


@pytest.mark.parametrize("host", ["8.8.8.8", "203.0.113.9"])
def test_public_addresses_are_rejected(connection, host):
    with pytest.raises(ValueError, match="private IPv4"):
        connection.settings(dict(RECORD, host=host))
