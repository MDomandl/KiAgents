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
