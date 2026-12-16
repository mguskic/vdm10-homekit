"""Home-Assistant-seitiger Betrieb des HomeKit-Zubehörs: Treiber, Kopplung, Klingel, Aufräumen."""

from __future__ import annotations

import io
import logging
import os
import secrets
from typing import Any

import pyqrcode
from homekit_audio_proxy import AudioProxy
from pyhap.accessory_driver import AccessoryDriver
from pyhap.loader import get_loader
from pyhap.util import callback as pyhap_callback

from homeassistant.components import camera as camera_component
from homeassistant.components import network, persistent_notification, zeroconf
from homeassistant.components.camera.helper import get_camera_from_entity_id
from homeassistant.components.ffmpeg import get_ffmpeg_manager
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.core import Event, EventStateChangedData, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import instance_id
from homeassistant.helpers.event import async_track_state_change_event

from .accessory import CameraBackend, Vdm10Camera
from .const import (
    CONF_CAMERA_ENTITY,
    CONF_DOORBELL_ENTITY,
    CONF_MAX_FPS,
    CONF_MAX_HEIGHT,
    CONF_MAX_WIDTH,
    CONF_NAME,
    CONF_PIN,
    CONF_PORT,
    CONF_STREAM_ADDRESS,
    CONF_TALK_GATE,
    CONF_TALK_THRESHOLD,
    CONF_VIDEO_MODE,
    DEFAULT_MAX_FPS,
    DEFAULT_MAX_HEIGHT,
    DEFAULT_MAX_WIDTH,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DEFAULT_TALK_GATE,
    DEFAULT_TALK_THRESHOLD,
    DEFAULT_VIDEO_MODE,
    DOMAIN,
    QR_URL,
    STORAGE_DIR,
)
from .hik import HikCameraAdapter, HikCompatibilityError

_LOGGER = logging.getLogger(__name__)

_HAS_IPV6 = hasattr(__import__("socket"), "AF_INET6")
_BIND = ["0.0.0.0", "::"] if _HAS_IPV6 else ["0.0.0.0"]


class Vdm10Driver(AccessoryDriver):  # type: ignore[misc]
    """AccessoryDriver, der die Kopplungsmeldung in Home Assistant steuert."""

    def __init__(self, hub: Vdm10Hub, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._hub = hub

    @pyhap_callback  # type: ignore[untyped-decorator]
    def pair(self, client_username_bytes: bytes, client_public: Any, client_permissions: Any) -> bool:
        success = super().pair(client_username_bytes, client_public, client_permissions)
        if success:
            self._hub.async_dismiss_setup_message()
        return bool(success)

    @pyhap_callback  # type: ignore[untyped-decorator]
    def unpair(self, client_uuid: Any) -> None:
        super().unpair(client_uuid)
        if not self.state.paired:
            self._hub.async_show_setup_message()


class Vdm10Hub:
    """Besitzt Treiber und Kamera-Zubehör eines Config Entries."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry) -> None:
        self.hass = hass
        self.entry = entry
        self.driver: Vdm10Driver | None = None
        self.accessory: Vdm10Camera | None = None
        self.pairing_qr: bytes | None = None
        self.pairing_qr_secret: str | None = None
        self._unsub_doorbell: Any = None
        self._started = False

    @property
    def _conf(self) -> dict[str, Any]:
        return {**self.entry.data, **self.entry.options}

    @property
    def persist_path(self) -> str:
        return self.hass.config.path(STORAGE_DIR, f"{DOMAIN}.{self.entry.entry_id}.state")

    # --- Start ----------------------------------------------------------------------------
    async def async_start(self) -> None:
        conf = self._conf
        hik = self._resolve_hik_camera(conf[CONF_CAMERA_ENTITY])
        ffmpeg_binary = get_ffmpeg_manager(self.hass).binary

        announce = await network.async_get_announce_addresses(self.hass)
        stream_address = conf.get(CONF_STREAM_ADDRESS) or next(
            (ip for ip in announce if ":" not in ip), None
        )
        if not stream_address:
            raise ConfigEntryNotReady("Keine IPv4-Adresse für den HomeKit-Stream gefunden")

        backend = CameraBackend(
            hik=hik,
            ffmpeg_binary=ffmpeg_binary,
            snapshot=self._async_snapshot,
            audio_proxy_factory=AudioProxy,
            video_mode=conf.get(CONF_VIDEO_MODE, DEFAULT_VIDEO_MODE),
            talk_gate=conf.get(CONF_TALK_GATE, DEFAULT_TALK_GATE),
            talk_threshold=float(conf.get(CONF_TALK_THRESHOLD, DEFAULT_TALK_THRESHOLD)),
            max_width=int(conf.get(CONF_MAX_WIDTH, DEFAULT_MAX_WIDTH)),
            max_height=int(conf.get(CONF_MAX_HEIGHT, DEFAULT_MAX_HEIGHT)),
            max_fps=int(conf.get(CONF_MAX_FPS, DEFAULT_MAX_FPS)),
            stream_address=stream_address,
        )
        zc = await zeroconf.async_get_async_instance(self.hass)
        uuid = await instance_id.async_get(self.hass)
        name = str(conf.get(CONF_NAME, DEFAULT_NAME))
        loaded = await self.hass.async_add_executor_job(
            self._setup_driver, backend, name, int(conf.get(CONF_PORT, DEFAULT_PORT)), announce, zc, uuid,
            conf.get(CONF_PIN),
        )  # fmt: skip
        assert self.driver is not None
        await self.driver.async_start()
        self._started = True
        if not loaded:
            # Erster Start: Kopplungsdaten (Pincode, MAC) sofort sichern
            await self.hass.async_add_executor_job(self.driver.persist)

        if doorbell := conf.get(CONF_DOORBELL_ENTITY):
            self._unsub_doorbell = async_track_state_change_event(
                self.hass, [doorbell], self._async_doorbell_changed
            )
        if not self.driver.state.paired:
            self.async_show_setup_message()
        _LOGGER.info("HomeKit-Videotürklingel '%s' läuft auf Port %s", name, self.driver.state.port)

    def _setup_driver(
        self,
        backend: CameraBackend,
        name: str,
        port: int,
        announce: list[str],
        zc: Any,
        uuid: str,
        pincode: str | None,
    ) -> bool:
        """Läuft im Executor (liest Ressourcen und die Zustandsdatei von der Platte)."""
        persist = self.persist_path
        os.makedirs(os.path.dirname(persist), exist_ok=True)
        driver = Vdm10Driver(
            self,
            loop=self.hass.loop,
            address=_BIND,
            port=port,
            persist_file=persist,
            # HAP-python persistiert den Pincode nicht: stabil aus dem Config Entry, sonst ungültiger QR nach Neustart
            pincode=pincode.encode() if pincode else None,
            advertised_address=announce,
            async_zeroconf_instance=zc,
            zeroconf_server=f"{uuid}-vdm10.local.",
            loader=get_loader(),
        )
        loaded = os.path.exists(persist)
        if loaded:
            driver.load()
        accessory = Vdm10Camera(backend, driver, name)
        driver.add_accessory(accessory)
        self.driver, self.accessory = driver, accessory
        return loaded

    def _resolve_hik_camera(self, entity_id: str) -> HikCameraAdapter:
        try:
            camera = get_camera_from_entity_id(self.hass, entity_id)
        except HomeAssistantError as err:
            raise ConfigEntryNotReady(
                f"Kamera {entity_id} der Hik-Connect-Integration ist (noch) nicht verfügbar"
            ) from err
        try:
            return HikCameraAdapter(camera)
        except HikCompatibilityError as err:
            raise ConfigEntryNotReady(
                f"{entity_id} ist nicht mit dieser Version der Hik-Connect-Integration kompatibel: {err}"
            ) from err

    async def _async_snapshot(self, width: int | None, height: int | None) -> bytes:
        assert self.accessory is not None
        entity_id = self._conf[CONF_CAMERA_ENTITY]
        image = await camera_component.async_get_image(self.hass, entity_id, width=width, height=height)
        return bytes(image.content)

    # --- Klingel ---------------------------------------------------------------------------
    @callback
    def _async_doorbell_changed(self, event: Event[EventStateChangedData]) -> None:
        """Ein event.*-Zustandswechsel der Hik-Connect-Klingel ist ein Klingeln."""
        old, new = event.data["old_state"], event.data["new_state"]
        if old is None or new is None or self.accessory is None:
            return
        if STATE_UNAVAILABLE in (old.state, new.state) or new.state == STATE_UNKNOWN:
            return
        if old.state == new.state:
            return
        self.accessory.ring()

    # --- Kopplung ----------------------------------------------------------------------------
    @callback
    def async_show_setup_message(self) -> None:
        """Pincode und QR-Code als Benachrichtigung in Home Assistant anzeigen."""
        if self.driver is None or self.accessory is None:
            return
        pin = self.driver.state.pincode.decode()
        uri = self.accessory.xhm_uri()
        buffer = io.BytesIO()
        pyqrcode.create(uri).svg(buffer, scale=5, module_color="#000", background="#FFF")
        self.pairing_qr = buffer.getvalue()
        self.pairing_qr_secret = secrets.token_hex(32)
        name = self._conf.get(CONF_NAME, DEFAULT_NAME)
        persistent_notification.async_create(
            self.hass,
            f"Zum Einrichten von **{name}** in der Home-App den QR-Code scannen oder diesen Code "
            f"eingeben:\n### {pin}\n"
            f"![QR-Code]({QR_URL}?{self.entry.entry_id}-{self.pairing_qr_secret})",
            "HomeKit-Kopplung VDM10",
            self.entry.entry_id,
        )

    @callback
    def async_dismiss_setup_message(self) -> None:
        persistent_notification.async_dismiss(self.hass, self.entry.entry_id)
        self.pairing_qr = None
        self.pairing_qr_secret = None

    # --- Ende ----------------------------------------------------------------------------------
    async def async_stop(self) -> None:
        """Beendet Klingelüberwachung, Live-Sitzungen, Treiber. Idempotent."""
        if self._unsub_doorbell is not None:
            self._unsub_doorbell()
            self._unsub_doorbell = None
        if self.accessory is not None:
            try:
                await self.accessory.async_shutdown()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Fehler beim Beenden der Live-Sitzungen")
        if self.driver is not None and self._started:
            self._started = False
            try:
                await self.driver.async_stop()
            except Exception:  # noqa: BLE001
                _LOGGER.exception("Fehler beim Beenden des HomeKit-Treibers")
        self.async_dismiss_setup_message()

    async def async_remove_data(self) -> None:
        """Entfernt die Kopplungsdaten beim Löschen des Eintrags (neues Pairing nötig)."""
        path = self.persist_path
        await self.hass.async_add_executor_job(remove_file, path)


def remove_file(path: str) -> None:
    try:
        os.remove(path)
    except FileNotFoundError:
        pass
