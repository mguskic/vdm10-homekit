"""G.711-, Opus- und RTP-Hilfsfunktionen, gegen echte Referenzen geprüft."""

from __future__ import annotations

import struct
import subprocess

import pytest

from custom_components.vdm10_homekit.audio_util import (
    ULAW_TO_LINEAR,
    build_rtp_packet,
    opus_packet_samples_48k,
    pcmu_rms,
    pcmu_silence,
)

from .conftest import FFMPEG, opus_rtp_packets


def test_ulaw_table_matches_ffmpeg() -> None:
    """Die µ-law-Tabelle muss exakt dem Dekoder von ffmpeg entsprechen."""
    raw = bytes(range(256))
    out = subprocess.run(
        [FFMPEG, "-v", "error", "-f", "mulaw", "-ar", "8000", "-ac", "1", "-i", "pipe:0", "-f", "s16le", "pipe:1"],
        input=raw, capture_output=True, check=True,
    ).stdout  # fmt: skip
    decoded = struct.unpack("<256h", out)
    assert list(decoded) == list(ULAW_TO_LINEAR)


def test_silence_is_quiet_and_has_right_length() -> None:
    silence = pcmu_silence(160)
    assert len(silence) == 160
    assert pcmu_rms(silence) < 5
    assert pcmu_rms(b"") == 0.0


def test_loud_block_has_high_rms() -> None:
    assert pcmu_rms(bytes([0x00, 0x80]) * 80) > 8000


@pytest.mark.parametrize("frame_ms", [10, 20, 40, 60])
@pytest.mark.parametrize("rate_hz", [16000, 24000])
def test_opus_duration_from_toc_matches_libopus(frame_ms: int, rate_hz: int) -> None:
    packets = opus_rtp_packets(rate_hz=rate_hz, frame_ms=frame_ms, seconds=0.6)
    # das letzte Paket kann ein kürzerer Rest sein, alle davor haben die volle Rahmendauer
    for packet in packets[:-1]:
        assert opus_packet_samples_48k(packet) == frame_ms * 48


def test_opus_invalid_packets() -> None:
    assert opus_packet_samples_48k(b"") == 0
    assert opus_packet_samples_48k(bytes([0x03])) == 0  # Code 3 ohne Rahmenzahl
    assert opus_packet_samples_48k(bytes([0x03, 0x00])) == 0  # null Rahmen


def test_opus_code3_multiple_frames() -> None:
    toc = (1 << 3) | 0x03  # SILK NB 20 ms, Code 3
    assert opus_packet_samples_48k(bytes([toc, 3])) == 3 * 960


def test_rtp_header_layout() -> None:
    packet = build_rtp_packet(b"abc", payload_type=111, sequence=0x1_0001, timestamp=0x1_0000_0002, ssrc=7)
    version, pt, seq, ts, ssrc = struct.unpack("!BBHII", packet[:12])
    assert (version, pt, seq, ts, ssrc) == (0x80, 111, 1, 2, 7)
    assert packet[12:] == b"abc"
