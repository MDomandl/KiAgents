"""Streamlit app of the portfolio assistant prototype (plan v4 §8 MR6).

Start with ``python -m aktien_oop.assistant.ui``; the launcher binds the
server to 127.0.0.1 and switches usage statistics off, and this script
refuses to run otherwise. The script only calls ``app_service`` (use cases
and view models); it computes nothing itself.
"""

import streamlit as st

from aktien_oop.assistant import app_service as svc

PAGES = ("Mein Portfolio", "Meine Strategie", "Meine Anlagevorschläge")

st.set_page_config(page_title="Portfolio-Assistent (Prototyp)", layout="centered")


def facts(pairs):
    st.dataframe([{"Angabe": key, "Wert": value} for key, value in pairs], hide_index=True, width="stretch")


def table(rows):
    if rows:
        st.dataframe(rows, hide_index=True, width="stretch")


def flash():
    message = st.session_state.pop("flash", None)
    if message:
        st.success(message[0])
        for hint in message[1]:
            st.warning(hint)


def seen(name, current):
    """The state the user saw in the previous run (MR6-04): a change in between is then refused by
    compare-and-swap instead of being overwritten unseen. Form keys stay stable, so a submit is never lost."""
    previous = st.session_state.get(name, current)
    st.session_state[name] = current
    return previous


def done(text, hints=()):
    st.session_state["flash"] = (text, list(hints))
    st.rerun()


def banner(session):
    st.warning(svc.PROTOTYPE_NOTICE)
    st.caption(f"{svc.DATA_SOURCE_LABEL} · {session.scenario_title} · Beobachtungszeitpunkt "
               f"{session.observed_at.isoformat()} (gepinnt; auch die Zeitstempel von Eingaben)")


def choose_depot(session):
    areas = session.areas()
    if not areas:
        st.sidebar.info("Noch kein Bereich angelegt.")
        return None
    area_ids = [area_id for area_id, _ in areas]
    names = dict(areas)
    area_id = st.sidebar.selectbox("Bereich", area_ids, format_func=names.get, key="area")
    depots = session.depots(area_id)
    if not depots:
        st.sidebar.info("In diesem Bereich gibt es noch kein Depot.")
        return None
    depot_names = dict(depots)
    return st.sidebar.selectbox("Depot", [depot_id for depot_id, _ in depots], format_func=depot_names.get,
                                key=f"depot-{area_id}")


# --- Mein Portfolio ------------------------------------------------------------------


def portfolio_page(session, depot_id):
    tabs = st.tabs(["Bestand", "Erfassen/Korrigieren", "Import/Export", "Einstellungen", "Bereiche & Depots"])
    with tabs[0]:
        holdings_tab(session, depot_id)
    with tabs[1]:
        edit_tab(session, depot_id)
    with tabs[2]:
        exchange_tab(session, depot_id)
    with tabs[3]:
        settings_tab(session, depot_id)
    with tabs[4]:
        admin_tab(session)


def holdings_tab(session, depot_id):
    if depot_id is None:
        st.info("Bitte zuerst einen Bereich und ein Depot anlegen.")
        return
    st.info(svc.VIEW_LABELS["actual"])
    view = session.holdings_view(depot_id)
    if not view.known:
        st.error(view.summary)
        return
    facts(view.revision)
    for hint in view.hints:
        st.warning(hint)
    if view.hint_problem:
        st.warning(view.hint_problem)
    table(view.lines)
    st.markdown(f"**{view.summary}** · Gesamtdepotwert: {view.total}")
    if view.display_note:
        st.caption(view.display_note)
    facts(view.data_state)
    with st.expander("Revisionshistorie"):
        table(session.revision_history(depot_id))


def edit_tab(session, depot_id):
    if depot_id is None:
        return
    view = session.holdings_view(depot_id)
    st.caption("Tatsächlich vorhandene Positionen und Cash erfassen. Jede Änderung erzeugt eine neue Revision; "
               "frühere Stände und Auswertungen bleiben unverändert.")
    positions = view.positions or [{"Symbol": "", "Menge": "", "Abrechnungswährung": ""}]
    cash = view.cash or [{"Betrag": "", "Währung": ""}]
    key = f"{depot_id}-{view.revision_no}"
    expected = seen(f"seen-revision-{depot_id}", view.revision_no)
    with st.form(f"edit-{depot_id}"):
        as_of = st.date_input("Bestandsstichtag", value=view.as_of or session.today(), max_value=session.today(),
                              format="DD.MM.YYYY")
        explicit_empty = st.checkbox("Bestand ist bewusst leer (nur Cash)", value=view.explicit_empty)
        st.caption(svc.NUMBER_HINT)
        st.markdown("Positionen")
        position_rows = st.data_editor(positions, num_rows="dynamic", key=f"positions-{key}",
                                       column_config={name: st.column_config.TextColumn(name)
                                                      for name in ("Symbol", "Menge", "Abrechnungswährung")})
        st.markdown("Cash je Währung")
        cash_rows = st.data_editor(cash, num_rows="dynamic", key=f"cash-{key}",
                                   column_config={name: st.column_config.TextColumn(name)
                                                  for name in ("Betrag", "Währung")})
        reason = st.text_input("Grund der Änderung (optional, z. B. Kauf umgesetzt oder Korrektur)")
        if st.form_submit_button("Bestand speichern"):
            try:
                text, hints = session.save_holdings(depot_id, as_of=as_of, explicit_empty=explicit_empty,
                                                    positions=position_rows, cash=cash_rows,
                                                    correction_reason=reason,
                                                    expected_predecessor=expected)
            except svc.ServiceError as error:
                st.error(str(error))
            else:
                done(text, hints)


def exchange_tab(session, depot_id):
    if depot_id is None:
        return
    st.markdown("**Import** (Format `aktien_oop.holdings.v1`) – die Datei wird vor der Übernahme geprüft.")
    upload = st.file_uploader("CSV-Datei", type=["csv"], key=f"upload-{depot_id}")
    if upload is not None:
        preview = session.preview_import(depot_id, upload.getvalue())
        expected = seen(f"seen-import-{depot_id}", preview.expected_predecessor)
        if not preview.ok:
            st.error(preview.error)
        else:
            st.markdown(f"Stichtag {preview.as_of} · {preview.status}")
            table(preview.rows)
            for hint in preview.hints:
                st.warning(hint)
            if preview.unchanged:
                st.info("Die Datei entspricht dem aktuellen Bestand – ein Import ändert nichts.")
            if st.button("Als neuen Bestand übernehmen", key=f"apply-{depot_id}"):
                try:
                    done(session.apply_import(depot_id, preview, expected_predecessor=expected))
                except svc.ServiceError as error:
                    st.error(str(error))
    st.markdown("**Export**")
    exported = session.export_csv(depot_id)
    if exported is None:
        st.caption("Kein Bestand erfasst – nichts zu exportieren.")
    else:
        st.download_button("Bestand als CSV herunterladen", exported[1], file_name=exported[0], mime="text/csv")


def settings_tab(session, depot_id):
    if depot_id is None:
        return
    values = session.settings_view(depot_id)
    modes = list(values["cost_modes"])
    expected = seen(f"seen-settings-{depot_id}", values["version"])
    with st.form(f"settings-{depot_id}"):
        st.caption(f"Einstellungsversion {values['version']} · Strategiewährung {values['strategy_currency']}")
        st.caption(svc.NUMBER_HINT)
        fee = st.text_input("Gebühr (Basispunkte, 0 zulässig)", value=values["fee_bps"])
        slippage = st.text_input("Slippage (Basispunkte, 0 zulässig)", value=values["slippage_bps"])
        tolerance = st.text_input("Handelstoleranz (Prozentpunkte)", value=values["tolerance_pp"])
        mode = st.radio("Kostenmodus", modes, index=modes.index(values["cost_mode"]),
                        format_func=values["cost_modes"].get)
        if st.form_submit_button("Einstellungen speichern"):
            try:
                done(session.update_settings(depot_id, fee_bps=fee, slippage_bps=slippage, tolerance_pp=tolerance,
                                             cost_mode=mode, expected_version=expected))
            except svc.ServiceError as error:
                st.error(str(error))
    currencies = list(svc.DISPLAY_CURRENCIES)
    with st.form(f"display-{depot_id}"):
        code = st.selectbox("Anzeigewährung (nur Darstellung)", currencies,
                            index=currencies.index(values["display_currency"])
                            if values["display_currency"] in currencies else 0)
        if st.form_submit_button("Anzeigewährung übernehmen"):
            try:
                done(session.set_display_currency(depot_id, code))
            except svc.ServiceError as error:
                st.error(str(error))


def admin_tab(session):
    with st.form("new-area"):
        name = st.text_input("Neuer Bereich (Name)")
        if st.form_submit_button("Bereich anlegen"):
            try:
                session.create_area(name)
            except svc.ServiceError as error:
                st.error(str(error))
            else:
                done(f"Bereich „{name.strip()}“ angelegt.")
    areas = session.areas()
    if not areas:
        return
    names = dict(areas)
    with st.form("new-depot"):
        area_id = st.selectbox("Bereich", list(names), format_func=names.get)
        depot_name = st.text_input("Neues Depot (Name)")
        strategies = dict(session.strategies())
        strategy = st.selectbox("Strategie", list(strategies), format_func=strategies.get)
        valid_from = st.date_input("Strategie gilt ab", value=session.today(), format="DD.MM.YYYY")
        st.caption(svc.STRATEGY_CHANGE_NOTICE)
        if st.form_submit_button("Depot anlegen"):
            try:
                session.create_depot(area_id, depot_name, strategy_key=strategy, valid_from=valid_from)
            except svc.ServiceError as error:
                st.error(str(error))
            else:
                done(f"Depot „{depot_name.strip()}“ angelegt. Bestand unter „Erfassen/Korrigieren“ eintragen.")
    with st.form("rename"):
        target = st.selectbox("Bereich umbenennen", list(names), format_func=names.get)
        new_name = st.text_input("Neuer Name des Bereichs")
        if st.form_submit_button("Bereich umbenennen"):
            try:
                session.rename_area(target, new_name)
            except svc.ServiceError as error:
                st.error(str(error))
            else:
                done("Bereich umbenannt.")
    labels = {depot_id: session.depot_label(depot_id) for depot_id, _ in session.depots()}
    if labels:
        with st.form("rename-depot"):
            target = st.selectbox("Depot umbenennen", list(labels), format_func=labels.get)
            new_name = st.text_input("Neuer Name des Depots")
            if st.form_submit_button("Depot umbenennen"):
                try:
                    session.rename_depot(target, new_name)
                except svc.ServiceError as error:
                    st.error(str(error))
                else:
                    done("Depot umbenannt.")


# --- Meine Strategie -----------------------------------------------------------------


def strategy_page(session, depot_id):
    assignment = None if depot_id is None else session.assignment_view(depot_id)
    key = (assignment or {}).get("current_key") or "balanced_v2"
    view = session.strategy_view(key)
    st.subheader(view["title"])
    st.error(f"Qualifikation: {view['qualification']} · Freigabe: {view['approval']}")
    st.write(view["description"])
    facts(view["facts"])
    st.markdown("**Historische Strategiebewertung**")
    st.info(view["notice"])
    facts(view["evidence"])
    table(view["years"])
    for gap in view["gaps"]:
        st.caption(f"Lücke: {gap}")
    if assignment is None:
        return
    st.markdown("**Zuordnung dieses Depots**")
    table(assignment["rows"])
    st.info(assignment["notice"])
    strategies = dict(session.strategies())
    expected = seen(f"seen-assignment-{depot_id}", assignment["latest_no"])
    with st.form(f"assign-{depot_id}"):
        strategy = st.selectbox("Strategie", list(strategies), format_func=strategies.get)
        valid_from = st.date_input("Gültig ab", value=session.today(), format="DD.MM.YYYY")
        confirmed = st.checkbox("Ich habe den Hinweis zum Strategiewechsel gelesen und ändere die Zuordnung bewusst.")
        if st.form_submit_button("Zuordnung speichern"):
            try:
                text, hints = session.assign_strategy(depot_id, strategy, valid_from, confirmed=confirmed,
                                                      expected_no=expected)
            except svc.ServiceError as error:
                st.error(str(error))
            else:
                done(text, hints)


# --- Meine Anlagevorschläge ----------------------------------------------------------


def show(depot_id, number, *, simulation):
    """After a run the new record is the one shown (MR6-02), not the previously selected one."""
    if simulation:
        st.session_state[f"sims-{depot_id}"] = True
    else:
        st.session_state[f"pick-{depot_id}-False"] = number
    st.session_state[f"pick-{depot_id}-True"] = number


def proposals_page(session, depot_id):
    if depot_id is None:
        st.info("Bitte zuerst ein Depot anlegen.")
        return
    notice, current = session.overview_notice(depot_id)
    if current:
        st.success(notice)
    else:
        st.warning(notice)
    if st.button("Jetzt auswerten", type="primary", key=f"run-{depot_id}"):
        try:
            number, text = session.evaluate(depot_id)
        except svc.ServiceError as error:
            st.error(str(error))
        else:
            show(depot_id, number, simulation=False)
            done(text)
    with st.expander("Simulation zu einem gewählten Stichtag (kein Vorschlag)"):
        with st.form(f"simulate-{depot_id}"):
            day = st.date_input("Bewertungsstichtag", value=session.today(), max_value=session.today(),
                                format="DD.MM.YYYY")
            reason = st.text_input("Anlass (optional)")
            if st.form_submit_button("Simulation berechnen"):
                try:
                    number, text = session.simulate(depot_id, day, reason)
                except svc.ServiceError as error:
                    st.error(str(error))
                else:
                    show(depot_id, number, simulation=True)
                    done(text)
    show_simulations = st.checkbox("Simulationen anzeigen", value=False, key=f"sims-{depot_id}")
    kinds = ("proposal", "simulation") if show_simulations else ("proposal",)
    items = session.evaluation_items(depot_id, kinds=kinds)
    if not items:
        st.caption("Noch keine Auswertung gespeichert.")
        return
    labels = {item.evaluation_no: item.label for item in items}
    number = st.selectbox("Auswertung", list(labels), format_func=labels.get, key=f"pick-{depot_id}-{show_simulations}")
    if number != items[0].evaluation_no:
        st.warning(f"Sie betrachten eine ältere Auswertung. Die neueste ist Nr. {items[0].evaluation_no}.")
    evaluation_detail(session, depot_id, session.evaluation_view(depot_id, number))


def evaluation_detail(session, depot_id, view):
    if view.kind == "simulation":
        st.warning(f"{view.kind_label}. Anlass: {view.simulation_reason}")
    else:
        st.info(view.kind_label)
    st.subheader(view.status_text)
    st.write(view.summary)
    if view.detail:
        st.caption(f"Detail: {view.detail}")
    if view.current:
        st.success(f"Gültigkeit: {view.validity}")
    else:
        st.warning(f"Gültigkeit: {view.validity}")
    for reason in view.validity_reasons:
        st.caption(f"• {reason}")
    if view.editing is not None:
        st.caption(f"Bearbeitungsstatus: {view.editing} (unabhängig von der Gültigkeit)")
    st.caption(f"Strategie {view.strategy} · {view.qualification} · Kostenmodus: {view.cost_mode}")
    if view.display.note:
        st.caption(view.display.note)
    facts(view.dates)
    if view.capital:
        facts(view.capital)
    for note in view.notes:
        st.caption(note)
    if view.measures:
        st.markdown("**Maßnahmen** (Gegenwert > 0 Kauf, < 0 Verkauf; rechnerisch, ohne Stückelung)")
        actions = st.multiselect("Maßnahmen filtern", list(svc.ACTIONS), key=f"filter-{depot_id}-{view.evaluation_no}")
        sort = st.selectbox("Sortierung", list(svc.SORT_OPTIONS), key=f"sort-{depot_id}-{view.evaluation_no}")
        table(svc.filter_measures(view.measures, actions, sort))
        st.markdown(f"**Ist und Soll je Titel** – {svc.VIEW_LABELS['actual']}; {svc.VIEW_LABELS['target']}")
        st.bar_chart(view.chart, x="Titel", y=["Ist (%)", "Soll (%)"], stack=False, horizontal=True)
    if view.limits:
        st.markdown("**Portfoliogrenzen**")
        table(view.limits)
    if view.costs:
        st.markdown("**Kosten**")
        facts(view.costs)
    if view.foreign:
        st.markdown("**Fremdtitel**")
        table(view.foreign)
    if view.conventions:
        with st.expander("Angewandte Konventionen"):
            table(view.conventions)
    with st.expander("Bewertung je Position"):
        table(view.valuation_lines)
    with st.expander("Berechnungsgrundlage"):
        facts(view.settings)
        facts(view.holdings)
        facts(view.frozen)
        facts(view.provenance)
    if view.editing_status is not None:
        editing_form(session, depot_id, view)


def editing_form(session, depot_id, view):
    statuses = list(svc.EDITING_TEXT)
    expected = seen(f"seen-editing-{depot_id}-{view.evaluation_no}", view.expected_event_no)
    with st.form(f"editing-{depot_id}-{view.evaluation_no}"):
        st.markdown("**Bearbeitung vermerken** – ändert weder den Bestand noch die Gültigkeit")
        status = st.radio("Status", statuses, index=statuses.index(view.editing_status),
                          format_func=svc.EDITING_TEXT.get, horizontal=True)
        note = st.text_input("Notiz (optional)")
        if st.form_submit_button("Status speichern"):
            try:
                done(session.set_editing(depot_id, view.evaluation_no, status, note=note,
                                         expected_event_no=expected))
            except svc.ServiceError as error:
                st.error(str(error))
    if view.editing_history:
        with st.expander("Bearbeitungsverlauf"):
            table(view.editing_history)


# --- main ----------------------------------------------------------------------------


def main():
    problem = svc.runtime_problem(st.get_option("server.address"), st.get_option("browser.gatherUsageStats"))
    if problem:
        st.error(problem)
        st.stop()
    scenarios = list(svc.SCENARIOS)
    scenario = st.sidebar.radio("Datenstand", scenarios, format_func=lambda key: svc.SCENARIOS[key].title,
                                key="scenario")
    st.sidebar.caption(svc.SCENARIOS[scenario].description)
    try:
        session = svc.Session.open(scenario)
    except svc.ServiceError as error:
        st.error(str(error))
        if st.button("Demo zurücksetzen"):
            try:
                svc.reset_demo(None, scenario)
            except svc.ServiceError as reset_error:
                st.error(str(reset_error))
            else:
                st.rerun()
        st.stop()
    try:
        page = st.sidebar.radio("Bereich der App", PAGES, key="page")
        depot_id = choose_depot(session)
        st.title(page)
        banner(session)
        flash()
        if page == PAGES[0]:
            portfolio_page(session, depot_id)
        elif page == PAGES[1]:
            strategy_page(session, depot_id)
        else:
            proposals_page(session, depot_id)
        st.sidebar.divider()
        if st.sidebar.button("Demo zurücksetzen", help="Löscht nur die Daten dieses Demo-Datenstands."):
            session.close()
            try:
                svc.reset_demo(None, scenario)
            except svc.ServiceError as error:
                st.sidebar.error(str(error))
            else:
                done("Demo-Datenstand zurückgesetzt.")
    finally:
        session.close()


main()
