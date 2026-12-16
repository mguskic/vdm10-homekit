# Funktionstest an der physischen Türstation (Apple Home)

Diese Punkte lassen sich **nicht automatisch** prüfen und müssen an Ihrer VDM10 getestet werden. Während des Tests
`custom_components.vdm10_homekit: debug` aktivieren (siehe `INSTALLATION.md`).

| # | Test | Erwartung | Bei Fehler |
|---|---|---|---|
| 1 | Kopplung per QR-Code | Zubehör „VDM10 Türklingel“ erscheint, Benachrichtigung verschwindet | Port/mDNS prüfen; Log `HomeKit-Videotürklingel … läuft auf Port` |
| 2 | Live-Ansicht öffnen (iPhone) | Bild nach wenigen Sekunden. **Keine** Sprechsitzung wird geöffnet (Log: kein `Sprechsitzung wird geöffnet`) | Videomodus `transcode` probieren |
| 3 | Live-Ansicht öffnen, während jemand klingelt | Der Anruf wird **nicht** beantwortet oder beendet | Meldung mit Log an den Entwickler |
| 4 | Mikrofon-Taste (Sprechen) antippen und sprechen | Log `Sprechsitzung wird geöffnet`, Stimme an der Türstation hörbar | Schwelle senken oder Modus `always` |
| 5 | Besucher antwortet | Stimme der Türstation in Apple Home hörbar, nicht abgehackt | Log `Audio-Ausgabe beendet (… verworfen …)` mitschicken |
| 6 | 2 Minuten am Stück sprechen | Kein `error 1003`. Falls doch: Zeitpunkt, Dauer und `Sprechsitzung beendet`-Zeile merken | siehe `ANALYSE.md` Abschnitt 4 |
| 7 | iPhone **und** iPad gleichzeitig live, beide sprechen | Nur ein Gerät wird gehört (Log `dropped_other_session`), keine zweite Hik-Sprechsitzung | – |
| 8 | Klingeln | Benachrichtigung auf iPhone/Apple Watch; Taste wird als Klingel gemeldet | `Klingel-Ereignis` in den Optionen gesetzt? Zustand von `event.…_ring` ändert sich beim Klingeln? |
| 9 | Benachrichtigung auf Apple TV/HomePod (Home Hub) | Bildschirm-Banner am Apple TV (Einstellung in Home-App: Kamera → Benachrichtigungen) | Von Apple abhängig, nicht verifiziert |
| 10 | Snapshot (Kachel in Home-App) | Standbild; frisch höchstens einmal je 60 s (Hik-Connect-Begrenzung) | – |
| 11 | WLAN/Internet der Station unterbrechen und wiederherstellen | Live-Ansicht danach wieder startbar, ohne Neustart von Home Assistant | Log senden |
| 12 | Integration neu laden | Keine hängenden ffmpeg-Prozesse (`ps aux \| grep ffmpeg`), Kopplung bleibt | – |
| 13 | Live-Ansicht öffnen, Besucher spricht (Sprechsitzung läuft) | Ton der Türstation innerhalb ca. 1 s hörbar (die Ton-Anlaufzeit liegt im Test bei 0,06 s) | Log `Audio-Ausgabe beendet` mitschicken |
| 14 | Zubehör vor der Kopplung: HA neu starten, **dann** den QR-Code scannen | Der zuvor angezeigte Code bleibt gültig (nur für neu eingerichtete Einträge) | Eintrag neu anlegen |

Mitschicken bei Problemen: Log-Auszug (Debug) vom Test, Uhrzeit, iOS-Version, welches Gerät gesprochen hat.