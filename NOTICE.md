# Verwendete Open-Source-Projekte

Diese Integration enthält keinen Code der folgenden Projekte, verwendet sie aber zur Laufzeit
bzw. orientiert sich an ihren öffentlichen Schnittstellen:

| Projekt | Lizenz | Verwendung |
|---|---|---|
| [home-assistant-hikconnect](https://github.com/tomasbedrich/home-assistant-hikconnect) (Tomas Bedrich) | MIT | Wird **unverändert** vorausgesetzt (Version 3.5.2). Zugriff nur zur Laufzeit auf die Kamera-Entität. |
| [HAP-python](https://github.com/ikalchev/HAP-python) | Apache-2.0 | HomeKit-Accessory-Protocol, Kamera-Basisklasse, Talkback-Empfang (SRTP). |
| [pylibsrtp](https://github.com/aiortc/pylibsrtp) | BSD-3-Clause | SRTP/SRTCP (über HAP-python). |
| homekit-audio-proxy | Apache-2.0 | Von Home Assistants HomeKit-Integration mitgelieferter Opus-Zeitstempel-Proxy. |
| [Home Assistant](https://github.com/home-assistant/core) | Apache-2.0 | Plattform. Die Auflösungstabelle und die Grundform der ffmpeg-Ausgabe orientieren sich an der HomeKit-Integration von Home Assistant. |
| [FFmpeg](https://ffmpeg.org) | LGPL/GPL | Als externes Programm (von Home Assistant bereitgestellt), nicht gelinkt. |
