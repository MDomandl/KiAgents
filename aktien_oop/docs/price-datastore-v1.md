# M1.80 · Versionierte Kursdatenpakete

Das Offline-Format V1 speichert einen fest benannten Stand täglicher Forschungskurse. Eine Version besteht aus einem Manifest und den darin gehashten Nutzdateien. Kopien desselben Pakets haben dieselbe ID. Änderungen an einer Nutzdatei oder an den fachlichen Angaben im Manifest ergeben eine neue Version.

## Dateien

| Datei | Inhalt |
|---|---|
| `manifest.json` | Schema, Datenstand-ID, Freigabezweck, Herkunft, Abruf und Kursrollen. |
| `universe.json` | `as_of` und `tickers` für das datierte Forschungsuniversum. |
| `sectors.csv` | Kopfzeile `ticker,sector` und genau eine nicht leere Zuordnung je Universumstitel. |
| `prices-strategy_close.csv.gz` | Pflichtmatrix der adjustierten XNYS-Schlusskurse für das Universum. |
| `prices-<role>.csv.gz` | Je eine Matrix für jede zusätzlich deklarierte Rolle, etwa `regime_close` für `^GSPC`. |

JSON und CSV sind UTF-8. Kursmatrizen verwenden `date` als erste Spalte, danach die eindeutigen Ticker in Manifestreihenfolge. Datumswerte sind `YYYY-MM-DD`. Die Zeilen enthalten genau eine Sitzung pro Kalendertag mit Handel im angegebenen, beidseitig inklusiven Sitzungsfenster. Sie sind aufsteigend sortiert. V1 unterstützt XNYS und XETR, die Strategie-Pflichtmatrix verwendet XNYS.

Kurse sind endliche, positive Zahlen mit Dezimalpunkt. Eine leere Zelle markiert eine bekannte Lücke, etwa vor einem Börsengang. Jede bei der Abfrage ausgewählte Spalte ist für das abgefragte Fenster verpflichtend. Eine Lücke in diesem Ausschnitt blockiert die Abfrage. An handelsfreien Tagen entstehen keine künstlichen Zeilen.

Die Kursbasis `adjusted_close` bezeichnet eine für die Renditeanalyse adjustierte Schlusskursreihe. `provider_close` bezeichnet die Schlusskursreihe in der vom Anbieter gelieferten Basis. Aus diesem Feld lässt sich keine Eignung als historischer Stückpreis ableiten.

## Manifest

Das folgende Schema-Beispiel verwendet Platzhalter für die Hashwerte.

```json
{
  "schema_version": 1,
  "dataset_id": "sha256:<manifest-digest>",
  "purpose": "strategy_research",
  "binding_eligible": false,
  "price_history_provenance": "provider_point_in_time_unverified",
  "universe_provenance": "universe_point_in_time_unverified",
  "source": "synthetic example",
  "library": {"name": "fixture", "version": "1"},
  "request": {"start": "2025-02-07", "end_exclusive": "2025-02-12"},
  "retrieved_at": "2025-02-12T05:00:00Z",
  "series": {
    "strategy_close": {
      "tickers": ["AAA", "BBB"], "calendar": "XNYS", "price_basis": "adjusted_close",
      "start": "2025-02-07", "end": "2025-02-11"
    },
    "regime_close": {
      "tickers": ["^GSPC"], "calendar": "XNYS", "price_basis": "provider_close",
      "start": "2025-02-07", "end": "2025-02-11"
    }
  },
  "sha256": {
    "universe.json": "<file-digest>",
    "sectors.csv": "<file-digest>",
    "prices-strategy_close.csv.gz": "<file-digest>",
    "prices-regime_close.csv.gz": "<file-digest>"
  }
}
```

`sha256` enthält exakt die verpflichtenden Dateinamen und SHA-256-Werte der gespeicherten Bytes, bei Kursdateien also der gzip-Dateien. Rollen sind kleingeschriebene Bezeichner aus ASCII-Buchstaben, Ziffern und Unterstrich. Dateinamen ergeben sich aus der Rolle. Der Reader wertet keine weiteren Verzeichnisinhalte aus. Die Manifest-ID lautet `sha256:` gefolgt vom SHA-256 über kanonisches JSON ohne `dataset_id`. `compute_dataset_id` verwendet sortierte Objektschlüssel, ASCII-Escapes und kompakte Trennzeichen. Einrückung und Schlüsselreihenfolge der Manifestdatei sind für die ID unerheblich.

`strategy_research` und `qualified_model_nav` bezeichnen unterschiedliche Zwecke. Der V1-Reader akzeptiert ausschließlich `strategy_research` und `binding_eligible: false`. Ein Paket kann sich auch mit gültigen Hashes keine NAV-Freigabe erteilen. Die bestehende BRK-B-Qualifikation bleibt im separaten `qualified_closes`-Reader. Die beiden Provenienzfelder weisen auf fehlende historische Nachweise für Anbieterstand und Universumsmitgliedschaft hin. Ein Abrufdatum und ein Inhaltshash ersetzen diese Nachweise nicht.

## Reader

```python
from datetime import date, datetime, timezone
from pathlib import Path

from aktien_oop.price_datastore import load_price_package

snapshot = load_price_package(
    Path(r"D:\data\research-package"), expected_dataset_id=approved_dataset_id
)
window = snapshot.read_prices(
    role="strategy_close",
    price_basis="adjusted_close",
    tickers=["AAA"],
    start=date(2025, 2, 7),
    end=date(2025, 2, 10),
    observed_at=datetime(2025, 2, 11, 5, tzinfo=timezone.utc),
)
```

Die erwartete ID stammt aus der Auswahl des Aufrufers. Der Reader prüft sie gegen die Manifest-Angabe und die berechnete ID. Er akzeptiert ein explizites absolutes Paketverzeichnis und liest ausschließlich die festen Paketdateien. Unter Windows sind feste lokale Laufwerke zulässig. Unter POSIX muss das Paket auf einem lokalen Dateisystem liegen. Links und Windows-Reparse-Points werden abgewiesen. Verzeichnishandles binden die Lesezugriffe an das geprüfte Paket. Der Reader lädt und prüft die Dateien einmal. Jede Abfrage liefert eine eigene pandas-Matrix sowie `dataset_id`, `role`, `price_basis` und `calendar` für den Laufnachweis.

`start` und `end` liegen im bereitgestellten Rollenfenster. `observed_at` enthält eine Zeitzone. Eine angeforderte Sitzung vor ihrer D6-Verfügbarkeit sperrt die Abfrage. Für eine historische Signalanfrage muss der Aufrufer den Signal-Beobachtungszeitpunkt übergeben. Ein komplett handelsfreies Teilfenster ergibt eine leere Matrix. Struktur-, Integritäts- und Abfragefehler verwenden blockierende `DataQualityError`-Diagnosen mit Feld und gegebenenfalls Kursrolle, Ticker und Sitzung.

## Gepinnter Offline-Modus für BT, RUN und AO

BT und RUN aktivieren den Offline-Modus gemeinsam über `--price-package` mit einem absoluten lokalen Paketpfad und `--dataset-id` mit der erwarteten Manifest-ID. Das Paket bestimmt Universum und Sektoren. Die bisherigen Dateiquellen, der Yahoo-Cache und Yahoo-Abfragen gehören zum Standardmodus. Der Offline-Adapter verwendet ausschließlich die vom V1-Reader geprüften Paketdaten. Ein unvollständiger Pin, fehlerhafte Hashes, falsche Kursrollen oder fehlende Pflichtkurse sperren den Lauf.

| Verwendung | Rolle und Kursbasis | Beobachtung |
|---|---|---|
| Signal und gehaltene Aktien | `strategy_close`, adjustiert | Entscheidungsgrenze des Signals nach D6 |
| Bewertung im BT | `strategy_close`, adjustiert | Letzte bewertete Sitzung nach D6 verfügbar |
| Ausführung | `strategy_close`, adjustiert | Erst bei verfügbarer, festgelegter Ausführungssitzung nach D6 |
| Regime | `regime_close`, `^GSPC`, Anbieter-Schlusskurs | Entscheidungsgrenze des Signals nach D6 |
| Benchmark und optional aktivierte BT-Diagnose | `benchmark_close` oder `benchmark2_close`, adjustiert | Native Sitzungen bis zur Grenze des BT-Laufs |

D6 setzt die Tageskursverfügbarkeit auf die nächste lokale Mitternacht. Der Ausführungszeitpunkt (Börsenschluss) bleibt separat erfasst. Eine ausstehende Entscheidung enthält keinen Ausführungskurs. RUN speichert seinen Forschungszustand in `offline-<Dataset-Hash>` unter dem angegebenen Ausgabeverzeichnis. Ausstehende Entscheidungen sind an die ID gebunden. Beim SXR8.DE-Vergleich werden die XETR-Pflichtsitzungen vor der Ausrichtung auf die US-Berichtstage geprüft. Liegt an einem Berichtstag kein neuer verfügbarer Xetra-Schluss vor, kann der zuletzt verfügbare native Schluss für den Vergleich fortgeschrieben werden. Pflichtkurslücken im nativen Kalender sperren die Benchmarkabfrage.

Für freigegebene Ausgabepfade schreiben BT und RUN `BT_price_package.json` beziehungsweise `RUN_price_package.json` und geben je einen `[PRICE_PACKAGE]`-Nachweis aus. Beide enthalten Paket- und Manifestbezug, Kursrollen, Zeitfenster, Kurswert-Hashes, D6-Grenzen, Diagnosen und die Forschungsfreigabe. Die JSON-Dateien enthalten zusätzlich die bestehende Konfigurationsevidenz. AO reicht einen Pin an beide Prozesse weiter. Bestätigte, zeitlich passende Entscheidungsdateien und passende Prozessnachweise sind Voraussetzung für den Vergleich. Fehler und ausstehende RUN-Ausführungen sperren die Vergleichsbestätigung. Das AO-Run-Manifest enthält die erwartete ID, die Prozessnachweise und den Prüfstatus.

### Kontrollierter Referenzlauf mit AP2a

Das Beispiel nutzt den Monatsschluss 2025-06-30 innerhalb des [freigegebenen AP2a-Zeitraums](m180-datastore-ap2a.md), um Regime, Signal und nächste Ausführung gemeinsam zu prüfen. Der konfigurierte RUN-Stichtag 2025-04-30 bleibt Teil der AP2a-Reader-Prüfung. Das zusätzliche Referenzfenster ändert keine Konfigurationsdateien oder Strategieparameter.

```powershell
# Aus dem AiAgents-Root
$datasetId = 'sha256:e05daa9e3b4cb43f630945434632de0dd3e2f1a2d3d1108245c543039af7e14e'
$packagePath = (Resolve-Path "artifacts/m180-datastore-ap2a/$($datasetId.Replace(':', '-'))").Path
$output = Join-Path (Get-Location) '.venv311/ap2b-research'
.venv311/Scripts/python.exe -B -m aktien_oop.backtest --config aktien_oop/backtest_config.toml --start 2025-06-25 --end 2025-07-01 --benchmark SXR8.DE --benchmark2 SPY --save-dir "$output/bt" --price-package $packagePath --dataset-id $datasetId
.venv311/Scripts/python.exe -B -m aktien_oop.main --config aktien_oop/configs/runner_config.toml --as-of 2025-06-30 --execution-as-of 2025-07-02T04:00:00Z --save-dir "$output/run" --price-package $packagePath --dataset-id $datasetId

# Aus dem benachbarten automation-agents-Root mit denselben Variablen
../AiAgents/.venv311/Scripts/python.exe -B -m scripts.run_bt_run_agent --start 2025-06-25 --end 2025-07-01 --offline-output-root "$output/ao" --price-package $packagePath --dataset-id $datasetId
```

Die Freigabe bleibt `strategy_research`, `binding_eligible=false` und `provider_point_in_time_unverified`. Ergebnisparität und der stückbasierte Modell-NAV bleiben eigenständige Abnahmen.
