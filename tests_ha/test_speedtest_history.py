"""Per-WAN speedtest sensors read from the v2 ``/speedtest`` history."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime
from typing import Any
from unittest.mock import AsyncMock, patch

import pytest
from custom_components.unifi_gateway_rest import coordinator as coordinator_module
from custom_components.unifi_gateway_rest.aiounifigw import (
    Capabilities,
    GwApiError,
    GwAuthError,
    SpeedtestHistory,
    WanSpeedtest,
)
from custom_components.unifi_gateway_rest.const import DOMAIN
from custom_components.unifi_gateway_rest.diagnostics import (
    async_get_config_entry_diagnostics,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant.common import MockConfigEntry

WITH_SPEEDTEST = Capabilities(device=True, health=True, sysinfo=True, speedtest_history=True)
WITHOUT_SPEEDTEST = Capabilities(device=True, health=True, sysinfo=True)


async def _setup(
    hass: HomeAssistant, entry: MockConfigEntry, client: AsyncMock, caps: Capabilities
) -> None:
    entry.add_to_hass(hass)
    with patch.multiple(
        "custom_components.unifi_gateway_rest",
        GatewayClient=lambda *a, **k: client,
        probe=AsyncMock(return_value=caps),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()


def _entity(hass: HomeAssistant, unique: str) -> str | None:
    return er.async_get(hass).async_get_entity_id("sensor", DOMAIN, unique)


async def test_per_wan_speedtest_entities(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    await _setup(hass, config_entry, mock_client, WITH_SPEEDTEST)
    uid = config_entry.unique_id

    def state(key: str) -> Any:
        entity_id = _entity(hass, f"{uid}_{key}")
        assert entity_id is not None, f"missing sensor {key}"
        return hass.states.get(entity_id).state

    assert state("wan_speedtest_download") == "1150.5"
    assert state("wan_speedtest_upload") == "560.0"
    assert state("wan_speedtest_ping") == "24"
    assert state("wan_speedtest_last_run") == "2026-11-18T11:06:40+00:00"

    assert state("wan2_speedtest_download") == "400.0"
    assert state("wan2_speedtest_upload") == "40.0"
    assert state("wan2_speedtest_ping") == "22"
    assert state("wan2_speedtest_last_run") == "2026-11-18T11:08:00+00:00"


async def test_no_per_wan_speedtest_entities_without_capability(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    await _setup(hass, config_entry, mock_client, WITHOUT_SPEEDTEST)
    uid = config_entry.unique_id
    for key in (
        "wan_speedtest_download",
        "wan_speedtest_upload",
        "wan_speedtest_ping",
        "wan_speedtest_last_run",
        "wan2_speedtest_download",
    ):
        assert _entity(hass, f"{uid}_{key}") is None, key
    mock_client.get_speedtest_history.assert_not_called()


async def test_speedtest_history_caching_and_immediate_refresh(
    hass: HomeAssistant,
    config_entry: MockConfigEntry,
    mock_client: AsyncMock,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    clock = [1000.0]
    monkeypatch.setattr(coordinator_module.time, "monotonic", lambda: clock[0])
    await _setup(hass, config_entry, mock_client, WITH_SPEEDTEST)
    assert mock_client.get_speedtest_history.await_count == 1

    coordinator = config_entry.runtime_data.coordinator
    # Normal 30s polls reuse the cached history without calling the v2 endpoint.
    clock[0] += coordinator_module.SPEEDTEST_REFRESH_S - 1
    await coordinator.async_refresh()
    assert mock_client.get_speedtest_history.await_count == 1

    # When health reports a newer speedtest_last_run, refresh immediately in the same poll.
    updated = SpeedtestHistory(
        by_wan={
            "WAN": WanSpeedtest(
                download_mbps=1300.0,
                upload_mbps=620.0,
                ping_ms=21,
                last_run=datetime.fromtimestamp(1795086400, UTC),
                interface_name="eth6",
            )
        },
        by_ifname={},
    )
    mock_client.get_speedtest_history = AsyncMock(return_value=updated)
    health = mock_client.get_health.return_value
    mock_client.get_health = AsyncMock(
        return_value=replace(
            health,
            speedtest=replace(health.speedtest, last_run=datetime.fromtimestamp(1795086400, UTC)),
        )
    )
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert mock_client.get_speedtest_history.await_count == 1

    uid = config_entry.unique_id
    dl_id = _entity(hass, f"{uid}_wan_speedtest_download")
    wan2_dl_id = _entity(hass, f"{uid}_wan2_speedtest_download")
    assert dl_id is not None and wan2_dl_id is not None
    assert hass.states.get(dl_id).state == "1300.0"
    assert hass.states.get(wan2_dl_id).state == "unknown"

    # A transient error on the next scheduled refresh keeps the last cached history.
    clock[0] += coordinator_module.SPEEDTEST_REFRESH_S + 1
    mock_client.get_speedtest_history = AsyncMock(side_effect=GwApiError("busy", status=503))
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert hass.states.get(dl_id).state == "1300.0"


async def test_speedtest_history_unknown_when_initial_fetch_fails(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    mock_client.get_speedtest_history = AsyncMock(side_effect=GwApiError("busy", status=503))
    await _setup(hass, config_entry, mock_client, WITH_SPEEDTEST)
    uid = config_entry.unique_id
    dl_id = _entity(hass, f"{uid}_wan_speedtest_download")
    assert dl_id is not None
    assert hass.states.get(dl_id).state == "unknown"


async def test_diagnostics_carry_speedtest_history(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client: AsyncMock
) -> None:
    await _setup(hass, config_entry, mock_client, WITH_SPEEDTEST)
    diag = await async_get_config_entry_diagnostics(hass, config_entry)
    assert diag["capabilities"]["speedtest_history"] is True
    assert diag["speedtest_history"]["by_wan"]["WAN"]["download_mbps"] == 1150.5
    assert diag["speedtest_history"]["by_wan"]["WAN2"]["download_mbps"] == 400.0


@pytest.mark.parametrize(
    "error",
    [
        GwApiError("not found", status=404),
        GwAuthError("unauthorized"),
        GwApiError("server error", status=500),
    ],
    ids=["404", "401", "500"],
)
async def test_a_failing_speedtest_history_never_stops_the_entry(
    hass: HomeAssistant, config_entry: MockConfigEntry, mock_client: AsyncMock, error: Exception
) -> None:
    mock_client.get_speedtest_history = AsyncMock(side_effect=error)
    config_entry.add_to_hass(hass)
    with patch("custom_components.unifi_gateway_rest.GatewayClient", lambda *a, **k: mock_client):
        assert await hass.config_entries.async_setup(config_entry.entry_id)
        await hass.async_block_till_done()

    assert config_entry.state is ConfigEntryState.LOADED
    uid = config_entry.unique_id
    assert _entity(hass, f"{uid}_wan_speedtest_download") is None
    assert _entity(hass, f"{uid}_cpu") is not None
    assert not hass.config_entries.flow.async_progress()
