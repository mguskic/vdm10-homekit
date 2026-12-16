# Installation (Home Assistant OS 18.4, Core 2026.12.2)

## Voraussetzungen

* Hik-Connect-Integration **3.5.2** läuft und `camera.aussen_outdoor_station` zeigt Bild; Sprechen in Home Assistant funktioniert.
  Diese Integration ändert sie **nicht**.
* Home Assistant bringt `ffmpeg`, `network`, `zeroconf`, `camera` mit. Die Python-Pakete (`HAP-python`, `pylibsrtp`,
  `homekit-audio-proxy`, `PyQRCode`, `base36`) werden beim ersten Start automatisch installiert bzw. sind durch die
  eingebaute HomeKit-Integration bereits vorhanden.
* ffmpeg von Home Assistant muss den Opus-Encoder (`libopus`) enthalten. Prüfen: Terminal/SSH-Add-on →
  `ffmpeg -encoders | grep opus`.
* Das Home-Assistant-Gerät und die Apple-Geräte liegen im selben Netz (mDNS/Bonjour muss durchkommen; VLANs brauchen einen mDNS-Reflektor).
* Freier TCP-Port (Standard `51827`). Er darf nicht von der HomeKit-Bridge von Home Assistant verwendet werden (deren Standard ist 21063).

## 1. Alte experimentelle Integration sichern und entfernen

Wenn schon eine `vdm10_homekit` existiert:

1. **Einstellungen → Geräte & Dienste:** Einen vorhandenen Eintrag der alten Integration entfernen (falls sie per YAML
   lief: Zeilen aus `configuration.yaml` entfernen).
2. **In Apple Home:** das alte Zubehör (Videotürklingel) entfernen – es hat eine andere Kopplung.
3. Per SSH/„Studio Code Server“/„Advanced SSH“ sichern (Beispiel mit Datum, außerhalb von `custom_components`):

   ```bash
   mkdir -p /config/backup_vdm10
   mv /config/custom_components/vdm10_homekit /config/backup_vdm10/vdm10_homekit_alt_$(date +%Y%m%d)
   ls /config/.storage | grep -i vdm10
   # gefundene alte Zustandsdateien mitsichern, NICHT löschen:
   mv /config/.storage/vdm10_homekit* /config/backup_vdm10/ 2>/dev/null
   ```

Die Original-Integration `custom_components/hikconnect` bleibt unangetastet.

## 2a. Installation über GitHub und HACS (empfohlen)

1. HACS → ⋮ → **Benutzerdefinierte Repositories** → URL des GitHub-Repositories, Kategorie **Integration**.
2. **VDM10 HomeKit Videotürklingel** herunterladen.
3. Home Assistant **neu starten**.

## 2b. Installation per ZIP

1. `vdm10_homekit.zip` entpacken. Es enthält `custom_components/vdm10_homekit/`.
2. Den Ordner `vdm10_homekit` nach `/config/custom_components/` kopieren (Samba, SSH oder Studio Code Server).
3. Home Assistant **neu starten**.

## 3. Einrichten

1. **Einstellungen → Geräte & Dienste → Integration hinzufügen → „VDM10 HomeKit Videotürklingel“.**
2. Name (so heißt es in Apple Home), Kamera `camera.aussen_outdoor_station`, optional das Klingel-Ereignis
   (`event.…_ring` der Hik-Connect-Integration, **ohne** Klingel-Ereignis gibt es keine Benachrichtigung) und den Port.
3. Es erscheint die Benachrichtigung **„HomeKit-Kopplung VDM10“** mit QR-Code und Code.
4. **Home-App → + → Gerät hinzufügen → QR-Code scannen** (oder „Weitere Optionen“ → Code eingeben). Die Warnung
   „Nicht zertifiziertes Zubehör“ bestätigen.
5. Sprechen-Button und Mikrofon erscheinen automatisch in der Live-Ansicht.

> **Hinweis zu Version 1.0.0:** Einträge, die mit Version 1.0.0 angelegt wurden, haben noch keinen gespeicherten Pincode. Ihr Kopplungscode ändert sich bei jedem Neustart, solange das Zubehör nicht gekoppelt ist. Gekoppeltes Zubehör ist nicht betroffen. Zum Beheben den Eintrag einmal löschen und neu anlegen (danach in Apple Home neu koppeln).

## Optionen (Einstellungen → Integration → Konfigurieren)

| Option | Bedeutung |
|---|---|
| Videomodus `copy` (Standard) | H.264 der Türstation unverändert; geringste CPU-Last. `transcode` kodiert neu (nur falls Apple Home mit `copy` kein Bild zeigt). |
| Max. Breite/Höhe/Bildrate | Obergrenze der angebotenen Auflösungen. |
| Sprechsitzung öffnen `voice` (Standard) | Die Hik-Connect-Sprechsitzung wird erst geöffnet, wenn Sprache erkannt wurde. `always`: sobald Apple Home Mikrofonpakete sendet. |
| Sprach-Schwelle | Effektivwert (16 Bit), ab dem ein 20-ms-Block als Sprache gilt (Standard 400). Zu niedrig → Rauschen öffnet die Sitzung, zu hoch → leises Sprechen wird nicht erkannt. |
| Stream-Adresse | Nur setzen, wenn die automatisch gewählte IPv4 falsch ist (mehrere Netzwerkkarten). |

## Debug-Logs

```yaml
logger:
  default: warning
  logs:
    custom_components.vdm10_homekit: debug
    pyhap.camera_talkback: debug
```

Logs enthalten weder Zugangsdaten noch Schlüssel; das RTSP-Token wird aus ffmpeg-Ausgaben entfernt.

## Deinstallation

Integration entfernen (löscht auch die Kopplungsdaten `.storage/vdm10_homekit.<id>.state`), Zubehör in Apple Home löschen, Ordner entfernen.
