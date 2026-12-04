# Projektverfassung

Diese Datei definiert die gemeinsamen Leitplanken und verweist auf die ausführbaren Workflows:

- [`implement-task`](.agents/skills/implement-task/SKILL.md) für fokussierte Implementierungen und Bugfixes.
- [`strict-review`](.agents/skills/strict-review/SKILL.md) für unabhängige, skeptische Reviews.

## Verbindliche Regeln

- **Clarification Gate:** Bei fachlich relevanten, widersprüchlichen oder mehrdeutigen Anforderungen vor der Implementierung gezielt nachfragen, statt zu raten.
- **Scope Discipline:** Keine ungefragten Refactorings, Bereinigungen oder sonstigen Änderungen außerhalb des Auftrags.
- **Human Gate:** Pull Requests dürfen vorbereitet, aber niemals automatisch gemergt werden.

## `aktien_oop`

- Erwartete Python-Version ist 3.11.
- Falls `.venv311` im Repository-Root fehlt, mit Python 3.11 erstellen.
- Vor Tests die Entwicklungsabhängigkeiten stets aus `aktien_oop/requirements-dev.txt` installieren beziehungsweise aktualisieren; dafür den Interpreter der Umgebung mit `-m pip install -r aktien_oop/requirements-dev.txt` verwenden.
- Tests anschließend über den Interpreter dieser Umgebung ausführen: `.venv311/Scripts/python.exe -m pytest aktien_oop/tests` unter Windows beziehungsweise `.venv311/bin/python -m pytest aktien_oop/tests` unter macOS/Linux.
- Die bestehende Architektur respektieren. Bei Bedarf [Systemgrenze und Integrationsverträge](aktien_oop/docs/architecture.md) oder [Projektstatus](aktien_oop/docs/project-status.md) lesen.
- Generierte oder untracked Artefakte nicht versehentlich committen.

## Kontext und Übergabe

- Mit bekannten Pfaden, Symbolen und Dokumentabschnitten beginnen. Suchen auf betroffene Verzeichnisse begrenzen, zuerst Treffer statt ganzer Dateien ausgeben und Logs auf Ergebnis und relevante Fehler kürzen. Historische Reports, Daten und Sicherungen nur bei konkretem Aufgabenbezug laden.
- Vor Compaction, Session- oder Agentenwechsel einen kopierbaren Markdown-Block im Chat sichern und ihn beim Wechsel als Startnachricht verwenden. Übergaben normalerweise auf maximal 300 Wörter begrenzen. Komplexe Aufgaben können mehr Platz erfordern.

### Übergabeformat

- Checkout — je betroffenem Repository Name, Worktree-Pfad, Branch, verifizierter HEAD und relevante lokale Änderungen
- Auftrag und Scope — Ziel, Abnahmekriterium, Grenzen und offene Freigaben
- Erledigt — abgeschlossene Schritte und Ergebnisse
- Einstiegspunkte — repo-relative Pfade und Symbole oder Dokumentabschnitte
- Entscheidungen — Beschluss und kurzer Grund
- Verifikation — Test- oder Prüfbefehl, Ergebnis und geprüfter Stand. Ausgelassene Prüfungen mit Grund angeben.
- Offene Findings — Auswirkung, Beleg und gegebenenfalls Blocker
- Nächster Schritt — eine konkrete Aktion mit erwartetem Ergebnis

### Wechsel und Wiederaufnahme

- **Manuelle Compaction:** Am nächsten stabilen Zwischenstand erwägen, wenn alte Analysen oder Logs den Kontext dominieren, der nächste Schritt viel Kontext benötigt oder etwa 150.000 Kontext-Tokens erreicht sind. Die Tokenzahl ist ein experimenteller Richtwert.
- **Neue Session:** Für ein klar abgegrenztes neues Arbeitspaket, einen Checkout-Wechsel oder die Fortsetzung nach einer Unterbrechung.
- **Agentenwechsel:** Für einen unabhängigen Review, eine benötigte Fähigkeit oder wegen der Verfügbarkeit des Clients.
- **Wiederaufnahme:** Die `AGENTS.md` des Ziel-Checkouts verwenden. Falls sie im Startkontext fehlt, gezielt lesen. Branch, HEAD und relevante lokale Änderungen einmal abgleichen. Bei unverändertem Arbeitsstand an den genannten Einstiegspunkten fortsetzen. Eine erneute Bestandsaufnahme entfällt. Bei Abweichungen die betroffenen Diffs, Befunde und Prüfnachweise gezielt prüfen.
- **Schutzvorgaben:** Die Regeln des Ziel-Checkouts und die Schutzvorgaben der Zielsession anwenden. Freigaben und Berechtigungen früherer Sessions vor ihrer Nutzung auf Gültigkeit und Geltungsbereich prüfen.

## Risikobasierte KI-gestützte Entwicklung

Vor Beginn Risikoklasse und Begründung in einem Satz festhalten. Maßgeblich sind mögliche Fehlerfolgen, betroffene Verträge und Seiteneffekte. Bei mehreren Risiken gilt die höchste Klasse. Werden weitere Auswirkungen sichtbar, Einstufung und Prüfumfang vor der Fortsetzung anpassen.

| Klasse | Mindestprüfung | Beispiele aus `aktien_oop` und `automation-agents` |
|---|---|---|
| **R1 · gering** | Gezielte Tests oder Dokumentationsprüfungen. Zusätzliches Review bei Bedarf. | Tippfehler, Linkkorrekturen und redaktionelle Klarstellungen ohne Änderung fachlicher Aussagen oder Freigaberegeln. |
| **R2 · mittel** | Gezielte und erweiterte Regressionen für betroffene Pfade und Aufrufer. Review auf die ermittelten Risiken ausrichten. | Änderung am lokalen Reportformat bei stabilen Decision Bundles oder besserer Fehlertext für einen fehlgeschlagenen AO-Subprozess bei unveränderter Statussemantik. |
| **R3 · hoch** | Umfassende Tests der betroffenen Pfade und Verträge, einschließlich Negativ- und Zustandsfolgefällen, soweit einschlägig. Unabhängiges Review und ausdrückliche menschliche Freigabe des geprüften Stands vor Integration, Veröffentlichung oder zustandswirksamer Ausführung. | D1–D6, Gewichtung, Kosten, Cash und NAV, RUN-Bestätigung, Snapshot-Persistenz und BT-Seeding, Änderungen an gemeinsamen CLI-, TOML- oder Bundle-Verträgen, Datenmigrationen, Datenschutz und zentrale Architekturänderungen. |

Analyse, Umsetzung, Tests und Korrekturen innerhalb des freigegebenen Arbeitspakets zusammenfassen. Klärungsbedarf, Scope-Erweiterungen und bestehende Freigabepunkte gezielt adressieren. Bei unverändertem Stand den vorhandenen Kontext nach dem bestehenden Übergabekonzept weiterverwenden.

Für jeden Auftrag ein geeignetes Modell und einen angemessenen Reasoning-Effort empfehlen. Codex und, sofern verfügbar, Claude Code können die Rollen Umsetzung und Review in beide Richtungen übernehmen. Ein unabhängiges Review führt ein separates Review-Gegenüber durch, das an der Umsetzung unbeteiligt war. Es prüft den konkreten Diff und die zugehörigen Nachweise. Für Nachreviews die behobenen Findings und betroffenen Auswirkungen prüfen. Bei neu betroffenen Verträgen den Prüfumfang entsprechend erweitern.

Bestehende Schutz-, Test-, Review- und Freigabevorgaben haben Vorrang. Dazu gehören die vorgeschriebene Testumgebung und Testsuite, Regressionstests bei Bugfixes, vorgeschriebene Reviewanfragen, Prüfungen in beiden Repositories bei betroffenen Integrationsverträgen und das Verbot automatischer PR-Merges. Ergebnisqualität, Kontingentverbrauch und Nachbesserungsaufwand zur weiteren Anpassung des Vorgehens heranziehen.
