# Tests

```bash
python -m venv .venv && . .venv/bin/activate
pip install -r requirements_test.txt
# Optional (Verträge zur Original-Integration): Checkout von Tag 3.5.2
git clone --branch 3.5.2 --depth 1 https://github.com/tomasbedrich/home-assistant-hikconnect /tmp/hik
HIKCONNECT_SRC=/tmp/hik pytest
```

Benötigt `ffmpeg` mit `libopus` und `libx264`. Ohne `HIKCONNECT_SRC` werden die Tests gegen die echte
Hik-Connect-Kamera übersprungen, alle anderen laufen. Die Tests ändern weder Hik-Connect noch installierte Bibliotheken.

| Datei | Prüft |
|---|---|
| `test_audio_util.py` | µ-law-Tabelle, Opus-Dauer (TOC), RTP-Kopf |
| `test_talk_router.py` | Gate, Pacing, Rückstau, Besitz bei mehreren Geräten |
| `test_talk_decoder.py` | Opus → PCMU mit echtem ffmpeg, Bursts, Neustart, Latenz |
| `test_srtp_talkback.py` | SRTP/SRTCP mit echtem HAP-python/pylibsrtp, keine Umgehung der Authentifizierung |
| `test_accessory_e2e.py` | Live-Sitzung Ende-zu-Ende mit simuliertem Controller |
| `test_hik_compat.py` | Schnittstellen der unveränderten Hik-Connect-Kamera 3.5.2 |
| `test_hass_integration.py` | Setup/Reload/Unload, Dialog, Klingel, Kopplungs-QR in einem Home Assistant |
