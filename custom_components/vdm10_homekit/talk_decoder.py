"""HomeKit-Mikrofon (Opus über RTP-Nutzdaten) -> G.711 µ-law in 20-ms-Blöcken.

pyhap entschlüsselt das SRTP und liefert nur die Nutzdaten der RTP-Pakete. Hier werden daraus
RTP-Pakete mit eigener Sequenznummer und eigenem Zeitstempel (exakt aus dem Opus-TOC berechnet)
gebaut und über Loopback an einen ffmpeg-Prozess gegeben, der dekodiert, auf 8 kHz mono
resampled und µ-law kodiert. ffmpeg kennt die Eingabe über eine SDP-Beschreibung auf stdin.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import socket
from collections.abc import Callable

from .audio_util import build_rtp_packet, opus_packet_samples_48k
from .const import DEVICE_CHUNK_BYTES, OPUS_RTP_CLOCK
from .ffmpeg_proc import FfmpegProcess

_LOGGER = logging.getLogger(__name__)

PT_OPUS_IN = 111
MAX_RESTARTS = 3
START_TIMEOUT = 5.0


def build_sdp(port: int) -> str:
    """SDP des lokalen RTP-Eingangs (Opus nach RFC 7587, immer 48 kHz / 2 Kanäle in der SDP)."""
    return (
        "v=0\r\n"
        "o=- 0 0 IN IP4 127.0.0.1\r\n"
        "s=vdm10_homekit talkback\r\n"
        "c=IN IP4 127.0.0.1\r\n"
        "t=0 0\r\n"
        f"m=audio {port} RTP/AVP {PT_OPUS_IN}\r\n"
        f"a=rtpmap:{PT_OPUS_IN} opus/{OPUS_RTP_CLOCK}/2\r\n"
        f"a=fmtp:{PT_OPUS_IN} sprop-stereo=0;stereo=0\r\n"
    )


def build_args() -> list[str]:
    """ffmpeg-Argumente: RTP/Opus (SDP auf stdin) -> mono 8 kHz µ-law auf stdout."""
    return [
        "-hide_banner", "-nostats", "-loglevel", "warning",
        "-fflags", "+nobuffer", "-flags", "low_delay",
        "-analyzeduration", "0", "-probesize", "32",
        "-protocol_whitelist", "pipe,udp,rtp,file",
        "-reorder_queue_size", "0",
        "-f", "sdp", "-i", "pipe:0",
        "-vn", "-ac", "1", "-ar", "8000",
        "-c:a", "pcm_mulaw", "-f", "mulaw", "pipe:1",
    ]  # fmt: skip


def _free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class OpusToPcmuDecoder:
    """Dekodiert die Opus-Nutzdaten einer HomeKit-Live-Sitzung zu µ-law-Blöcken (160 Byte)."""

    def __init__(
        self,
        ffmpeg_binary: str,
        on_chunk: Callable[[bytes], None],
        *,
        label: str = "",
    ) -> None:
        self._binary = ffmpeg_binary
        self._on_chunk = on_chunk
        self._label = label
        self._proc: FfmpegProcess | None = None
        self._transport: asyncio.DatagramTransport | None = None
        self._reader_task: asyncio.Task[None] | None = None
        self._lock = asyncio.Lock()
        self._seq = int.from_bytes(os.urandom(2), "big")
        self._timestamp = int.from_bytes(os.urandom(4), "big")
        self._ssrc = int.from_bytes(os.urandom(4), "big")
        self._restarts = 0
        self._stopped = False
        self.packets_in = 0
        self.packets_invalid = 0
        self.chunks_out = 0

    @property
    def running(self) -> bool:
        return self._proc is not None and self._proc.running

    async def async_start(self) -> None:
        """Startet ffmpeg und den Loopback-Sender. Idempotent."""
        async with self._lock:
            if self._stopped or self.running:
                return
            await self._async_start_locked()

    async def _async_start_locked(self) -> None:
        port = _free_udp_port()
        loop = asyncio.get_running_loop()
        self._transport, _ = await loop.create_datagram_endpoint(
            asyncio.DatagramProtocol, remote_addr=("127.0.0.1", port)
        )
        proc = FfmpegProcess(f"talk-in {self._label}".strip(), self._binary, build_args())
        try:
            await proc.async_start(stdin=True, stdout=True)
            assert proc.stdin is not None and proc.stdout is not None
            proc.stdin.write(build_sdp(port).encode())
            await proc.stdin.drain()
            proc.stdin.close()
        except Exception:
            await proc.async_stop()
            self._close_transport()
            raise
        self._proc = proc
        self._reader_task = asyncio.create_task(
            self._read_output(proc), name="vdm10_homekit talk decoder reader"
        )

    def _close_transport(self) -> None:
        if self._transport is not None:
            self._transport.close()
            self._transport = None

    def feed(self, payload: bytes) -> None:
        """Ein Opus-Paket aus HomeKit. Muss im Event-Loop aufgerufen werden."""
        self.packets_in += 1
        samples = opus_packet_samples_48k(payload)
        if samples == 0 or self._transport is None or self._stopped:
            self.packets_invalid += 1
            return
        packet = build_rtp_packet(
            payload,
            payload_type=PT_OPUS_IN,
            sequence=self._seq,
            timestamp=self._timestamp,
            ssrc=self._ssrc,
        )
        self._seq = (self._seq + 1) & 0xFFFF
        self._timestamp = (self._timestamp + samples) & 0xFFFFFFFF
        self._transport.sendto(packet)
        if not self.running and self._restarts < MAX_RESTARTS and not self._lock.locked():
            self._restarts += 1
            _LOGGER.debug("Talk-Decoder %s: ffmpeg lief nicht mehr, Neustart %d", self._label, self._restarts)
            asyncio.get_running_loop().create_task(self._async_restart())

    async def _async_restart(self) -> None:
        async with self._lock:
            if self._stopped or self.running:
                return
            await self._async_teardown_locked()
            try:
                await self._async_start_locked()
            except OSError as err:
                _LOGGER.error("Talk-Decoder konnte nicht neu gestartet werden: %s", err)

    async def _read_output(self, proc: FfmpegProcess) -> None:
        assert proc.stdout is not None
        buffer = bytearray()
        try:
            while data := await proc.stdout.read(4096):
                buffer += data
                while len(buffer) >= DEVICE_CHUNK_BYTES:
                    chunk = bytes(buffer[:DEVICE_CHUNK_BYTES])
                    del buffer[:DEVICE_CHUNK_BYTES]
                    self.chunks_out += 1
                    try:
                        self._on_chunk(chunk)
                    except Exception:  # noqa: BLE001
                        _LOGGER.exception("Fehler beim Weiterreichen von Mikrofon-Audio")
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001
            _LOGGER.debug("Talk-Decoder-Leser beendet", exc_info=True)

    async def _async_teardown_locked(self) -> None:
        task, self._reader_task = self._reader_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        proc, self._proc = self._proc, None
        if proc is not None:
            await proc.async_stop()
        self._close_transport()

    async def async_stop(self) -> None:
        """Beendet ffmpeg und gibt alle Ressourcen frei. Idempotent."""
        async with self._lock:
            self._stopped = True
            await self._async_teardown_locked()
        _LOGGER.debug(
            "Talk-Decoder %s beendet: %d Pakete empfangen (%d ungültig), %d Blöcke dekodiert",
            self._label, self.packets_in, self.packets_invalid, self.chunks_out,
        )  # fmt: skip
