"""Laufzeit-Kompatibilität zu HAP-python (ohne die Bibliothek zu verändern).

HAP-python 5.2.0 reicht jedes Paket des Talkback-Ports an ``unprotect()`` (SRTP) weiter. Apple
sendet auf demselben Port (RTCP-Multiplexing) aber auch alle ~5 s einen SRTCP-Sender-Report. Dieser
besteht die SRTP-Authentifizierung zwangsläufig nicht und erzeugt je Report einen ERROR-Eintrag
``pylibsrtp.Error: authentication failure`` (camera_talkback.py, Zeile 214). Die Sprachpakete sind
davon nicht betroffen. HAP-python 6.0.0 behebt das (Commit e150ca7 "Fix SRTCP packet handling in
talkback receiver"). Bis dahin stuft dieser Filter die seltene (RTCP-Takt) Meldung auf DEBUG herab.
Häufige Fehler bleiben sichtbar, damit ein echter Schlüsselfehler nie versteckt wird.

Die Authentifizierung wird dadurch nicht umgangen: das Paket wird weiterhin verworfen.
"""

from __future__ import annotations

import collections
import logging
import time
from collections.abc import Callable

_TALKBACK_LOGGER = "pyhap.camera_talkback"
_MESSAGE = "Failed to process incoming talkback audio packet"


def hap_python_version() -> str | None:
    """Version von HAP-python ohne Dateizugriff (läuft im Event-Loop, importlib.metadata liest Dateien)."""
    try:
        from pyhap.const import __version__
    except ImportError:
        return None
    return str(__version__)


def hap_python_has_srtcp_fix(installed: str | None = None) -> bool:
    """True ab HAP-python 6.0.0."""
    installed = installed or hap_python_version()
    if not installed:
        return False
    try:
        return int(installed.split(".")[0]) >= 6
    except ValueError:
        return False


# Apple sendet etwa alle 5 s einen SRTCP-Report. Sprachpakete kommen alle 20 ms. Ein echter
# Schlüssel-/Sitzungsfehler erzeugt deshalb Dutzende Fehler pro Sekunde und darf nie als
# harmloses SRTCP-Artefakt versteckt werden.
SRTCP_WINDOW = 4.0  # s
SRTCP_MAX_IN_WINDOW = 2  # mehr Fehler als das im Fenster: kein RTCP-Takt mehr
REAL_FAILURE_LOG_INTERVAL = 10.0  # s zwischen zwei sichtbaren Meldungen


class _SrtcpNoiseFilter(logging.Filter):
    """Senkt die seltene SRTCP-Fehlermeldung von HAP-python < 6 auf DEBUG.

    Häufen sich die Fehler (mehr als ``SRTCP_MAX_IN_WINDOW`` in ``SRTCP_WINDOW`` Sekunden), handelt es
    sich nicht um Reports, sondern um echte SRTP-Fehler (falscher Schlüssel, falsche Sitzung). Dann
    bleibt die Meldung auf ERROR, höchstens einmal je ``REAL_FAILURE_LOG_INTERVAL`` Sekunden.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        super().__init__(name="")
        self._clock = clock
        self._recent: collections.deque[float] = collections.deque()
        self._last_real_log = float("-inf")
        self.suppressed = 0
        self.passed = 0

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno < logging.ERROR or record.getMessage() != _MESSAGE:
            return True
        exc = record.exc_info[1] if record.exc_info else None
        if exc is None or "authentication failure" not in str(exc):
            return True
        now = self._clock()
        self._recent.append(now)
        while self._recent and now - self._recent[0] > SRTCP_WINDOW:
            self._recent.popleft()
        if len(self._recent) > SRTCP_MAX_IN_WINDOW:
            # echter Fehler: sichtbar lassen, aber nicht 50 Meldungen je Sekunde
            if now - self._last_real_log < REAL_FAILURE_LOG_INTERVAL:
                return False
            self._last_real_log = now
            self.passed += 1
            return True
        self.suppressed += 1
        record.levelno = logging.DEBUG
        record.levelname = "DEBUG"
        record.exc_info = None
        record.msg = (
            "SRTCP-Paket auf dem Talkback-Port verworfen (bekanntes Verhalten von "
            "HAP-python < 6, Sprachpakete sind nicht betroffen)"
        )
        record.args = ()
        return logging.getLogger(_TALKBACK_LOGGER).isEnabledFor(logging.DEBUG)


_filter: _SrtcpNoiseFilter | None = None


def install_srtcp_log_filter() -> None:
    """Idempotent. Nur nötig (und nur aktiv) bei HAP-python < 6."""
    global _filter
    if _filter is not None or hap_python_has_srtcp_fix():
        return
    _filter = _SrtcpNoiseFilter()
    logging.getLogger(_TALKBACK_LOGGER).addFilter(_filter)


def remove_srtcp_log_filter() -> None:
    global _filter
    if _filter is not None:
        logging.getLogger(_TALKBACK_LOGGER).removeFilter(_filter)
        _filter = None
