"""Setup, Reload, Unload, Kopplung, Klingel und Dialog in einem echten Home Assistant (Test-Instanz).

Die Kamera ist die ORIGINALE ``HikConnectCamera`` aus Hik-Connect 3.5.2 (mit gefälschter Cloud-API).
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from homeassistant.components import camera as camera_component
from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import entity_registry as er
from homeassistant.setup import async_setup_component
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.vdm10_homekit.const import (
    CONF_CAMERA_ENTITY,
    CONF_DOORBELL_ENTITY,
    CONF_NAME,
    CONF_PIN,
    CONF_PORT,
    CONF_STREAM_ADDRESS,
    DOMAIN,
)

from .conftest import free_udp_port
from .e2e import child_pids, talkback_threads

_SRC = os.environ.get("HIKCONNECT_SRC")
pytestmark = pytest.mark.skipif(
    not _SRC or not (Path(_SRC) / "custom_components" / "hikconnect" / "camera.py").exists(),
    reason="HIKCONNECT_SRC zeigt nicht auf ein Checkout von home-assistant-hikconnect 3.5.2",
)

CAMERA_ID = "camera.aussen_outdoor_station"
DOORBELL_ID = "event.aussen_outdoor_station_ring"


@pytest.fixture(autouse=True)
def _auto_enable(enable_custom_integrations: None) -> None:  # noqa: PT004
    return None


@pytest.fixture(autouse=True)
def _network_and_zeroconf(hass, tmp_path, mock_async_zeroconf: MagicMock):
    hass.config.config_dir = str(tmp_path)  # Kopplungsdaten nie in das Testpaket schreiben
    with patch(
        "homeassistant.components.network.async_get_announce_addresses", AsyncMock(return_value=["127.0.0.1"])
    ):
        yield


def _free_tcp_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


async def _add_hik_camera(hass, *, talk: int = 1):
    assert _SRC
    if _SRC not in sys.path:
        sys.path.append(_SRC)
    from custom_components.hikconnect.camera import HikConnectCamera

    assert await async_setup_component(hass, "camera", {})
    api = MagicMock()
    api.get_call_status = AsyncMock(return_value={"status": "idle"})
    api.answer_call = AsyncMock()
    device = {"id": "dev1", "serial": "SERIAL1234", "type": "VDM10", "talk": talk, "locks": {}, "name": "Tür"}
    camera = HikConnectCamera(api, "entry", device, {"id": "c1", "name": "Aussen Outdoor Station", "channel_number": 1, "is_shown": True}, None)
    camera.entity_id = CAMERA_ID
    await hass.data[camera_component.DATA_COMPONENT].async_add_entities([camera])
    # Die Original-Integration registriert ihre Kamera unter der Plattform "hikconnect"
    import attr

    registry = er.async_get(hass)
    reg_entry = registry.async_get(CAMERA_ID)
    assert reg_entry is not None
    registry.entities[CAMERA_ID] = attr.evolve(reg_entry, platform="hikconnect")
    return camera, api


async def _setup(hass, **extra) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="VDM10",
        unique_id=CAMERA_ID,
        data={CONF_NAME: "VDM10 Türklingel", CONF_CAMERA_ENTITY: CAMERA_ID, CONF_PORT: _free_tcp_port(),
              CONF_STREAM_ADDRESS: "127.0.0.1", CONF_PIN: "123-45-678", **extra},
    )  # fmt: skip
    entry.add_to_hass(hass)
    await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_setup_pairing_reload_unload(hass, tmp_path) -> None:
    camera, api = await _add_hik_camera(hass)
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.LOADED
    hub = entry.runtime_data
    assert hub.driver is not None and hub.accessory is not None
    assert hub.accessory.category == 18  # Video Door Bell
    port = hub.driver.state.port
    pin = hub.driver.state.pincode

    # Kopplungsmeldung mit QR-Code
    notifications = hass.data["persistent_notification"]
    assert entry.entry_id in notifications
    assert hub.pairing_qr and hub.pairing_qr.startswith(b"<?xml") or b"<svg" in (hub.pairing_qr or b"")

    # Zustandsdatei wurde sofort geschrieben (Kopplung übersteht einen Neustart)
    assert os.path.exists(hub.persist_path)

    # Reload: gleiche Kopplungsdaten, kein hängender Prozess/Thread
    assert await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    hub2 = entry.runtime_data
    assert hub2 is not hub and hub2.driver.state.pincode == pin == b"123-45-678" and hub2.driver.state.port == port

    # Unload räumt alles auf
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED
    assert not child_pids() and not talkback_threads()
    assert entry.entry_id not in hass.data["persistent_notification"]
    api.answer_call.assert_not_called()

    # Eintrag löschen entfernt die Kopplungsdaten
    persist = hub2.persist_path
    assert await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()
    assert not os.path.exists(persist)


async def test_pairing_qr_view_requires_secret(hass, hass_client_no_auth) -> None:
    await _add_hik_camera(hass)
    entry = await _setup(hass)
    hub = entry.runtime_data
    client = await hass_client_no_auth()
    good = f"/api/{DOMAIN}/pairingqr?{entry.entry_id}-{hub.pairing_qr_secret}"
    resp = await client.get(good)
    assert resp.status == 200 and resp.content_type == "image/svg+xml"
    assert (await client.get(f"/api/{DOMAIN}/pairingqr?{entry.entry_id}-{'0' * 64}")).status == 401
    assert (await client.get(f"/api/{DOMAIN}/pairingqr")).status == 401
    await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()


async def test_doorbell_event_rings_homekit(hass) -> None:
    await _add_hik_camera(hass)
    entry = await _setup(hass, **{CONF_DOORBELL_ENTITY: DOORBELL_ID})
    hub = entry.runtime_data
    accessory = hub.accessory
    ring_iids = {accessory.iid_manager.get_iid(accessory._char_doorbell), accessory.iid_manager.get_iid(accessory._char_switch)}  # noqa: SLF001
    published: list[tuple[str, int]] = []
    hub.driver.publish = lambda data, *a, **k: published.append(
        ("Programmable Switch Event" if data["iid"] in ring_iids else "other", data["value"])
    )

    hass.states.async_set(DOORBELL_ID, "unavailable")  # Start/Wiederverbindung: kein Klingeln
    hass.states.async_set(DOORBELL_ID, "2026-12-15T09:00:00.000+00:00")  # wiederhergestellter Zeitstempel
    await hass.async_block_till_done()
    assert published == []

    hass.states.async_set(DOORBELL_ID, "2026-12-15T10:05:00.000+00:00")
    await hass.async_block_till_done()
    assert [name for name, _ in published].count("Programmable Switch Event") == 2  # Doorbell + Stateless Switch

    hass.states.async_set(DOORBELL_ID, "unavailable")  # Verbindungsverlust ist kein Klingeln
    hass.states.async_set(DOORBELL_ID, "2026-12-15T10:06:00.000+00:00")
    await hass.async_block_till_done()
    assert [name for name, _ in published].count("Programmable Switch Event") == 2

    hass.states.async_set(DOORBELL_ID, "2026-12-15T10:07:00.000+00:00")  # zweites echtes Klingeln
    await hass.async_block_till_done()
    assert [name for name, _ in published].count("Programmable Switch Event") == 4
    await hass.config_entries.async_unload(entry.entry_id)


async def test_snapshot_does_not_talk_or_answer(hass) -> None:
    camera, api = await _add_hik_camera(hass)
    entry = await _setup(hass)
    hub = entry.runtime_data
    api.talk = MagicMock(side_effect=AssertionError("talk()"))
    with patch.object(type(camera), "async_camera_image", AsyncMock(return_value=b"\xff\xd8x\xff\xd9")):
        jpeg = await hub.accessory.async_get_snapshot({"image-width": 640, "image-height": 360})
    assert jpeg.startswith(b"\xff\xd8")
    api.talk.assert_not_called()
    api.answer_call.assert_not_called()
    await hass.config_entries.async_unload(entry.entry_id)


async def test_incompatible_or_missing_camera_retries(hass) -> None:
    # Kamera existiert nicht (Hik-Connect noch nicht geladen) -> später erneut versuchen, kein Absturz
    assert await async_setup_component(hass, "camera", {})
    entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    await hass.config_entries.async_unload(entry.entry_id)


async def test_foreign_camera_is_rejected_with_clear_reason(hass, caplog) -> None:
    assert await async_setup_component(hass, "camera", {})
    foreign = MagicMock()
    foreign.entity_id = CAMERA_ID
    with patch("custom_components.vdm10_homekit.hub.get_camera_from_entity_id", return_value=foreign):
        entry = await _setup(hass)
    assert entry.state is ConfigEntryState.SETUP_RETRY
    assert "nicht mit dieser Version der Hik-Connect-Integration kompatibel" in caplog.text
    await hass.config_entries.async_unload(entry.entry_id)


async def test_config_flow_and_options(hass) -> None:
    await _add_hik_camera(hass)
    from homeassistant.data_entry_flow import FlowResultType

    port = _free_tcp_port()
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    assert result["type"] is FlowResultType.FORM

    # Kamera, die nicht von Hik-Connect stammt, wird abgelehnt
    registry = er.async_get(hass)
    registry.async_get_or_create("camera", "other", "x", suggested_object_id="fremd")
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "T", CONF_CAMERA_ENTITY: "camera.fremd", CONF_PORT: port}
    )
    assert result["errors"] == {CONF_CAMERA_ENTITY: "not_hikconnect"}

    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "Tür", CONF_CAMERA_ENTITY: CAMERA_ID, CONF_PORT: port}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    await hass.async_block_till_done()
    entry = hass.config_entries.async_entries(DOMAIN)[0]
    assert entry.state is ConfigEntryState.LOADED
    assert len(entry.data[CONF_PIN]) == 10 and entry.data[CONF_PIN].count("-") == 2

    # derselbe Port / dieselbe Kamera ein zweites Mal
    result = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_NAME: "Zweite", CONF_CAMERA_ENTITY: CAMERA_ID, CONF_PORT: port}
    )
    assert result["errors"] == {CONF_PORT: "port_in_use"}

    # Optionen laden die Integration neu
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] is FlowResultType.FORM
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"video_mode": "transcode", "max_width": 1024, "max_height": 576, "max_fps": 10, "talk_gate": "always", "talk_threshold": 300},
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.LOADED
    assert entry.runtime_data.accessory._backend.video_mode == "transcode"  # noqa: SLF001
    assert entry.runtime_data.accessory._backend.talk_gate == "always"  # noqa: SLF001
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert not child_pids() and not talkback_threads()
