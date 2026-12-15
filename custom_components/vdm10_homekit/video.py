"""Video der Türstation -> Apple Home (H.264 über SRTP direkt von ffmpeg).

Quelle ist die lokale RTSP-URL der Hik-Connect-Integration (``stream_source()``). Das Video wird
je Live-Sitzung von einem eigenen ffmpeg gelesen und SRTP-verschlüsselt an den Controller
gesendet. Audio läuft getrennt (siehe ``audio_out``), damit ein stockender Audiostrom nie das
Video blockiert.
"""

from __future__ import annotations

import asyncio
import contextlib
import ipaddress
import logging
import shlex
from collections.abc import Awaitable, Callable
from typing import Any

from .const import VIDEO_MODE_COPY
from .ffmpeg_proc import FfmpegProcess

_LOGGER = logging.getLogger(__name__)

PT_VIDEO = 99
DEFAULT_PKT_SIZE = 1316
PROFILE_NAMES = {0: "baseline", 1: "main", 2: "high"}
LEVEL_NAMES = {0: "3.1", 1: "3.2", 2: "4.0"}
SRTP_SUITE = "AES_CM_128_HMAC_SHA1_80"


def _byte(value: Any, default: int = 0) -> int:
    if isinstance(value, bytes | bytearray) and value:
        return int.from_bytes(value, "big")
    if isinstance(value, int):
        return value
    return default


def srtp_url(
    address: str, port: int, pkt_size: int = DEFAULT_PKT_SIZE, *, bind_local_port: bool = True
) -> str:
    """Ziel-URL für ffmpeg (IPv6-Adressen in eckigen Klammern).

    HomeKit-Controller erwarten Video und RTCP von demselben Quellport, der dem Zielport
    entspricht (``localrtpport``). Nur Tests auf einem einzigen Host brauchen ``False``.
    """
    host = address
    try:
        if ipaddress.ip_address(address).version == 6:
            host = f"[{address}]"
    except ValueError:
        pass
    local = f"&localrtpport={port}" if bind_local_port else ""
    return f"srtp://{host}:{port}?rtcpport={port}{local}&pkt_size={pkt_size}"


def build_args(
    source: str, stream_config: dict[str, Any], *, mode: str, bind_local_port: bool = True
) -> list[str]:
    """ffmpeg-Argumente für Video: RTSP (TCP) -> SRTP."""
    fps = int(stream_config.get("fps", 15))
    bitrate = int(stream_config.get("v_max_bitrate", 299))
    args = [
        "-hide_banner", "-nostats", "-loglevel", "warning",
        "-fflags", "+nobuffer+genpts", "-flags", "low_delay",
    ]  # fmt: skip
    if source.startswith("-"):
        # Quelle mit eigenen Eingabe-Optionen ("-re -i datei"), wie bei Home Assistants HomeKit
        args += shlex.split(source)
    else:
        if source.lower().startswith("rtsp"):
            args += ["-rtsp_transport", "tcp"]  # lokaler RTSP-Server: nur TCP-Interleaved
        args += ["-i", source]
    args += ["-map", "0:v:0", "-an"]
    if mode == VIDEO_MODE_COPY:
        # SPS/PPS vor jedem Keyframe wiederholen, HomeKit startet Streams an beliebigen Keyframes
        args += ["-c:v", "copy", "-bsf:v", "dump_extra=freq=keyframe"]
    else:
        profile = PROFILE_NAMES.get(_byte(stream_config.get("v_profile_id")), "main")
        level = LEVEL_NAMES.get(_byte(stream_config.get("v_level")), "3.1")
        width, height = int(stream_config["width"]), int(stream_config["height"])
        args += [
            "-c:v", "libx264", "-preset", "ultrafast", "-tune", "zerolatency",
            "-profile:v", profile, "-level:v", level, "-pix_fmt", "yuv420p",
            "-vf", f"scale={width}:{height}", "-r", str(fps), "-g", str(fps * 2),
            "-b:v", f"{bitrate}k", "-maxrate", f"{bitrate}k", "-bufsize", f"{bitrate * 4}k",
        ]  # fmt: skip
    args += [
        "-payload_type", str(PT_VIDEO),
        "-ssrc", str(int(stream_config["v_ssrc"])),
        "-f", "rtp",
        "-srtp_out_suite", SRTP_SUITE,
        "-srtp_out_params", str(stream_config["v_srtp_key"]),
        srtp_url(
            str(stream_config["address"]), int(stream_config["v_port"]), bind_local_port=bind_local_port
        ),
    ]  # fmt: skip
    return args


class VideoStream:
    """Ein ffmpeg für das Video einer HomeKit-Live-Sitzung."""

    def __init__(
        self,
        ffmpeg_binary: str,
        source: str,
        stream_config: dict[str, Any],
        *,
        mode: str,
        on_exit: Callable[[int | None], Awaitable[None] | None],
        label: str = "",
        bind_local_port: bool = True,
    ) -> None:
        self._proc = FfmpegProcess(
            f"video {label}".strip(),
            ffmpeg_binary,
            build_args(source, stream_config, mode=mode, bind_local_port=bind_local_port),
        )
        self._on_exit = on_exit
        self._watcher: asyncio.Task[None] | None = None
        self._stopping = False

    @property
    def running(self) -> bool:
        return self._proc.running

    async def async_start(self) -> None:
        await self._proc.async_start()
        self._watcher = asyncio.create_task(self._watch(), name="vdm10_homekit video watcher")

    async def _watch(self) -> None:
        process = self._proc.process
        if process is None:
            return
        code = await process.wait()
        if self._stopping:
            return
        if code == 0:
            _LOGGER.debug("Videoquelle zu Ende, Live-Sitzung wird beendet")
        else:
            _LOGGER.warning("ffmpeg für Video endete unerwartet (Code %s)", code)
        try:
            result = self._on_exit(code)
            if asyncio.iscoroutine(result):
                await result
        except Exception:  # noqa: BLE001
            _LOGGER.exception("Fehler beim Behandeln des Video-Endes")

    async def async_stop(self) -> None:
        self._stopping = True
        watcher, self._watcher = self._watcher, None
        if watcher is not None and watcher is not asyncio.current_task():
            watcher.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await watcher
        await self._proc.async_stop()
