"""Dünner Adapter auf die Kamera-Entität der originalen Hik-Connect-Integration.

Die Hik-Connect-Integration (Tomas Bedrich, Version 3.5.2) wird nicht verändert. Verwendet werden
ausschließlich Mitglieder von `HikConnectCamera` (camera.py der Integration), die dort
nachweislich existieren:

* ``stream_source()``      - coroutine, liefert die lokale RTSP-URL (H.264/H.265, Token im Query)
* ``talk(codec, audio)``   - sync, ``codec`` "PCMU"/"PCMA", Blöcke zu 160 Byte (20 ms); startet bei
                             Bedarf eine Sprechsitzung und beendet sie nach 3 s ohne Audio
* ``audio_listeners``      - ``set`` von Callbacks, bekommen PCMU-Audio des Geräts (nur während
                             einer Sprechsitzung)
* ``supports_talk``        - bool, True bei Voll-Duplex-Geräten (support_talk == 1)

``talk``/``audio_listeners``/``supports_talk`` sind interne (nicht dokumentierte) Schnittstellen der
Integration. Sie werden bei jedem Setup mit :func:`check_compatibility` geprüft; passt die
installierte Version nicht, startet die Integration mit einer klaren Fehlermeldung statt mit
undefiniertem Verhalten.
"""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from typing import Any

_LOGGER = logging.getLogger(__name__)

HIK_MODULE_PREFIX = "custom_components.hikconnect"


class HikCompatibilityError(Exception):
    """Die installierte Hik-Connect-Kamera bietet nicht die erwarteten Schnittstellen."""


def check_compatibility(camera: Any) -> None:
    """Prüft, ob ``camera`` die benötigten Schnittstellen der Hik-Connect-Integration hat."""
    problems: list[str] = []
    module = type(camera).__module__
    if not module.startswith(HIK_MODULE_PREFIX):
        problems.append(f"Entität stammt nicht aus der Hik-Connect-Integration ({module})")
    stream_source = getattr(camera, "stream_source", None)
    if not inspect.iscoroutinefunction(stream_source):
        problems.append("stream_source() ist keine Coroutine")
    talk = getattr(camera, "talk", None)
    if not callable(talk):
        problems.append("talk() fehlt")
    else:
        try:
            positional = [
                p
                for p in inspect.signature(talk).parameters.values()
                if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)
            ]
            if len(positional) < 2:
                problems.append("talk() erwartet nicht (codec, audio)")
        except (TypeError, ValueError):
            problems.append("Signatur von talk() nicht lesbar")
        if inspect.iscoroutinefunction(talk):
            problems.append("talk() ist eine Coroutine (erwartet: synchron)")
    if not isinstance(getattr(camera, "audio_listeners", None), set):
        problems.append("audio_listeners ist kein set")
    if not isinstance(getattr(camera, "supports_talk", None), bool):
        problems.append("supports_talk fehlt")
    if problems:
        raise HikCompatibilityError("; ".join(problems))


class HikCameraAdapter:
    """Kapselt alle Zugriffe auf die Hik-Connect-Kamera an einer Stelle."""

    def __init__(self, camera: Any) -> None:
        check_compatibility(camera)
        self._camera = camera

    @property
    def entity_id(self) -> str:
        return str(self._camera.entity_id)

    @property
    def supports_talk(self) -> bool:
        return bool(self._camera.supports_talk)

    async def async_stream_source(self) -> str | None:
        """Lokale RTSP-URL (enthält ein Token, nie loggen)."""
        return await self._camera.stream_source()  # type: ignore[no-any-return]

    def talk(self, audio: bytes) -> None:
        """Ein 20-ms-PCMU-Block zur Türstation. Startet/hält die Hik-Connect-Sprechsitzung."""
        self._camera.talk("PCMU", audio)

    def add_audio_listener(self, listener: Callable[[bytes], None]) -> None:
        self._camera.audio_listeners.add(listener)

    def remove_audio_listener(self, listener: Callable[[bytes], None]) -> None:
        self._camera.audio_listeners.discard(listener)
