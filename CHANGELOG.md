# Änderungen

## 1.1.0
* Tests hinzugefügt (65), gegen echte Bibliotheken und die unveränderte Hik-Connect-Integration 3.5.2.
* Ton der Türstation: ffmpeg-Anlaufzeit von ~2 s auf ~0,06 s verringert.
* Behoben: verlorenes Video-Ende während des Starts (Zombie-Sitzung).
* Behoben: Talkback-Empfänger (Thread, UDP-Port) wurde bei selbst beendeten Sitzungen und beim Entladen nicht freigegeben; Beenden blockiert den Event-Loop nicht mehr.
* Kopplungscode wird für neu eingerichtete Einträge gespeichert (HAP-python persistiert ihn nicht).
* Der SRTCP-Log-Filter versteckt echte, häufige SRTP-Fehler nicht mehr.

## 1.0.0
* Erste Fassung.
