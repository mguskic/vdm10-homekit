"""Leitet Mikrofon-Audio aus HomeKit an die (einzige) Hik-Connect-Sprechsitzung.

Aufgaben:

* **Arbitrierung** - mehrere Apple-Geräte können gleichzeitig eine Live-Ansicht offen haben.
  Es gibt höchstens eine Sprechsitzung; wer zuerst Audio liefert, behält sie, bis er
  ``OWNER_TIMEOUT`` lang schweigt. Pakete anderer Sitzungen werden verworfen.
* **Öffnen nur bei Bedarf** - im Modus ``voice`` wird die Sprechsitzung der Türstation erst
  geöffnet, wenn tatsächlich Sprache erkannt wurde. Stille Pakete (oder reines Rauschen) lösen nie
  eine Sprechverbindung aus. Das bloße Öffnen der Live-Ansicht beeinflusst die Türstation nicht.
* **Pacing und Jitter-Puffer** - ffmpeg liefert Blöcke in Bursts; zur Türstation gehen sie mit
  genau 20 ms Abstand. Die Warteschlange ist begrenzt, ein Rückstau wird verworfen (neueste Audio
  gewinnt), damit die Latenz nie über ``MAX_BACKLOG`` * 20 ms wächst.
* **Sauberes Ende** - nach ``IDLE_CLOSE`` ohne Audio wird der Pacer beendet und der Besitz
  freigegeben. Die Hik-Connect-Integration beendet ihre Sprechsitzung nach 3 s ohne Audio selbst.
"""

from __future__ import annotations

import asyncio
import collections
import contextlib
import logging
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from .audio_util import pcmu_rms
from .const import (
    DEVICE_CHUNK_BYTES,
    DEVICE_CHUNK_SECONDS,
    TALK_GATE_ALWAYS,
    TALK_GATE_VOICE,
)

_LOGGER = logging.getLogger(__name__)

OWNER_TIMEOUT = 1.5  # s ohne Audio, danach darf eine andere Sitzung übernehmen
IDLE_CLOSE = 1.0  # s ohne Audio, danach wird die Sprechsitzung beendet
MAX_BACKLOG = 10  # Blöcke (200 ms), danach wird der Rückstau verworfen
PREROLL_CHUNKS = 5  # 100 ms vor dem ersten Sprachblock, damit der Anfang nicht fehlt
VOICE_CHUNKS_TO_OPEN = 3  # aufeinanderfolgende laute Blöcke, bevor geöffnet wird


@dataclass
class TalkStats:
    chunks_in: int = 0
    chunks_sent: int = 0
    dropped_other_session: int = 0
    dropped_muted: int = 0
    dropped_backlog: int = 0
    dropped_gate: int = 0
    voiced_chunks: int = 0
    peak_rms: float = 0.0
    opens: int = 0
    _extra: dict[str, int] = field(default_factory=dict)


class TalkRouter:
    """Ein Router je Kamera. Alle Methoden laufen im Home-Assistant-Event-Loop."""

    def __init__(
        self,
        send: Callable[[bytes], None],
        *,
        gate: str = TALK_GATE_VOICE,
        threshold: float = 400.0,
        muted: Callable[[], bool] = lambda: False,
        label: str = "",
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if gate not in (TALK_GATE_VOICE, TALK_GATE_ALWAYS):
            raise ValueError(f"Unbekannter Gate-Modus: {gate}")
        self._send = send
        self._gate = gate
        self._threshold = threshold
        self._muted = muted
        self._label = label
        self._clock = clock
        self._owner: object | None = None
        self._last_audio = 0.0
        self._open = False
        self._voice_run = 0
        self._preroll: collections.deque[bytes] = collections.deque(maxlen=PREROLL_CHUNKS)
        self._queue: collections.deque[bytes] = collections.deque()
        self._pacer: asyncio.Task[None] | None = None
        self._closed = False
        self.stats = TalkStats()

    @property
    def is_open(self) -> bool:
        return self._open

    @property
    def owner(self) -> object | None:
        return self._owner

    # ------------------------------------------------------------------------------------
    def accept(self, session: object, chunk: bytes) -> None:
        """Ein 20-ms-PCMU-Block einer HomeKit-Sitzung."""
        if self._closed or len(chunk) != DEVICE_CHUNK_BYTES:
            return
        stats = self.stats
        stats.chunks_in += 1
        now = self._clock()

        if self._owner is not None and self._owner is not session:
            if now - self._last_audio < OWNER_TIMEOUT:
                stats.dropped_other_session += 1
                return
            self._release_owner("Besitzer schweigt")
        if self._muted():
            stats.dropped_muted += 1
            return
        self._owner = session
        self._last_audio = now

        level = pcmu_rms(chunk)
        stats.peak_rms = max(stats.peak_rms, level)
        voiced = level >= self._threshold
        if voiced:
            stats.voiced_chunks += 1

        if not self._open:
            if self._gate == TALK_GATE_VOICE:
                self._voice_run = self._voice_run + 1 if voiced else 0
                self._preroll.append(chunk)
                if self._voice_run < VOICE_CHUNKS_TO_OPEN:
                    stats.dropped_gate += 1
                    return
                self._open_talk()
                return
            self._open_talk()
        self._enqueue(chunk)

    # ------------------------------------------------------------------------------------
    def _open_talk(self) -> None:
        self._open = True
        self.stats.opens += 1
        _LOGGER.debug("%s: Sprechsitzung wird geöffnet (Modus %s)", self._label, self._gate)
        for chunk in self._preroll:
            self._enqueue(chunk)
        self._preroll.clear()
        self._voice_run = 0

    def _enqueue(self, chunk: bytes) -> None:
        queue = self._queue
        queue.append(chunk)
        if len(queue) > MAX_BACKLOG:
            dropped = len(queue) - MAX_BACKLOG
            for _ in range(dropped):
                queue.popleft()
            self.stats.dropped_backlog += dropped
        if self._pacer is None or self._pacer.done():
            self._pacer = asyncio.get_running_loop().create_task(
                self._run_pacer(), name=f"vdm10_homekit talk pacer {self._label}"
            )

    async def _run_pacer(self) -> None:
        """Gibt alle 20 ms genau einen Block weiter (Deadline-basiert, driftfrei)."""
        deadline = self._clock()
        try:
            while True:
                if self._queue:
                    chunk = self._queue.popleft()
                    try:
                        self._send(chunk)
                        self.stats.chunks_sent += 1
                    except Exception:  # noqa: BLE001
                        _LOGGER.exception("%s: Senden zur Türstation fehlgeschlagen", self._label)
                elif self._clock() - self._last_audio > IDLE_CLOSE:
                    return
                deadline += DEVICE_CHUNK_SECONDS
                delay = deadline - self._clock()
                if delay < -0.2:  # Prozess stand still: nicht aufholen, neu ansetzen
                    deadline = self._clock()
                    delay = 0
                await asyncio.sleep(max(0.0, delay))
        finally:
            self._finish_talk()

    def _finish_talk(self) -> None:
        if self._open:
            _LOGGER.debug(
                "%s: Sprechsitzung beendet (empfangen %d, gesendet %d, Rückstau verworfen %d, "
                "andere Sitzung %d, stumm %d, Spitzenpegel %.0f)",
                self._label, self.stats.chunks_in, self.stats.chunks_sent,
                self.stats.dropped_backlog, self.stats.dropped_other_session,
                self.stats.dropped_muted, self.stats.peak_rms,
            )  # fmt: skip
        self._open = False
        self._voice_run = 0
        self._queue.clear()
        self._preroll.clear()
        self._release_owner("Ende")

    def _release_owner(self, reason: str) -> None:
        if self._owner is not None:
            _LOGGER.debug("%s: Sprechbesitz freigegeben (%s)", self._label, reason)
        self._owner = None

    # ------------------------------------------------------------------------------------
    def session_ended(self, session: object) -> None:
        """Eine HomeKit-Sitzung ist zu Ende: Besitz freigeben, damit andere sofort sprechen können."""
        if self._owner is session:
            self._release_owner("Sitzung beendet")
            self._queue.clear()
            if self.stats.opens == 0 and self.stats.chunks_in:
                _LOGGER.debug(
                    "%s: Mikrofon-Pakete empfangen (%d), aber nie Sprache erkannt: Spitzenpegel %.0f, "
                    "Schwelle %.0f, laute Blöcke %d",
                    self._label, self.stats.chunks_in, self.stats.peak_rms, self._threshold,
                    self.stats.voiced_chunks,
                )  # fmt: skip

    async def async_close(self) -> None:
        """Beendet den Pacer. Danach werden keine Blöcke mehr angenommen."""
        self._closed = True
        task, self._pacer = self._pacer, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task
        self._finish_talk()
