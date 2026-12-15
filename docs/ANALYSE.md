# Fehleranalyse und Architektur

Stand der untersuchten Quellen: Hik-Connect-Integration **3.5.2** (Tag `3.5.2`), HAP-python **5.2.0**
(Tag `v5.2.0`, Vergleich mit `v6.0.1`), pylibsrtp **1.1.0**, Home Assistant **2026.12.2**
(Wheel, Komponenten `homekit`, `camera`, `ffmpeg`, `network`, `zeroconf`).

## 1. Schnittstellen der Hik-Connect-Integration (aus `camera.py`, `rtsp.py`)

| Schnittstelle | Verhalten (im Quelltext belegt) | Nutzung hier |
|---|---|---|
| `stream_source()` | Coroutine, liefert `rtsp://127.0.0.1:<port>/<pfad>?auth=<token>`. Nur Video (H.264/H.265). | Videoquelle für ffmpeg |
| `talk(codec, audio)` | Synchron. `codec` `"PCMU"`/`"PCMA"`, Pakete zu 160 Byte (20 ms). Das erste Paket startet eine Sprechsitzung; 3 s ohne Audio beenden sie; Warteschlange 10 Pakete, mehr wird verworfen; nach Fehler 5 s Pause. | Mikrofon zur Türstation |
| `audio_listeners` | `set` von Callbacks, bekommt PCMU-Audio **nur während einer Sprechsitzung**. | Ton der Türstation |
| `supports_talk` | `True` bei `support_talk == 1` (Voll-Duplex). | Sprechen-Button ja/nein |
| `event.*_ring` | `RingEvent` (Geräteklasse Doorbell), feuert bei „ringing“ (Push oder Poll). | Klingel |

Wichtige Folgen:

* `talk()` ruft vor dem Sprechen `_end_ringing()` auf: Ist die Station gerade am Klingeln, wird der Anruf
  **beantwortet und aufgelegt**, weil die Station nur im Ruhezustand ein Sprechen annimmt. Das passiert
  ausschließlich, wenn `talk()` aufgerufen wird. Deshalb ruft diese Integration `talk()` nie beim bloßen
  Öffnen der Live-Ansicht auf (siehe Sprach-Gate unten).
* Es gibt **keinen Geräteton ohne Sprechsitzung**. Ton der Türstation ist in Apple Home deshalb erst hörbar,
  nachdem eine Sprechsitzung läuft (also nach dem ersten Sprechen). Das ist eine Eigenschaft der
  Hik-Connect-Integration/des Cloud-Protokolls, die nicht verändert werden darf.
* `talk`, `audio_listeners`, `supports_talk` sind interne, undokumentierte Mitglieder. `hik.py` prüft sie bei
  jedem Start (`check_compatibility`) und verweigert mit klarer Meldung den Start, wenn eine andere
  Hik-Connect-Version sie ändert.

## 2. Die SRTP-Fehler: `authentication failure` bei `camera_talkback.py:214`

**Nachgewiesen:**

1. HAP-python 5.2.0 reicht in `TalkbackReceiver._run` *jedes* UDP-Paket an `unprotect()` (SRTP). In
   v6.0.0 wurde durch Commit `e150ca7` („Fix SRTCP packet handling in talkback receiver“, #587) eine
   Verzweigung `192 <= data[1] <= 223 -> unprotect_rtcp()` ergänzt.
2. Apple sendet auf dem Audio-Port per RTCP-Multiplexing alle ~5 s einen verschlüsselten SRTCP-Sender-Report.
   Ein SRTCP-Paket besteht `unprotect()` (SRTP) zwangsläufig nicht.
3. Reproduktion (`tests/test_accessory_e2e.py`, echtes pyhap 5.2.0 + pylibsrtp 1.1.0): Ein gültig
   verschlüsselter SRTCP-Report erzeugt exakt die Meldung aus Ihrem Log
   (`Failed to process incoming talkback audio packet … pylibsrtp.Error: authentication failure`,
   `camera_talkback.py` Zeile 214), **während gleichzeitig alle Sprachpakete korrekt entschlüsselt und bis zur
   Türstation weitergeleitet werden**.
4. Ihr Log zeigt die Fehler im exakten 5,0-s-Takt (23:59:57, 00:00:02, 00:00:07 …) – das passt zu RTCP und
   nicht zu Sprachpaketen (die kämen alle 20 ms).

**Folgerung:** Die SRTP-Fehlermeldungen sind ein harmloses Log-Artefakt von HAP-python < 6 und **nicht die Ursache**
dafür, dass die Stimme nicht ankam. Schlüssel, Richtung und Sitzung sind korrekt (derselbe Master-Key
+ Salt wird in beide Richtungen verwendet; pyhap übernimmt ihn aus `SetupEndpoints`). Die Authentifizierung wird
nicht umgangen: `compat.py` stuft nur diese eine, bekannte Meldung bei HAP-python < 6 auf DEBUG herab; die Pakete
werden weiterhin verworfen.

**Nicht belegt (Vermutung):** Warum in Ihrer experimentellen Integration keine Stimme ankam. Plausible, in
dieser Integration vermiedene Ursachen: (a) HomeKit sendet **Opus** (16/24 kHz), die Türstation erwartet G.711 –
ohne Dekodierung und Resampling kommt nur Rauschen/Stille an; (b) Pakete wurden ohne Pacing in Bursts an die
Hik-Connect-Warteschlange (10 Pakete) gegeben und verworfen; (c) mehrere Sitzungen sprachen gleichzeitig.
Ob das bei Ihnen die Ursache war, lässt sich ohne den Code der alten Integration nicht beweisen.

## 3. „Ton kommt abgehackt an“ (Türstation → Apple)

**Nachgewiesen im Quelltext:** `homekit_audio_proxy` (Teil von Home Assistants HomeKit-Integration)
existiert, weil ffmpeg Opus-RTP *immer* mit 48-kHz-Zeitstempeln sendet (RFC 7587), HomeKit aber die
ausgehandelte Taktrate (16/24 kHz) erwartet. Home Assistants eigene Kamera leitet ffmpegs Opus deshalb über
diesen Proxy (`type_cameras.py`, `AUDIO_OUTPUT`/`AudioProxy`). Ein direkter ffmpeg-Aufruf an den Controller liefert
falsche Zeitstempel → Jitter-Puffer verwirft/dehnt Audio → abgehackter Ton. Diese Integration verwendet
denselben Proxy. **Vermutung**, dass dies Ihre Ursache war; auf Ihrer Hardware zu bestätigen.

Zusätzlich liefert die Hik-Connect-Integration Gerätetonpakete unregelmäßig. `audio_out.py` glättet sie mit einem
20-ms-Takt (Stille zwischen den Sprechphasen, begrenzter Puffer).

## 4. `TTS server ended the talk with error 1003`

**Nicht belegt.** Der Fehler stammt aus der Hik-Connect-Cloud (`hikconnect.talk`), die Bedeutung des Codes ist im
Quelltext nicht dokumentiert. Im Log trat er jeweils nach langen, ununterbrochen gesendeten Sprechströmen
(3822 Pakete ≈ 76 s) auf. Gegenmaßnahmen dieser Integration: höchstens eine Sprechsitzung, Öffnen erst bei erkannter
Sprache, Beenden 1 s nach dem letzten Mikrofonpaket, exaktes 20-ms-Pacing, begrenzte Warteschlange. Ob 1003
damit verschwindet, muss am Gerät getestet werden (siehe `FUNKTIONSTEST.md`).

## 5. Architektur

```
Apple Home ──HAP──> Vdm10Driver / Vdm10Camera (HAP-python, eigener Port, eigener QR-Code)
   Video  : ffmpeg (RTSP von stream_source() -> H.264 copy -> SRTP)                 [video.py]
   Ton ↓  : audio_listeners -> DeviceAudioPump (ffmpeg PCMU->Opus) -> AudioProxy -> SRTP [audio_out.py]
   Ton ↑  : pyhap Talkback (SRTP) -> OpusToPcmuDecoder (ffmpeg) -> TalkRouter -> camera.talk() [talk_decoder.py, talk_router.py]
   Klingel: event.*_ring Zustandswechsel -> Doorbell / ProgrammableSwitchEvent        [hub.py]
   Snapshot: camera.async_get_image()                                                  [hub.py]
```

* Eigenständiges HomeKit-Zubehör (kein Bridge-Modus): eigener Pairing-Code/QR, eigener TCP-Port.
* ffmpeg läuft als kontrollierter Unterprozess (`ffmpeg_proc.py`): kein Shell-Aufruf, SIGTERM→SIGKILL,
  Logs werden von Token/Schlüsseln bereinigt, je Live-Sitzung 3 Prozesse (Video, Ton aus, Ton ein), alle am
  Sitzungsende beendet.
* `TalkRouter`: ein Besitzer je Zeit (mehrere Apple-Geräte konkurrieren nicht), 20-ms-Takt, Rückstau ≤ 200 ms,
  Öffnen nur bei Sprache (`voice`) oder sofort (`always`), Freigabe 1 s nach dem letzten Paket.
* Opus-Dauer wird aus dem TOC-Byte berechnet (RFC 6716), RTP-Sequenz/Zeitstempel für ffmpeg werden
  lückenlos neu erzeugt (pyhap liefert nur die Nutzdaten).
* AAC-ELD wird bewusst **nicht** angeboten: Dafür bräuchte ffmpeg `libfdk_aac`, das in Home Assistants ffmpeg
  nicht enthalten ist. Opus wird von allen aktuellen Apple-Geräten unterstützt.

## 6. HomeKit Secure Video und Apple-TV-Benachrichtigungen

* **HomeKit Secure Video: nicht implementiert, nicht verifiziert.** HAP-python 5.2.0 enthält Bausteine
  (`hksv_recording`, `hds_recording`), Home Assistants HomeKit-Integration nutzt sie für Kameras mit Bewegungsmelder.
  Es braucht einen Home Hub (Apple TV/HomePod), iCloud+, fMP4-Aufnahmen mit Vorpuffer und einen Bewegungsmelder; auf
  der Türstation ist H.264-Copy bis zum Hub ungeprüft. Ohne Hardwaretest wird keine Unterstützung behauptet.
* **Benachrichtigungen auf Apple TV:** Klingelereignisse gehen über das HomeKit-Zubehör (Service *Doorbell*) an den
  Home Hub. Ob Apple TV/HomePod den Hub-Weg nutzen und Benachrichtigungen anzeigen, hängt von Apple ab und ist
  im `FUNKTIONSTEST.md` als Hardwaretest aufgeführt – nicht automatisiert verifizierbar.
