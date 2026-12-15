"""Kontrollierte ffmpeg-Unterprozesse (kein Shell-Aufruf, begrenzte Laufzeit, Log-Bereinigung)."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
from collections.abc import Sequence

_LOGGER = logging.getLogger(__name__)

# Zugangsdaten und Schlüssel dürfen nie in Logs landen
_SECRET_PATTERNS = (
    re.compile(r"(auth=)[^&\s'\"]+", re.IGNORECASE),
    re.compile(r"(srtp_out_params\s+)\S+", re.IGNORECASE),
    re.compile(r"(srtp_key=)\S+", re.IGNORECASE),
)

STOP_TERMINATE_TIMEOUT = 2.0
STOP_KILL_TIMEOUT = 2.0


def sanitize(text: str) -> str:
    """Entfernt Tokens und Schlüssel aus einer Logzeile."""
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub(r"\1***", text)
    return text


class FfmpegProcess:
    """Ein ffmpeg-Prozess mit eigenem stderr-Logger und garantiertem Aufräumen."""

    def __init__(self, name: str, binary: str, args: Sequence[str]) -> None:
        self.name = name
        self._argv = [binary, *args]
        self.process: asyncio.subprocess.Process | None = None
        self._stderr_task: asyncio.Task[None] | None = None

    @property
    def running(self) -> bool:
        return self.process is not None and self.process.returncode is None

    @property
    def stdin(self) -> asyncio.StreamWriter | None:
        return self.process.stdin if self.process else None

    @property
    def stdout(self) -> asyncio.StreamReader | None:
        return self.process.stdout if self.process else None

    async def async_start(self, *, stdin: bool = False, stdout: bool = False) -> None:
        """Startet den Prozess. Wirft OSError, wenn die Binärdatei fehlt."""
        self.process = await asyncio.create_subprocess_exec(
            *self._argv,
            stdin=asyncio.subprocess.PIPE if stdin else asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.PIPE if stdout else asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.PIPE,
        )
        self._stderr_task = asyncio.create_task(
            self._log_stderr(), name=f"vdm10_homekit ffmpeg stderr {self.name}"
        )
        _LOGGER.debug("ffmpeg %s gestartet (PID %s)", self.name, self.process.pid)

    async def _log_stderr(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        stderr = self.process.stderr
        try:
            while line := await stderr.readline():
                _LOGGER.debug(
                    "ffmpeg %s: %s", self.name, sanitize(line.decode(errors="replace").rstrip())
                )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - Logging darf nie den Stream beenden
            _LOGGER.debug("stderr-Logger von ffmpeg %s beendet", self.name, exc_info=True)

    async def async_stop(self) -> None:
        """Beendet den Prozess (SIGTERM, danach SIGKILL) und räumt alle Tasks auf."""
        process, self.process = self.process, None
        if process is not None and process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                if process.stdin is not None and not process.stdin.is_closing():
                    process.stdin.close()
                process.terminate()
            try:
                async with asyncio.timeout(STOP_TERMINATE_TIMEOUT):
                    await process.wait()
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                try:
                    async with asyncio.timeout(STOP_KILL_TIMEOUT):
                        await process.wait()
                except TimeoutError:
                    _LOGGER.warning("ffmpeg %s ließ sich nicht beenden", self.name)
        task, self._stderr_task = self._stderr_task, None
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await task
        _LOGGER.debug("ffmpeg %s beendet", self.name)
