# M1.95 · Abschluss Berechnungssicherheit

M1 ist im nachgewiesenen technischen Umfang abgeschlossen. Der unabhängige
Review lautet **APPROVE**. Die beiden Zustandsbestätigungsfehler sind behoben.
RUN bestätigt ohne bekannten Anfangsbestand keine Umschichtung und speichert
keinen neuen Snapshot. Bei widersprüchlichem bestätigtem RUN-Zustand am selben
Ausführungstag bricht das BT-Seeding vor RUN und Vergleich ab. Der gespeicherte
Zustand bleibt bytegleich.

| Abschnitt | Abgeschlossener Umfang |
| --- | --- |
| M1.10–M1.20 | Berechnungsverträge D1–D6 und Testisolation |
| M1.30 | Effektive Konfiguration und Herkunft der wirksamen Parameter |
| M1.40–M1.50 | Datenqualität und Timing nach D6 |
| M1.60–M1.70 | Legacy-Regeln, Friction, Turnover und Kosten |
| M1.80 | Synthetische Buchhaltung, qualifizierter Reader und [Datastore AP2a](m180-datastore-ap2a.md) |
| M1.90 | Zustandsbehaftete BT-/RUN-Ergebnisparität einschließlich Cash |
| M1.95 | Beide Zustandsbestätigungsfehler behoben und unabhängig geprüft |

## Abnahmenachweise

Die dokumentierten Abschlussläufe ergaben **34 bestandene AiAgents-Tests** und
**682 bestandene automation-agents-Tests**. Die isolierten Belege umfassen
**12 von 12 AP2a-Paritätsereignissen** über die drei bestehenden Strategieprofile
und **6 von 6 qualifizierte BRK-B-Bewertungen** mit Stückzahlen, Cash, Kosten und
NAV. Die Zahlen gelten für diese Läufe und Prüffälle.
[Paritäts- und Buchhaltungsnachweise](https://github.com/MDomandl/automation-agents/blob/20eea7aa5c9f3a88ffd5ddb1c8fb054ca690f0c8/docs/m1_result_parity.md)

Integrierter Stand auf GitHub

- [AiAgents/main · `60c41b91aef8fd318b5d79bcd05b91a27a49f5de`](https://github.com/MDomandl/KiAgents/commit/60c41b91aef8fd318b5d79bcd05b91a27a49f5de)
- [automation-agents/master · `20eea7aa5c9f3a88ffd5ddb1c8fb054ca690f0c8`](https://github.com/MDomandl/automation-agents/commit/20eea7aa5c9f3a88ffd5ddb1c8fb054ca690f0c8)

## Geltungsgrenzen und Übergabe an M2

AP2a bleibt `strategy_research` mit `binding_eligible=false`. Eine breite
historische Stückzahl-, Cash- und NAV-Qualifikation steht aus. Für Corporate
Actions und FX fehlt die vollständige Qualifikation. Historische
Point-in-Time-Anbieterstände sind unverifiziert. Standardreports ersetzen keine
strikten Bundle- und Cash-Prüfungen. Strategievalidierung und
Investitionsfreigabe liegen außerhalb der technischen M1-Abnahme.

M2 übernimmt `conservative_v1`, `balanced_v1` und `offensive_v1`, die
geprüften effektiven Parameter, den D6-Vertrag, den eingefrorenen Datenstand
und explizite Anfangsbestände. M2 prüft die wirtschaftliche und statistische
Aussagekraft mit besonderem Blick auf das kleine AP2a-Universum mit zwölf
Titeln und den Survivorship Bias. Die Übergabe eröffnet keine Infrastrukturphase.
