"""Ende-zu-Ende: echte HAP-python-Kamera, echtes ffmpeg, echter Audio-Proxy, echtes SRTP."""

from __future__ import annotations

import asyncio
import statistics
from pathlib import Path

import pytest

from custom_components.vdm10_homekit.audio_util import pcmu_rms
from custom_components.vdm10_homekit.const import TALK_GATE_ALWAYS, TALK_GATE_VOICE
from custom_components.vdm10_homekit.talk_decoder import OpusToPcmuDecoder

from .conftest import FFMPEG, dominant_frequency, opus_rtp_packets, ulaw_to_linear
from .e2e import Controller, FakeHik, child_pids, make_camera, make_h264_file, talkback_threads


@pytest.fixture
def h264_file(tmp_path: Path) -> Path:
    path = tmp_path / "door.mp4"
    make_h264_file(path)
    return path


def _source(path: Path) -> str:
    return f"-re -stream_loop -1 -i {path}"


async def _opus_to_pcmu(payloads: list[bytes]) -> bytes:
    chunks: list[bytes] = []
    decoder = OpusToPcmuDecoder(FFMPEG, chunks.append)
    await decoder.async_start()
    await asyncio.sleep(0.6)
    for p in payloads:
        decoder.feed(p)
        await asyncio.sleep(0.02)
    await asyncio.sleep(0.5)
    await decoder.async_stop()
    return b"".join(chunks)


async def _wait(predicate, timeout: float = 5.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.02)


async def test_video_and_device_audio_reach_controller(h264_file: Path) -> None:
    hik = FakeHik(source=_source(h264_file))
    camera = await make_camera(hik)
    ctl = Controller(camera, audio_khz=24)
    try:
        ctl.setup_endpoints()
        await ctl.start()
        assert camera.live_session_count == 1 and len(hik.listeners) == 1

        video = ctl.receiver(ctl.video_sock, ctl.video_key)
        audio = ctl.receiver(ctl.audio_sock, ctl.audio_key)

        async def device_speaks() -> None:  # Besucher spricht: 440-Hz-Ton als PCMU nach dem Anlauf
            await asyncio.sleep(1.0)
            tone = _pcmu_tone(440, 2.0)
            for i in range(0, len(tone), 160):
                hik.emit_device_audio(tone[i : i + 160])
                await asyncio.sleep(0.02)

        await asyncio.gather(video.collect(4.0), audio.collect(4.0), device_speaks())

        assert video.failures == 0 and audio.failures == 0, "SRTP-Authentifizierung ist fehlgeschlagen"
        assert len(video.packets) > 20, "kein Video angekommen"
        assert all((p[1] & 0x7F) == 99 for p in video.packets)
        assert len(audio.packets) > 100, "kein Ton angekommen"
        assert all((p[1] & 0x7F) == 110 for p in audio.packets)
        # RTP-Zeitstempel müssen auf der mit HomeKit ausgehandelten Taktrate (24 kHz) laufen:
        # 20 ms = 480 Ticks. Mit ffmpegs festen 48 kHz wären es 960 (= abgehacktes Audio).
        stamps = [int.from_bytes(p[4:8], "big") for p in audio.packets]
        deltas = [b - a for a, b in zip(stamps, stamps[1:]) if 0 < b - a < 4000]
        assert statistics.median(deltas) == 480
        # Der Gerätton muss als Sprache ankommen (nicht nur Stille)
        pcmu = await _opus_to_pcmu([p[12:] for p in audio.packets])
        assert pcmu_rms(pcmu[len(pcmu) // 4 : -len(pcmu) // 4]) > 1500
        loud = [c for c in (pcmu[i : i + 160] for i in range(0, len(pcmu), 160)) if pcmu_rms(c) > 1500]
        assert abs(dominant_frequency(ulaw_to_linear(b"".join(loud)), 8000) - 440) < 40
    finally:
        await ctl.stop()
        await camera.async_shutdown()
        ctl.close()
    assert camera.live_session_count == 0 and not hik.listeners
    await _wait(lambda: not child_pids())


def _pcmu_tone(freq: float, seconds: float) -> bytes:
    import subprocess

    return subprocess.run(
        [FFMPEG, "-v", "error", "-f", "lavfi", "-i", f"sine=frequency={freq}:sample_rate=8000:duration={seconds}",
         "-af", "volume=4", "-ac", "1", "-c:a", "pcm_mulaw", "-f", "mulaw", "pipe:1"],
        capture_output=True, check=True,
    ).stdout  # fmt: skip


async def test_talkback_voice_reaches_hik_as_pcmu_and_is_not_silence(h264_file: Path) -> None:
    """HomeKit-Mikrofon (Opus/SRTP) -> Hik-Connect talk(): echte Sprachdaten, 20-ms-Takt."""
    hik = FakeHik(source=_source(h264_file))
    camera = await make_camera(hik, talk_gate=TALK_GATE_VOICE)
    ctl = Controller(camera, audio_khz=16)
    try:
        ctl.setup_endpoints()
        await ctl.start()
        assert len(talkback_threads()) == 1
        await asyncio.sleep(0.8)  # ffmpeg-Dekoder anlaufen lassen (wie beim Öffnen der Live-Ansicht)
        assert hik.sent == [], "Das bloße Öffnen der Live-Ansicht darf keine Sprechsitzung auslösen"

        packets = opus_rtp_packets(frequency=440, seconds=2.0, rate_hz=16000)
        for i, packet in enumerate(packets):
            ctl.send_talk_rtp(packet, 960)
            if i % 250 == 249:
                ctl.send_talk_srtcp()  # Apples periodischer SRTCP-Report darf nichts stören
            await asyncio.sleep(0.02)
        await asyncio.sleep(1.5)

        assert hik.sent, "keine Sprache bei der Türstation angekommen"
        assert all(len(c) == 160 for c in hik.sent)
        voiced = b"".join(hik.sent)
        assert pcmu_rms(voiced) > 2000
        assert abs(dominant_frequency(ulaw_to_linear(voiced), 8000) - 440) < 25
        stats = camera.talk_router.stats
        assert stats.opens == 1 and stats.voiced_chunks > 40
        assert not camera.talk_router.is_open, "Sprechsitzung muss nach Sprechende freigegeben werden"
    finally:
        await ctl.stop()
        await camera.async_shutdown()
        ctl.close()
    assert not talkback_threads()
    await _wait(lambda: not child_pids())


async def test_talkback_silence_never_opens_hik_talk(h264_file: Path) -> None:
    hik = FakeHik(source=_source(h264_file))
    camera = await make_camera(hik, talk_gate=TALK_GATE_VOICE)
    ctl = Controller(camera)
    try:
        ctl.setup_endpoints()
        await ctl.start()
        await asyncio.sleep(0.8)
        silent = opus_rtp_packets(frequency=440, seconds=1.5, rate_hz=16000, amplitude=0.0)
        for packet in silent:
            ctl.send_talk_rtp(packet, 960)
            await asyncio.sleep(0.02)
        await asyncio.sleep(0.8)
        assert hik.sent == []
        assert camera.talk_router.stats.chunks_in > 30  # die Pakete kamen an, wurden aber nicht weitergeleitet
        assert camera.talk_router.stats.opens == 0
    finally:
        await ctl.stop()
        await camera.async_shutdown()
        ctl.close()


async def test_two_apple_devices_do_not_compete(h264_file: Path) -> None:
    hik = FakeHik(source=_source(h264_file))
    camera = await make_camera(hik, talk_gate=TALK_GATE_ALWAYS)
    iphone, ipad = Controller(camera), Controller(camera)
    try:
        for ctl in (iphone, ipad):
            ctl.setup_endpoints()
            await ctl.start()
        assert camera.live_session_count == 2
        await asyncio.sleep(0.8)
        low = opus_rtp_packets(frequency=300, seconds=1.2, rate_hz=16000)
        high = opus_rtp_packets(frequency=900, seconds=1.2, rate_hz=16000)
        for a, b in zip(low, high):
            iphone.send_talk_rtp(a, 960)
            ipad.send_talk_rtp(b, 960)
            await asyncio.sleep(0.02)
        await asyncio.sleep(1.5)
        stats = camera.talk_router.stats
        assert stats.dropped_other_session > 20, "zweites Gerät hätte verworfen werden müssen"
        voiced = b"".join(c for c in hik.sent if pcmu_rms(c) > 1500)
        freq = dominant_frequency(ulaw_to_linear(voiced), 8000)
        # Wer zuerst Audio liefert, behält die Sprechsitzung (welches Gerät, ist Zufall). Gemischt wäre ein
        # Wert dazwischen.
        assert abs(freq - 300) < 30 or abs(freq - 900) < 50, f"Stimmen vermischt (Frequenz {freq})"
    finally:
        for ctl in (iphone, ipad):
            await ctl.stop()
            ctl.close()
        await camera.async_shutdown()
    assert not talkback_threads()
    await _wait(lambda: not child_pids())


async def test_ending_session_releases_everything_and_survives_repeats(h264_file: Path) -> None:
    hik = FakeHik(source=_source(h264_file))
    camera = await make_camera(hik)
    try:
        for _ in range(3):
            ctl = Controller(camera)
            ctl.setup_endpoints()
            await ctl.start()
            assert len(child_pids()) >= 3  # Video, Ton aus, Ton ein (+ Audio-Proxy)
            await ctl.stop()
            ctl.close()
            await _wait(lambda: not child_pids())
            assert camera.live_session_count == 0 and not hik.listeners and not talkback_threads()
    finally:
        await camera.async_shutdown()


async def test_broken_source_ends_session_and_reports_available() -> None:
    hik = FakeHik(source="rtsp://127.0.0.1:9/gibtsnicht")
    camera = await make_camera(hik)
    ctl = Controller(camera)
    try:
        ctl.setup_endpoints()
        await ctl.start()
        await _wait(lambda: camera.live_session_count == 0, timeout=15)
        await _wait(lambda: not child_pids())
        assert not hik.listeners
    finally:
        await camera.async_shutdown()
        ctl.close()


async def test_no_stream_source_fails_cleanly() -> None:
    hik = FakeHik(source="")
    camera = await make_camera(hik)
    ctl = Controller(camera)
    try:
        ctl.setup_endpoints()
        await ctl.start()
        assert camera.live_session_count == 0 and not child_pids() and not hik.listeners
    finally:
        await camera.async_shutdown()
        ctl.close()


async def test_camera_without_talk_support_has_no_talkback(h264_file: Path) -> None:
    hik = FakeHik(supports_talk=False, source=_source(h264_file))
    camera = await make_camera(hik)
    ctl = Controller(camera)
    try:
        assert not camera.support_talkback
        assert camera.get_service("Speaker") is None  # kein Sprechen-Button ohne Voll-Duplex
    finally:
        await camera.async_shutdown()
        ctl.close()
