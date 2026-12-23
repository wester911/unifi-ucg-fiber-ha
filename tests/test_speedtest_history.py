"""Per-WAN speedtest history parsing (v2 ``/speedtest``)."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import pytest

from aiounifigw.models import SpeedtestHistory, Wan


def _wan(wan_id: str, ifname: str) -> Wan:
    return Wan(
        id=wan_id,
        ifname=ifname,
        up=True,
        is_active=wan_id == "WAN",
        enabled=True,
        ip="",
        media="SFP+",
        speed=10000,
        max_speed=10000,
        latency_ms=15,
        availability=100.0,
        uptime_s=1000,
        rx_rate_bps=0,
        tx_rate_bps=0,
        rx_bytes=0,
        tx_bytes=0,
    )


@pytest.mark.parametrize(
    "payload",
    [
        # Network 11 shape: single-element list wrapping {"data": [...]}
        [
            {
                "data": [
                    {
                        "wan_networkgroup": "WAN",
                        "interface_name": "eth6",
                        "download_mbps": 1100.0,
                        "upload_mbps": 550.0,
                        "latency_ms": 24.0,
                        "time": 1795000000000,
                    }
                ]
            }
        ],
        # Dict wrapper: {"data": [...]}
        {
            "data": [
                {
                    "wan_group": "wan1",
                    "interface": "eth6",
                    "xput_download": 1100.0,
                    "xput_upload": 550.0,
                    "latency": 24,
                    "timestamp": 1795000000,
                }
            ]
        },
        # Bare list of rows with classic field names
        [
            {
                "wan_networkgroup": "WAN",
                "ifname": "eth6",
                "xput_down": 1100.0,
                "xput_up": 550.0,
                "speedtest_ping": 24,
                "rundate": 1795000000,
            }
        ],
    ],
    ids=["network11-list-wrapper", "dict-wrapper-seconds", "bare-list-classic"],
)
def test_response_shapes_and_field_aliases(payload: Any) -> None:
    history = SpeedtestHistory.from_api(payload)
    wan1 = history.for_wan(_wan("WAN", "eth6"))
    assert wan1 is not None
    assert (wan1.download_mbps, wan1.upload_mbps, wan1.ping_ms) == (1100.0, 550.0, 24)
    assert wan1.last_run == datetime.fromtimestamp(1795000000, UTC)
    assert wan1.interface_name == "eth6"


def test_newest_record_wins_per_wan_regardless_of_order() -> None:
    payload = {
        "data": [
            {
                "wan_networkgroup": "WAN",
                "interface_name": "eth6",
                "download_mbps": 1200.0,
                "upload_mbps": 600.0,
                "latency_ms": 20,
                "time": 1795000200000,
            },
            {
                "wan_networkgroup": "WAN",
                "interface_name": "eth6",
                "download_mbps": 800.0,
                "upload_mbps": 400.0,
                "latency_ms": 30,
                "time": 1795000100000,
            },
            {
                "wan_networkgroup": "WAN2",
                "interface_name": "eth4",
                "download_mbps": 940.0,
                "upload_mbps": 120.0,
                "latency_ms": 18,
                "time": 1795000280000,
            },
        ]
    }
    history = SpeedtestHistory.from_api(payload)
    w1 = history.for_wan(_wan("WAN", "eth6"))
    w2 = history.for_wan(_wan("WAN2", "eth4"))
    assert w1 is not None and w1.download_mbps == 1200.0
    assert w2 is not None and w2.download_mbps == 940.0


def test_interface_fallback_when_wan_networkgroup_absent() -> None:
    payload = {
        "data": [
            {
                "interface_name": "eth4",
                "download_mbps": 910.0,
                "upload_mbps": 115.0,
                "latency_ms": 19,
                "time": 1795000000000,
            }
        ]
    }
    history = SpeedtestHistory.from_api(payload)
    assert history.by_wan == {}
    w2 = history.for_wan(_wan("WAN2", "eth4"))
    assert w2 is not None
    assert (w2.download_mbps, w2.upload_mbps, w2.ping_ms) == (910.0, 115.0, 19)
    assert history.for_wan(_wan("WAN", "eth6")) is None
    assert history.for_wan(_wan("WAN3", "")) is None


def test_normalizes_wan_group_names() -> None:
    payload = {
        "data": [
            {"wan_networkgroup": "wan02", "download": 500.0, "upload": 50.0, "time": 1795000000},
            {"wan_networkgroup": "CUSTOM", "download": 300.0, "upload": 30.0, "time": 1795000000},
        ]
    }
    history = SpeedtestHistory.from_api(payload)
    assert "WAN2" in history.by_wan
    assert "CUSTOM" in history.by_wan


def test_skips_incomplete_and_zero_sentinel_rows() -> None:
    payload = {
        "data": [
            "not-a-dict",
            {"download_mbps": 100.0, "upload_mbps": 10.0, "time": 1795000000000},  # no wan/ifname
            {"wan_networkgroup": "WAN", "time": 1795000000000},  # no throughput
            {
                "wan_networkgroup": "WAN2",
                "download_mbps": 0.0,
                "upload_mbps": 0.0,
                "time": 0,
            },  # zero-sentinel never-run
            {
                "wan_networkgroup": "WAN2",
                "download_mbps": 250.0,
                "upload_mbps": None,
                "time": -1,
            },  # negative ts -> last_run None, but valid download kept
        ]
    }
    history = SpeedtestHistory.from_api(payload)
    assert "WAN" not in history.by_wan
    w2 = history.by_wan["WAN2"]
    assert w2.download_mbps == 250.0
    assert w2.upload_mbps is None
    assert w2.last_run is None


@pytest.mark.parametrize("payload", [None, {}, {"data": "bad"}, "oops", 42])
def test_malformed_payload_degrades_to_empty(payload: Any) -> None:
    history = SpeedtestHistory.from_api(payload)
    assert history.by_wan == {}
    assert history.by_ifname == {}
