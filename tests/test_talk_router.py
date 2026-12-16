"""Arbitrierung, Gate, Pacing und Rückstau des TalkRouter."""

from __future__ import annotations

import asyncio

from custom_components.vdm10_homekit.const import DEVICE_CHUNK_BYTES, TALK_GATE_ALWAYS, TALK_GATE_VOICE
from custom_components.vdm10_homekit.talk_router import MAX_BACKLOG, TalkRouter

LOUD = bytes([0x00, 0x80]) * (DEVICE_CHUNK_BYTES // 2)
QUIET = bytes([0xFF]) * DEVICE_CHUNK_BYTES


async def _wait_for(predicate, timeout: float = 3.0) -> None:
    async with asyncio.timeout(timeout):
        while not predicate():
            await asyncio.sleep(0.01)


async def test_silence_never_opens_talk_in_voice_mode() -> None:
    sent: list[bytes] = []
    router = TalkRouter(sent.append, gate=TALK_GATE_VOICE)
    for _ in range(100):
        router.accept("a", QUIET)
    await asyncio.sleep(0.1)
    assert sent == []
    assert not router.is_open
    assert router.stats.opens == 0
    await router.async_close()


async def test_voice_opens_after_three_blocks_with_preroll() -> None:
    sent: list[bytes] = []
    router = TalkRouter(sent.append, gate=TALK_GATE_VOICE)
    router.accept("a", QUIET)
    router.accept("a", QUIET)
    router.accept("a", LOUD)
    router.accept("a", LOUD)
    assert not router.is_open
    router.accept("a", LOUD)
    assert router.is_open
    await _wait_for(lambda: len(sent) == 5)
    assert sent[2:] == [LOUD] * 3  # Vorlauf (2 Stille-Blöcke) bleibt erhalten
    await router.async_close()


async def test_always_mode_opens_immediately() -> None:
    sent: list[bytes] = []
    router = TalkRouter(sent.append, gate=TALK_GATE_ALWAYS)
    router.accept("a", QUIET)
    assert router.is_open
    await _wait_for(lambda: len(sent) == 1)
    await router.async_close()


async def test_pacing_is_20ms() -> None:
    times: list[float] = []
    loop = asyncio.get_running_loop()
    router = TalkRouter(lambda _c: times.append(loop.time()), gate=TALK_GATE_ALWAYS)
    for _ in range(8):  # Burst: alle Blöcke auf einmal
        router.accept("a", LOUD)
    await _wait_for(lambda: len(times) == 8)
    gaps = [b - a for a, b in zip(times, times[1:])]
    assert all(0.012 < gap < 0.05 for gap in gaps), gaps
    await router.async_close()


async def test_backlog_is_bounded_and_newest_wins() -> None:
    sent: list[bytes] = []
    router = TalkRouter(sent.append, gate=TALK_GATE_ALWAYS)
    chunks = [bytes([0x80 + i % 100]) * DEVICE_CHUNK_BYTES for i in range(50)]
    for chunk in chunks:
        router.accept("a", chunk)
    assert len(router._queue) <= MAX_BACKLOG  # noqa: SLF001
    assert router.stats.dropped_backlog >= 50 - MAX_BACKLOG - 1
    await _wait_for(lambda: not router._queue)  # noqa: SLF001
    assert sent[-1] == chunks[-1]
    await router.async_close()


async def test_only_one_session_talks() -> None:
    sent: list[bytes] = []
    router = TalkRouter(sent.append, gate=TALK_GATE_ALWAYS)
    router.accept("iphone", LOUD)
    for _ in range(10):
        router.accept("ipad", LOUD)
    assert router.owner == "iphone"
    assert router.stats.dropped_other_session == 10
    await _wait_for(lambda: len(sent) == 1)
    await router.async_close()


async def test_owner_changes_after_silence_and_on_session_end() -> None:
    now = [0.0]
    router = TalkRouter(lambda _c: None, gate=TALK_GATE_ALWAYS, clock=lambda: now[0])
    router.accept("iphone", LOUD)
    now[0] = 0.5
    router.accept("ipad", LOUD)
    assert router.owner == "iphone"
    now[0] = 2.5  # Besitzer schweigt länger als OWNER_TIMEOUT
    router.accept("ipad", LOUD)
    assert router.owner == "ipad"
    router.session_ended("ipad")
    assert router.owner is None
    await router.async_close()


async def test_muted_speaker_drops_audio() -> None:
    sent: list[bytes] = []
    router = TalkRouter(sent.append, gate=TALK_GATE_ALWAYS, muted=lambda: True)
    for _ in range(5):
        router.accept("a", LOUD)
    await asyncio.sleep(0.1)
    assert sent == [] and router.stats.dropped_muted == 5 and not router.is_open
    await router.async_close()


async def test_pacer_stops_and_releases_after_idle() -> None:
    router = TalkRouter(lambda _c: None, gate=TALK_GATE_ALWAYS)
    router.accept("a", LOUD)
    await _wait_for(lambda: not router.is_open, timeout=3.0)
    assert router.owner is None
    router.accept("b", LOUD)  # danach darf jede Sitzung sofort sprechen
    assert router.owner == "b"
    await router.async_close()


async def test_wrong_block_size_ignored_and_close_is_final() -> None:
    sent: list[bytes] = []
    router = TalkRouter(sent.append, gate=TALK_GATE_ALWAYS)
    router.accept("a", b"\x00" * 10)
    assert router.stats.chunks_in == 0
    await router.async_close()
    router.accept("a", LOUD)
    await asyncio.sleep(0.05)
    assert sent == []


async def test_send_error_does_not_kill_pacer() -> None:
    calls = []

    def flaky(chunk: bytes) -> None:
        calls.append(chunk)
        if len(calls) == 1:
            raise RuntimeError("boom")

    router = TalkRouter(flaky, gate=TALK_GATE_ALWAYS)
    for _ in range(3):
        router.accept("a", LOUD)
    await _wait_for(lambda: len(calls) == 3)
    await router.async_close()
