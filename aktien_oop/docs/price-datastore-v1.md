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

Für Arbeitspaket 2 sind ein kontrolliert ausgewähltes Universum, ein veröffentlichter Datenstand mit ausreichendem Warm-up und benötigten Zusatzreihen sowie die Weitergabe der erwarteten ID und der D6-Beobachtungszeiten durch BT, RUN und AO erforderlich.
