"""Gemeinsame Testhilfen: echte ffmpeg-Opus-Pakete, SRTP-Hilfen, Zugriff auf die Hik-Connect-Quellen."""

from __future__ import annotations

import math
import os
import shutil
import socket
import struct
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

FFMPEG = shutil.which("ffmpeg")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if FFMPEG is None:
        skip = pytest.mark.skip(reason="ffmpeg nicht installiert")
        for item in items:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def _allow_localhost(socket_enabled: None) -> None:  # noqa: PT004
    """Die Tests brauchen echte UDP-Sockets auf localhost und ffmpeg-Prozesse."""


def opus_rtp_packets(
    *, frequency: float = 440.0, seconds: float = 1.0, rate_hz: int = 16000, frame_ms: float = 20, amplitude: float = 4.0
) -> list[bytes]:
    """Kodiert einen Sinuston mit dem echten libopus (ffmpeg) und liefert die RTP-Nutzdaten."""
    assert FFMPEG
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.bind(("127.0.0.1", 0))
    sock.settimeout(1.0)
    port = sock.getsockname()[1]
    cmd = [
        FFMPEG, "-hide_banner", "-loglevel", "error",
        "-f", "lavfi", "-i", f"sine=frequency={frequency}:sample_rate={rate_hz}:duration={seconds}",
        "-af", f"volume={amplitude}",
        "-c:a", "libopus", "-frame_duration", f"{frame_ms:g}", "-application", "voip",
        "-f", "rtp", f"rtp://127.0.0.1:{port}?pkt_size=1200",
    ]  # fmt: skip
    proc = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    packets: list[bytes] = []
    try:
        while True:
            try:
                data, _ = sock.recvfrom(4096)
            except TimeoutError:
                if proc.poll() is not None:
                    break
                continue
            packets.append(data[12:])  # RTP-Kopf (12 Byte, ohne CSRC) entfernen
    finally:
        proc.wait(timeout=10)
        sock.close()
    assert packets, "ffmpeg lieferte keine Opus-Pakete"
    return packets


def ulaw_to_linear(data: bytes) -> list[int]:
    from custom_components.vdm10_homekit.audio_util import ULAW_TO_LINEAR

    return [ULAW_TO_LINEAR[b] for b in data]


def dominant_frequency(samples: list[int], rate_hz: int) -> float:
    """Grundfrequenz über die Nulldurchgänge (reicht für einen reinen Sinuston)."""
    crossings = sum(1 for a, b in zip(samples, samples[1:]) if a < 0 <= b)
    return crossings * rate_hz / len(samples)


@pytest.fixture
def opus_packets_16k() -> list[bytes]:
    return opus_rtp_packets(rate_hz=16000)


def free_udp_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


__all__ = ["opus_rtp_packets", "ulaw_to_linear", "dominant_frequency", "free_udp_port", "struct", "math", "os"]
