"""Konstanten der Integration vdm10_homekit."""

from __future__ import annotations

DOMAIN = "vdm10_homekit"

# --- Konfiguration (Config Entry data / options) ---------------------------------------
CONF_CAMERA_ENTITY = "camera_entity"
CONF_DOORBELL_ENTITY = "doorbell_entity"
CONF_NAME = "name"
CONF_PIN = "pincode"  # Kopplungscode, von HAP-python nicht persistiert
CONF_PORT = "port"
CONF_VIDEO_MODE = "video_mode"
CONF_MAX_WIDTH = "max_width"
CONF_MAX_HEIGHT = "max_height"
CONF_MAX_FPS = "max_fps"
CONF_STREAM_ADDRESS = "stream_address"
CONF_TALK_GATE = "talk_gate"
CONF_TALK_THRESHOLD = "talk_threshold"

VIDEO_MODE_COPY = "copy"
VIDEO_MODE_TRANSCODE = "transcode"
VIDEO_MODES = (VIDEO_MODE_COPY, VIDEO_MODE_TRANSCODE)

# "voice": die Hik-Connect-Sprechsitzung wird erst bei erkannter Sprache geöffnet.
# "always": sobald HomeKit Mikrofonpakete sendet.
TALK_GATE_VOICE = "voice"
TALK_GATE_ALWAYS = "always"
TALK_GATES = (TALK_GATE_VOICE, TALK_GATE_ALWAYS)

DEFAULT_NAME = "VDM10 Türklingel"
DEFAULT_PORT = 51827
DEFAULT_VIDEO_MODE = VIDEO_MODE_COPY
DEFAULT_MAX_WIDTH = 1280
DEFAULT_MAX_HEIGHT = 720
DEFAULT_MAX_FPS = 15
DEFAULT_TALK_GATE = TALK_GATE_VOICE
# Effektivwert (16-Bit-Skala) ab dem ein 20-ms-Paket als Sprache gilt
DEFAULT_TALK_THRESHOLD = 400

# --- Hik-Connect-Integration (nur lesend verwendet) -----------------------------------
HIKCONNECT_DOMAIN = "hikconnect"

# --- Audio ------------------------------------------------------------------------------
DEVICE_SAMPLE_RATE = 8000  # G.711
DEVICE_CHUNK_BYTES = 160  # 20 ms G.711 bei 8 kHz, wie die Hik-Connect-Integration sie erwartet
DEVICE_CHUNK_SECONDS = 0.02
PCMU_SILENCE = 0xFF
OPUS_RTP_CLOCK = 48000  # RFC 7587
PT_OPUS_OUT = 110  # Payload-Typ, den HomeKit für die Kamera-Audioausgabe erwartet

# HomeKit-Kategorie "Video Door Bell" (HAP-Spezifikation, Tabelle 12-3)
CATEGORY_VIDEO_DOORBELL = 18

# Speicher
STORAGE_DIR = ".storage"
PERSIST_PREFIX = f"{DOMAIN}."
QR_URL = f"/api/{DOMAIN}/pairingqr"
