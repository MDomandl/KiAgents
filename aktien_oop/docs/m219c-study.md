# M2.19c.1 – Festlegung der explorativen Marktphasenvalidierung

Diese Festlegung erfolgt vor den acht neuen Läufen. Sie erlaubt weder die Ausführung
neuer Sequenzen noch eine produktive Verwendung. Alle Ergebnisse bleiben
`purpose=strategy_research`, `binding_eligible=false`. Vier gezielt ausgewählte
Marktphasen erlauben keinen langfristigen Rentabilitätsnachweis.

## D1 und D2 – feste Stichprobe und Zeitgrenzen

Die Auswahl wurde vorab fachlich festgelegt und allein mit adjustiertem SPY aus
dem lokalen, gegen das Inventar geprüften Sharadar-Fondsarchiv vom 17.12.2026
bestätigt. Keine Optimierung, kein Ersatz bei Datenproblemen oder Abbruch.

| Jahr | Charakter | Warmup ab | Startsignal | Erste Ausführung | Ende | Bewertungen | SPY | Max. Drawdown | Volatilität |
|---|---|---|---|---|---|---:|---:|---:|---:|
| 2015 | Seitwärts mit zwischenzeitlichen Verlusten | 01.10.2012 | 31.12.2014 | 02.01.2015 | 31.12.2015 | 253 | +1,25 % | −11,91 % | 15,43 % |
| 2017 | Aufwärts bei geringen Rückschlägen | 01.10.2014 | 30.12.2016 | 03.01.2017 | 29.12.2017 | 252 | +21,70 % | −2,61 % | 6,74 % |
| 2020 | Crash und Erholung | 01.10.2017 | 31.12.2019 | 02.01.2020 | 31.12.2020 | 254 | +18,37 % | −33,70 % | 33,39 % |
| 2022 | Abwärts ohne vollständige Erholung | 01.10.2019 | 31.12.2021 | 03.01.2022 | 30.12.2022 | 252 | −18,17 % | −24,50 % | 24,24 % |

Warmup ab einschließlich der ersten XNYS-Sitzung ab dem genannten Datum.
Die Tabelle bestätigt die Benchmark im Bewertungsfenster. Prüfung von Warmup,
Regime und Aktienhistorien folgt separat. M2.19b bleibt überlappende Kontrollreferenz.

Je Jahr und Profil neuer Start mit 10.000 USD Modellcash ohne Positionen.
Keine Zustandsübernahme. Jeweils dieselbe qualifizierte Datenbasis für
`balanced_v1` und `balanced_v2` mit [unveränderten Profilen](m218j-portfolio.md).
^GSPC bleibt SMA200-Regimefilter. HOLD lässt Positionen bestehen, SELL würde
in Cash wechseln und ist bei beiden Profilen regulär nicht zu erwarten.

### Zwölf Signale und Ausführungen je Jahr

XNYS-Monatsultimo Dezember des Vorjahres bis November, nächster zulässiger
Ausführungsschluss gemäß D6. Angaben als Tag.Monat für Signal / Ausführung.
Der letzte Dezember dient nach der letzten Ausführung nur der Bewertung.

| Ausführungsmonat | 2015 | 2017 | 2020 | 2022 |
|---|---|---|---|---|
| Jan | 31.12/02.01 | 30.12/03.01 | 31.12/02.01 | 31.12/03.01 |
| Feb | 30.01/02.02 | 31.01/01.02 | 31.01/03.02 | 31.01/01.02 |
| Mär | 27.02/02.03 | 28.02/01.03 | 28.02/02.03 | 28.02/01.03 |
| Apr | 31.03/01.04 | 31.03/03.04 | 31.03/01.04 | 31.03/01.04 |
| Mai | 30.04/01.05 | 28.04/01.05 | 30.04/01.05 | 29.04/02.05 |
| Jun | 29.05/01.06 | 31.05/01.06 | 29.05/01.06 | 31.05/01.06 |
| Jul | 30.06/01.07 | 30.06/03.07 | 30.06/01.07 | 30.06/01.07 |
| Aug | 31.07/03.08 | 31.07/01.08 | 31.07/03.08 | 29.07/01.08 |
| Sep | 31.08/01.09 | 31.08/01.09 | 31.08/01.09 | 31.08/01.09 |
| Okt | 30.09/01.10 | 29.09/02.10 | 30.09/01.10 | 30.09/03.10 |
| Nov | 30.10/02.11 | 31.10/01.11 | 30.10/02.11 | 31.10/01.11 |
| Dez | 30.11/01.12 | 30.11/01.12 | 30.11/01.12 | 30.11/01.12 |

**2020 ausschließlich rückblickend auswerten.** Das SPY-Hoch vor dem maximalen
Drawdown am 19.02. und sein Tief am 23.03. begrenzen drei Renditeintervalle
mit gemeinsamem Grenzschluss. SPY erreichte bis zum Hoch +5,12 %, danach
−33,70 % und ab Tief bis Jahresende +69,85 %. Das Hoch wurde am 10.08.
wieder erreicht. Beide Strategien erhalten für die Auswertung dieselben Grenzen.
Keine Signale, Ausschlüsse, Neustarts oder Zustandsänderungen aus diesen Informationen.

## D3 und D4 – Kennzahlen

- Täglicher Netto-NAV nach M1.80 einschließlich Kosten. Anfangsschluss zählt
  als Bewertung ohne Tagesrendite. Einfache Renditen aus aufeinanderfolgenden
  Schlusswerten. Gesamtrendite = Endwert / Startwert − 1. Annualisierung mit
  Exponent 365,25 / tatsächlich verstrichene Kalendertage auf den Wertquotienten.
- Größter Verlust relativ zum laufenden Hoch, negativ ausgewiesen. Erstes
  maximales Tief, letztes zugehöriges Hoch. Erholung in Sitzungen ab Tief bis
  zum ersten Wiedererreichen des Hochs. Fehlende Erholung bleibt offen.
- Stichprobenstandardabweichung der Tagesrenditen × √252. Sharpe bei Nullzins
  = arithmetisches Tagesmittel / tägliche Stichprobenstandardabweichung × √252.
  Bei Nullstreuung keine Sharpe, bei weniger als zwei Renditen auch keine Volatilität.
- SPY adjustiert, Buy-and-Hold ohne Kosten ab Startsignal. Ergänzend ab
  erstem vorgesehenen Ausführungsschluss, auch bei HOLD. Primärer Abstand
  = Modellrendite minus SPY ab Signal. Quoten im JSON als Dezimalzahlen,
  Differenzen für die Darstellung mit 100 multiplizieren und in Prozentpunkten berichten.
- Voller D4 inkl. Cash, zusätzlich ohne erste tatsächliche Investition. Gebühren
  10 bp und Slippage 5 bp je D4, Gesamtkosten in USD und relativ zum Startkapital.
- Tägliche Schlussgewichte einschließlich Starttag nach eventueller Buchung.
  Mittlere und maximale Zahl positiver Aktienpositionen, maximale Titelzahl
  und maximales Kapitalgewicht je normalisiertem Sektor über alle Tage und
  Sektoren, mittlerer Cash- und Investitionsanteil. Keine Gleichsetzung
  gedrifteter Sektorgewichte mit den v2-Zielgrenzen.
- Größte absolute Einzelabweichung inkl. Cash am Signal vom letzten Ziel
  (anfangs Cash, HOLD setzt kein neues Ziel). Zu-, Abgänge und fortgeführte
  Titel je Buchung gegenüber Signalbestand aufsummiert, einschließlich HOLD.
  PROCEED, HOLD und SELL einzeln zählen.

## D5 und D6 – Evidenz und Abbruch

Die [B/2-Regeln](m219b-annual-sequence.md) gelten mit neuen, separat
qualifizierten Nachweisen. Keine Übernahme alter Einzelfreigaben.
Mitgliedschaft, verfügbare Kurse, Identität und Kapitalmaßnahmen bleiben
Voraussetzungen. Historische Sektoren und Revisionen sind nicht vollständig
Point-in-Time bestätigt. Ungeklärte gehaltene Ereignisse und wirksame
Indexaustritte bleiben Abbruchgründe. Keine Zwangsliquidation.

Jede Kombination aus Jahr und Profil bleibt im Ergebnisregister, auch bei
fehlender Datenfreigabe. Technischen Status vor wirtschaftlichen Kennzahlen berichten.

| Status | Auswertung |
|---|---|
| COMPLETE | Geprüfte vollständige Stage-B-Reihe, zwölf gebuchte Ereignisse und vollständiger SPY-Vergleich |
| BLOCKED_DATA | Fehlende Datenfreigabe oder gesperrtes/offenes Ergebnis ohne Signal, Diagnose erhalten |
| ABORTED | Gesperrtes/offenes Ergebnis mit mindestens einem erzeugten Signal, gebuchte Ereignisse separat zählen |
| FAILED_VALIDATION | Fehlgeschlagene Kontrolle, keine wirtschaftliche Freigabe |

Stage B liefert bei Abbruch keine tägliche NAV-Reihe. Für den Teilvergleich
ist daher ein separat geprüfter lückenloser Verlauf bis zur letzten gültigen
Bewertung erforderlich. Ohne Nachweis bleibt der Vergleich offen.
`common_prefix` vergleicht nur die gemeinsame Anfangsstrecke von v1, v2 und
SPY, ohne Annualisierung. Kein Füllen, Hochrechnen oder Kürzen vollständiger
Einzelergebnisse. Abbrüche bleiben sichtbar.

## M2.19c.2 – Sequenzvertrag für die vier Studienjahre

`historical_research.study_window` liefert den gemeinsamen XNYS-Kalender
für Builder, Stage B und Auswertung. Der nominelle Warmup-Beginn bleibt
der 1. Oktober. Für 2020 beginnt die tatsächliche Historie am Montag,
02.10.2017. Für Paket und `history_start` gilt jeweils `window.first_session`.

Der Builder `aktien_oop.tools.build_sp500_sequence` akzeptiert neben den
bisherigen Modi separat `--study-year 2015|2017|2020|2022`. Er rekonstruiert
den ersten Signalbestand vom 30. September des Vorjahres aus und prüft
alle Quartalsstände bis zum letzten Bewertungstag. Die Größe ergibt sich
aus den Beständen und Änderungen. Der Kurspool enthält auch vorübergehende
und nach dem letzten Signal aufgenommene Mitglieder. Ab dem ersten Signal
gelten die Änderungen jeweils ab ihrem Wirksamkeitstag, auch im Dezember.

Für `M2.19c/B/2` braucht jedes Jahr einen geprüften `StudyPin` mit Dataset-ID
und SHA-256 von `sequence.json` und `spins.json`. In `STUDY_PINS` müssen
Jahr und Dataset-ID jeweils eindeutig sein. Der Builder gibt beim ersten Aufbau der
Nachweise die drei Werte aus und stoppt ohne passenden Eintrag vor der
Ablage. Erst mit eingetragenem Nachweis prüft er das Paket und legt es
lokal als `M2.19c-sp500-<Jahr>-v1` ab. Vorhandene Dateien müssen bytegleich
sein. Ein Aufrufer kann die Prüfsummen nicht als Parameter vorgeben.

`sequence_dataset(path, study_year=...)` bindet beide Nachweise an dasselbe
Paket. Vorbereitung und Signalplan verlangen den festen Zeitraum, 10.000 USD
Cash ohne Anteile und zwölf monatliche Termine. Stage A und Offline-BT/RUN
bleiben gesperrt. Abspaltungen im Warmup bleiben ungeklärt. Danach muss jedes
Mutterwert-Datum-Paar im Einzelnachweis als freigegeben oder gesperrt
erscheinen. Keine Übernahme der Sonderfälle von M2.19b. Nicht unterstützte
Rollen können bereits den Paketaufbau blockieren. M2.18i.1 und M2.19b
behalten ihre bisherigen IDs, Nachweise und Aufrufe.

Bei `blocked` und `pending` muss die Ereignisfolge lückenlos am ersten
Plantermin beginnen. Nur das letzte Ereignis darf offen sein. Die Auswertung
zählt ausschließlich gebuchte Ereignisse und prüft eine mitgelieferte
`booked`-Angabe dagegen. Liegt bei vorhandenen Signalen ein Diagnosedatum vor,
müssen Signale und Buchungen den vor diesem Tag fälligen Terminen entsprechen.
Eine vorhandene Tagesreihe oder ein widersprüchlicher Nachweis führt zu
`FAILED_VALIDATION`. Teilperioden-NAVs bleiben M2.19c.4 vorbehalten.

## M2.19c.3 – Datenprüfung vor den Strategieläufen

Quelle ist das über SHA-256 gebundene Inventar vom 17.12.2026 mit sieben
Archiven. Die drei technisch qualifizierten Pakete benötigen vor einem Lauf
noch unabhängiges R3-Review und menschliche Freigabe. Die vollständigen
IDs und beide SHA-256 stehen in `historical_research.STUDY_PINS`, in der
Reihenfolge Dataset, `sequence.json`, `spins.json`.

| Jahr | Datenstatus | Pool | Sitzungen inkl. Warmup | Mitglieder Start → Ende | Zugänge / Abgänge nach Start | Spätere Anfänge / Enden | Ereigniszeilen |
|---|---|---:|---:|---|---|---|---:|
| 2015 | BLOCKED_DATA | 531 | 818 | 502 → 504 | 29 / 27 | 18 / 17 | 6.345 |
| 2017 | technisch qualifiziert | 533 | 819 | 505 → 505 | 28 / 28 | 12 / 14 | 6.528 |
| 2020 | technisch qualifiziert | 521 | 819 | 505 → 505 | 16 / 16 | 10 / 5 | 6.183 |
| 2022 | technisch qualifiziert | 520 | 820 | 505 → 503 | 15 / 17 | 4 / 10 | 5.972 |

| Jahr | Bewertungstage | Ereignissperren je Signal | Danach < 260 Kurse | Datenkandidaten je Signal | Abspaltungen ab Start, freigegeben / gesperrt |
|---|---:|---|---|---|---|
| 2017 | 252 | 23–28 | 2–4 | 473–480 | 2 / 12 |
| 2020 | 254 | 11–17 | 2–5 | 485–490 | 1 / 6 |
| 2022 | 252 | 13–19 | 1–2 | 483–491 | 0 / 4 |

Die Bereiche sind Minima und Maxima aus zwölf Signalen je Jahr vor
Scoring und Auswahl. Freigegeben sind nach erneuter B/2-Einzelprüfung
VAR (2017, Eröffnung), CTXS (2017, Schluss) und AIV (2020, Eröffnung).
Nur implizite Wiederanlage in der adjustierten Mutterreihe, ohne zusätzliche
Stücke, Cash oder Ereigniskosten. Keine Aussage über tatsächlich gehaltene
Titel oder erreichte Strategieergebnisse.

**2015 bleibt für beide Profile gesperrt.** Bei 103 Übergängen scheitert
`check_return` mit unveränderter Toleranz. Die Adjustierungsprüfung betrifft
WINMQ (93) und BCR (1), die Splitprüfung AAPL (5) und GOOGL (4).
WINMQ ist noch bis zum Austritt am 07.04.2015 relevant. Keine Fehlerkorrektur,
kein vorgezogener Ausschluss und kein Ersatzjahr. Die folgenden Prüfsummen
identifizieren nur den verworfenen Entwurf. Keine Freischaltung, keine
Paketablage und keine Renditeauswertung.

| Entwurf 2015 | SHA-256 |
|---|---|
| Dataset | `3523e9bb1444f88722dcecf752f6f16f9936b93a572c3a3c90e07659ac08de7a` |
| sequence.json | `a4035dc5fb41ac1180ae24a83ef232a7cb94e770858c11fd1667ce21d4222d1f` |
| spins.json | `c4be616ef66ce24e85c5de287a8653288c6b2a6fb77e478231ebc0bd29c75934` |

### Zeitgrenzen und Rollen

- Die Originalbestände tragen das **Kalenderquartalsende**. Die Änderungen
  am 30.09.2016 sind bereits im Anker enthalten. Auch der 31.12.2016 und
  30.09.2017 sind Samstagstermine. Die Jahresendbestände vom 31.12.2017
  und 31.12.2022 bestätigen nachträglich die letzte Sitzung am 29. bzw.
  30. Dezember. Dezember 2017 hat keine Änderungen, Dezember 2022 zwei
  Wechsel. Die Bestätigung liefert keine Kandidaten, Termine oder Kurse.
  Fehlender oder abweichender Bestand und nachgelagerte Änderungen sperren
  die Prüfung. Zusätzlicher Abgleich ab Juni des Vorjahres.
- USD, eindeutige permanente Identitäten, Aliasfolgen, Sektorfeld und
  lückenlose XNYS-Abdeckung zwischen belegtem Anfang und Ende geprüft.
  SPY adjustiert und ^GSPC mit Anbieter-Schlusskurs vollständig. Am ersten
  Kurs gibt es keine Rendite gegen einen früheren Kurs im Paket. Die dort
  oder vor Erstnotiz liegenden Dividenden und Splits erzeugen keinen
  Zahlungsanspruch im Modell. Historische Revisionen und Sektoren bleiben
  Point-in-Time unbestätigt.
- `study_roles` bindet exakt 91 / 84 / 30 / 47 Zeilen in Jahresreihenfolge
  zusätzlich über `STUDY_ROLE_HASHES`. Dazu gehören externe Aliasnotierungen,
  erste Kurse, gespiegelte Vorgängerbeziehungen sowie Delistings und
  Übernahmeverweise am Historienende. Auch die doppelten unbenannten
  NLSN-Verweise bleiben im Quellenhash. Keine Fortschreibung eines
  Vorgängers als Nachfolger, keine Abfindung und kein Verkauf.
- Ab dem letzten Kurs eines terminierten Titels gilt die bestehende
  Ereignissperre, auch wenn der Indexaustritt später erfolgt. BCR endet
  am 28.12.2017 und gehört noch zum Jahresendbestand. Bei LVLT geht der
  Austritt dem Historienende voraus. Ein betroffener Bestand oder ein
  ausstehendes positives Ziel stoppt am ersten wirksamen Sperrgrund.
- Abspaltungen werden pro Mutter und Datum gezählt. Warmup-Fälle bleiben
  ungeklärt. Fehlende Zuteilung (EXC), fehlender Ausschüttungsbetrag
  (u. a. GE), Mehrfachabspaltungen (HLT, RTX), Begleitereignisse und
  abweichende Kursbasis erhalten keine Freigabe. Bekannte Beträge dienen
  nur dem Faktorabgleich. Für gesperrte Eltern gilt ab Ereignistag die
  Kandidatensperre bzw. bei Bestand der Abbruch. Keine rückwirkende
  Änderung. Unbekannte Rollen bleiben Fehler.

### Reproduktion ohne Strategie

```powershell
.venv311/Scripts/python.exe -B -m aktien_oop.tools.build_sp500_sequence ../market-data/sharadar --study-year 2017
```

Entsprechend für 2020 und 2022 wiederholen. Bei 2015 ist der erwartete
Ausgang ein Fehler mit `BLOCKED_DATA` nach Ausgabe der Entwurfsprüfsummen.
Die beiden Profilplätze 2015 bleiben im späteren Register sichtbar.

## M2.19c.4 – Explorative Ergebnisse vor unabhängigem Review

Sechs freigegebene Läufe und sechs frische Wiederholungen mit bytegleichen
Ergebnisdateien je Paar. Die beiden Plätze 2015 wurden nicht ausgeführt.
Je Profil und Jahr 10.000 USD Modellcash. D4 inklusive Erstanlage, Kosten
in USD. Die Abbruchzeilen zeigen ausschließlich Buchungen bis zum jeweiligen
Stopp. P/H/S zählt gebuchte PROCEED/HOLD/SELL.

| Jahr | Profil | Status | P/H/S | D4 | Kosten | Netto | SPY ab Signal | Max. Drawdown |
|---|---|---|---|---:|---:|---:|---:|---:|
| 2015 | balanced_v1 | BLOCKED_DATA | – | – | – | – | – | – |
| 2015 | balanced_v2 | BLOCKED_DATA | – | – | – | – | – | – |
| 2017 | balanced_v1 | ABORTED | 12/0/0 | 428,75 % | 68,10 | – | – | – |
| 2017 | balanced_v2 | ABORTED | 8/0/0 | 449,16 % | 69,74 | – | – | – |
| 2020 | balanced_v1 | COMPLETE | 9/3/0 | 405,39 % | 59,72 | +10,87 % | +18,37 % | −39,23 % |
| 2020 | balanced_v2 | COMPLETE | 9/3/0 | 550,35 % | 81,21 | +8,75 % | +18,37 % | −37,94 % |
| 2022 | balanced_v1 | COMPLETE | 4/8/0 | 263,81 % | 37,38 | −12,09 % | −18,17 % | −19,49 % |
| 2022 | balanced_v2 | COMPLETE | 4/8/0 | 322,22 % | 46,29 | −4,78 % | −18,17 % | −18,07 % |

**Abbrüche und Evidenz (R-2, O-A).** 2017 greift zweimal
`UNRESOLVED_HELD_RESEARCH_EVENT` bei Übernahme und Historienende.
BCR (v1) stoppt am 28.12. trotz fortbestehender Mitgliedschaft. WFM (v2)
stoppt am 28.08. vor dem Indexaustritt am 29.08. Kein eigenständiger
Abbruch durch Indexaustritt. Keine Liquidation oder Bewertung am Sperrtag.
Auch ohne Ereignisse verlangt die Auswertung bei gemeldetem Diagnosedatum
eine zulässige Sitzung und eine bis dahin konsistente Signal- und Buchungszahl.
Beide übernommenen Titel kamen erst nach Ankündigung der Übernahme in den
Bestand (BCR ab Signal 31.05., WFM ab Signal 31.07.). Das deutet auf ein
mögliches strukturelles Risiko hin, dass das Momentum-Modell dealgebundene
Titel auswählt. Zwei Fälle belegen keinen statistisch nachgewiesenen
systematischen Effekt.

Stage B bleibt unverändert. Aus gebuchten Ereignissen separat rekonstruierte
NAVs wurden mit M1.80 und direkter Mengen-, Cash- und Kostenrechnung bis
27.12. bzw. 25.08. geprüft. Die lokalen Nachweise binden Dataset-ID, Vertrag,
Profil, Start-NAV, Quelldigests und SHA-256. Nach unabhängiger R3-Nachweisprüfung
(APPROVE) ergibt sich vom 30.12.2016 bis 25.08.2017 über 165 Bewertungen ein gemeinsamer
Teilvergleich von +10,31 % / +11,90 % / +10,42 % (v1 / v2 / SPY).
Keine Annualisierung. Ausdrücklich nur ein Teilperiodenvergleich, keine
Aussage zum Gesamtjahr. Die Übernahmeprämie von WFM liegt nicht im Fenster.

**Auswahlverzerrung (O-G).** Ungeklärte Abspaltungen im Warmup sperren
bereits vor der Rangbildung je Signal 21–23 Mitglieder 2017, elf 2020 und
13 im Jahr 2022. Solche Unternehmen fehlen auch nach Ende des Scorefensters.
Das kann Sektormix, Querschnittsränge und Keeper verändern. Beide Profile
teilen die Sperre, SPY bildet weiterhin den breiten Markt ab. Richtung und
Größe des Effekts sind unbekannt. Historische Sektoren und Revisionen bleiben
unbestätigt.

**Einordnung.** HOLD beließ die Bestände in allen 22 Fällen ohne Kosten
im Markt. 2020 verloren beide Profile im Crash mehr als SPY, 2022 verloren
sie im Gesamtjahr weniger. v2 hielt die Zielgrenzen 9/2 bei allen 21
PROCEED-Entscheidungen ein. v1 erreichte bis zu 35 Positionen und acht je
Sektor. v2 gewährleistet Anzahlgrenzen, aber keine harten Kapitalgewichts-
oder Kostengrenzen; 2022 lag sein maximales Sektorgewicht über v1. v2 hatte
in beiden vollständigen Jahren höheren Turnover und höhere Kosten.
Zwei vollständige Jahre erlauben keine belastbare Profilrangfolge. Lokales
Register und Review-Anleitung unter `artifacts/m219c4/`, außerhalb von Git.

## Lokale Prüfung und R3-Review

Aus AiAgents mit Python 3.11, ohne Strategieausführung oder Schreibzugriffe auf Nachweise:

```powershell
.venv311/Scripts/python.exe -B -m aktien_oop.tools.check_research_metrics
```

Der Prüfer benötigt das lokale Sharadar-Verzeichnis, das Jahrespaket und die
bestehenden Nachweise unter `artifacts/m219b` und `artifacts/m219b2`.
Er prüft die gespeicherten Dateien gegen ihre lokalen SHA256SUMS, die Paket-ID
und das Fondsarchiv gegen das gepinnte Inventar. Lokale Prüfsummenlisten
setzen eine vertrauenswürdige Ablage voraus. Keine Rohdaten in Git übernehmen.

Prüfschwerpunkte für Claude sind Kalender und D6, Zähler und Nenner der
Kennzahlen, identische Benchmarkgrenzen, Abbruchschutz und die ausschließlich
nachträgliche Segmentierung. Gegen B/2 gelten absolut 1e−8 Toleranz in der
jeweiligen Referenzeinheit (USD, D4-Quote oder Prozentwert), Stückzahlen
der Ereignisse und Maxima exakt. B/1 muss zweimal am 03.08.2021 nach zehn
Buchungen abbrechen. Die Auswertung erwartet bereits geprüfte Stage-B-Nachweise.
Sie ersetzt weder Datenfreigabe noch unabhängige Buchungsprüfung oder frische
Wiederholung in M2.19c.4.
