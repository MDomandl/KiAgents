"""MR6: UI use cases, synthetic demo, display currency, binding and a Streamlit AppTest smoke."""

import ast
from dataclasses import replace
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from aktien_oop.assistant import app_service as svc
from aktien_oop.assistant.demo.synthetic_package import build_synthetic_package
from aktien_oop.assistant.market_data import MarketDataUnavailable, PackageMarketData
from aktien_oop.assistant.ui import __main__ as launcher
from aktien_oop.assistant.valuation import display_amount

UI_DIR = Path(__file__).resolve().parents[1] / "assistant" / "ui"
APP = UI_DIR / "app.py"
DEFAULT_DATASET = "sha256:e6e613e490c08d92be05f64a688e5f3a962965726daebd3afca7f6b526530bc6"
DEPOTS = ("demo-ausgerichtet", "demo-neuaufbau", "demo-ohne-bestand", "demo-umschichtung")


def run_all(data_dir, scenario):
    with svc.Session.open(scenario, data_dir) as session:
        result = {}
        for depot_id, _ in session.depots():
            number, _text = session.evaluate(depot_id)
            stored = session.repository.evaluation(depot_id, number)
            result[depot_id] = (stored.status, stored.record["code"], stored.record_sha256)
        return result


# --- synthetic package --------------------------------------------------------------


def test_default_package_is_unchanged_and_falling_regime_is_below_its_average(tmp_path):
    default = build_synthetic_package(tmp_path / "a", end=date(2026, 12, 22))
    assert default.dataset_id == DEFAULT_DATASET  # byte-identical to MR2–MR5
    falling = build_synthetic_package(tmp_path / "b", end=date(2026, 12, 22), regime="falling")
    assert falling.dataset_id != default.dataset_id
    port = PackageMarketData(falling.path, dataset_id=falling.dataset_id, valuation_sha256=falling.valuation_sha256,
                             clock=falling.clock)
    regime = port.strategy_inputs(signal_day=date(2026, 11, 30), period_days=400).regime.iloc[:, 0]
    assert regime.iloc[-1] < regime.tail(200).mean()
    with pytest.raises(ValueError):
        build_synthetic_package(tmp_path / "c", end=date(2026, 12, 22), regime="sideways")


# --- demo --------------------------------------------------------------------------


def test_demo_is_reproducible_and_covers_the_scenarios(tmp_path):
    invest = run_all(tmp_path / "one", "invest")
    assert invest == run_all(tmp_path / "two", "invest")  # records byte-identical (pinned clock)
    status = {depot: (s, c) for depot, (s, c, _) in invest.items()}
    assert status == {
        "demo-neuaufbau": ("action_required", ""),
        "demo-umschichtung": ("action_required", ""),
        "demo-ausgerichtet": ("no_change", "WITHIN_TOLERANCE"),
        "demo-ohne-bestand": ("invalid_input", "HOLDINGS_UNKNOWN"),
    }
    hold = run_all(tmp_path / "one", "hold")
    assert {d: (s, c) for d, (s, c, _) in hold.items()} == {
        "demo-neuaufbau": ("no_change", "REGIME_HOLD"),
        "demo-umschichtung": ("no_change", "REGIME_HOLD"),
        "demo-ausgerichtet": ("no_change", "REGIME_HOLD"),
        "demo-ohne-bestand": ("invalid_input", "HOLDINGS_UNKNOWN"),
    }
    with svc.Session.open("invest", tmp_path / "one") as session:
        mixed = session.evaluation_view("demo-umschichtung", 1)
        assert {row["Titel"] for row in mixed.foreign} == {"ZZXU", "ZZXE.DE"}
        assert any(key == "Zusätzlicher Kapitalbedarf" for key, _ in mixed.costs)
        assert "nur anzeigen" in mixed.cost_mode
        assert "einberechnet" in session.evaluation_view("demo-neuaufbau", 1).cost_mode
        assert session.holdings_view("demo-umschichtung").hints  # foreign title hint (F3 class 1)
        assert not session.holdings_view("demo-ohne-bestand").known
        assert session.holdings_view("demo-neuaufbau").explicit_empty


def test_demo_lives_in_its_own_directory_and_reset_touches_nothing_else(tmp_path):
    (tmp_path / "keep.txt").write_text("x", encoding="utf-8")
    workspace = svc.prepare_demo(tmp_path, "invest")
    assert workspace.directory == tmp_path / "demo" / "invest"
    assert not (tmp_path / "assistant.db").exists()  # the personal store stays untouched
    svc.prepare_demo(tmp_path, "hold")
    with svc.Session(workspace) as session:
        session.evaluate("demo-neuaufbau")
        assert session.repository.evaluations("demo-neuaufbau")
    svc.reset_demo(tmp_path, "invest")
    with svc.Session.open("invest", tmp_path) as session:
        assert not session.repository.evaluations("demo-neuaufbau")
    assert (tmp_path / "keep.txt").exists() and (tmp_path / "demo" / "hold" / svc.DEMO_MARKER).exists()
    with pytest.raises(svc.ServiceError):
        svc.prepare_demo(tmp_path, "unknown")
    (tmp_path / "demo" / "broken").mkdir()
    broken = tmp_path / "x" / "demo" / "invest"
    broken.mkdir(parents=True)
    (broken / "stray").write_text("x", encoding="utf-8")
    with pytest.raises(svc.ServiceError, match="unvollständig"):
        svc.prepare_demo(tmp_path / "x", "invest")
    assert svc.reset_demo(tmp_path / "x", "invest").directory == broken


def test_reset_refuses_a_linked_scenario_directory(tmp_path):
    winapi = pytest.importorskip("_winapi")
    if not hasattr(winapi, "CreateJunction"):
        pytest.skip("no junctions on this platform")
    victim = tmp_path / "victim" / "demo" / "hold"
    victim.mkdir(parents=True)
    (victim / "precious.txt").write_text("x", encoding="utf-8")
    data = tmp_path / "data"
    (data / "demo").mkdir(parents=True)
    winapi.CreateJunction(str(victim), str(data / "demo" / "hold"))
    with pytest.raises(svc.ServiceError, match="Verweis"):
        svc.reset_demo(data, "hold")
    with pytest.raises(svc.ServiceError, match="Verweis"):
        svc.prepare_demo(data, "hold")
    assert (victim / "precious.txt").exists()
    other = tmp_path / "other"
    other.mkdir()
    linked = tmp_path / "linked"
    linked.mkdir()
    winapi.CreateJunction(str(other), str(linked / "demo"))
    with pytest.raises(svc.ServiceError, match="Verweis"):
        svc.prepare_demo(linked, "invest")
    assert not any(other.iterdir())


def test_reset_with_an_open_store_reports_instead_of_failing(tmp_path):
    workspace = svc.prepare_demo(tmp_path, "invest")
    with svc.Session(workspace):
        with pytest.raises(svc.ServiceError, match="Zurücksetzen nicht möglich"):
            svc.reset_demo(tmp_path, "invest")
    assert svc.reset_demo(tmp_path, "invest").db_path.exists()


def test_broken_marker_is_reported(tmp_path):
    workspace = svc.prepare_demo(tmp_path, "invest")
    (workspace.directory / svc.DEMO_MARKER).write_text("{", encoding="utf-8")
    with pytest.raises(svc.ServiceError, match="nicht lesbar"):
        svc.prepare_demo(tmp_path, "invest")


def test_demo_refuses_a_directory_inside_the_repository():
    with pytest.raises(svc.ServiceError, match="im Repository"):
        svc.prepare_demo(Path(__file__).resolve().parents[2] / "artifacts" / "mr6-demo", "invest")


# --- display currency (MR2-10, decision 24.12.2026) ----------------------------------


class SwitchedPort:
    """The demo port with a failing or foreign-source FX observation for the display probe."""

    def __init__(self, base, *, fail=False, source=None):
        self.base, self.fail, self.source = base, fail, source

    def snapshot(self, symbols, **kwargs):
        if self.fail:
            raise MarketDataUnavailable("PROVIDER_DOWN", "test")
        snapshot = self.base.snapshot(symbols, **kwargs)
        if self.source:
            fx = {code: replace(rate, source=self.source) for code, rate in snapshot.fx.items()}
            snapshot = replace(snapshot, source=self.source, fx=fx)
        return snapshot

    def strategy_inputs(self, **kwargs):
        return self.base.strategy_inputs(**kwargs)


def test_display_currency_uses_the_valuation_rate_and_never_changes_the_record(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        depot = "demo-neuaufbau"
        number, _ = session.evaluate(depot)
        stored = session.repository.evaluation(depot, number)
        euro = session.evaluation_view(depot, number)
        rate = euro.display.rate
        assert euro.display.currency == "EUR" and rate is not None
        assert rate.as_of.isoformat() == stored.record["valuation"]["valuation_date"]
        assert rate.source == stored.record["valuation"]["source"]
        capital = stored.record["capital"]["strategic_capital"]
        assert dict(euro.capital)["Strategisch verwaltetes Kapital (Strategie-NAV)"] == svc.money_text(
            display_amount(capital, rate), "EUR")

        session.set_display_currency(depot, "USD")
        again, text = session.evaluate(depot)
        assert again == number and text.startswith("Unverändert")  # identical record, no new version
        dollar = session.evaluation_view(depot, number)
        assert dollar.display.rate is None and dollar.display.currency == "USD"
        assert dict(dollar.capital)["Strategisch verwaltetes Kapital (Strategie-NAV)"] == svc.money_text(capital, "USD")

        session.set_display_currency(depot, "EUR")
        assert session.evaluate(depot)[0] == number
        assert session.repository.evaluation(depot, number).record_sha256 == stored.record_sha256

        base = session.port
        session.port = SwitchedPort(base, fail=True)
        down = session.evaluation_view(depot, number)
        assert down.display.currency == "USD" and "nicht abrufbar" in down.display.note
        session.port = SwitchedPort(base, source="other source")
        foreign = session.evaluation_view(depot, number)
        assert foreign.display.currency == "USD" and "fremder Quelle" in foreign.display.note
        with pytest.raises(svc.ServiceError):
            session.set_display_currency(depot, "CHF")


def test_strategy_currency_texts_are_labelled_next_to_display_values(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        for depot in ("demo-neuaufbau", "demo-umschichtung"):
            number, _ = session.evaluate(depot)
            view = session.evaluation_view(depot, number)
            assert view.display.currency == "EUR"
            cash = [row for row in view.limits if row["Grenze"] == "Cash"]
            assert cash and all(row["Wert"].endswith(" USD") and row["Grenzwert"] == "≥ 0 USD" for row in cash)
            assert all("Gründe (Beträge in USD)" in row.cells for row in view.measures)
            assert all("Gründe" not in key or key == "Gründe (Beträge in USD)" for row in view.measures
                       for key in row.cells)


def test_holdings_view_shows_display_values_from_the_valuation(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        view = session.holdings_view("demo-umschichtung")
        assert "Anzeige in EUR" in view.display_note
        assert "Wert (EUR)" in view.lines[0]
        assert any("FX-abhängig" in line["Hinweis"] for line in view.lines)


# --- holdings, import, export ----------------------------------------------------------


def test_manual_entry_import_and_export(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        depot = session.create_depot("bereich-a", "Mein Testdepot", strategy_key="balanced_v2",
                                     valid_from=date(2026, 1, 1))
        assert depot == "mein-testdepot"
        assert session.create_depot("bereich-a", "Mein Testdepot", strategy_key="balanced_v2",
                                    valid_from=date(2026, 1, 1)) == "mein-testdepot-2"
        with pytest.raises(svc.ServiceError, match="bewusst leer"):
            session.save_holdings(depot, as_of=date(2026, 12, 22), explicit_empty=False, positions=[],
                                  cash=[{"Betrag": "100", "Währung": "USD"}], correction_reason="",
                                  expected_predecessor=None)
        text, hints = session.save_holdings(
            depot, as_of=date(2026, 12, 22), explicit_empty=False,
            positions=[{"Symbol": "ZZAA", "Menge": "2,5", "Abrechnungswährung": None},
                       {"Symbol": "ZZXU", "Menge": "1", "Abrechnungswährung": "eur"},
                       {"Symbol": None, "Menge": float("nan"), "Abrechnungswährung": None}],
            cash=[{"Betrag": "100,5", "Währung": "usd"}], correction_reason="  ", expected_predecessor=None)
        assert text == "Revision 1 gespeichert." and any(h.startswith("ZZXU") for h in hints)
        revision = session.repository.latest_revision(depot)
        assert [(p.symbol, p.quantity, p.settlement_currency) for p in revision.content.positions] == [
            ("ZZAA", Decimal("2.5"), None), ("ZZXU", Decimal(1), "EUR")]
        assert revision.correction_reason is None and revision.origin == "manual"
        with pytest.raises(svc.ServiceError, match="zwischenzeitlich"):
            session.save_holdings(depot, as_of=date(2026, 12, 22), explicit_empty=True, positions=[],
                                  cash=[], correction_reason="", expected_predecessor=None)

        name, csv_text = session.export_csv(depot)
        assert name == "mein-testdepot-bestand-2026-12-22.csv"
        preview = session.preview_import(depot, csv_text.encode("utf-8"))
        assert preview.ok and preview.unchanged and preview.expected_predecessor == 1
        assert session.apply_import(depot, preview).startswith("Unverändert")  # no duplication
        changed = csv_text.replace("position,ZZAA,2.5", "position,ZZAA,3")
        preview = session.preview_import(depot, changed.encode("utf-8"))
        assert preview.ok and not preview.unchanged
        assert session.apply_import(depot, preview) == "Import als Revision 2 gespeichert."
        assert session.repository.latest_revision(depot).origin == "import"
        with pytest.raises(svc.ServiceError, match="zwischenzeitlich"):
            session.apply_import(depot, preview)  # stale preview: predecessor changed meanwhile
        bad = session.preview_import(depot, changed.replace("currency=USD", "currency=EUR").encode("utf-8"))
        assert not bad.ok and "Strategiewährung" in bad.error
        with pytest.raises(svc.ServiceError):
            session.apply_import(depot, bad)
        assert session.export_csv("demo-ohne-bestand") is None
        history = session.revision_history(depot)
        assert [row["Revision"] for row in history] == [2, 1]


@pytest.mark.parametrize("text, message", [
    *[(text, "Zahl nicht eindeutig") for text in ("1.000", "1.5", "16.071", "-1.000", "1.000,5", "1 000", "12,5,0")],
    *[(text, "Keine gültige Zahl") for text in ("abc", "1e3", ",5", "12 Stück")],
])
def test_numbers_outside_the_german_input_format_are_refused(tmp_path, text, message):
    with svc.Session.open("invest", tmp_path) as session:
        with pytest.raises(svc.ServiceError, match=f"{message}.*Komma als Dezimaltrennzeichen") as error:
            session.save_holdings("demo-ohne-bestand", as_of=date(2026, 12, 22), explicit_empty=False,
                                  positions=[{"Symbol": "ZZAA", "Menge": text}], cash=[], correction_reason="",
                                  expected_predecessor=None)
        assert text in str(error.value) and "Menge ZZAA" in str(error.value)
        assert session.repository.latest_revision("demo-ohne-bestand") is None


def test_german_decimals_and_a_blank_cash_row_are_accepted(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        session.save_holdings("demo-ohne-bestand", as_of=date(2026, 12, 22), explicit_empty=False,
                              positions=[{"Symbol": "ZZAA", "Menge": "0,125"}, {"Symbol": "ZZAB", "Menge": "12,500"},
                                         {"Symbol": "ZZAC", "Menge": "1000"}, {"Symbol": "ZZBA", "Menge": "1,0005"},
                                         {"Symbol": "ZZCA", "Menge": "16,071"}],
                              cash=[{"Betrag": "", "Währung": ""}], correction_reason="", expected_predecessor=None)
        content = session.repository.latest_revision("demo-ohne-bestand").content
        assert {p.symbol: p.quantity for p in content.positions} == {
            "ZZAA": Decimal("0.125"), "ZZAB": Decimal("12.5"), "ZZAC": Decimal(1000), "ZZBA": Decimal("1.0005"),
            "ZZCA": Decimal("16.071")}
        assert content.cash == ()
        with pytest.raises(svc.ServiceError, match="Cash-Beträge dürfen nicht negativ sein"):
            session.save_holdings("demo-ohne-bestand", as_of=date(2026, 12, 22), explicit_empty=True, positions=[],
                                  cash=[{"Betrag": "-5", "Währung": "USD"}], correction_reason="",
                                  expected_predecessor=1)
        with pytest.raises(svc.ServiceError, match="Zahl nicht eindeutig"):
            session.update_settings("demo-ohne-bestand", fee_bps="1.000", slippage_bps="0", tolerance_pp="0,15",
                                    cost_mode="included", expected_version=1)
        with pytest.raises(svc.ServiceError, match="Zahl nicht eindeutig"):
            session.update_settings("demo-ohne-bestand", fee_bps="10", slippage_bps="5", tolerance_pp="0.15",
                                    cost_mode="included", expected_version=1)


def test_prefilled_values_use_the_input_format_and_save_unchanged(tmp_path):
    """N1: the form's own prefill (three decimals, cash, settings) is accepted as it stands."""
    depot = "demo-ausgerichtet"
    with svc.Session.open("invest", tmp_path) as session:
        view = session.holdings_view(depot)
        quantities = {row["Symbol"]: row["Menge"] for row in view.positions}
        assert quantities["ZZAC"] == "16,071" and quantities["ZZBA"] == "11,775"
        assert view.cash == [{"Betrag": "0,7", "Währung": "USD"}]
        before = session.repository.latest_revision(depot)
        text, _ = session.save_holdings(depot, as_of=view.as_of, explicit_empty=view.explicit_empty,
                                        positions=view.positions, cash=view.cash, correction_reason="",
                                        expected_predecessor=view.revision_no)
        assert text.startswith("Unverändert")
        cash = [{"Betrag": "100,25", "Währung": "USD"}]
        text, _ = session.save_holdings(depot, as_of=view.as_of, explicit_empty=view.explicit_empty,
                                        positions=view.positions, cash=cash, correction_reason="Einzahlung",
                                        expected_predecessor=view.revision_no)
        assert text.startswith(f"Revision {view.revision_no + 1}")
        after = session.repository.latest_revision(depot).content
        assert after.positions == before.content.positions
        assert [(m.amount, m.currency) for m in after.cash] == [(Decimal("100.25"), "USD")]

        values = session.settings_view(depot)
        assert values["tolerance_pp"] == "0,15"
        assert session.update_settings(depot, fee_bps=values["fee_bps"], slippage_bps=values["slippage_bps"],
                                       tolerance_pp=values["tolerance_pp"], cost_mode=values["cost_mode"],
                                       expected_version=values["version"]) == "Unverändert."
        _, csv_text = session.export_csv(depot)
        assert "16.071" in csv_text and "16,071" not in csv_text  # the CSV exchange format is unchanged


def test_import_preview_is_bound_to_its_depot_and_to_the_revision_seen(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        _, text = session.export_csv("demo-neuaufbau")
        preview = session.preview_import("demo-ausgerichtet", text.encode("utf-8"))
        with pytest.raises(svc.ServiceError, match="anderen Depot"):
            session.apply_import("demo-neuaufbau", preview)
        with pytest.raises(svc.ServiceError, match="zwischenzeitlich"):
            session.apply_import("demo-ausgerichtet", preview, expected_predecessor=None)
        assert session.repository.latest_revision("demo-ausgerichtet").revision_no == 1


def test_editor_rows_may_come_as_a_dataframe(tmp_path):
    pd = pytest.importorskip("pandas")
    with svc.Session.open("invest", tmp_path) as session:
        rows = pd.DataFrame([{"Symbol": "ZZAA", "Menge": "1", "Abrechnungswährung": None},
                             {"Symbol": None, "Menge": None, "Abrechnungswährung": None}])
        cash = pd.DataFrame([{"Betrag": "5", "Währung": "USD"}])
        text, _ = session.save_holdings("demo-ohne-bestand", as_of=date(2026, 12, 22), explicit_empty=False,
                                        positions=rows, cash=cash, correction_reason="Ersterfassung",
                                        expected_predecessor=None)
        assert text == "Revision 1 gespeichert."


# --- settings, strategy, evaluations, editing -------------------------------------------


def test_settings_change_outdates_the_proposal_and_editing_changes_nothing_else(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        depot = "demo-neuaufbau"
        number, _ = session.evaluate(depot)
        view = session.evaluation_view(depot, number)
        assert view.current and view.editing == "offen" and view.expected_event_no == 0
        revision = session.repository.latest_revision(depot)
        text = session.set_editing(depot, number, "partial", note="ZZAC gekauft", expected_event_no=0)
        assert "Bestand bleibt unverändert" in text
        after = session.evaluation_view(depot, number)
        assert after.current and after.editing == "teilweise umgesetzt" and after.expected_event_no == 1
        assert session.repository.latest_revision(depot) == revision
        with pytest.raises(svc.ServiceError, match="zwischenzeitlich"):
            session.set_editing(depot, number, "complete", expected_event_no=0)

        values = session.settings_view(depot)
        with pytest.raises(svc.ServiceError):
            session.update_settings(depot, fee_bps="-1", slippage_bps="5", tolerance_pp="0,15",
                                    cost_mode="included", expected_version=values["version"])
        assert session.update_settings(depot, fee_bps="10", slippage_bps="5", tolerance_pp="0,15",
                                       cost_mode="included", expected_version=values["version"]) == "Unverändert."
        text = session.update_settings(depot, fee_bps="0", slippage_bps="0", tolerance_pp="0,2",
                                       cost_mode="display_only", expected_version=values["version"])
        assert "Version 2" in text
        outdated = session.evaluation_view(depot, number)
        assert not outdated.current
        assert svc.REASON_TEXT["SETTINGS_CHANGED"] in outdated.validity_reasons
        notice, current = session.overview_notice(depot)
        assert not current and "Letzte erfolgreiche Auswertung" in notice
        assert session.settings_view(depot)["cost_mode"] == "display_only"


def test_editing_only_for_proposals_with_action_required(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        number, _ = session.evaluate("demo-ausgerichtet")
        view = session.evaluation_view("demo-ausgerichtet", number)
        assert view.editing_status is None
        with pytest.raises(svc.ServiceError, match="Handlungsbedarf"):
            session.set_editing("demo-ausgerichtet", number, "complete", expected_event_no=0)


def test_simulation_is_never_a_proposal(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        depot = "demo-neuaufbau"
        number, text = session.simulate(depot, date(2026, 12, 18), "Rückblick")
        view = session.evaluation_view(depot, number)
        assert view.kind == "simulation" and view.simulation_reason == "Rückblick"
        assert view.editing_status is None and not view.current
        assert [item.kind for item in session.evaluation_items(depot)] == ["simulation"]
        assert session.evaluation_items(depot, kinds=("proposal",)) == []
        assert session.overview_notice(depot) == ("Noch keine reguläre Auswertung.", False)
        default_reason = session.evaluation_view(depot, session.simulate(depot, date(2026, 12, 17))[0])
        assert "gewählten Stichtag 2026-12-17" in default_reason.simulation_reason


def test_strategy_change_needs_the_confirmed_notice(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        depot = "demo-umschichtung"
        view = session.assignment_view(depot)
        assert view["latest_no"] == 1 and view["notice"] == svc.STRATEGY_CHANGE_NOTICE
        with pytest.raises(svc.ServiceError, match="bestätigen"):
            session.assign_strategy(depot, "balanced_v2", date(2026, 12, 1), confirmed=False, expected_no=1)
        with pytest.raises(svc.ServiceError, match="Unbekannte Strategie"):
            session.assign_strategy(depot, "other", date(2026, 12, 1), confirmed=True, expected_no=1)
        text, hints = session.assign_strategy(depot, "balanced_v2", date(2027, 1, 4), confirmed=True,
                                              expected_no=1)
        assert text.startswith("Zuordnung 2") and any(h.startswith("ZZXU") for h in hints)
        rows = session.assignment_view(depot)["rows"]
        assert [(r["Nr."], r["Zustand"]) for r in rows] == [(2, "wartet bis Gültigkeitsdatum"), (1, "wirksam")]
        with pytest.raises(svc.ServiceError, match="zwischenzeitlich"):
            session.assign_strategy(depot, "balanced_v2", date(2027, 2, 1), confirmed=True, expected_no=1)


def test_strategy_view_shows_qualification_and_evidence_gaps(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        view = session.strategy_view("balanced_v2")
        assert view["qualification"] == "Prototyp / wirtschaftlich nicht qualifiziert"
        assert view["approval"] == "keine Freigabe dokumentiert"
        assert [row["Status"] for row in view["years"]] == ["BLOCKED_DATA", "ABORTED", "COMPLETE", "COMPLETE"]
        assert view["years"][0]["Rendite netto"] == "–" and view["gaps"]
        assert "nicht die Entwicklung Ihres eigenen Portfolios" in view["notice"]


def test_measure_filter_and_sort_use_record_values(tmp_path):
    with svc.Session.open("invest", tmp_path) as session:
        number, _ = session.evaluate("demo-umschichtung")
        view = session.evaluation_view("demo-umschichtung", number)
        record = session.repository.evaluation("demo-umschichtung", number).record
        assert [row["Titel"] for row in view.chart] == [m["symbol"] for m in record["measures"]]
        assert [row["Ist (%)"] for row in view.chart] == [round(m["current_weight"] * 100, 4)
                                                          for m in record["measures"]]
        added = svc.filter_measures(view.measures, ["neu"], svc.SORT_OPTIONS[0])
        assert [row["Titel"] for row in added] == sorted(m["symbol"] for m in record["measures"]
                                                         if m["action"] == "neu")
        assert svc.filter_measures(view.measures, ["entfernen"], svc.SORT_OPTIONS[0]) == []
        by_trade = svc.filter_measures(view.measures, [], svc.SORT_OPTIONS[3])
        trades = sorted(record["measures"], key=lambda m: (-abs(m["trade_value"]), m["symbol"]))
        assert [row["Titel"] for row in by_trade] == [m["symbol"] for m in trades]
        by_action = svc.filter_measures(view.measures, [], svc.SORT_OPTIONS[1])
        order = [svc.ACTIONS.index(row["Maßnahme"]) for row in by_action]
        assert order == sorted(order)


# --- binding, launcher and the "no calculation in the UI" rule ------------------------------


def test_runtime_guard_and_launcher_flags():
    assert svc.runtime_problem("127.0.0.1", False) == ""
    assert "gebunden" in svc.runtime_problem("", False)
    assert "gebunden" in svc.runtime_problem("0.0.0.0", False)
    assert "Nutzungsstatistik" in svc.runtime_problem("127.0.0.1", True)
    command = launcher.command(8600)
    assert "--server.address=127.0.0.1" in command and "--browser.gatherUsageStats=false" in command
    assert "--server.port=8600" in command and command[-1].startswith("--")
    with pytest.raises(ValueError):
        launcher.main(["--data-dir", str(Path(__file__).resolve().parents[2] / "artifacts")])


ALLOWED_IMPORTS = {"streamlit", "aktien_oop.assistant.app_service"}
FORBIDDEN_ATTRIBUTES = {"repository", "port", "workspace", "record"}
FORBIDDEN_CALLS = {"abs", "divmod", "float", "int", "max", "min", "pow", "round", "sum"}


def test_ui_only_calls_use_cases_and_computes_nothing():
    for path in UI_DIR.glob("*.py"):
        if path.name == "__main__.py":
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                assert {alias.name for alias in node.names} <= ALLOWED_IMPORTS, (path.name, node.lineno)
            elif isinstance(node, ast.ImportFrom):
                names = {f"{node.module}.{alias.name}" for alias in node.names}
                assert names <= ALLOWED_IMPORTS, (path.name, node.lineno)
            assert not isinstance(node, (ast.BinOp, ast.AugAssign)), (path.name, node.lineno)
            if isinstance(node, ast.Attribute):
                assert node.attr not in FORBIDDEN_ATTRIBUTES, (path.name, node.lineno)
                if isinstance(node.value, ast.Name) and node.value.id == "svc":
                    assert node.attr in svc.__all__, (path.name, node.lineno, node.attr)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
                assert node.func.id not in FORBIDDEN_CALLS, (path.name, node.lineno, node.func.id)


# --- Streamlit AppTest smoke -----------------------------------------------------------------


@pytest.fixture
def bound(monkeypatch, tmp_path):
    from streamlit import config

    previous = {name: config.get_option(name) for name in ("server.address", "browser.gatherUsageStats")}
    config.set_option("server.address", "127.0.0.1")
    config.set_option("browser.gatherUsageStats", False)
    monkeypatch.setenv(svc.DATA_DIR_ENV, str(tmp_path))
    yield tmp_path
    for name, value in previous.items():
        config.set_option(name, value)


def texts(elements):
    return [element.value for element in elements]


@pytest.mark.parametrize("address, statistics", [("", False), ("0.0.0.0", False), ("127.0.0.1", True)])
def test_app_refuses_to_run_unbound(monkeypatch, tmp_path, address, statistics):
    from streamlit import config
    from streamlit.testing.v1 import AppTest

    previous = {name: config.get_option(name) for name in ("server.address", "browser.gatherUsageStats")}
    config.set_option("server.address", address)
    config.set_option("browser.gatherUsageStats", statistics)
    monkeypatch.setenv(svc.DATA_DIR_ENV, str(tmp_path))
    try:
        app = AppTest.from_file(str(APP), default_timeout=60).run()
    finally:
        for name, value in previous.items():
            config.set_option(name, value)
    assert not app.exception
    assert any("Start abgebrochen" in text for text in texts(app.error))
    assert not app.title and not (tmp_path / "demo").exists()


def test_app_smoke_core_flow(bound):
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(APP), default_timeout=120).run()
    assert not app.exception
    assert texts(app.title) == ["Mein Portfolio"]
    assert svc.PROTOTYPE_NOTICE in texts(app.warning)
    assert any(svc.DATA_SOURCE_LABEL in text for text in texts(app.caption))
    assert app.dataframe  # holdings with valuation

    app.sidebar.radio(key="page").set_value("Meine Anlagevorschläge").run()
    assert not app.exception and svc.PROTOTYPE_NOTICE in texts(app.warning)
    depot = app.sidebar.selectbox(key="depot-bereich-a").value
    app.button(key=f"run-{depot}").click().run()
    assert not app.exception
    assert any(text.startswith("Auswertung 1 gespeichert") for text in texts(app.success))
    assert any(text.startswith("Vorschlag – hypothetisch") for text in texts(app.info))
    assert texts(app.subheader) == ["Handlungsbedarf"]
    assert any("Anzeige in EUR" in text for text in texts(app.caption))

    app.sidebar.radio(key="page").set_value("Meine Strategie").run()
    assert not app.exception
    assert any("wirtschaftlich nicht qualifiziert" in text for text in texts(app.error))

    app.sidebar.radio(key="scenario").set_value("hold").run()
    app.sidebar.radio(key="page").set_value("Meine Anlagevorschläge").run()
    depot = app.sidebar.selectbox(key="depot-bereich-a").value
    app.button(key=f"run-{depot}").click().run()
    assert not app.exception
    assert texts(app.subheader) == ["Keine Änderungen erforderlich"]
    assert (bound / "demo" / "invest").exists() and (bound / "demo" / "hold").exists()


def test_app_shows_the_new_evaluation_after_a_second_run(bound):
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(APP), default_timeout=120).run()
    app.sidebar.radio(key="page").set_value("Meine Anlagevorschläge").run()
    app.button(key="run-demo-neuaufbau").click().run()
    assert app.selectbox(key="pick-demo-neuaufbau-False").value == 1
    with svc.Session.open("invest") as other:  # a change in another window
        other.update_settings("demo-neuaufbau", fee_bps="0", slippage_bps="0", tolerance_pp="0,15",
                              cost_mode="included", expected_version=1)
    app.button(key="run-demo-neuaufbau").click().run()
    assert not app.exception
    assert app.selectbox(key="pick-demo-neuaufbau-False").value == 2
    assert not any("ältere Auswertung" in text for text in texts(app.warning))
    assert any(text.startswith("Gültigkeit: aktuell") for text in texts(app.success))
    app.selectbox(key="pick-demo-neuaufbau-False").set_value(1).run()
    assert any("ältere Auswertung" in text for text in texts(app.warning))


def test_app_refuses_a_stale_settings_form(bound):
    from streamlit.testing.v1 import AppTest

    app = AppTest.from_file(str(APP), default_timeout=120).run()
    with svc.Session.open("invest") as other:
        other.update_settings("demo-neuaufbau", fee_bps="1", slippage_bps="5", tolerance_pp="0,15",
                              cost_mode="included", expected_version=1)
    next(t for t in app.text_input if t.label == "Gebühr (Basispunkte, 0 zulässig)").input("25")
    next(b for b in app.button if b.label == "Einstellungen speichern").click().run()
    assert not app.exception
    assert any("zwischenzeitlich" in text for text in texts(app.error))
    with svc.Session.open("invest") as other:
        version, values = other.repository.settings("demo-neuaufbau")
        assert version == 2 and values.fee_bps == Decimal(1)
