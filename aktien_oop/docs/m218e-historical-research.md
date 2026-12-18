# M2.18e · Historische Forschung

## Evidenz aus M2.18d

[Sharadar-Pilot](m218c-sharadar-pilot.md) und [Yahoo AP2a](m180-datastore-ap2a.md)
hatten vom 01.08.2018 bis 02.11.2020 569 gemeinsame XNYS-Sitzungen.
Bei 6.816 Aktien-Tagesrenditepaaren betrug die mittlere absolute Differenz
0,0643 Basispunkte, das Maximum 17,085. Vier Abstände über 10 Basispunkten
bei JNJ und HD am 12./13.08.2019 kompensierten sich über zwei Tage bis auf
unter 0,033 Basispunkte. Absolute Kursabstände lagen im Mittel bei 0,148 USD,
kumulierte Aktienrenditen höchstens 0,106 Prozentpunkte auseinander.
SPY kumuliert 22,8304 % gegenüber 22,7757 %. Bei ^GSPC stimmten alle
370 vergleichbaren SMA200-Entscheidungen überein.

108 Aktiendividenden, neun SPY-Dividenden und der AAPL-Split 4:1 zeigten
konsistente Adjustierung bei leicht unterschiedlicher Dividendenmethodik.
118 analytische Bewertungen mit unverändertem Modellcash wichen höchstens
1,82e-12 USD vom Soll ab. Dies belegt keine vollständige Ereignisabdeckung.

Alle 115 geprüften Indexübergänge ließen sich aus historischen Beständen
und Änderungen rekonstruieren. Von 505 Titeln am 30.09.2020 fehlen 92
im heutigen Bestand. Die zwölf AP2a-Titel sind Überlebende. Sektoren,
Revisionsstände und historische Veröffentlichungszeiten sind unbestätigt.

## Eingabe und Sperren

- Synthetische Eingaben behalten `synthetic_close_usd_per_model_unit`,
  `model_unit`, `event_free` und in B `adjusted=False`.
- Beide Stufen nehmen alternativ `HistoricalDataset` aus `historical_research.py`
  mit absolutem lokalem V1-Pfad und separat festgehaltener SHA-256-Dataset-ID an.
  Der Loader prüft Manifest und Dateien bei jedem Aufruf. Ein Anbieterwechsel
  ändert die ID. Neuer Vergleich nur mit eigenem Startzustand.
- `HistoricalState(dataset_id, model)` bindet einen M1.80-Modellzustand an
  `historical_adjusted_close_usd_per_model_unit` und `dataset_model_unit`.
  Der Aufrufer muss dieselbe Mengenbasis angeben. Startbestände sind eine
  explizite Erklärung des Aufrufers. Keine automatische Übernahme realer
  Bestände oder Umrechnung zwischen Datenständen. Für Erstläufe Cashstart.
- `AdjustmentReview` ist ein externer Prüfnachweis für alle Strategietitel
  und SPY einschließlich Warmup. Er erfordert dieselbe ID, abdeckende Daten,
  Belegreferenz, USD, `complete`, die tatsächlich festgestellten Ereignisarten
  (nur `dividend` und `split`, leeres Tupel bei nachgewiesener Ereignisfreiheit)
  und `included_in_adjusted_close_only`. Keine zusätzliche Cash- oder
  Stückbuchung. V1 enthält kein Ereignisregister und keine Währungsprüfung
  im Loader. Die inhaltliche Richtigkeit der Erklärung muss separat geprüft
  werden. Ungeklärte Umfirmierungen, Abspaltungen und Delistings sperren
  die Freigabe. Nur kanonische Modellticker sind zulässig. Ihre stabile
  Identität über das gesamte Fenster muss separat belegt werden.
- V1 liefert XNYS-Tageskurse frühestens ab dem nächsten lokalen Kalendertag.
  Fehlende oder zu frühe Paketdaten blockieren schon beim Lesen. B verwendet
  `adjusted=True`, ausschließlich Paket-Sektoren und die bestehenden D6-Signal-
  und Ausführungsgrenzen. A setzt extern festgelegte Pläne voraus.
  Nur Strategie-Adjusted-Close dient der Modellbewertung. ^GSPC bleibt
  Provider-Close für das Regime, SPY adjustierte Benchmark außerhalb der
  Auswahl. Der Vertrag prüft die Benchmarkabdeckung, berechnet keinen Vergleich.
- Kein Start vor dem Universumsstichtag. Damit ist das Yahoo-AP2a-Universum
  vom 30.11.2026 für einen Lauf 2020 gesperrt. Es bleibt Kursreferenz.
  Keine dynamische Mitgliedschaftsprüfung. Das statische Sharadar-Universum
  nur innerhalb des separat belegten Fensters verwenden.

## Aussagegrenze

`qualified` bezeichnet einen technisch erfolgreichen Forschungsdurchlauf.
`purpose=strategy_research`, `binding_eligible=false`. Modellanteile und
hypothetische Bewertungen sind weder Ausführungskurse noch Depotbestände.
Keine Point-in-Time-Zusage. Vor einem separat freizugebenden Pilotlauf
(13.10.–02.11.2020 mit 554 Vorlaufsitzungen) Ereignisabdeckung belegen
und Sektor- und Revisionsrisiken bewerten. Für breitere Aussagen historische
Mitglieder, Tickerwechsel und das Ausscheiden gehaltener Titel klären.
