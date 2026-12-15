"""VDM10 HomeKit: native Apple-Home-Videotürklingel auf Basis der Hik-Connect-Integration.

Die originale Hik-Connect-Integration (Tomas Bedrich) bleibt unverändert und für die gesamte
Kommunikation mit der Türstation zuständig. Diese Integration übersetzt nur zwischen ihr und
Apple Home (HomeKit Accessory Protocol über HAP-python).
"""

from __future__ import annotations

import hmac
import logging

from aiohttp import web

from homeassistant.components.http import KEY_HASS, HomeAssistantView
from homeassistant.config_entries import ConfigEntry
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import Event, HomeAssistant
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers.typing import ConfigType

from .compat import install_srtcp_log_filter, remove_srtcp_log_filter
from .const import DOMAIN, QR_URL, STORAGE_DIR
from .hub import Vdm10Hub, remove_file

_LOGGER = logging.getLogger(__name__)

type Vdm10ConfigEntry = ConfigEntry[Vdm10Hub]

_VIEW_REGISTERED = f"{DOMAIN}_view_registered"
_ACTIVE_ENTRIES = f"{DOMAIN}_active_entries"


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    if not hass.data.get(_VIEW_REGISTERED):
        hass.http.register_view(Vdm10PairingQRView)
        hass.data[_VIEW_REGISTERED] = True
    return True


async def async_setup_entry(hass: HomeAssistant, entry: Vdm10ConfigEntry) -> bool:
    hub = Vdm10Hub(hass, entry)
    try:
        await hub.async_start()
    except ConfigEntryNotReady:
        await hub.async_stop()
        raise
    except Exception:
        _LOGGER.exception("Start der HomeKit-Videotürklingel fehlgeschlagen")
        await hub.async_stop()
        raise ConfigEntryNotReady("Start der HomeKit-Videotürklingel fehlgeschlagen") from None

    entry.runtime_data = hub
    active = hass.data.setdefault(_ACTIVE_ENTRIES, set())
    if not active:
        install_srtcp_log_filter()
    active.add(entry.entry_id)

    async def _stop(_event: Event) -> None:
        await hub.async_stop()

    entry.async_on_unload(hass.bus.async_listen_once(EVENT_HOMEASSISTANT_STOP, _stop))
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: Vdm10ConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: Vdm10ConfigEntry) -> bool:
    await entry.runtime_data.async_stop()
    active = hass.data.get(_ACTIVE_ENTRIES, set())
    active.discard(entry.entry_id)
    if not active:
        remove_srtcp_log_filter()
    return True


async def async_remove_entry(hass: HomeAssistant, entry: Vdm10ConfigEntry) -> None:
    """Beim Löschen des Eintrags auch die Kopplungsdaten entfernen."""
    path = hass.config.path(STORAGE_DIR, f"{DOMAIN}.{entry.entry_id}.state")
    await hass.async_add_executor_job(remove_file, path)


class Vdm10PairingQRView(HomeAssistantView):
    """QR-Code der Kopplung, nur mit dem geheimen Teil der URL abrufbar."""

    url = QR_URL
    name = f"api:{DOMAIN}:pairingqr"
    requires_auth = False

    async def get(self, request: web.Request) -> web.Response:
        entry_id, _, secret = request.query_string.partition("-")
        hass = request.app[KEY_HASS]
        entry = hass.config_entries.async_get_entry(entry_id) if entry_id else None
        hub: Vdm10Hub | None = getattr(entry, "runtime_data", None)
        if (
            hub is None
            or not secret
            or hub.pairing_qr is None
            or hub.pairing_qr_secret is None
            or not hmac.compare_digest(secret, hub.pairing_qr_secret)
        ):
            raise web.HTTPUnauthorized
        return web.Response(body=hub.pairing_qr, content_type="image/svg+xml")
