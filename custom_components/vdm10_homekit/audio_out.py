"""Audio der Türstation -> Apple Home (Opus über RTP an den HomeKit-Audio-Proxy).

Pro HomeKit-Live-Sitzung läuft ein ffmpeg, der PCMU (G.711 µ-law, 8 kHz) von stdin liest, nach
Opus kodiert und als RTP an den ``homekit_audio_proxy`` von Home Assistant schickt. Der Proxy
rechnet die Zeitstempel von ffmpegs fest verdrahteten 48 kHz auf die mit HomeKit ausgehandelte
Taktrate um und verschlüsselt (SRTP). Genau diese Umrechnung fehlt bei einem direkten ffmpeg-
Aufruf - abgehacktes Audio ist die typische Folge.

Die Türstation liefert Audio nur während einer Sprechsitzung. Damit der Strom zu HomeKit nie
abreißt (Jitter-Puffer, Lippensynchronität), erzeugt ein 20-ms-Takt zwischen den Sprechphasen
Stille und gibt Gerätesprache unverändert weiter.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import time
from collections.abc import Callable

from .audio_util import pcmu_silence
from .const import (
    DEVICE_CHUNK_BYTES,
    DEVICE_CHUNK_SECONDS,
    DEVICE_SAMPLE_RATE,
    PT_OPUS_OUT,
)
from .ffmpeg_proc import FfmpegProcess

_LOGGER = logging.getLogger(__name__)

VALID_OPUS_FRAME_MS = (2.5, 5, 10, 20, 40, 60)
RTP_HEADER = 12
OPUS_PACKET_HEADROOM = 2
DEFAULT_PKT_SIZE = 188
MAX_BUFFER_SECONDS = 1.0
TRIM_TO_SECONDS = 0.2
MAX_PIPE_BACKLOG = DEVICE_CHUNK_BYTES * 25  # 500 ms im Pipe-Puffer, danach wird verworfen


def opus_frame_duration(packet_time_ms: int) -> float:
    """Größte von libopus unterstützte Rahmendauer, die nicht über ``packet_time_ms`` liegt."""
    valid = [d for d in VALID_OPUS_FRAME_MS if d <= packet_time_ms]
    return valid[-1] if valid else VALID_OPUS_FRAME_MS[0]


def build_args(
    *,
    proxy_port: int,
    sample_rate_khz: int,
    packet_time_ms: int,
    max_bitrate_kbps: int,
    ssrc: int,
) -> list[str]:
    """ffmpeg-Argumente für PCMU (stdin) -> Opus/RTP (lokaler Proxy)."""
    frame = opus_frame_duration(packet_time_ms)
    pkt_size = max(
        DEFAULT_PKT_SIZE,
        RTP_HEADER + OPUS_PACKET_HEADROOM * math.ceil(max_bitrate_kbps * packet_time_ms / 8),
    )
    return [
        "-hide_banner", "-nostats", "-loglevel", "warning",
        "-fflags", "+nobuffer", "-flags", "low_delay",
        # Rohes G.711 mit bekannten Parametern: keine Eingangsanalyse (kostet sonst ~2 s Anlaufzeit)
        "-probesize", "32", "-analyzeduration", "0",
        "-f", "mulaw", "-ar", str(DEVICE_SAMPLE_RATE), "-ac", "1", "-i", "pipe:0",
        "-vn", "-c:a", "libopus", "-application", "lowdelay",
        "-ac", "1", "-ar", str(sample_rate_khz * 1000),
        "-b:a", f"{max_bitrate_kbps}k", "-bufsize", f"{max_bitrate_kbps * 4}k",
        "-frame_duration", f"{frame:g}",
        "-payload_type", str(PT_OPUS_OUT), "-ssrc", str(ssrc), "-flush_packets", "1",
        "-f", "rtp", f"rtp://127.0.0.1:{proxy_port}?pkt_size={pkt_size}",
    ]  # fmt: skip


class DeviceAudioPump:
    """Gerätesprache (PCMU) + Stille im 20-ms-Takt -> ffmpeg -> Opus/RTP."""

    def __init__(
        self,
        ffmpeg_binary: str,
        *,
        proxy_port: int,
        sample_rate_khz: int,
        packet_time_ms: int,
        max_bitrate_kbps: int,
        ssrc: int,
        muted: Callable[[], bool] = lambda: False,
        label: str = "",
    ) -> None:
        self._proc = FfmpegProcess(
            f"audio-out {label}".strip(),
            ffmpeg_binary,
            build_args(
                proxy_port=proxy_port,
                sample_rate_khz=sample_rate_khz,
                packet_time_ms=packet_time_ms,
                max_bitrate_kbps=max_bitrate_kbps,
                ssrc=ssrc,
            ),
        )
        self._muted = muted
        self._label = label
        self._buffer = bytearray()
        self._task: asyncio.Task[None] | None = None
        self._stopped = False
        self.voice_chunks = 0
        self.silence_chunks = 0
        self.dropped_bytes = 0

    @property
    def running(self) -> bool:
        return self._proc.running and self._task is not None and not self._task.done()

    async def async_start(self) -> None:
        await self._proc.async_start(stdin=True)
        self._task = asyncio.create_task(
            self._run(), name=f"vdm10_homekit audio pump {self._label}"
        )

    def push(self, pcmu: bytes) -> None:
        """Gerätesprache (PCMU), beliebige Blocklänge. Wird im Event-Loop aufgerufen."""
        if self._stopped:
            return
        self._buffer += pcmu
        limit = int(MAX_BUFFER_SECONDS * DEVICE_SAMPLE_RATE)
        if len(self._buffer) > limit:
            keep = int(TRIM_TO_SECONDS * DEVICE_SAMPLE_RATE)
            self.dropped_bytes += len(self._buffer) - keep
            del self._buffer[:-keep]

    async def _run(self) -> None:
        stdin = self._proc.stdin
        assert stdin is not None
        deadline = time.monotonic()
        try:
            while not self._stopped:
                if self._buffer and not self._muted():
                    chunk = bytes(self._buffer[:DEVICE_CHUNK_BYTES])
                    del self._buffer[:DEVICE_CHUNK_BYTES]
                    if len(chunk) < DEVICE_CHUNK_BYTES:  # letzter Rest: mit Stille auffüllen
                        chunk += pcmu_silence(DEVICE_CHUNK_BYTES - len(chunk))
                    self.voice_chunks += 1
                else:
                    if self._muted():
                        self._buffer.clear()
                    chunk = pcmu_silence(DEVICE_CHUNK_BYTES)
                    self.silence_chunks += 1
                transport = stdin.transport
                if transport.get_write_buffer_size() > MAX_PIPE_BACKLOG:
                    self.dropped_bytes += len(chunk)  # ffmpeg liest zu langsam: nicht aufstauen
                else:
                    stdin.write(chunk)
                deadline += DEVICE_CHUNK_SECONDS
                delay = deadline - time.monotonic()
                if delay < -0.2:
                    deadline = time.monotonic()
                    delay = 0.0
                await asyncio.sleep(max(0.0, delay))
                if not self._proc.running:
                    _LOGGER.debug("%s: ffmpeg für Audio-Ausgabe ist beendet", self._label)
                    return
        except (ConnectionError, BrokenPipeError):
            _LOGGER.debug("%s: Audio-Pipe geschlossen", self._label)
        except asyncio.CancelledError:
            raise

    async def async_stop(self) -> None:
        """Beendet Takt und ffmpeg. Idempotent."""
        self._stopped = True
        task, self._task = self._task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        await self._proc.async_stop()
        _LOGGER.debug(
            "%s: Audio-Ausgabe beendet (Sprache %d, Stille %d Blöcke, verworfen %d Byte)",
            self._label, self.voice_chunks, self.silence_chunks, self.dropped_bytes,
        )  # fmt: skip
