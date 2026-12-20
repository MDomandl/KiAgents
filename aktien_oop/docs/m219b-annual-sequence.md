# M2.19b – Jahresfolge in Stage B (Verträge B/1 und B/2)

Gilt ergänzend zu [M2.18i](m218i-historical-sequence.md). Abbruchregeln, Offline-Sperre
(`PACKAGE_SEQUENCE_STAGE_B_ONLY`) und Modellbuchhaltung sind unverändert.
Nur Forschung, `binding_eligible = false`.

## Paket und Ablage

Das Paket `M2.19b-sp500-2020-10-2021-10-v1` liegt lokal im Datenverzeichnis
(`..\market-data\sharadar`, nicht in Git). Neben den Paketdateien liegen dort:

| Datei | Bindung | Inhalt |
|---|---|---|
| `sequence.json` | `YEAR_HASH` | Mitgliedschaft, Ereignisse, ungeklärte Abspaltungen (`spins`) und Historienenden (`ends`) |
| `spins.json` | `SPIN_HASH` | Abspaltungsnachweis für B/2, abgeleitet aus lizenzierten Sharadar-Daten |

Beide Dateien bleiben lokal und werden nie in Git aufgenommen.
Ein Hashwechsel erfordert einen neuen Vertrag. Die Datei darf nicht stillschweigend ersetzt werden.

## Reproduzierbare Erzeugung

Aus dem AiAgents-Root mit Python 3.11 und den Archiven unter `raw/2026-12-17` ausführen:

```powershell
.venv311\Scripts\python.exe -B -m aktien_oop.tools.build_sp500_sequence ..\market-data\sharadar --annual
.venv311\Scripts\python.exe -B -m aktien_oop.tools.qualify_sp500_spins ..\market-data\sharadar
```

`qualify_sp500_spins` prüft zuerst das Inventar, alle Archive, das Paket und `sequence.json`.
Dann erzeugt es `spins.json` und schreibt die Datei nur, wenn ihr SHA-256 `SPIN_HASH` entspricht.
Eine vorhandene Datei muss bytegleich sein. Es gibt weder einen Strategielauf noch einen Paketumbau.

## Vertragsunterscheidung

| Merkmal | B/1 | B/2 |
|---|---|---|
| Aufruf | `sequence_dataset(path, annual=True)` | `sequence_dataset(path, annual=True, spin_proof_dir=path)` |
| `contract_version` | `M2.19b/B/1` | `M2.19b/B/2` |
| `adjustment_review.event_kinds` | `dividend`, `split` | `dividend`, `split`, `spinoff` |
| `adjustment_review.spins_sha256` | fehlt | `SPIN_HASH` |
| Abspaltungen ab 30.10.2020 | alle ungeklärt | nur die freigegebenen Paare geklärt |

Die Dataset-ID ist in beiden Fällen `YEAR_ID`. `year_review(spins)` liefert das Review.
`spinoff` ist ausschließlich zulässig, wenn alle drei Bedingungen erfüllt sind:
B/2-Review, Jahresdatensatz und Nachweisverzeichnis.
Ein B/1-Review mit Nachweis scheitert mit `INVALID_RESEARCH_SEQUENCE`.
Ein B/2-Review ohne Nachweis scheitert mit `UNSUPPORTED_RESEARCH_EVENT`.
Ein ungültiger Nachweis scheitert mit `PACKAGE_FILE_MISSING`, `PACKAGE_HASH_MISMATCH`
oder `INVALID_RESEARCH_SPIN_PROOF`.

## Qualifizierte Abspaltungen in B/2

Freigegeben wird nur, wenn Anteil × Kurs des Kindes (Eröffnung oder Schluss am Ereignistag)
um höchstens 0,0005 USD je Mutteraktie vom Anbieterwert `spinoffdividend` abweicht.
Das muss für genau einen der beiden Kurse gelten.
Weitere Bedingungen sind eindeutige USD-Identitäten (Permaticker),
gespiegelte Zuordnung und keine zusätzliche Ausschüttung. Die Adjustierung muss `check_return` bestehen.
Die Toleranz entspricht der halben letzten Kursstelle bei Anteilen ≤ 1.
Sie prüft die Konsistenz des Anbieters, nicht die wirtschaftliche Angemessenheit.

| Mutterwert | Kind | Ereignis | Ergebnis | Bewertungsbasis |
|---|---|---|---|---|
| AIV | AIRC | 15.12.2020 | freigegeben | Eröffnung |
| BBWI (vorher LB) | VSCO, heute VSXY | 03.08.2021 | freigegeben | Eröffnung |
| IP | SLVM | 01.10.2021 | freigegeben | Schluss |
| DTE | DTM | 01.07.2021 | gesperrt | keine eindeutige Bewertung |
| MRK | OGN | 03.06.2021 | gesperrt | keine eindeutige Bewertung |
| PFE | VTRS | 17.11.2020 | gesperrt | keine eindeutige Bewertung |
| FTI | THNPY | 16.02.2021 | gesperrt | Kindnachweis fehlt |

Abspaltungen der Warmup-Phase und gesperrte Ereignisse bleiben wirksam ungeklärt.
Ihre Mutterwerte bleiben ab dem Ereignistag ausgeschlossen.
Ein gehaltener gesperrter Mutterwert führt zum Abbruch.
Eine pauschale Freigabe weiterer Abspaltungen gibt es nicht.
Jede weitere Freigabe braucht einen neuen Nachweis mit neuem Hash und einen neuen Vertrag.

## Bewertungskonventionen und Modellannahmen

- **Keine einheitliche Konvention:** Sharadar bewertet das Kind je Ereignis unterschiedlich,
  bei AIV und BBWI mit der Eröffnung, bei IP mit dem Schluss.
  `spins.json` hält die Konvention je Ereignis fest, sie wird nicht vereinheitlicht.
- **Implizite Wiederanlage:** Der adjustierte Schlusskurs des Mutterwerts enthält den Kindwert so,
  als würde er am Ereignistag zum Bewertungskurs in den Mutterwert reinvestiert.
  Es gibt weder eine Kindposition noch Cash, Gebühren oder Slippage für das Ereignis.
  So wird der Ertrag genau einmal erfasst.
- **Keine Ereigniskosten:** Die Wiederanlage verursacht keine Transaktionskosten.
  Die regulären Rebalancings bleiben unverändert.
- **Wirtschaftliche Abweichung:** Das Modell entspricht nicht dem separaten Halten des Kindes.
  Konvention: Positionsrendite im Modell minus Positionsrendite bei separatem Halten von Mutter
  und Kind, jeweils seit dem letzten Schluss vor dem Ereignistag, in Prozentpunkten.
  Ein negativer Wert bedeutet, dass das Modell unter dem separaten Halten liegt.
  Bei BBWI beträgt die Abweichung −4,27 pp am 03.08.2021,
  −8,14 pp bis 01.09.2021 und −0,05 pp bis 29.10.2021.
  Bei AIV beträgt sie am Ex-Tag −4,85 pp, weil auf Eröffnungsbasis bewertet wird.
  AIV und IP wurden in keiner geprüften Variante gehalten. Die Freigabe wirkt erst ab dem Ereignistag
  und verändert frühere Auswahlentscheidungen nicht.
- **Sensitivität:** Bewertet wird nur der Ereignistag vor Handel, mit derselben Konvention
  (Modell minus separates Halten): balanced_v1 −8,34 USD, balanced_v2 −58,75 USD.
  Daraus folgt weder eine Fehlergrenze noch eine alternative Portfoliorendite.
- **Offene Punkte:** Historische Revisionsstände und Sektorzuordnungen sind nicht Point-in-Time bestätigt.
  Spätere Ticker-Aliase (VSCO → VSXY) dienen nur der Identifikation.
