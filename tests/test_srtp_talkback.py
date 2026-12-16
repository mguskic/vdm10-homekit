"""SRTP/SRTCP auf dem Talkback-Port mit dem echten HAP-python 5.2.0 und pylibsrtp 1.1.0.

Reproduziert die Meldung ``pylibsrtp.Error: authentication failure`` (camera_talkback.py) und belegt,
dass sie von SRTCP-Reports stammt, nicht von Sprachpaketen - und dass die Authentifizierung nie
umgangen wird.
"""

from __future__ import annotations

import logging
import os
import socket
import struct
import threading
import time

import pylibsrtp
import pytest
from pyhap.camera_talkback import TalkbackReceiver

from custom_components.vdm10_homekit import compat
from custom_components.vdm10_homekit.compat import _MESSAGE, _SrtcpNoiseFilter


def _rtp(seq: int, ts: int, payload: bytes, ssrc: int = 0x1234, pt: int = 110) -> bytes:
    return struct.pack("!BBHII", 0x80, pt, seq, ts, ssrc) + payload


def _rtcp_sender_report(ssrc: int = 0x1234) -> bytes:
    # V=2, PT=200 (SR), Länge 6 Wörter, SSRC, NTP (8), RTP-TS, Pakete, Oktette
    return struct.pack("!BBHIQIII", 0x80, 200, 6, ssrc, 0, 0, 0, 0)


class Rig:
    def __init__(self, key: bytes, *, controller: str | None = "127.0.0.1") -> None:
        self.payloads: list[bytes] = []
        self._lock = threading.Lock()
        self.receiver = TalkbackReceiver(key, self._on_payload, controller_address=controller)
        self.receiver.start()
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.target = ("127.0.0.1", self.receiver.local_port)

    def _on_payload(self, payload: bytes) -> None:
        with self._lock:
            self.payloads.append(payload)

    def sender_session(self, key: bytes) -> pylibsrtp.Session:
        return pylibsrtp.Session(pylibsrtp.Policy(key=key, ssrc_type=pylibsrtp.Policy.SSRC_ANY_OUTBOUND))

    def send(self, data: bytes) -> None:
        self.sock.sendto(data, self.target)

    def wait_for(self, count: int, timeout: float = 3.0) -> None:
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self._lock:
                if len(self.payloads) >= count:
                    return
            time.sleep(0.01)

    def close(self) -> None:
        self.receiver.stop()
        self.sock.close()


@pytest.fixture
def key() -> bytes:
    return os.urandom(30)  # 16 Byte Schlüssel + 14 Byte Salt, wie in SetupEndpoints


@pytest.fixture
def rig(key: bytes):
    r = Rig(key)
    yield r
    r.close()


def test_voice_packets_decrypt_and_arrive(rig: Rig, key: bytes) -> None:
    sender = rig.sender_session(key)
    payloads = [bytes([i]) * 40 for i in range(20)]
    for i, payload in enumerate(payloads):
        rig.send(sender.protect(_rtp(i, i * 960, payload)))
    rig.wait_for(20)
    assert rig.payloads == payloads


def test_srtcp_report_causes_exact_logged_error_but_voice_unaffected(rig: Rig, key: bytes, caplog) -> None:
    """Belegt die Ursache: ein gültig verschlüsselter SRTCP-Report löst die Fehlermeldung aus."""
    caplog.set_level(logging.DEBUG, logger="pyhap.camera_talkback")
    sender = rig.sender_session(key)
    rig.send(sender.protect(_rtp(0, 0, b"a" * 30)))
    rig.send(sender.protect_rtcp(_rtcp_sender_report()))  # Apple: SRTCP über denselben Port
    rig.send(sender.protect(_rtp(1, 960, b"b" * 30)))
    rig.wait_for(2)
    assert rig.payloads == [b"a" * 30, b"b" * 30], "Sprachpakete müssen weiter ankommen"
    errors = [r for r in caplog.records if r.levelno == logging.ERROR and r.getMessage() == _MESSAGE]
    assert len(errors) == 1
    assert "authentication failure" in str(errors[0].exc_info[1])


def test_wrong_key_is_never_accepted(rig: Rig) -> None:
    """Keine Umgehung der Authentifizierung: Pakete mit fremdem Schlüssel erreichen nie den Empfänger."""
    attacker = rig.sender_session(os.urandom(30))
    for i in range(10):
        rig.send(attacker.protect(_rtp(i, i * 960, b"x" * 30)))
    time.sleep(0.3)
    assert rig.payloads == []


def test_unauthenticated_plain_rtp_is_never_accepted(rig: Rig) -> None:
    for i in range(10):
        rig.send(_rtp(i, i * 960, b"x" * 30))
    time.sleep(0.3)
    assert rig.payloads == []


def test_packets_from_other_source_are_dropped(key: bytes) -> None:
    rig = Rig(key, controller="192.0.2.1")  # nicht die Quelle 127.0.0.1
    try:
        sender = rig.sender_session(key)
        for i in range(5):
            rig.send(sender.protect(_rtp(i, i * 960, b"x" * 30)))
        time.sleep(0.3)
        assert rig.payloads == []
    finally:
        rig.close()


def test_replayed_packet_is_rejected(rig: Rig, key: bytes) -> None:
    sender = rig.sender_session(key)
    packet = sender.protect(_rtp(0, 0, b"a" * 30))
    rig.send(packet)
    rig.send(packet)
    rig.wait_for(2, timeout=0.5)
    assert rig.payloads == [b"a" * 30]


# --- Log-Filter (compat) ---------------------------------------------------------------------


def _record(exc: Exception | None, msg: str = _MESSAGE) -> logging.LogRecord:
    exc_info = (type(exc), exc, None) if exc else None
    return logging.LogRecord("pyhap.camera_talkback", logging.ERROR, __file__, 1, msg, (), exc_info)


def test_filter_downgrades_periodic_srtcp_errors() -> None:
    now = [0.0]
    flt = _SrtcpNoiseFilter(clock=lambda: now[0])
    for _ in range(5):  # alle 5 s
        rec = _record(pylibsrtp.Error("authentication failure"))
        flt.filter(rec)
        assert rec.levelno == logging.DEBUG
        now[0] += 5.0
    assert flt.suppressed == 5


def test_filter_keeps_frequent_failures_visible_and_rate_limited() -> None:
    """Ein echter Schlüsselfehler (Fehler alle 20 ms) darf nicht versteckt werden."""
    now = [0.0]
    flt = _SrtcpNoiseFilter(clock=lambda: now[0])
    visible = 0
    for _ in range(500):  # 10 s Sprachpakete mit falschem Schlüssel
        rec = _record(pylibsrtp.Error("authentication failure"))
        if flt.filter(rec) and rec.levelno == logging.ERROR:
            visible += 1
        now[0] += 0.02
    assert 1 <= visible <= 3


def test_filter_ignores_other_errors() -> None:
    flt = _SrtcpNoiseFilter()
    rec = _record(ValueError("Packet too short"))
    assert flt.filter(rec) and rec.levelno == logging.ERROR
    rec = _record(None, msg="anderes")
    assert flt.filter(rec) and rec.levelno == logging.ERROR


def test_filter_install_remove_is_idempotent() -> None:
    compat.remove_srtcp_log_filter()
    compat.install_srtcp_log_filter()
    compat.install_srtcp_log_filter()
    logger = logging.getLogger("pyhap.camera_talkback")
    assert sum(isinstance(f, _SrtcpNoiseFilter) for f in logger.filters) == 1
    compat.remove_srtcp_log_filter()
    assert not any(isinstance(f, _SrtcpNoiseFilter) for f in logger.filters)


def test_version_detection() -> None:
    assert compat.hap_python_has_srtcp_fix("6.0.0")
    assert compat.hap_python_has_srtcp_fix("6.1.2")
    assert not compat.hap_python_has_srtcp_fix("5.2.0")
    assert not compat.hap_python_has_srtcp_fix("garbage")


def test_version_lookup_does_no_file_io(monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression: importlib.metadata las im Event-Loop Dateien (Warnung von Home Assistant im Log)."""
    import importlib.metadata

    def boom(*_a: object, **_k: object) -> str:
        raise AssertionError("Dateizugriff bei der Versionsprüfung")

    monkeypatch.setattr(importlib.metadata, "version", boom)
    assert compat.hap_python_version() == "5.2.0"
