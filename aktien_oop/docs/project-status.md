# Projektstatus `aktien_oop`

Fix- und Testnachweis vom 12. Oktober 2026 auf Repository-Basis `59b2eb3`.
Die Aussage zur Seed-Migration wurde am 3. Dezember 2026 anhand des lokalen
M190-Quellstands ergänzt.

## Einordnung

`aktien_oop` ist das Fachsystem für Aktienstrategie, Backtest, Runner und
Portfoliozustand. Das separate Projekt `automation-agents` nutzt diese
Funktionalität und orchestriert darauf den BT/RUN-Ablauf. Die Systemgrenze und
die belegten Verträge sind in [architecture.md](architecture.md) festgehalten.

## Dokumentierter Fix-Stand vom 12. Oktober 2026

Der dokumentierte Fix-Stand behebt zusammenhängende Fehler an Konfiguration und
Portfolio-Snapshots:

- `Config.from_cli()` übernimmt `include_cash` und `cash_yield_annual` aus dem
  Abschnitt `[regime]` und reicht beide Werte in die Runner-Konfiguration weiter.
- Der Backtest schreibt auch für eine leere Zielauswahl einen Positions-Snapshot
  mit stabilem CSV-Schema (`as_of`, `ticker`, `weight`, `score`, `rank`, `sector`).
- `PortfolioStore.save_positions()` behandelt einen Stichtag als vollständigen
  Snapshot: erneutes Speichern ersetzt für dieses `as_of` alle alten Positionen,
  statt nur übereinstimmende Ticker zu aktualisieren.
- Ein ausdrücklich leerer Snapshot entfernt über `snapshot_as_of` die bisherigen
  Positionen dieses Stichtags. Ältere und neuere Stichtage bleiben erhalten.
- Der additive Index `portfolio_snapshots.csv` hält jeden ausdrücklich
  gespeicherten Stichtag fest, ohne das Schema von `portfolio_positions.csv` zu
  verändern. `load_positions_snapshot_before()` unterscheidet dadurch fehlende,
  leere und nicht leere Snapshots; `load_positions_before()` liefert für einen
  bekannten leeren Snapshot ein leeres DataFrame statt auf ältere Positionen
  zurückzufallen.
- Der Runner behandelt nur einen fehlenden Snapshot als First Run. Ein bekannter
  leerer Snapshot ist der autoritative Zustand „flat“.

Diese Semantik ist für `automation-agents` relevant, weil dessen Vergleiche,
Seed-Logik und Reports die Konfigurationswerte sowie Backtest- und Runner-Artefakte
von `aktien_oop` lesen.

## Reproduzierbare Testumgebung

Das verbindliche Setup mit Python 3.11, `.venv311`, Synchronisierung der
Entwicklungsabhängigkeiten und Testaufruf steht in [AGENTS.md](../../AGENTS.md#aktien_oop).

Die fokussierten Regressionstests liegen insbesondere in
`test_config_cash.py`, `test_backtest_empty_positions.py` und
`test_store_positions.py`. Der vollständige Stand wird mit der gesamten Suite
unter `aktien_oop/tests` geprüft.

Der Testlauf vom 12. Oktober 2026 ergab mit Python 3.11.9 und synchronisierten
Entwicklungsabhängigkeiten `34 passed`. Dabei traten
zwei bekannte NumPy-`RuntimeWarning`s im Test des leeren Backtest-Snapshots auf;
sie führten nicht zu Testfehlern.

## Noch offene Architekturarbeit

Die Kopplung zu `automation-agents` ist real und wird derzeit über CLI,
Konfigurationen, Dateien und teilweise direkte Python-Imports getragen. Sie ist
noch nicht als versionierte öffentliche API gekapselt. Außerdem ist die dortige
Zielregel „Agenten koordinieren, Side Effects liegen in Infrastructure“ noch
nicht überall technisch erzwungen. Beides ist bei späteren Refactorings als
Kompatibilitäts- beziehungsweise Architekturrisiko zu behandeln; dieser
Dokumentationsstand nimmt keine entsprechende Produktionsänderung vorweg.

## Lokaler Implementierungsstand der Seed-Migration

Im lokalen M190-Stand von `automation-agents` (`581ec6d7f7db`) verwendet der
[Seed-Adapter](../../../automation-agents/app/infrastructure/storage/portfolio_store_previous_state_seeder.py)
`PortfolioStore.load_positions_snapshot_before()`. Bei einem fehlenden
Snapshot bleibt der Runner-Zustand unverändert. Ein explizit leerer Snapshot
wird als Flat-Zustand geschrieben. Ein nicht leerer Snapshot ersetzt den
Zustand des betreffenden Stichtags. Die
[Regressionstests](../../../automation-agents/tests/unit/infrastructure/storage/test_portfolio_store_previous_state_seeder.py)
decken diese Fälle ab. Die Prüfung für diesen Eintrag beschränkte sich auf
Quellcode und Testdefinitionen. Integrationsabschluss und Freigabe bleiben
separat nachzuweisen.

## M2.16 · Synthetische Strategievalidierung, Stufe A

[`compare_stage_a`](../strategy_research.py) vergleicht im Speicher die
Festgewichtssemantik aus `Backtester.run.mark_through` mit der Gewichtsdrift des
M1.80-Kerns. Eingaben sind ein expliziter `PortfolioState` am Startschluss, die
letzte XNYS-Sitzung, ein Beobachtungszeitpunkt und eingefrorene `RebalancePlan`-Objekte.
Beide Modelle bewerten den Altbestand durch den D6-Ausführungsschluss. HOLD
belässt die Gewichte beziehungsweise Modellmengen. SELL wechselt in Cash.
Gebühren, Slippage und Cashzins sind null.

`SyntheticDataset` ordnet stabile Instrument-IDs kanonischen Modell-Tickern zu.
Für jede erwartete XNYS-Sitzung liefert `SyntheticClose` die Ereignisabdeckung,
die gemeinsame Verfügbarkeit der Schlusskurse und die Preise der benötigten
Instrumente in USD je `model_unit`. Ausschließlich explizit ereignisfreie
Sitzungen werden unterstützt. Bei `pending` kann derselbe unveränderte Plan mit
späterem Beobachtungszeitpunkt erneut ausgewertet werden. Fehlende Pflichtkurse
einer verfügbaren Sitzung blockieren auch bei einem späteren offenen Termin.
`pending` und `blocked` liefern Diagnosen ohne NAV-Reihe. Doppelte
Ausführungstermine werden vor der Buchung abgewiesen. Jeder Aufruf beginnt beim
expliziten Startzustand.

Ergebnisse sind als `strategy_research`, Stufe `A` und
`binding_eligible=false` gekennzeichnet. Die synthetische Qualifikation gilt
für das bereitgestellte Fenster. Der
[analytische Referenztest](../tests/test_strategy_research.py) verifiziert bei
Start-NAV 100 die Pfade `100 → 105 → 110,25` und `100 → 105 → 110,00`
mit absoluter Toleranz `1e-10` und relativer Toleranz `0`.

Verifikation mit Python 3.11.9 und isolierten Testausgaben im temporären
Verzeichnis. Alle 14 Stufe-A-Fälle und die vollständige AiAgents-Suite mit
48 Fällen bestanden. Die gezielten AO-M1-Vertragstests ergaben 146 bestandene
Fälle. Der optionale Fall mit externen M1.80-Referenzdateien wurde übersprungen.

## M2.17 · Synthetische Strategievalidierung, Stufe B

[`run_stage_b`](../strategy_research.py) nutzt dieselben synthetischen
Kurs- und Ereignisprüfungen wie Stufe A. Der Aufruf erhält einen expliziten
Startzustand, die Vorlaufhistorie, `CalcParams` und die effektiven D1-Werte des
Profils. `^GSPC` dient bei aktivem Regimefilter als eigene synthetische
Referenzreihe. Die Core-Auswahl erhält ausschließlich bis zum D6-Signalzeitpunkt
verfügbare Kurse, bewertete Signalgewichte einschließlich Cash und gehaltene
Titel. Der endgültige Zielvorschlag bleibt bis zur Ausführung eingefroren.

Am D6-Ausführungsschluss bewertet M1.80 den Altbestand, berechnet den D4-Turnover
einschließlich Cash und belastet Gebühren und Slippage einmalig. Die Buchung
liefert den fortgeschriebenen Zustand. Standardmäßig gelten die Gebühren und
Slippage aus `CalcParams` bei Cashzins null. Ein explizites `ModelCosts`
überschreibt diese Werte, etwa für den Nullkostenvergleich. Der Forschungslauf
beginnt bei jedem Aufruf mit dem expliziten Startzustand. `pending` und `blocked` enthalten keine
NAV-Reihe und keinen Endzustand. Das Ergebnis ist `strategy_research`, Stufe
`B`, mit `binding_eligible=false`.

Der [Core-Integrationsfall](../tests/test_strategy_research_stage_b.py) belegt
bei Friction `0,125` für Titel A ein Kandidatengewicht von 50 %, ein Signal- und
Zielgewicht von 43,75 % und ein Vorhandelsgewicht von 68,75 %. Bei Vorhandels-NAV
6 ergeben sich 25 % D4-Turnover, Gebühr 0,00150, Slippage 0,00075 und Netto-NAV
5,99775. Der Nullkostenvergleich hält für den Bewertungseffekt die Entscheidungen
konstant und vergleicht für den Strategieeffekt zwei Ziele im Driftmodell. Ein
separater Lauf mit Kosten misst die Kostenwirkung bei derselben Zielentscheidung.

## M2 · Abschluss der Strategie- und Risikoqualifikation

M2.18 bis M2.20 qualifizierten Daten, Stage B und die Profile explorativ
an historischen Marktphasen. Einzelheiten stehen in
[M2.19c](m219c-study.md) und [M2.20](m220-qualification.md). Das
unabhängige R3-Ergebnisreview von M2.20.2 endete einschließlich aller
Nachbesserungen mit APPROVE.

- `balanced_v2` bleibt wegen seiner verbindlichen Anzahlgrenzen bevorzugter
  Produktkandidat.
- Die V1-Profile bleiben Forschungsreferenzen, ohne wirtschaftliche Rangfolge.
- E3 bis E5 gelten unverändert. Weitere historische Untersuchungen sind
  zurückgestellt.
- Die operative BT/RUN-Integration von V2 wird in M3 geplant (siehe
  [Übergabe an M3](m220-qualification.md#übergabe-an-m3)).
- Alle Ergebnisse sind `strategy_research` mit `binding_eligible=false`. Es gibt
  keine Freigabe für reale Anlageentscheidungen oder automatischen Handel.

Regressionsreferenz für den Abschluss: 946 bestandene Tests (AiAgents 260,
`automation-agents` 686) mit Python 3.11.9 und isolierten Testausgaben.
M2 ist fachlich abgenommen. Die Git-Integration erfordert eine gesonderte
menschliche Freigabe.

Das langfristige wirtschaftliche Projektziel ist eine Überrendite gegenüber
einer passiven Indexanlage nach Handelskosten bei vertretbarem Risiko. Es ist
bislang nicht nachgewiesen. M2 ist kein wirtschaftlicher Eignungsnachweis. Die
vorgemerkte wirtschaftliche Qualifikation (siehe
[M2.20.3](m220-qualification.md#m2203--entscheidungen-und-abnahme-von-m2))
bleibt Voraussetzung für die Freigabe zur realen Nutzung. M3 kann unabhängig
davon als Prototyp entwickelt werden.
