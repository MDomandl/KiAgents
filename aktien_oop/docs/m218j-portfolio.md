# M2.18j.1 – Portfolioregeln für Stage B

Der neue Forschungsstand wird im Aufruf von `strategy_research.run_stage_b`
explizit über `profile=BALANCED_V2_PROFILE` aus diesem Modul und
`params=balanced_v2_params(str(start.model.as_of), adjusted=True)` aus `core_calc`
für HistoricalState gewählt. Synthetische Fixtures verwenden
`balanced_v2_params(str(start.as_of), adjusted=False)`. Der gemeinsame Core
erkennt den typisierten Parametersatz auch beim Ersetzen des Signalstichtags.
Abweichende V2-Parameter, Profile oder Kosten blockieren die Forschung.
Dataset-ID, Profil, effektive Parameter und Modellversionen stehen im Ergebnis.

1. **Vertrag** `balanced_v2` übernimmt aus M2.18i.2 monatliche Signale,
   800D, Score/Volatilität 200/63, Mindesthistorie 260, Gap 0,12,
   Preis- und Volumenminimum null, keinen Under-SMA-Filter und keine Rundung.
   ^GSPC SMA200 entscheidet über PROCEED oder HOLD.
2. **Keeper** aus den gefilterten Rängen 1–18 haben Vorrang. Score absteigend,
   bei Gleichstand Ticker aufsteigend, auch beim Auffüllen bis Top-15.
3. **Grenzen** höchstens zwei je normalisiertem Sektor, erste neun der
   Auswahl gleich gewichten. Finale positive Aktienmenge, Sektoren, Anzahl
   und Gesamtbudget werden bei PROCEED geprüft. Leere Auswahl blockiert.
4. **Friction** nur bei fortgeführten Titeln mit absoluter Differenz unter
   0,0015 (0,15 Prozentpunkte) das Signalgewicht übernehmen. Reguläre Abgänge
   fallen heraus, Zugänge starten mit dem Zielgewicht. Kein Cash-Puffer.
   Abstände zur Schwelle bis zu einer Gleitkommaeinheit bei 1,0
   gelten in V2 als Gleichheit. Bei direktem Core-Aufruf ohne
   prev_holdings liefern positive Signalgewichte die Keeper.
5. **Normalisierung** alle so gebildeten Gewichte einmal proportional auf
   100 % skalieren. Dadurch können auch übernommene Gewichte leicht abweichen.
6. **Vorrang** bestehende Abbruchregeln für gehaltene Indexaustritte und
   ungeklärte Ereignisse bleiben erhalten. Keine Zwangsliquidation.
   HOLD bleibt ohne Handel, SELL anderer Profile bleibt unverändert.
7. **Turnover** kein Handelslimit. Das geerbte Feld max_turnover_cap
   (1,0) wird in Stage B nicht zur Begrenzung ausgewertet.
8. **Kosten** M1.80 bucht auf dem vollständigen D4-Turnover inklusive Cash
   (halbe L1-Distanz am Ausführungsschluss) 10 bp Gebühren und 5 bp
   Slippage, Cashzins null. Dies gilt auch für die Erstanlage.

BT/RUN und bisherige CalcParams bleiben auf dem bisherigen Vertrag.
Der Legacy-BT kann die Kostenbasis kappen. Auch die frühere Stage B nutzte
bereits volle D4-Kosten, aber die bisherige Auswahl und Friction. Für
M2.18i.2 gelten weiterhin balanced_v1, Friction 0,10 und Legacy-Feld 0,20.
Ergebnisse getrennt ausweisen. Keine Freigabe für historische Läufe.
