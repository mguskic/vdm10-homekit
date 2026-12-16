"""Opus (HomeKit-Mikrofon) -> G.711 µ-law mit echtem ffmpeg/libopus: es muss echte Sprache ankommen."""

from __future__ import annotations

import asyncio

import pytest

from custom_components.vdm10_homekit.audio_util import pcmu_rms
from custom_components.vdm10_homekit.const import DEVICE_CHUNK_BYTES
from custom_components.vdm10_homekit.talk_decoder import OpusToPcmuDecoder, build_sdp

from .conftest import FFMPEG, dominant_frequency, opus_rtp_packets, ulaw_to_linear


async def _decode(packets: list[bytes], *, realtime: bool = True) -> list[bytes]:
    chunks: list[bytes] = []
    decoder = OpusToPcmuDecoder(FFMPEG, chunks.append, label="test")
    await decoder.async_start()
    try:
        # Im Betrieb startet der Decoder mit der Live-Ansicht, lange bevor gesprochen wird. UDP-Pakete
        # vor dem Öffnen des ffmpeg-Eingangs gingen verloren, deshalb erst nach dem Anlauf senden.
        await asyncio.sleep(0.6)
        for packet in packets:
            decoder.feed(packet)
            if realtime:
                await asyncio.sleep(0.02)
        await asyncio.sleep(0.5)
    finally:
        await decoder.async_stop()
    assert decoder.packets_invalid == 0
    return chunks


@pytest.mark.parametrize("rate_hz", [16000, 24000])
async def test_tone_survives_the_chain(rate_hz: int) -> None:
    packets = opus_rtp_packets(frequency=440, seconds=1.5, rate_hz=rate_hz)
    chunks = await _decode(packets)
    assert all(len(c) == DEVICE_CHUNK_BYTES for c in chunks)
    assert len(chunks) >= 50  # 1,5 s = 75 Blöcke, ffmpeg-Anlauf darf einige kosten
    voiced = b"".join(chunks[10:])
    samples = ulaw_to_linear(voiced)
    assert pcmu_rms(voiced) > 3000, "nur Stille angekommen"
    assert abs(dominant_frequency(samples, 8000) - 440) < 15


async def test_burst_delivery_still_decodes() -> None:
    """Pakete ohne Abstand (Netzwerk-Burst) müssen vollständig dekodiert werden."""
    packets = opus_rtp_packets(frequency=300, seconds=1.0, rate_hz=16000)
    chunks = await _decode(packets, realtime=False)
    assert len(chunks) >= 40
    assert pcmu_rms(b"".join(chunks[5:])) > 3000


async def test_invalid_packets_are_counted_not_fatal() -> None:
    chunks: list[bytes] = []
    decoder = OpusToPcmuDecoder(FFMPEG, chunks.append)
    await decoder.async_start()
    try:
        decoder.feed(b"")
        decoder.feed(bytes([0x03]))
        assert decoder.packets_invalid == 2
        assert decoder.running
    finally:
        await decoder.async_stop()


async def test_stop_is_idempotent_and_kills_ffmpeg() -> None:
    decoder = OpusToPcmuDecoder(FFMPEG, lambda _c: None)
    await decoder.async_start()
    process = decoder._proc.process  # noqa: SLF001
    assert process is not None and process.returncode is None
    await decoder.async_stop()
    await decoder.async_stop()
    assert process.returncode is not None
    assert not decoder.running
    decoder.feed(bytes([0x78, 0x00]))  # nach dem Stopp: kein Fehler, kein Neustart
    assert not decoder.running


async def test_restart_after_ffmpeg_crash() -> None:
    chunks: list[bytes] = []
    decoder = OpusToPcmuDecoder(FFMPEG, chunks.append)
    await decoder.async_start()
    try:
        await asyncio.sleep(0.6)
        decoder._proc.process.kill()  # noqa: SLF001
        await asyncio.sleep(0.2)
        decoder.feed(bytes([0x78, 0x00]))  # löst den Neustart aus
        await asyncio.sleep(0.8)
        packets = opus_rtp_packets(frequency=500, seconds=1.0, rate_hz=16000)
        for packet in packets:
            decoder.feed(packet)
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.5)
        assert decoder.running
        assert pcmu_rms(b"".join(chunks[10:])) > 3000
    finally:
        await decoder.async_stop()


def test_sdp_is_opus_48k() -> None:
    sdp = build_sdp(5004)
    assert "opus/48000/2" in sdp and "m=audio 5004 RTP/AVP 111" in sdp


async def test_microphone_latency_is_low() -> None:
    """Vom Eintreffen des ersten Opus-Pakets bis zum ersten µ-law-Block (aufgewärmter Dekoder)."""
    import time

    arrival: list[float] = []
    decoder = OpusToPcmuDecoder(FFMPEG, lambda _c: arrival.append(time.monotonic()))
    await decoder.async_start()
    try:
        await asyncio.sleep(0.6)
        packets = opus_rtp_packets(frequency=440, seconds=1.0, rate_hz=16000)
        start = time.monotonic()
        for packet in packets:
            decoder.feed(packet)
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.3)
    finally:
        await decoder.async_stop()
    assert arrival, "kein Audio dekodiert"
    assert arrival[0] - start < 0.25, f"Dekoder-Latenz {arrival[0] - start:.3f} s"
