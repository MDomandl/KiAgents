# M1.80 Datastore AP2a · Forschungsuniversum

Festgelegt am 2026-11-30 vor dem ersten Kursabruf und der Prüfung der Kursvollständigkeit. Die Reihenfolge entspricht der Paketmatrix. Die Ticker bezeichnen die US-Stammaktien der genannten Emittenten. AMT ist ein Equity-REIT. Die Sektorzuordnung folgt der Haupttätigkeit der Emittenten und den [GICS-Sektordefinitionen](https://www.spglobal.com/spdji/en/landing/topic/gics/).

| Ticker | Emittent | Sektor | Haupttätigkeit |
| --- | --- | --- | --- |
| AAPL | Apple Inc. | Information Technology | Geräte, Software und digitale Dienste |
| AMT | American Tower Corporation | Real Estate | Vermietung von Mobilfunkstandorten |
| APD | Air Products and Chemicals, Inc. | Materials | Industriegase |
| CAT | Caterpillar Inc. | Industrials | Bau- und Bergbaumaschinen |
| CVX | Chevron Corporation | Energy | Integriertes Öl- und Gasgeschäft |
| DUK | Duke Energy Corporation | Utilities | Strom- und Gasversorgung |
| HD | The Home Depot, Inc. | Consumer Discretionary | Baumarkteinzelhandel |
| JNJ | Johnson & Johnson | Health Care | Pharma und Medizintechnik |
| JPM | JPMorgan Chase & Co. | Financials | Bank- und Finanzdienstleistungen |
| MSFT | Microsoft Corporation | Information Technology | Software und Cloud-Dienste |
| PG | The Procter & Gamble Company | Consumer Staples | Haushalts- und Körperpflegeprodukte |
| VZ | Verizon Communications Inc. | Communication Services | Telekommunikation |

Die zwölf Titel decken elf Sektoren ab. Apple wurde auch wegen seiner Bardividenden und des 4:1-Splits im August 2020 ausgewählt. [Apple-Dividenden- und Split-Historie](https://investor.apple.com/dividend-history/default.aspx)

Die Auswahl bevorzugt bekannte, heute noch gelistete US-Großunternehmen. Delistings, historische Indexwechsel, kleinere Emittenten und die tatsächliche damalige Branchenstruktur sind dadurch unterrepräsentiert oder fehlen. Das Universum ist ein festes technisches Referenzset für Reader, Handelssitzungen und Kursrollen. `as_of` bezeichnet den Festlegungstag. Weder die Titelauswahl noch die Sektorzuordnung sind historisch stichtagsgesichert.

## Fenster und Kursrollen

Der angeforderte Zeitraum beginnt am 2018-08-01 und endet exklusiv am 2025-10-11. Er deckt den BT-Zeitraum ab 2020-10-13, den 800-Kalendertage-Preload vor dem ersten monatlichen Signal am 2020-10-30, das 800-Kalendertage-Fenster des planmäßigen RUN-Signals am 2025-04-30 und die Konfigurationsstichtage im Oktober 2025 ab. Die BT-Standardeinstellung von 260 Handelssitzungen liegt über dem Strategiebedarf aus `max(score_days, 63) + 21` (221) und `vol_days + 1` (64). Die Regime-SMA braucht 200 Handelssitzungen. D6 trennt Signal und Ausführung. Der 2025-10-10 deckt zusätzlich die nächste US-Sitzung nach dem konfigurierten BT-Ende 2025-10-09 ab.

| Rolle | Symbole | Kalender | Kursbasis | Währung |
| --- | --- | --- | --- | --- |
| `strategy_close` | Zwölf US-Aktien laut Tabelle | XNYS | `adjusted_close` | USD |
| `regime_close` | `^GSPC` | XNYS | `provider_close` | USD |
| `benchmark_close` | `SPY` | XNYS | `adjusted_close` | USD |
| `benchmark2_close` | `SXR8.DE` | XETR | `adjusted_close` | EUR |

Der BT-Loader liest Benchmark-Schlüssel am TOML-Root. Die vorhandenen Einträge stehen unter `[limits]`. Daher greift effektiv der Standard `benchmark=SXR8.DE` mit leerem `benchmark2`. Die Paketrollen behalten die bei der Planung festgelegten Bezeichner. `SPY` ist ein zusätzlicher USD-Forschungsvergleich, `SXR8.DE` bleibt der wirksame BT-Vergleich. Die Reihen folgen jeweils ihren eigenen Kalendersitzungen. `SPY` ist der US-ETF der State Street und `SXR8.DE` der EUR-Handelsplatzkurs des iShares Core S&P 500 UCITS ETF (ISIN IE00B5BMR087). [SPY-Listing](https://www.ssga.com/us/en/intermediary/etfs/state-street-spdr-sp-500-etf-trust-spy) · [SXR8-Listing](https://www.ishares.com/de/professionelle-anleger/de/produkte/253743/ishares-sp-500-b-ucits-etf-acc-fund)

## Veröffentlichung und Nachbau

Freigabe `strategy_research` mit `binding_eligible=false`. Die Kursherkunft ist `provider_point_in_time_unverified`. Die ID des Referenzpakets lautet `sha256:e05daa9e3b4cb43f630945434632de0dd3e2f1a2d3d1108245c543039af7e14e`. Der Abruf der 15 Symbole über die Yahoo Finance Chart API (`query2.finance.yahoo.com`) lief am 2026-11-30 von 17:35:54 bis 17:36:02 UTC mit curl 8.13.0. Im vorhandenen Projektcache war kein geeigneter Datenbestand vorhanden. Der historische Qualifikationsabruf umfasst BRK-B in einer anderen Woche.

Der Abruf verwendete pro Symbol `interval=1d`, `includeAdjustedClose=true` und `events=div,splits`. `period1` und `period2` sind die Unix-Sekunden der lokalen Mitternacht an den jeweiligen Fenstergrenzen. Für XNYS sind es `1533096000` und `1760155200`, für XETR `1533074400` und `1760133600`. `capture.json` dokumentiert jede URL, UTC-Abrufzeit, Client-Version und jeden Antwort-Hash. Die Tagesstempel werden in den lokalen Handelstag umgerechnet. Strategie und Vergleiche verwenden das Yahoo-Feld `indicators.adjclose[0].adjclose`, das Regime `indicators.quote[0].close`. Bereits enthaltene Adjustierungen stammen aus dem Abrufstand des Anbieters. D6 verwendet die nächste lokale Mitternacht als Verfügbarkeitsgrenze für Tageskurse.

Alle elf Sektoren und 15 Kursreihen sind abgedeckt. Die 1.809 XNYS-Sitzungen und 1.829 XETR-Sitzungen ergeben 27.155 Kurswerte. Es gab keine fehlenden oder nichtpositiven Werte, keine doppelten oder außerplanmäßigen Sitzungen und keine Ersetzungen. Yahoo weist 29 Apple-Dividenden und den 4:1-Split mit erster splitbereinigter Handelssitzung am 2020-08-31 aus. `data-quality.json` enthält die Diagnose je Symbol und die Build-Versionen. Die vollständigen Abrufdaten und Diagnosen liegen neben den V1-Paketdateien im AP2a-Artefaktordner. `SHA256SUMS.txt` sichert Paket und Begleitdaten ab.

Aus dem AiAgents-Root lässt sich das Paket in einem neuen Verzeichnis aus den gesicherten Antworten nachbauen. Für einen bytegleichen Nachbau wurden Python 3.11.9, pandas 3.0.1, exchange-calendars 4.13.3 und zlib 1.3.1 verwendet. Ein erneuter Providerabruf kann wegen späterer Revisionen einen anderen Datenstand ergeben.

```powershell
$root = 'artifacts/m180-datastore-ap2a'
$id = 'e05daa9e3b4cb43f630945434632de0dd3e2f1a2d3d1108245c543039af7e14e'
New-Item -ItemType Directory -Path .venv311/ap2a-rebuild
.venv311/Scripts/python.exe -B -m aktien_oop.tools.m180_research_package build "$root/yahoo-capture" .venv311/ap2a-rebuild .venv311/ap2a-rebuild/data-quality.json
.venv311/Scripts/python.exe -B -m aktien_oop.tools.verify_m180_research_package "$root/sha256-$id" "sha256:$id" .venv311
```

Der Offline-Prüfer verwendet die integrierten Konfigurationsloader und den unveränderten V1-Reader. Er prüft D6 für 60 BT-Monatssignale und das planmäßige RUN-Signal, einschließlich der jeweils nächsten US-Ausführungssitzung. Die Signalabfragen enthalten mindestens 548 Sitzungen für BT und 550 für RUN, bei einem Strategieminimum von 260 beziehungsweise 221 Sitzungen. Das verzögerte RUN-Ausführungsfenster wird auf Datenverfügbarkeit geprüft. Der konfigurierte RUN-Stichtag selbst endet vor der D6-Verfügbarkeit dieser Ausführung. Die Prüfungen lesen Daten und berechnen weder Portfolios noch historische Ergebnisse.
