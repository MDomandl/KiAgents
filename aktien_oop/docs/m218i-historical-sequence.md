# M2.18i – Historische Indexmitgliedschaft in Stage B

## Lokaler Build

Aus dem AiAgents-Root mit Python 3.11 und den lokalen Sharadar-Archiven
unter `raw/2026-12-17` sowie dem geprüften M2.18h-Paket im Datenverzeichnis ausführen.

```powershell
.venv311\Scripts\python.exe -B -m aktien_oop.tools.build_sp500_sequence ..\market-data\sharadar
```

Der Builder prüft die Quellen, rekonstruiert die Mitgliedschaft ab 30.09.2020,
gleicht den Dezemberbestand mit dem Quartalsstand ab und qualifiziert das V1-Paket
`M2.18i.1-sp500-2020-10-2021-01-v1` ohne Strategielauf. Bei vorhandenem Ziel
müssen die erzeugten Dateien bytegleich sein. Das Paket bleibt lokal.

## Geltungsbereich

`historical_research.sequence_dataset` bindet das Paket an `SEQUENCE_ID`,
`SEQUENCE_REVIEW` und die separat per `SEQUENCE_HASH` geprüfte `sequence.json`.
Nur `run_stage_b` unterstützt diese feste Folge. Der gemeinsame Offline-Einstieg
von BT und RUN (`--price-package`) lehnt das Paket mit `PACKAGE_SEQUENCE_STAGE_B_ONLY` ab, unmittelbar
nachdem `load_price_package` es vollständig geladen und geprüft hat (Manifest, Hashes, Universum und alle
Kursreihen). Ausgabe- und Entscheidungsverzeichnisse werden nicht angelegt, Kursfenster für Signal, Bewertung
oder Ausführung nicht ausgewertet und keine Caches beschrieben. Erkannt wird es
über `SEQUENCE_ID` oder die Quellkennung `union only; evidence sha256:` im Manifest. Stage A verwendet den Modellstart
als Historienbeginn und scheitert deshalb am vorgeschriebenen Warmup.
Der Zeitraum umfasst 01.08.2018 bis 04.01.2021, der Start am 30.10.2020
genau 10.000 USD synthetisches Cash ohne Positionen. Signal und Ausführung sind
30.10./02.11.2020, 30.11./01.12.2020 und 31.12.2020/04.01.2021.

Nach erfolgreicher Vorbereitung führt das Ergebnis `contract_version = M2.18i.1/B/1`
und `union_size = 506`. Die Union ist der gemeinsame Aktienkurspool für alle
Termine. Je Signal gehören 505 Titel zum Index. Ab 21.12.2020 ersetzt TSLA AIV.
SPY (adjustiert) und ^GSPC (Anbieterschlusskurs) zählen separat.
Es gilt `purpose = strategy_research`, `binding_eligible = false`.
Historische Revisionsstände und Sektorzuordnungen sind nicht Point-in-Time bestätigt.

## Evidenz je Signal

| Feld in `events[].universe` | Bedeutung |
|---|---|
| `members` | Mitgliederzahl vor Ausschlüssen und Mindesthistorienprüfung |
| `membership_sha256` | SHA-256 der sortierten Mitgliederliste als JSON, beim Einlesen gegen die rekonstruierte Menge geprüft |
| `excluded_parents` | Sortierte Liste aktueller Mitglieder mit bis zum Signal wirksamer ungeklärter Abspaltung |
| `actions_sha256` | Beim Build gebildeter SHA-256 der sortierten, normalisierten Ereignistupel als JSON |
| `action_rows` | Anzahl der in diesem Ereignishash erfassten Zeilen |

Der Ereignisumfang reicht vom Warmup-Beginn bis einschließlich Signal.
Ticker oder Gegenticker muss zum Signalbestand oder zu SPY gehören.
Ereignisse zwischen Signal und Ausführung gehören nicht zu diesem Signalhash.
Zur Laufzeit werden Hash und Anzahl aus der integritätsgeprüften Evidenz übernommen.
Es erfolgt keine erneute Berechnung aus den Rohdaten. Der Hash allein belegt
weder vollständige Anbieterabdeckung noch die wirtschaftliche Bewertung der Ereignisse.

## Diagnosen und Abbruchentscheidung

| Code | Auslöser |
|---|---|
| `INVALID_RESEARCH_SEQUENCE` | Verletzung der sequenzspezifischen Vorgaben für Paket, Review, Zeitfenster, Cash-Start oder Signal-/Ausführungsfolge. Dazu zählt der Stage-A-Zugriff auf das gültige Paket. |
| `RESEARCH_MEMBERSHIP_MISMATCH` | Rekonstruierte Mitgliedschaft weicht am Signal vom hinterlegten Hash ab |
| `RESEARCH_MEMBERSHIP_EXIT` | Erforderlicher Titel gehört am Prüfungstag nicht mehr zum Index |
| `UNRESOLVED_HELD_RESEARCH_EVENT` | Erforderlicher Titel ist von einer wirksamen ungeklärten Abspaltung betroffen |

Vorgelagerte Prüfungen behalten ihre eigenen Diagnosen, etwa
`UNKNOWN_RESEARCH_EVENT_COVERAGE` bei fehlender Abdeckung durch das Review.
Eine veränderte Belegdatei scheitert bereits mit `PACKAGE_HASH_MISMATCH`.
Die inhaltliche Mitgliedschaftsprüfung greift erst nach erfolgreicher Integritätsprüfung.

Gehaltene Titel werden täglich vor Bewertung und Buchung geprüft, auch bei HOLD.
Am Ausführungstag umfasst die Prüfung zusätzlich positive Aktienziele.
Bei wirksamem Indexaustritt oder ungeklärter Kapitalmaßnahme einer Position
bricht der Lauf kontrolliert ab. Eine automatische Zwangsliquidation würde
eine zusätzliche Handelsregel und einen Ausführungspreis voraussetzen.
Es gibt weder eine solche Liquidation noch ein stilles Entfernen der Position.
Bei `blocked` fehlen Tagesreihe und Endzustand. Spätere Performanceauswertungen
müssen abgebrochene Läufe mit Anzahl, Zeitpunkt und Ursache ausweisen.
Ein stillschweigender Ausschluss würde die Stichprobe zugunsten der
vollständig durchlaufenen Fälle verzerren.

Die Jahresfolge M2.19b mit den Verträgen B/1 und B/2 ist in [M2.19b](m219b-annual-sequence.md) beschrieben.
