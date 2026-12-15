"""Laufzeit-Kompatibilität zu HAP-python (ohne die Bibliothek zu verändern).

HAP-python 5.2.0 reicht jedes Paket des Talkback-Ports an ``unprotect()`` (SRTP) weiter. Apple
sendet auf demselben Port (RTCP-Multiplexing) aber auch alle ~5 s einen SRTCP-Sender-Report. Dieser
besteht die SRTP-Authentifizierung zwangsläufig nicht und erzeugt je Report einen ERROR-Eintrag
``pylibsrtp.Error: authentication failure`` (camera_talkback.py, Zeile 214). Die Sprachpakete sind
davon nicht betroffen. HAP-python 6.0.0 behebt das (Commit e150ca7 "Fix SRTCP packet handling in
talkback receiver"). Bis dahin stuft dieser Filter genau diese Meldung auf DEBUG herab.

Die Authentifizierung wird dadurch nicht umgangen: das Paket wird weiterhin verworfen.
"""

from __future__ import annotations

import logging
from importlib.metadata import PackageNotFoundError, version

_TALKBACK_LOGGER = "pyhap.camera_talkback"
_MESSAGE = "Failed to process incoming talkback audio packet"


def hap_python_version() -> str | None:
    try:
        return version("HAP-python")
    except PackageNotFoundError:
        return None


def hap_python_has_srtcp_fix(installed: str | None = None) -> bool:
    """True ab HAP-python 6.0.0."""
    installed = installed or hap_python_version()
    if not installed:
        return False
    try:
        return int(installed.split(".")[0]) >= 6
    except ValueError:
        return False


class _SrtcpNoiseFilter(logging.Filter):
    """Senkt die bekannte SRTCP-Fehlermeldung von HAP-python < 6 auf DEBUG."""

    def __init__(self) -> None:
        super().__init__(name="")
        self.suppressed = 0

    def filter(self, record: logging.LogRecord) -> bool:
        if record.levelno >= logging.ERROR and record.getMessage() == _MESSAGE:
            exc = record.exc_info[1] if record.exc_info else None
            if exc is not None and "authentication failure" in str(exc):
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
        return True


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
