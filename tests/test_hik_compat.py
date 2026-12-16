"""Verträge zur ORIGINALEN Hik-Connect-Integration 3.5.2 (unverändert, aus dem Quelltext geladen).

Benötigt ein Checkout von https://github.com/tomasbedrich/home-assistant-hikconnect auf Tag 3.5.2
(Umgebungsvariable ``HIKCONNECT_SRC``) und die Bibliothek ``hikconnect==3.5.2``. Beides ist nur
Testabhängigkeit; die Integration enthält und verändert keinen Code von Hik-Connect.
"""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.vdm10_homekit.hik import HikCameraAdapter, HikCompatibilityError, check_compatibility

_SRC = os.environ.get("HIKCONNECT_SRC")
pytestmark = pytest.mark.skipif(
    not _SRC or not (Path(_SRC) / "custom_components" / "hikconnect" / "camera.py").exists(),
    reason="HIKCONNECT_SRC zeigt nicht auf ein Checkout von home-assistant-hikconnect 3.5.2",
)


@pytest.fixture(scope="module")
def hik_camera_cls():
    assert _SRC
    sys.path.append(_SRC)  # Namespace-Paket custom_components: beide Teile werden zusammengeführt
    from custom_components.hikconnect.camera import HikConnectCamera

    return HikConnectCamera


def test_source_is_version_3_5_2() -> None:
    import json

    manifest = json.loads((Path(_SRC) / "custom_components/hikconnect/manifest.json").read_text())
    assert manifest["version"] == "3.5.2"


def _make_camera(hass, cls, *, talk: int = 1, api: MagicMock | None = None):
    api = api or MagicMock()
    device = {"id": "dev1", "serial": "SERIAL1234", "type": "VDM10", "talk": talk, "locks": {}, "name": "Tür"}
    camera_info = {"id": "cam1", "name": "Außen", "channel_number": 1, "is_shown": True}
    camera = cls(api, "entry", device, camera_info, None)
    camera.hass = hass
    camera.entity_id = "camera.aussen_outdoor_station"
    return camera, api


async def test_real_camera_passes_compatibility(hass, hik_camera_cls) -> None:
    camera, _ = _make_camera(hass, hik_camera_cls)
    check_compatibility(camera)
    adapter = HikCameraAdapter(camera)
    assert adapter.supports_talk is True
    assert adapter.entity_id == "camera.aussen_outdoor_station"
    camera, _ = _make_camera(hass, hik_camera_cls, talk=3)  # nur Push-to-Talk-Geräte
    assert HikCameraAdapter(camera).supports_talk is False


def test_foreign_entity_is_rejected() -> None:
    camera = MagicMock()  # kein Hik-Connect-Objekt
    with pytest.raises(HikCompatibilityError):
        check_compatibility(camera)


def test_missing_members_are_reported() -> None:
    class Fake:
        __module__ = "custom_components.hikconnect.camera"

        async def stream_source(self) -> str:
            return "rtsp://x"

        def talk(self, codec: str) -> None:  # falsche Signatur
            ...

        audio_listeners: list = []  # kein set
        supports_talk = "ja"  # kein bool

    with pytest.raises(HikCompatibilityError) as err:
        check_compatibility(Fake())
    for part in ("talk()", "audio_listeners", "supports_talk"):
        assert part in str(err.value)


class FakeTalkSession:
    codec = 1  # G711_MU
    codec_name = "G711_MU"

    def __init__(self) -> None:
        self.sent: list[bytes] = []
        self.device_audio: asyncio.Queue[bytes | None] = asyncio.Queue()

    async def send(self, audio: bytes) -> None:
        self.sent.append(audio)

    async def received(self) -> AsyncIterator[bytes]:
        while (audio := await self.device_audio.get()) is not None:
            yield audio


def _api_with_session(session: FakeTalkSession, *, call_status: str = "idle") -> MagicMock:
    api = MagicMock()

    @asynccontextmanager
    async def talk(serial: str, channel: int):
        yield session

    api.talk = talk
    api.get_call_status = AsyncMock(return_value={"status": call_status})
    api.answer_call = AsyncMock()
    return api


async def test_talk_roundtrip_with_real_hik_camera(hass, hik_camera_cls) -> None:
    """Unsere 20-ms-PCMU-Blöcke erreichen die (gefälschte) Cloud-Sprechsitzung unverändert; Gerätton kommt zurück."""
    session = FakeTalkSession()
    camera, api = _make_camera(hass, hik_camera_cls, api=_api_with_session(session))
    adapter = HikCameraAdapter(camera)

    heard: list[bytes] = []
    adapter.add_audio_listener(heard.append)
    blocks = [bytes([i]) * 160 for i in range(10)]
    for block in blocks:
        adapter.talk(block)
        await asyncio.sleep(0.02)
    session.device_audio.put_nowait(b"\x11" * 160)
    await asyncio.sleep(0.2)
    assert session.sent == blocks
    assert heard == [b"\x11" * 160]  # Gerät -> Listener (PCMU bleibt PCMU)
    api.answer_call.assert_not_called()  # kein Anruf wurde angenommen (Status idle)

    adapter.remove_audio_listener(heard.append)
    assert not camera.audio_listeners
    session.device_audio.put_nowait(None)
    await asyncio.sleep(3.3)  # die Hik-Connect-Integration beendet die Sitzung nach 3 s ohne Audio
    assert camera._talk_queue is None  # noqa: SLF001
    await hass.async_block_till_done()


async def test_opening_live_view_never_touches_call_or_talk(hass, hik_camera_cls) -> None:
    """stream_source() (= Live-Ansicht öffnen) darf weder sprechen noch einen Anruf beantworten."""
    session = FakeTalkSession()
    api = _api_with_session(session, call_status="ringing")
    api.talk = MagicMock(side_effect=AssertionError("talk() beim Öffnen der Live-Ansicht aufgerufen"))
    camera, _ = _make_camera(hass, hik_camera_cls, api=api)
    adapter = HikCameraAdapter(camera)
    url = await adapter.async_stream_source()
    assert url and url.startswith("rtsp://127.0.0.1:")
    api.talk.assert_not_called()
    api.answer_call.assert_not_called()
    api.get_call_status.assert_not_called()
    # den RTSP-Server der Hik-Connect-Integration wieder beenden
    server = hass.data.get("hikconnect_rtsp")
    if server is not None:
        await server.stop()
