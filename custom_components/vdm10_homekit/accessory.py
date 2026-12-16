"""HomeKit-Videotürklingel (pyhap-Kamera) auf Basis der Hik-Connect-Kamera.

Dieses Modul kennt Home Assistant nicht: alles Home-Assistant-Spezifische (Snapshot,
Stream-Quelle, ffmpeg-Pfad) kommt über :class:`CameraBackend` herein. Dadurch lässt sich die
gesamte Sitzungslogik mit echtem pyhap/pylibsrtp/ffmpeg ohne Home Assistant testen.
"""

from __future__ import annotations

import asyncio
import functools
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any
from uuid import UUID

from pyhap.camera import (
    VIDEO_CODEC_PARAM_LEVEL_TYPES,
    VIDEO_CODEC_PARAM_PROFILE_ID_TYPES,
    Camera,
)

from .audio_out import DeviceAudioPump
from .const import CATEGORY_VIDEO_DOORBELL, DEVICE_CHUNK_BYTES, TALK_GATE_VOICE, VIDEO_MODE_COPY
from .hik import HikCameraAdapter
from .talk_decoder import OpusToPcmuDecoder
from .talk_router import TalkRouter
from .video import VideoStream

_LOGGER = logging.getLogger(__name__)

DOORBELL_SINGLE_PRESS = 0
SESSION_KEY = "vdm10"

SLOW_RESOLUTIONS = [(320, 180, 15), (320, 240, 15)]
RESOLUTIONS = [
    (320, 180), (320, 240), (480, 270), (480, 360), (640, 360), (640, 480),
    (1024, 576), (1024, 768), (1280, 720), (1280, 960), (1920, 1080), (1600, 1200),
]  # fmt: skip


@dataclass
class CameraBackend:
    """Alles, was die Kamera von außen braucht."""

    hik: HikCameraAdapter
    ffmpeg_binary: str
    snapshot: Callable[[int | None, int | None], Awaitable[bytes]]
    audio_proxy_factory: Callable[..., Any]
    video_mode: str = VIDEO_MODE_COPY
    talk_gate: str = TALK_GATE_VOICE
    talk_threshold: float = 400.0
    max_width: int = 1280
    max_height: int = 720
    max_fps: int = 15
    stream_address: str = "127.0.0.1"
    bind_local_video_port: bool = True


@dataclass
class LiveSession:
    """Laufende Ressourcen einer HomeKit-Live-Sitzung."""

    session_id: UUID
    video: VideoStream | None = None
    proxy: Any = None
    pump: DeviceAudioPump | None = None
    decoder: OpusToPcmuDecoder | None = None
    listener: Callable[[bytes], None] | None = None
    closed: bool = False
    starting: bool = True
    tasks: set[asyncio.Task[None]] = field(default_factory=set)


def build_options(backend: CameraBackend) -> dict[str, Any]:
    """pyhap-Kameraoptionen: H.264 und ausschließlich Opus (AAC-ELD braucht libfdk_aac)."""
    resolutions = [
        (w, h, fps)
        for w, h, fps in SLOW_RESOLUTIONS
        if w <= backend.max_width and h <= backend.max_height and fps < backend.max_fps
    ] + [
        (w, h, backend.max_fps)
        for w, h in RESOLUTIONS
        if w <= backend.max_width and h <= backend.max_height
    ]
    return {
        "video": {
            "codec": {
                "profiles": [
                    VIDEO_CODEC_PARAM_PROFILE_ID_TYPES["BASELINE"],
                    VIDEO_CODEC_PARAM_PROFILE_ID_TYPES["MAIN"],
                    VIDEO_CODEC_PARAM_PROFILE_ID_TYPES["HIGH"],
                ],
                "levels": [
                    VIDEO_CODEC_PARAM_LEVEL_TYPES["TYPE3_1"],
                    VIDEO_CODEC_PARAM_LEVEL_TYPES["TYPE3_2"],
                    VIDEO_CODEC_PARAM_LEVEL_TYPES["TYPE4_0"],
                ],
            },
            "resolutions": resolutions,
        },
        "audio": {"codecs": [{"type": "OPUS", "samplerate": 24}, {"type": "OPUS", "samplerate": 16}]},
        "address": backend.stream_address,
        "srtp": True,
        "talkback": backend.hik.supports_talk,
        "stream_count": 2,
    }


class Vdm10Camera(Camera):
    """Videotürklingel: Livebild, Ton in beide Richtungen, Klingel, Snapshot."""

    category = CATEGORY_VIDEO_DOORBELL

    def __init__(self, backend: CameraBackend, *args: Any, **kwargs: Any) -> None:
        self._backend = backend
        self._live: dict[UUID, LiveSession] = {}
        self._shutdown = False
        self._router = TalkRouter(
            backend.hik.talk,
            gate=backend.talk_gate,
            threshold=backend.talk_threshold,
            muted=self._speaker_muted,
            label=backend.hik.entity_id,
        )
        super().__init__(build_options(backend), *args, **kwargs)

        service = self.add_preload_service("Doorbell")
        self.set_primary_service(service)
        self._char_doorbell = service.configure_char("ProgrammableSwitchEvent", value=0)
        # Zusätzlich als Stateless Programmable Switch, wie es Home Assistants eigene HomeKit-
        # Integration macht: Automationen in Apple Home können darauf reagieren
        switch = self.add_preload_service("StatelessProgrammableSwitch")
        self._char_switch = switch.configure_char(
            "ProgrammableSwitchEvent", value=0, valid_values={"SinglePress": DOORBELL_SINGLE_PRESS}
        )

    # --- Zustände ---------------------------------------------------------------------
    def _speaker_muted(self) -> bool:
        if not self.support_talkback:
            return True
        try:
            return bool(self.get_service("Speaker").get_characteristic("Mute").value)
        except Exception:  # noqa: BLE001
            return False

    def _microphone_muted(self) -> bool:
        try:
            return bool(self.get_service("Microphone").get_characteristic("Mute").value)
        except Exception:  # noqa: BLE001
            return False

    @property
    def talk_router(self) -> TalkRouter:
        return self._router

    @property
    def live_session_count(self) -> int:
        return len(self._live)

    # --- Klingel ------------------------------------------------------------------------
    def ring(self) -> None:
        """Klingeltaster betätigt: einfache Betätigung an Apple Home melden."""
        _LOGGER.debug("%s: Klingel -> HomeKit", self._backend.hik.entity_id)
        self._char_doorbell.set_value(DOORBELL_SINGLE_PRESS)
        self._char_switch.set_value(DOORBELL_SINGLE_PRESS)

    # --- Snapshot -------------------------------------------------------------------------
    async def async_get_snapshot(self, image_size: dict[str, int]) -> bytes:
        """JPEG für Apple Home. Löst nie eine Sprech- oder Anrufaktion aus."""
        if not self.homekit_camera_active:
            raise RuntimeError("Kamera ist in Apple Home ausgeschaltet")
        return await self._backend.snapshot(image_size.get("image-width"), image_size.get("image-height"))

    # --- Live-Sitzungen ---------------------------------------------------------------------
    async def start_stream(self, session_info: dict[str, Any], stream_config: dict[str, Any]) -> bool:
        session_id: UUID = session_info["id"]
        _LOGGER.debug(
            "[%s] Live-Sitzung startet: %sx%s@%s, Audio %s kHz Paketzeit %s ms, Talkback %s",
            session_id, stream_config.get("width"), stream_config.get("height"),
            stream_config.get("fps"), stream_config.get("a_sample_rate"),
            stream_config.get("a_packet_time"), self.support_talkback,
        )  # fmt: skip
        if not self.homekit_camera_active:
            _LOGGER.debug("[%s] Kamera ist in Apple Home aus", session_id)
            return False
        source = await self._backend.hik.async_stream_source()
        if not source:
            _LOGGER.error("Die Hik-Connect-Kamera liefert keine Stream-Quelle")
            return False

        live = LiveSession(session_id=session_id)
        # Früh registrieren: endet das Video schon während des Starts (z. B. Quelle nicht erreichbar),
        # muss _on_video_exit die Sitzung finden und darf das Ende nicht verlieren.
        session_info[SESSION_KEY] = live
        self._live[session_id] = live
        try:
            live.video = VideoStream(
                self._backend.ffmpeg_binary, source, stream_config,
                mode=self._backend.video_mode,
                on_exit=functools.partial(self._on_video_exit, session_info),
                label=str(session_id)[:8],
                bind_local_port=self._backend.bind_local_video_port,
            )  # fmt: skip
            await live.video.async_start()
            await self._start_audio_out(live, stream_config)
            if self.support_talkback:
                live.decoder = OpusToPcmuDecoder(
                    self._backend.ffmpeg_binary,
                    functools.partial(self._router.accept, session_id),
                    label=str(session_id)[:8],
                )
                await live.decoder.async_start()
        except Exception:
            _LOGGER.exception("[%s] Live-Sitzung konnte nicht gestartet werden", session_id)
            await self._close_live(live)
            self._forget_live(session_info, live)
            return False
        live.starting = False
        if live.closed:  # das Video ist schon während des Starts beendet worden
            _LOGGER.debug("[%s] Video endete beim Start, Sitzung wird nicht geöffnet", session_id)
            # Audio-Prozesse, die nach dem ersten Schließen noch gestartet wurden, ebenfalls beenden
            live.closed = False
            await self._close_live(live)
            self._forget_live(session_info, live)
            return False
        return True

    def _forget_live(self, session_info: dict[str, Any], live: LiveSession) -> None:
        self._live.pop(live.session_id, None)
        session_info.pop(SESSION_KEY, None)

    async def _start_audio_out(self, live: LiveSession, stream_config: dict[str, Any]) -> None:
        proxy = self._backend.audio_proxy_factory(
            dest_addr=stream_config["address"],
            dest_port=stream_config["a_port"],
            srtp_key_b64=stream_config["a_srtp_key"],
            target_clock_rate=int(stream_config["a_sample_rate"]) * 1000,
        )
        await proxy.async_start()
        if not proxy.local_port:
            await proxy.async_stop()
            _LOGGER.error("Audio-Proxy konnte nicht gestartet werden - Livebild ohne Ton")
            return
        live.proxy = proxy
        live.pump = DeviceAudioPump(
            self._backend.ffmpeg_binary,
            proxy_port=proxy.local_port,
            sample_rate_khz=int(stream_config["a_sample_rate"]),
            packet_time_ms=int(stream_config.get("a_packet_time", 20)),
            max_bitrate_kbps=int(stream_config.get("a_max_bitrate", 24)),
            ssrc=int(stream_config["a_ssrc"]),
            muted=self._microphone_muted,
            label=str(live.session_id)[:8],
        )
        await live.pump.async_start()
        live.listener = live.pump.push
        self._backend.hik.add_audio_listener(live.listener)

    async def _on_video_exit(self, session_info: dict[str, Any], _code: int | None) -> None:
        """ffmpeg-Video ist unerwartet beendet: Sitzung abbauen und Apple Home Bereitschaft melden."""
        live = session_info.get(SESSION_KEY)
        if live is None or self._shutdown:
            return
        await self._close_live(live)
        if live.starting:
            # start_stream läuft noch und meldet HAP-python das Scheitern selbst
            return
        self._forget_live(session_info, live)
        await self._async_close_hap_session(session_info)
        if "stream_idx" in session_info:
            self.set_streaming_available(session_info["stream_idx"])

    async def _async_stop_receiver(self, session_info: dict[str, Any]) -> None:
        """Beendet den von HAP-python geöffneten Talkback-Empfänger (Thread + UDP-Socket) der Sitzung.

        ``stop()`` des Empfängers wartet auf seinen Thread (bis zu 0,5 s Abfrageintervall) und läuft
        deshalb im Executor statt den Event-Loop zu blockieren. HAP-python findet danach keinen
        Empfänger mehr vor und überspringt sein eigenes, blockierendes Beenden.
        """
        receiver = session_info.pop("audio_backchannel", None)
        if receiver is None:
            return
        try:
            await asyncio.get_running_loop().run_in_executor(None, receiver.stop)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Talkback-Empfänger konnte nicht beendet werden")

    async def _async_close_hap_session(self, session_info: dict[str, Any]) -> None:
        """Räumt eine Sitzung auf, die die Kamera selbst beendet (nicht Apple Home).

        Beendet die Kamera eine Sitzung von sich aus, räumt HAP-python weder den Talkback-Empfänger noch
        den Sitzungseintrag selbst auf.
        """
        await self._async_stop_receiver(session_info)
        session_id = session_info.get("id")
        if session_id is not None:
            self.sessions.pop(session_id, None)

    async def stop_stream(self, session_info: dict[str, Any]) -> None:
        await self._async_stop_receiver(session_info)
        live = session_info.pop(SESSION_KEY, None)
        if live is None:
            return
        self._live.pop(live.session_id, None)
        await self._close_live(live)
        _LOGGER.debug("[%s] Live-Sitzung beendet", live.session_id)

    async def reconfigure_stream(self, session_info: dict[str, Any], stream_config: dict[str, Any]) -> bool:
        """Apple Home passt Bitrate/Größe an. Der Stream wird unverändert weiter gesendet."""
        return SESSION_KEY in session_info

    async def _close_live(self, live: LiveSession) -> None:
        if live.closed:
            return
        live.closed = True
        self._router.session_ended(live.session_id)
        if live.listener is not None:
            self._backend.hik.remove_audio_listener(live.listener)
            live.listener = None
        for task in list(live.tasks):
            task.cancel()
        # Reihenfolge: erst Quellen, dann Senken; jeder Schritt isoliert, damit nichts hängen bleibt
        for name, closer in (
            ("video", live.video.async_stop if live.video else None),
            ("decoder", live.decoder.async_stop if live.decoder else None),
            ("pump", live.pump.async_stop if live.pump else None),
            ("proxy", live.proxy.async_stop if live.proxy else None),
        ):
            if closer is None:
                continue
            try:
                await closer()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("[%s] Fehler beim Beenden von %s", live.session_id, name)

    # --- Talkback (HomeKit -> Türstation) --------------------------------------------------------
    def talkback_audio_received(self, session_id: UUID, payload: bytes) -> None:
        """Opus-Nutzdaten eines Pakets. Läuft im Event-Loop (von pyhap dorthin gehoben)."""
        live = self._live.get(session_id)
        if live is None or live.decoder is None or live.closed:
            return
        live.decoder.feed(payload)

    # --- Lebenszyklus ------------------------------------------------------------------------------
    async def stop(self) -> None:
        """Vom pyhap-Treiber beim Beenden aufgerufen."""
        await self.async_shutdown()
        await super().stop()

    async def async_shutdown(self) -> None:
        """Beendet alle Live-Sitzungen und den Sprech-Router. Idempotent."""
        self._shutdown = True
        for live in list(self._live.values()):
            await self._close_live(live)
        self._live.clear()
        # Auch Sitzungen ohne laufenden Strom: Talkback-Empfänger (Thread, UDP-Port) nie liegen lassen
        for session_info in list(self.sessions.values()):
            await self._async_close_hap_session(session_info)
        await self._router.async_close()


__all__ = ["CameraBackend", "Vdm10Camera", "DEVICE_CHUNK_BYTES"]
