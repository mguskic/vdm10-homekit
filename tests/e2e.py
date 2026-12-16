"""Testaufbau für Ende-zu-Ende-Tests: ein simulierter Apple-Controller gegen die echte Kamera."""

from __future__ import annotations

import asyncio
import os
import socket
import struct
import tempfile
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pylibsrtp
from homekit_audio_proxy import AudioProxy
from pyhap import tlv
from pyhap.accessory_driver import AccessoryDriver
from pyhap.camera import (
    AUDIO_TYPES,
    SELECTED_STREAM_CONFIGURATION_TYPES,
    SETUP_ADDR_INFO,
    SETUP_SRTP_PARAM,
    SETUP_TYPES,
    VIDEO_TYPES,
)

from custom_components.vdm10_homekit.accessory import CameraBackend, Vdm10Camera

from .conftest import FFMPEG


class FakeHik:
    """Erfüllt die Schnittstelle von HikCameraAdapter, ohne Cloud."""

    entity_id = "camera.fake_hik"

    def __init__(self, supports_talk: bool = True, source: str = "") -> None:
        self.supports_talk = supports_talk
        self.source = source
        self.sent: list[bytes] = []
        self.sent_at: list[float] = []
        self.listeners: set[Callable[[bytes], None]] = set()
        self.stream_source_calls = 0

    async def async_stream_source(self) -> str | None:
        self.stream_source_calls += 1
        return self.source

    def talk(self, audio: bytes) -> None:
        self.sent.append(audio)

    def add_audio_listener(self, listener: Callable[[bytes], None]) -> None:
        self.listeners.add(listener)

    def remove_audio_listener(self, listener: Callable[[bytes], None]) -> None:
        self.listeners.discard(listener)

    def emit_device_audio(self, pcmu: bytes) -> None:
        for listener in list(self.listeners):
            listener(pcmu)


def make_h264_file(path: Path, seconds: int = 4) -> None:
    import subprocess

    subprocess.run(
        [FFMPEG, "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc=size=320x180:rate=15:duration={seconds}",
         "-c:v", "libx264", "-preset", "ultrafast", "-g", "15", "-pix_fmt", "yuv420p", str(path)],
        check=True,
    )  # fmt: skip


async def make_camera(hik: FakeHik, **backend_kwargs: Any) -> Vdm10Camera:
    loop = asyncio.get_running_loop()
    persist = os.path.join(tempfile.mkdtemp(), "state")
    driver = AccessoryDriver(loop=loop, port=0, persist_file=persist, address="127.0.0.1")
    backend = CameraBackend(
        hik=hik,  # type: ignore[arg-type]
        ffmpeg_binary=FFMPEG or "ffmpeg",
        snapshot=_snapshot,
        audio_proxy_factory=AudioProxy,
        stream_address="127.0.0.1",
        bind_local_video_port=False,  # Controller und Kamera laufen im Test auf demselben Host
        **backend_kwargs,
    )
    return Vdm10Camera(backend, driver, "Test-Türklingel")


async def _snapshot(width: int | None, height: int | None) -> bytes:
    return b"\xff\xd8jpeg\xff\xd9"


class Controller:
    """Simulierter iPhone-Controller: Kopplungsschlüssel, UDP-Ziele, SRTP in beide Richtungen."""

    def __init__(self, camera: Vdm10Camera, *, audio_khz: int = 16) -> None:
        self.camera = camera
        self.session_id: UUID = uuid4()
        self.audio_khz = audio_khz
        self.video_sock = self._udp()
        self.audio_sock = self._udp()
        self.video_key = os.urandom(30)
        self.audio_key = os.urandom(30)
        self.talk_port = 0
        self.talk_session: pylibsrtp.Session | None = None
        self.talk_sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self._seq = 0
        self._ts = 0

    @staticmethod
    def _udp() -> socket.socket:
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        # Der Audio-Proxy bindet seinen Quellport auf den Zielport (wie HomeKit es erwartet, SO_REUSEADDR).
        # Da Controller und Kamera im Test auf einem Host laufen, muss der Controller das auch setzen.
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        s.bind(("127.0.0.1", 0))
        s.setblocking(False)
        return s

    def setup_endpoints(self) -> None:
        addr = tlv.encode(
            SETUP_ADDR_INFO["ADDRESS_VER"], b"\x00",
            SETUP_ADDR_INFO["ADDRESS"], b"127.0.0.1",
            SETUP_ADDR_INFO["VIDEO_RTP_PORT"], struct.pack("<H", self.video_sock.getsockname()[1]),
            SETUP_ADDR_INFO["AUDIO_RTP_PORT"], struct.pack("<H", self.audio_sock.getsockname()[1]),
        )  # fmt: skip

        def srtp(key: bytes) -> bytes:
            return tlv.encode(
                SETUP_SRTP_PARAM["CRYPTO"], b"\x00", SETUP_SRTP_PARAM["MASTER_KEY"], key[:16],
                SETUP_SRTP_PARAM["MASTER_SALT"], key[16:],
            )  # fmt: skip

        value = tlv.encode(
            SETUP_TYPES["SESSION_ID"], self.session_id.bytes,
            SETUP_TYPES["ADDRESS"], addr,
            SETUP_TYPES["VIDEO_SRTP_PARAM"], srtp(self.video_key),
            SETUP_TYPES["AUDIO_SRTP_PARAM"], srtp(self.audio_key),
            to_base64=True,
        )  # fmt: skip
        self.camera.set_endpoints(value)
        response = tlv.decode(
            self.camera._management[0].get_characteristic("SetupEndpoints").value, from_base64=True  # noqa: SLF001
        )
        assert response[SETUP_TYPES["STATUS"]] == b"\x00"
        accessory_addr = tlv.decode(response[SETUP_TYPES["ADDRESS"]])
        self.talk_port = struct.unpack("<H", accessory_addr[SETUP_ADDR_INFO["AUDIO_RTP_PORT"]])[0]
        # Wie HAP-python antwortet: derselbe Schlüssel gilt für Kamera -> Controller und zurück
        self.talk_session = pylibsrtp.Session(
            pylibsrtp.Policy(key=self.audio_key, ssrc_type=pylibsrtp.Policy.SSRC_ANY_OUTBOUND)
        )

    async def start(self, *, fps: int = 15, width: int = 320, height: int = 180) -> None:
        def rtp_param(ssrc: int, pt: int) -> bytes:
            return tlv.encode(
                b"\x01", bytes([pt]), b"\x02", struct.pack("<I", ssrc), b"\x03", struct.pack("<H", 299),
                b"\x04", struct.pack("<f", 0.5), b"\x05", struct.pack("<H", 1378),
            )  # fmt: skip

        video = tlv.encode(
            VIDEO_TYPES["CODEC"], b"\x00",
            VIDEO_TYPES["CODEC_PARAM"], tlv.encode(b"\x01", b"\x01", b"\x02", b"\x00"),
            VIDEO_TYPES["ATTRIBUTES"], tlv.encode(
                b"\x01", struct.pack("<H", width), b"\x02", struct.pack("<H", height), b"\x03", struct.pack("<B", fps)
            ),
            VIDEO_TYPES["RTP_PARAM"], rtp_param(0x1111, 99),
        )  # fmt: skip
        rate_code = {8: 0, 16: 1, 24: 2}[self.audio_khz]
        audio_rtp = tlv.encode(
            b"\x01", bytes([110]), b"\x02", struct.pack("<I", 0x2222), b"\x03", struct.pack("<H", 24),
            b"\x04", struct.pack("<f", 5.0), b"\x06", bytes([13]),
        )  # fmt: skip
        audio = tlv.encode(
            AUDIO_TYPES["CODEC"], b"\x03",
            AUDIO_TYPES["CODEC_PARAM"], tlv.encode(
                b"\x01", b"\x01", b"\x02", struct.pack("?", False), b"\x03", bytes([rate_code]),
                b"\x04", struct.pack("<B", 20),
            ),
            AUDIO_TYPES["RTP_PARAM"], audio_rtp,
            AUDIO_TYPES["COMFORT_NOISE"], b"\x00",
        )  # fmt: skip
        objs = {
            SELECTED_STREAM_CONFIGURATION_TYPES["SESSION"]: tlv.encode(
                b"\x01", self.session_id.bytes, b"\x02", b"\x01"
            ),
            SELECTED_STREAM_CONFIGURATION_TYPES["VIDEO"]: video,
            SELECTED_STREAM_CONFIGURATION_TYPES["AUDIO"]: audio,
        }
        await self.camera._start_stream(objs, reconfigure=False)  # noqa: SLF001

    async def stop(self) -> None:
        objs = {
            SELECTED_STREAM_CONFIGURATION_TYPES["SESSION"]: tlv.encode(
                b"\x01", self.session_id.bytes, b"\x02", b"\x00"
            )
        }
        await self.camera._stop_stream(objs)  # noqa: SLF001

    # --- Empfang (Kamera -> Controller) ---------------------------------------------------
    def receiver(self, sock: socket.socket, key: bytes) -> "SrtpReceiver":
        return SrtpReceiver(sock, key)

    # --- Senden (Controller -> Kamera, Talkback) -------------------------------------------
    def send_talk_rtp(self, opus_payload: bytes, samples_48k: int, *, ssrc: int = 0x3333) -> None:
        assert self.talk_session is not None
        rtp = struct.pack("!BBHII", 0x80, 110, self._seq & 0xFFFF, self._ts & 0xFFFFFFFF, ssrc) + opus_payload
        self._seq += 1
        self._ts += samples_48k * self.audio_khz * 1000 // 48000
        self.talk_sock.sendto(self.talk_session.protect(rtp), ("127.0.0.1", self.talk_port))

    def send_talk_srtcp(self, ssrc: int = 0x3333) -> None:
        assert self.talk_session is not None
        sr = struct.pack("!BBHIQIII", 0x80, 200, 6, ssrc, 0, 0, 0, 0)
        self.talk_sock.sendto(self.talk_session.protect_rtcp(sr), ("127.0.0.1", self.talk_port))

    def close(self) -> None:
        for s in (self.video_sock, self.audio_sock, self.talk_sock):
            s.close()


class SrtpReceiver:
    """Sammelt entschlüsselte RTP-Pakete eines UDP-Sockets."""

    def __init__(self, sock: socket.socket, key: bytes) -> None:
        self.sock = sock
        self.session = pylibsrtp.Session(pylibsrtp.Policy(key=key, ssrc_type=pylibsrtp.Policy.SSRC_ANY_INBOUND))
        self.packets: list[bytes] = []
        self.failures = 0

    async def collect(self, seconds: float) -> None:
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while (remaining := end - loop.time()) > 0:
            try:
                data = await asyncio.wait_for(loop.sock_recv(self.sock, 4096), remaining)
            except TimeoutError:
                break
            try:
                if 192 <= data[1] <= 223:
                    self.session.unprotect_rtcp(data)
                    continue
                self.packets.append(self.session.unprotect(data))
            except pylibsrtp.Error:
                self.failures += 1


def child_pids() -> list[int]:
    """Direkte Kindprozesse dieses Python-Prozesses (ffmpeg, Audio-Proxy)."""
    me = os.getpid()
    result = []
    for name in os.listdir("/proc"):
        if not name.isdigit():
            continue
        try:
            with open(f"/proc/{name}/stat") as f:
                fields = f.read().rsplit(")", 1)[1].split()
        except OSError:
            continue
        if int(fields[1]) == me and fields[0] != "Z":
            result.append(int(name))
    return result


def talkback_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name == "hap-camera-talkback"]
