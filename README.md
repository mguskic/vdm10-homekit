# VDM10 HomeKit Videotürklingel (Home Assistant)

Stellt eine Hikvision-**VDM10**-Türstation, die über die Hik-Connect-Integration von Tomas Bedrich in Home Assistant läuft,
als **native HomeKit-Videotürklingel** in Apple Home bereit:

* Kopplung per HomeKit-**QR-Code**, eigenes Zubehör (kein Bridge)
* Livebild (H.264), Snapshot, Klingelereignisse und Benachrichtigungen
* Ton von der Türstation, Mikrofon/Sprechen-Button von iPhone/iPad/Mac (Opus ↔ G.711)
* ein gemeinsamer Sprechkanal – mehrere Apple-Geräte konkurrieren nicht um die Hik-Connect-Sprechsitzung
* das bloße Öffnen der Live-Ansicht beantwortet **keinen** Anruf

Die Hik-Connect-Integration wird **nicht verändert**; diese Integration verwendet nur ihre Kamera-Entität.

> **Status (Version 1.1.0):** 65 automatisierte Tests bestehen gegen echtes HAP-python 5.2.0, pylibsrtp 1.1.0, ffmpeg und die
> unveränderte Hik-Connect-Integration 3.5.2 (Testumgebung: Home Assistant 2026.2.3, Python 3.13). **Noch nicht getestet**
> sind Home Assistant 2026.12.2 / Python 3.14, die VDM10-Hardware und echte Apple-Geräte –
> siehe [Funktionstest](docs/FUNKTIONSTEST.md).

* [Installation und Migration](docs/INSTALLATION.md)
* [Funktionstest an der Hardware](docs/FUNKTIONSTEST.md)
* [Fehleranalyse (SRTP, Ton, 1003) und Architektur](docs/ANALYSE.md)
* [Verwendete Projekte](NOTICE.md) · Lizenz MIT

## Einschränkungen

* Ton der Türstation ist nur **während einer Hik-Connect-Sprechsitzung** verfügbar (Eigenschaft der Hik-Connect-Integration).
* HomeKit Secure Video: nicht implementiert. Apple-TV-Benachrichtigungen: nicht verifiziert.
* Nur Opus (kein AAC-ELD). Nur Geräte mit Voll-Duplex-Sprechen (`support_talk == 1`, wie die VDM10) erhalten den Sprechen-Button.
* Der Snapshot unterliegt der 60-Sekunden-Begrenzung der Hik-Connect-Integration.
* Verwendet die internen Mitglieder `talk()`, `audio_listeners`, `supports_talk` der Hik-Connect-Integration 3.5.x; bei anderen Versionen startet die Integration mit klarer Fehlermeldung.

## Entwicklung

```bash
python -m venv .venv && . .venv/bin/activate
pip install "HAP-python==5.2.0" pylibsrtp homekit-audio-proxy==1.2.1 pytest pytest-asyncio imageio-ffmpeg
pytest
```
