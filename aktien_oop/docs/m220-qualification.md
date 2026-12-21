# M2.20 – Abschließende Strategie- und Risikoqualifikation

Alle Auswertungen bleiben `purpose=strategy_research`, `binding_eligible=false`.
Keine Freigabe für reale Anlageentscheidungen oder automatischen Handel.

## M2.20.1 – Kennzahlen zur Regimesteuerung

Festgelegt vor den M2.20-Läufen. Der Vergleich von HOLD und SELL nutzt die
unveränderten Profile `balanced_v1` (HOLD), `conservative_v1` (SELL mit Cash)
und `offensive_v1` (ohne Regimefilter). Die Profile sind vorab definiert, die
Marktphasen 2017, 2020 und 2022 aber bereits bekannt. Das ist daher keine
unabhängige Holdout-Validierung. Ergebnisse aus V1 werden nicht ungeprüft
auf `balanced_v2` übertragen.

[`research_metrics.evaluate`](../tools/research_metrics.py) ergänzt
vollständige Ergebnisse um `regime`. Bestehende Kennzahlen bleiben unverändert.

- **Risk-off-Phase:** Folge aufeinanderfolgender gebuchter HOLD- oder SELL-
  Ereignisse. Beginn am Ausführungsschluss des ersten Ereignisses, Ende am
  letzten Schluss vor dem nächsten PROCEED (Wiedereinstieg) oder an der
  letzten Sitzung. Offene Phasen bleiben offen.
- **Je Phase:** Anzahl Schlusskurse, HOLD/SELL-Zähler, Wiedereinstiegstag,
  Modell- und SPY-Rendite von Beginn bis Ende, schlechtester Modellwert
  relativ zum Beginn sowie Ausstiegs- und Wiedereinstiegskosten in USD.
  Die Renditen enthalten keine Wiedereinstiegskosten. Der Beginnwert ist
  bereits um die Kosten der ersten Buchung der Phase gemindert; diese
  Ausstiegskosten fließen daher nicht in die Phasenrendite ein. Kosten
  späterer Buchungen derselben Phase, etwa eines SELL nach HOLD, mindern sie.
  `exit_costs` weist alle Ausstiegskosten der Phase aus.
- **Zusammenfassung:** Risk-off-Signale, Wiedereinstiege, offene Phase am
  Ende, Phasen mit SPY-Anstieg, Sitzungen vollständig in Cash
  (einschließlich Starttag vor der ersten Buchung) und Kostensummen.
- **SPY-Anstieg in einer Phase** ist nur ein diagnostischer Hinweis auf
  entgangene Marktpartizipation, kein alleiniger Nachweis eines Fehlsignals.
- **Validierung:** Nach einer SELL-Buchung muss das Modell vollständig in
  Cash sein, sonst `FAILED_VALIDATION`. Gewichtsbudget, SELL-Prüfung und
  `cash_sessions` verwenden ausschließlich die absolute Toleranz `1e-10`
  (`WEIGHT_TOL`, ohne relative Toleranz) und dieselbe Cash-Prüfung.

`common_prefix` vergleicht nun beliebig viele benannte Teilreihen mit SPY
als letzter Reihe. Ohne Namen gilt weiterhin das M2.19c-Paar.

Abgebrochene Läufe erhalten keine Regimekennzahlen. Abbrüche werden nicht
vorweggenommen, sondern mit ihrem tatsächlichen Status ausgewiesen.

**Nachweis.** Die gespeicherten M2.19c.4-Ergebnisse ergeben unveränderte
bisherige Kennzahlen für alle sechs Läufe. Die neuen HOLD-Phasen stimmen
mit den separat berechneten Haltephasen bis `1e-12` überein.

## M2.20.2 – Historische Qualifikation der V1-Profile

Explorativ, keine unabhängige Holdout-Validierung. Die Profile
`balanced_v1`, `conservative_v1` und `offensive_v1` liefen unverändert über
die qualifizierten Studienpakete 2017, 2020 und 2022. 2015 bleibt
`BLOCKED_DATA` (M2.19c.3). Die effektiven Parameter entstehen wie in M2.18h.4
und M2.19a aus dem unveränderten AO-Profil als temporäres Overlay auf
`backtest_config.toml`. Sie stimmen mit den Profilverträgen überein.
`conservative_v1` weicht von `balanced_v1` nur in SELL und `include_cash`
ab, `offensive_v1` nur im abgeschalteten Regimefilter. Profilwerte, die
in Stage B nicht wirken (`weight_round_step`, eigenständiges `vol_days`,
Legacy-Turnover-Feld), erhalten alle drei Profile identisch.

**Technische Belastbarkeit.** Alle neun Läufe sind in frischen Prozessen
bytegleich reproduziert. `balanced_v1` ist bytegleich mit M2.19c.4. Ein
unabhängiger Replay bestätigt alle 108 Signale und Buchungen
(max. NAV-Abweichung 5,46 × 10⁻¹² USD). Die M2.20.1-Phasen stimmen mit separat
rekonstruierten Risk-off-Blöcken überein. Bis zum ersten abweichenden
Regimesignal sind die Profile identisch. 72 Negativkontrollen der NAV-Bindung
wurden abgewiesen. Unabhängiges R3-Ergebnisreview einschließlich aller
Nachbesserungen: APPROVE. Das Nachreview bestätigte die Korrekturen und alle
40 Prüfsummen. AP2 ist fachlich abgenommen.

| Jahr | Profil | Status | P/H/S | Rendite | Vol | Sharpe | MDD | Kosten USD |
|---|---|---|---|---:|---:|---:|---:|---:|
| 2017 | alle drei | ABORTED (BCR, 28.12.) | 12/0/0 | – | – | – | – | – |
| 2020 | balanced_v1 | COMPLETE | 9/3/0 | +10,87 % | 38,55 % | 0,46 | −39,23 % | 59,72 |
| 2020 | conservative_v1 | COMPLETE | 9/0/3 | +14,89 % | 21,68 % | 0,75 | −14,94 % | 81,73 |
| 2020 | offensive_v1 | COMPLETE | 12/0/0 | +11,98 % | 36,47 % | 0,49 | −37,72 % | 67,45 |
| 2020 | SPY | – | – | +18,37 % | 33,39 % | 0,67 | −33,70 % | – |
| 2022 | balanced_v1 | COMPLETE | 4/8/0 | −12,09 % | 26,02 % | −0,37 | −19,49 % | 37,38 |
| 2022 | conservative_v1 | COMPLETE | 4/0/8 | −17,55 % | 13,05 % | −1,42 | −19,15 % | 75,67 |
| 2022 | offensive_v1 | COMPLETE | 12/0/0 | −9,52 % | 23,87 % | −0,30 | −21,83 % | 56,16 |
| 2022 | SPY | – | – | −18,17 % | 24,24 % | −0,71 | −24,50 % | – |

Täglich auf Schlusskursen, 10.000 USD Start, Sharpe ohne risikofreien Zins,
SPY ohne Kosten ab Startsignal. 2017 lagen alle Signale über der SMA200. Der
gemeinsame Teilvergleich 30.12.2016–27.12.2017 ergibt je +23,96 % gegenüber
SPY +21,91 %. 2017 enthält keine Information zur Regimesteuerung.
`balanced_v2` (M2.19c.4, nicht neu gerechnet) erreichte 2020 +8,75 % und
2022 −4,78 %. Wegen abweichender Auswahl-, Friction- und Zielregeln ist das
kein isolierter Regimevergleich.

**Regimesteuerung.** Die Risk-off-Phasen von HOLD und SELL waren identisch
terminiert: 02.03.–29.05.2020, 01.03.–31.03.2022 und 02.05.–30.11.2022.
Mit monatlichem SMA200-Signal reagierte SELL 2020 erst nach dem ersten
Kursrutsch und verringerte danach Volatilität und MDD deutlich. 2022 brachte
SELL bei 31,7 % durchschnittlichem Investitionsgrad eine geringere
Volatilität, aber eine schlechtere Rendite und einen kaum geringeren MDD.
Die Round-Trip-Kosten von SELL betrugen 27,86 USD (2020) und 51,50 USD (2022).
SPY stieg in einer von drei Phasen (03/2022). Das ist nur ein diagnostischer
Hinweis auf entgangene Marktpartizipation. Ohne Filter blieb `offensive_v1`
dauerhaft investiert, mit bis zu 42 Titeln und höherem D4. Zwei vollständige
Jahre mit gegensätzlichem Ergebnis erlauben keine Verallgemeinerung und keine
wirtschaftliche Rangfolge der Profile.

**Findings.**

- F1: `include_cash` ist in Stage B wirkungslos, weil SELL immer die volle
  Cashposition bucht. Information, keine Änderung.
- F2: Die V1-Titelzahl driftet bis 42 Titel bzw. 9 je Sektor. Das ist bekannt
  und gemäß E3 hingenommen.
- F3: 2015 und 2017 liefern keine Regimeinformation. Effektiv bleiben zwei Jahre.
- F4: Sektoren sind nicht point-in-time. Abspaltungen verursachen eine
  Auswahlverzerrung. Es gibt keinen Holdout. Verglichen wird mit SPY in USD,
  im Betrieb gilt SXR8.DE in EUR.

Lokale Nachweise unter `artifacts/m220/` mit Ergebnisbericht `RESULTS.md`,
Review-Anleitung `REVIEW.md` und `SHA256SUMS`, außerhalb von Git.

## M2.20.3 – Entscheidungen und Abnahme von M2

Menschlich beschlossen nach dem R3-Review:

- `balanced_v2` bleibt aufgrund seiner verbindlichen Anzahlgrenzen
  bevorzugter Produktkandidat. Das ist keine Aussage über eine wirtschaftliche
  Überlegenheit.
- `balanced_v1`, `conservative_v1` und `offensive_v1` bleiben
  Forschungsreferenzen. Eine wirtschaftliche Rangfolge wird nicht behauptet.
- E3: Der V1-Legacy-Vertrag bleibt unverändert. Anzahlgrenzen gelten nur bei der
  Auswahl.
- E4: Die Übernahme-Abbruchregel bleibt in der Forschung erhalten. Der Betrieb
  erhält nur manuelle Hinweise.
- E5: Kapitalgewichtsgrenzen sind zurückgestellt.
- Weitere historische Untersuchungen sind zurückgestellt.
- Die operative BT/RUN-Integration von V2 wird in M3 geplant.
- Es gibt keine Freigabe für reale Anlageentscheidungen oder automatischen Handel.

**Abnahme.** M2 ist als explorative Strategie- und Risikoqualifikation
fachlich abgeschlossen. Die Ergebnisse bleiben `purpose=strategy_research`,
`binding_eligible=false`. Regressionsreferenz: 946 bestandene Tests
(AiAgents 260, automation-agents 686). Die Git-Integration dieses
Dokumentationsstands steht unter menschlichem Vorbehalt.

**Wirtschaftliches Projektziel.** Das langfristige Ziel ist eine Überrendite
gegenüber einer passiven Indexanlage nach Handelskosten bei vertretbarem
Risiko. Dieses Ziel ist bislang nicht nachgewiesen. M2 ist als explorative
Strategie- und Risikoqualifikation abgeschlossen, nicht als wirtschaftlicher
Eignungsnachweis. Für eine spätere wirtschaftliche Qualifikation vorgemerkt:

- Index Buy & Hold
- Index mit SMA200-Regimesteuerung
- Momentum ohne Regimefilter
- Momentum mit Regimefilter
- Validierung auf bisher nicht verwendeten Zeiträumen

M3 kann unabhängig davon als Prototyp entwickelt werden. Die wirtschaftliche
Qualifikation bleibt Voraussetzung für die Freigabe zur realen Nutzung.

## Übergabe an M3

**Fachlich.** Ziel ist die geplante Überführung von `balanced_v2` in BT/RUN.
Der Vertrag umfasst: Keeper aus Rang 1–18, höchstens zwei Titel je Sektor,
neun Titel gleichgewichtet, Friction-Schwelle 0,15 pp, einmalige
Normalisierung und ^GSPC SMA200 mit HOLD. Kapitalgewichts- und Kostengrenzen
fehlen bewusst (E5). In beiden vollständigen Jahren hatte V2 höheren Turnover
und höhere Kosten als V1. Abbrüche bei Übernahmen und Indexaustritten bleiben
Forschungsregeln (E4). Für den Betrieb braucht es eine eigene Regel mit
manuellen Hinweisen. Die Benchmark im Betrieb ist SXR8.DE in EUR.

**Technisch.**

- V2 existiert nur in Stage B:
  - [`BALANCED_V2_PROFILE`](../strategy_research.py)
  - [`balanced_v2_params`](../core_calc.py)
  - [Regeln](m218j-portfolio.md)
- BT/RUN in `automation-agents` kennt nur die V1-Profile unter
  `configs/profiles/` und den Legacy-Pfad über `backtest_config.toml`.
- M3 braucht dafür:
  - einen V2-Profil- bzw. TOML-Vertrag
  - die Abbildung auf BT, RUN, Snapshot und Seeding
  - Prüfungen in beiden Repositories
- Diese Arbeit ist R3 und erfordert ein unabhängiges Review und eine
  menschliche Freigabe vor der Integration.
- Die Abweichung von F1 zwischen Stage B und Legacy-BT (`include_cash`
  bei SELL) ist beim Profilvertrag zu berücksichtigen.
- Die Regression bleibt die bekannte isolierte Ausführung beider Repositories.
