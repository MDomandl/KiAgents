# M2.18c · Technische Qualifikation des Sharadar-Pakets

Lokales Forschungsartefakt für Personal Use. Keine Veröffentlichung, keine Strategieausführung,
keine NAV-Freigabe. Vom Checkout aus mit Python 3.11.9, pandas 3.0.1, exchange-calendars
4.13.3 und zlib 1.3.1 reproduzierbar. Andere Kompressionsversionen können die Paket-ID ändern.

```powershell
$root='D:\Dev\aktien-oop\market-data\sharadar'; .venv311\Scripts\python.exe -B -m aktien_oop.tools.sharadar_pilot "$root\raw\2026-12-17" "$root\M2.18c-pilot-2020-10-v1"
```

Der Zielordner muss neu sein und außerhalb von Git liegen. Für die temporären Kopien
aller sieben ZIPs etwa 1,3 GB zusätzlich einplanen. Der Importer prüft das bytegenau
fixierte SHA256SUMS aus M2.18b einschließlich CRLF und alle Kopien vor dem Lesen.
Die SHA-256-Werte der Originale stehen dort, der Inventarhash in manifest.json unter
source. retrieved_at entspricht näherungsweise dem jüngsten lokalen ZIP-Änderungszeitpunkt
am 17.12.2026 um 20:38:00 UTC, auf Sekunden abgerundet. Er belegt keine historische
Veröffentlichungszeit. Das Manifest enthält die Nutzdateihashes und die dataset_id.
Für spätere Prüfungen die ID separat festhalten und load_price_package explizit übergeben.

## Festgelegter Ausschnitt

Die zwölf [AP2a-Referenztitel](m180-datastore-ap2a.md) müssen im historischen
S&P-500-Bestand vom 30.09.2020 genau einmal vertreten sein. Ein Eintritt oder Austritt
eines dieser Titel bis einschließlich 02.11.2020 blockiert den Aufbau. Keine Verwendung
von current. Die feste Auswahl dient ausschließlich dem technischen Quellenvergleich.
Die 554 XNYS-Sitzungen ab 01.08.2018 vor dem 13.10.2020 sind nur Vorlauf, kein
Nachweis früherer Mitgliedschaft. Das Fenster umfasst 569 Sitzungen bis 02.11.2020
und über 800 Kalendertage vor dem Signalstichtag 30.10.2020. V1 prüft die Verfügbarkeit
der Tageskurse ab dem nächsten lokalen Kalendertag. V1 erzwingt keine zeitliche
Nutzungssperre für die Universumsdatei. Vor dem Pilotbeginn keine Entscheidungen ableiten.

## Datenvertrag und Grenzen

- stocks.closeadj liefert strategy_close in adjustierten USD-Modelleinheiten.
  Renditen und hypothetische Modellbewertung müssen dieselbe Basis verwenden.
  Dividenden, Splits und Spin-offs sind enthalten. Keine weitere Buchung aus actions.
  stocks.close ist nur für Splits und Aktiendividenden bereinigt, closeunadj ist
  unbereinigt. Weder tatsächliche Fills noch reale Stückzahlen sind abgebildet.
- funds.closeadj von SPY liefert benchmark_close, funds.close von ^GSPC liefert
  regime_close auf provider_close-Basis. Keine zweite Benchmark. Volumen, OHLC,
  Ereignisse und metrics bleiben außerhalb des Schlusskursvertrags.
- tickers der Tabelle stocks liefert Sektoren für eindeutige USD-Ticker.
  Keine Ersetzung durch Yahoo. Fehlende Preise, zusätzliche Sitzungen, Duplikate
  oder fehlende Sektoren blockieren den Pilot. Keine Interpolation.
- BT und RUN behalten OfflinePrices und den Yahoo-DataClient. Kein Anschluss an
  den synthetischen M2.17-Vertrag. strategy_research und binding_eligible=false.

## Vor historischer Strategievalidierung

Der Stand von 2026 belegt weder historische Revisionen noch historische Sektoren.
Rückwirkende Adjustierungen auf Einfluss auf Renditen, Schwellen und Modellbewertung
prüfen. Sektoren gegen damalige Klassifikationen und die wirksamen Sektorlimits
prüfen. Die spätere AP2a-Auswahl birgt Selektionsbias. Für Performanceaussagen
ein zeitlich korrekt bestimmtes Universum samt Wirksamkeit von Änderungen und
Tickeridentitäten untersuchen. Jeweils Auswirkungen quantifizieren oder fehlende
Nachweise als Blocker behandeln. Keine vollständige Point-in-Time-Qualität belegt.
