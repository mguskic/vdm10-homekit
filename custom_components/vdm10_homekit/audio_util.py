"""Reine Hilfsfunktionen für Audio und RTP (ohne Home-Assistant-Abhängigkeit)."""

from __future__ import annotations

import math
import struct

from .const import PCMU_SILENCE

# --- G.711 µ-law -------------------------------------------------------------------------


def _ulaw_to_linear(code: int) -> int:
    code = ~code & 0xFF
    value = (((code & 0x0F) << 3) + 0x84) << ((code & 0x70) >> 4)
    return 0x84 - value if code & 0x80 else value - 0x84


ULAW_TO_LINEAR: tuple[int, ...] = tuple(_ulaw_to_linear(i) for i in range(256))
_ULAW_SQUARES: tuple[int, ...] = tuple(v * v for v in ULAW_TO_LINEAR)


def pcmu_rms(data: bytes) -> float:
    """Effektivwert (16-Bit-Skala) eines G.711-µ-law-Blocks."""
    if not data:
        return 0.0
    squares = _ULAW_SQUARES
    return math.sqrt(sum(squares[b] for b in data) / len(data))


def pcmu_silence(length: int) -> bytes:
    """Stille als G.711 µ-law."""
    return bytes([PCMU_SILENCE]) * length


# --- Opus (RFC 6716, Abschnitt 3.1) ------------------------------------------------------

# Rahmendauer in Zehntel-Millisekunden: 2,5 ms -> 25, 20 ms -> 200, 60 ms -> 600
_FRAME_TENTHS_MS = (
    100, 200, 400, 600,  # SILK NB  (config 0-3)
    100, 200, 400, 600,  # SILK MB  (4-7)
    100, 200, 400, 600,  # SILK WB  (8-11)
    100, 200,            # Hybrid SWB (12-13)
    100, 200,            # Hybrid FB  (14-15)
    25, 50, 100, 200,    # CELT NB  (16-19)
    25, 50, 100, 200,    # CELT WB  (20-23)
    25, 50, 100, 200,    # CELT SWB (24-27)
    25, 50, 100, 200,    # CELT FB  (28-31)
)  # fmt: skip


def opus_packet_samples_48k(payload: bytes) -> int:
    """Anzahl Samples bei 48 kHz, die ein Opus-Paket kodiert (0 bei ungültigem Paket)."""
    if not payload:
        return 0
    toc = payload[0]
    frame_tenths_ms = _FRAME_TENTHS_MS[toc >> 3]
    code = toc & 0x03
    if code == 0:
        frames = 1
    elif code in (1, 2):
        frames = 2
    else:
        if len(payload) < 2:
            return 0
        frames = payload[1] & 0x3F
        if frames == 0:
            return 0
    # frame_tenths_ms ist in 1/10 ms; bei 48 kHz sind das 4,8 Samples je Einheit
    return frames * frame_tenths_ms * 48 // 10


# --- RTP -----------------------------------------------------------------------------------

RTP_VERSION_BYTE = 0x80


def build_rtp_packet(
    payload: bytes,
    *,
    payload_type: int,
    sequence: int,
    timestamp: int,
    ssrc: int,
    marker: bool = False,
) -> bytes:
    """Einfaches RTP-Paket (RFC 3550) ohne CSRC/Extension."""
    return (
        struct.pack(
            "!BBHII",
            RTP_VERSION_BYTE,
            (0x80 if marker else 0) | (payload_type & 0x7F),
            sequence & 0xFFFF,
            timestamp & 0xFFFFFFFF,
            ssrc & 0xFFFFFFFF,
        )
        + payload
    )
