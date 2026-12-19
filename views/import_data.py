import json
import re

import pandas as pd
import streamlit as st

from outlet_insights import db, importer, layout_ai, ui
from outlet_insights.column_rules import FIELDS
from outlet_insights.config import REVIEW_SOURCES
from outlet_insights.parsing import clean_text

settings, path = ui.current()
outlets = db.outlets(path)
NOT_IN_FILE, CHOOSE, SKIP = "(not in this file)", "Choose...", "Leave these rows out"
AUTOMATIC = "Work it out for me"
KINDS = {"Sales": "sales", "Wastage": "wastage", "Customer reviews": "reviews", "Item list and costs": "items"}

st.title("Import data")
if settings.demo_mode:
    st.warning("Demo mode is on, so anything imported here goes into the demo data and is lost when the demo is refreshed. "
               "Switch demo mode off in Settings before importing your own files.", icon=":material/science:")
with st.container():  # a fixed slot, so that the tabs below do not move
    if done := st.session_state.pop("import_message", None):
        st.success(done)
        if st.session_state.pop("just_imported", None):
            st.page_link("views/insights.py", label="**See what the data shows**", icon=":material/lightbulb:")


@st.cache_data(show_spinner="Reading the file...", max_entries=3)
def read(name: str, content: bytes):
    return importer.read_file(name, content)


@st.cache_data(show_spinner="This layout is new. The AI is reading it...", max_entries=10)
def read_with_ai(name: str, content: bytes, sheet: str, kind: str | None, model: str):
    return layout_ai.read_layout(read(name, content)[sheet], ui.ready_client(settings), kind)


def offer_outlets(names: dict[str, str | None]) -> None:
    """Take outlet names from the file. On a fresh start this happens by itself, later only on request."""
    new = {n: p for n, p in names.items() if n.lower() not in {o.lower() for o in outlets}}
    if not new:
        return
    unused = set(db.unused_outlets(path))
    fresh = all(db.PLACEHOLDER.fullmatch(o) and o in unused for o in outlets)
    shown = ", ".join(ui.safe_markdown(n) for n in new)
    if (fresh and len(new) <= db.MAX_OUTLETS) or st.button(f"Set up the outlets from this file: {shown}"):
        try:
            db.set_up_outlets(path, new)
        except ValueError as exc:
            st.error(str(exc))
        else:
            st.rerun()


def import_panel() -> None:
    columns = st.columns([1, 2])
    choice = columns[0].radio("What is in the file?", [AUTOMATIC, *KINDS])
    kind = KINDS.get(choice)
    upload = columns[1].file_uploader("CSV or Excel file", type=["csv", "xlsx", "xlsm", "xls", "txt", "tsv", "html", "htm"])
    if upload is None:
        return
    content = upload.getvalue()
    try:
        sheets = read(upload.name, content)
    except importer.UnreadableFile as exc:
        st.error(str(exc))
        return
    sheet = next(iter(sheets)) if len(sheets) == 1 else st.selectbox("Sheet", list(sheets))
    grid = sheets[sheet]
    looks_like = importer.guess_kind(grid, sheet)
    if kind and looks_like and looks_like != kind:
        name = next(label for label, k in KINDS.items() if k == looks_like)
        st.warning(f"This file looks like **{name.lower()}**. Please change the choice on the left.", icon=":material/help:")
        chosen_name = next(label for label, k in KINDS.items() if k == kind)
        if not st.checkbox(f"No, it really is {chosen_name.lower()}", key=f"sure-{kind}-{upload.file_id}-{sheet}"):
            return
    asked_for, kind = kind, kind or looks_like
    proposal = None
    header_guess = importer.find_header(grid, kind) if kind else 0
    known = kind and importer.load_layout(path, importer.layout_key(kind, importer.headers_of(grid, header_guess)))
    if not known and layout_ai.needs_help(kind, importer.suggest_mapping(grid, header_guess, kind) if kind else {}):
        if problem := ui.model_problem(settings):
            st.warning(f"This layout is new, and the AI that could read it is not available. {problem} You can also match the columns yourself below.", icon=":material/power_off:")
        else:
            # Keep the kind the rules found only if the owner chose it: an unknown layout can fool the rules.
            proposal = read_with_ai(upload.name, content, sheet, asked_for, settings.model)
    if proposal:
        kind = proposal.kind
        st.info(f"This layout is new, so the AI matched the columns. It looks like **{next(n for n, k in KINDS.items() if k == kind).lower()}**. Please check the preview before importing.", icon=":material/auto_awesome:")
    elif kind is None:
        st.warning("The app could not work out what is in this file. Please choose it on the left.", icon=":material/help:")
        return
    elif asked_for is None:
        st.caption(f"Recognised as **{next(n for n, k in KINDS.items() if k == kind).lower()}**. If that is wrong, choose the right type on the left.")
    key = importer.file_key(kind, sheet, content)
    if previous := importer.find_import(path, key):
        st.info(f"This file was already imported on {previous['imported_at']}. Importing it again would add nothing. "
                "To import it with different settings, undo it under 'Past imports' first.", icon=":material/done_all:")
        return

    tag = key[:80]
    guess = proposal.header_row if proposal else importer.find_header(grid, kind)
    details = st.container()  # the column choices, folded away when nothing is missing
    header_row = details.number_input("Row with the column headings", 1, len(grid), guess + 1, key=f"header{tag}",
                                 help="Change this only if the column names below look wrong.") - 1
    with details.expander("File as it was read (first 15 rows)"):
        st.dataframe(pd.DataFrame([[clean_text(c) for c in row] for row in grid[:15]], index=range(1, min(len(grid), 15) + 1)), width="stretch")

    headers = importer.headers_of(grid, header_row)
    layout = importer.layout_key(kind, headers)
    tag += str(header_row)
    remembered = importer.load_layout(path, layout)
    by_ai = proposal is not None and proposal.header_row == header_row and not remembered
    mapping = remembered[0] if remembered else proposal.mapping if by_ai else importer.suggest_mapping(grid, header_row, kind)
    suggested, notes = importer.suggest_options(grid, header_row, mapping)
    options = remembered[1] if remembered else suggested
    if remembered:
        st.success("This file layout is known. Your earlier column choices are filled in. Check the preview and import.", icon=":material/bookmark_added:")
        options.swap_excel_dates = suggested.swap_excel_dates  # depends on each file, not on its layout
        options.fill_down = options.fill_down or suggested.fill_down
    for note in notes:
        st.info(note)

    ready = not layout_ai.needs_help(kind, mapping)
    chosen: dict[str, str] = {}
    matching = st.expander("Columns matched. Open to check or change them." if ready else "Match the columns", expanded=by_ai or not ready)
    columns = matching.columns(4)
    choices = [NOT_IN_FILE, *headers]
    for position, (name, field) in enumerate(FIELDS[kind].items()):
        current = mapping.get(name)
        pick = columns[position % 4].selectbox(field.label + (" *" if field.required else ""), choices,
                                               index=choices.index(current) if current in choices else 0, key=f"map-{name}{tag}")
        if pick != NOT_IN_FILE:
            chosen[name] = pick
    left_over = [h for h in headers if h not in chosen.values() and not re.fullmatch(r"Column \d+", h)]
    if left_over:
        matching.caption("Columns that are not used: " + ", ".join(map(ui.safe_markdown, left_over[:20])))
    used = [h for n, h in chosen.items() if n != "time" or h != chosen.get("date")]
    repeated = sorted({h for h in used if used.count(h) > 1})
    if repeated:
        st.warning("The same column is used more than once: " + ", ".join(map(ui.safe_markdown, repeated)))

    columns = st.columns(2)
    if "outlet" not in chosen and kind != "items":
        named = importer.title_outlet(grid, header_row)
        match = importer.match_outlet(named, outlets) if named else None
        outlet = columns[0].selectbox("Which outlet is this file for? *", [CHOOSE, *outlets], key=f"outlet{tag}",
                                      index=outlets.index(match) + 1 if match else 0)
        if named:
            st.caption(f"The file says: {ui.safe_markdown(named)}")
            if match:
                offer_outlets({named: match if db.PLACEHOLDER.fullmatch(match) else None} if db.PLACEHOLDER.fullmatch(match) else {})
            else:
                offer_outlets({named: None})
        options.default_outlet = None if outlet == CHOOSE else outlet
    if kind == "reviews" and "source" not in chosen:
        source = columns[1].selectbox("Where are these reviews from? *", [CHOOSE, *REVIEW_SOURCES], key=f"source{tag}")
        options.default_source = None if source == CHOOSE else source
    if kind != "items":
        with st.expander("Date and layout options"):
            order = st.radio("Order of numeric dates", ["Day first (31/01/2026)", "Month first (01/31/2026)"], index=int(not options.day_first), key=f"order{tag}", horizontal=True)
            options.day_first = order.startswith("Day")
            options.swap_excel_dates = st.checkbox("Fix dates where Excel swapped day and month", options.swap_excel_dates, key=f"swap{tag}")
            options.fill_down = st.checkbox("Rows without a date use the date and bill details from the row above", options.fill_down, key=f"fill{tag}")

    missing = importer.missing_fields(kind, chosen, options)
    if missing:
        st.info("Still needed: " + ", ".join(missing))
        return
    prepared = importer.prepare(grid, header_row, kind, chosen, options, outlets)
    unmatched = [u for u in prepared.unknown_outlets] + [a for a in options.outlet_aliases if a not in prepared.unknown_outlets]
    if unmatched and "outlet" in chosen:
        guesses = {name: importer.match_outlet(name, outlets) for name in unmatched}
        offer_outlets({name: g for name, g in guesses.items() if g is None or db.PLACEHOLDER.fullmatch(g)})
        st.subheader("Match the outlet names")
        picks = {}
        for number, name in enumerate(unmatched[:20]):
            known = [SKIP, *outlets]
            current = options.outlet_aliases.get(name) or importer.match_outlet(name, outlets) or SKIP
            pick = st.selectbox(f"'{ui.safe_markdown(name)}' in the file is", known, index=known.index(current) if current in known else 0, key=f"alias{number}{tag}")
            if pick != SKIP:
                picks[name] = pick
        options.outlet_aliases = picks
        prepared = importer.prepare(grid, header_row, kind, chosen, options, outlets)

    if kind == "items":
        preview_items(prepared, layout, chosen, options)
        return
    st.subheader("Preview")
    already, overlap = importer.check_existing(path, prepared, layout)
    new = len(prepared.rows) - already
    columns = st.columns(4)
    columns[0].metric("New rows", f"{new:,}")
    columns[1].metric("Already imported", f"{already:,}")
    columns[2].metric("Skipped", f"{len(prepared.skipped):,}")
    if kind == "sales" and prepared.rows:
        columns[3].metric("Total amount in file", ui.rupees(sum(r["amount"] or 0 for r in prepared.rows)), help="Compare this with the total on the POS report.")
    if check := prepared.total_check():
        agrees, difference = check
        returns = f" after {ui.rupees(prepared.returns_value)} of returns" if prepared.returns_value else ""
        if agrees:
            st.success(f"This agrees with the total in the file ({ui.rupees(prepared.file_total)}{returns}).", icon=":material/check_circle:")
        else:
            st.warning(f"The file's own total is {ui.rupees(prepared.file_total)}, which differs by {ui.rupees(abs(difference))}. "
                       "Check the amount column and the skipped rows.")
    if prepared.rows:
        days = [r["date"] for r in prepared.rows]
        st.caption(f"Dates from {pd.Timestamp(min(days)):%d %b %Y} to {pd.Timestamp(max(days)):%d %b %Y}. First rows as they will be saved:")
        frame = pd.DataFrame(prepared.rows[:50]).drop(columns="row_key")
        st.dataframe(frame, hide_index=True, width="stretch", height=250)
    for warning in prepared.warnings + overlap:
        st.warning(warning)
    if prepared.skipped:
        with st.expander(f"Skipped rows: {', '.join(f'{n} {reason}' for reason, n in prepared.skip_reasons.items())}"):
            st.dataframe(pd.DataFrame([vars(s) for s in prepared.skipped[:2000]]), hide_index=True, width="stretch",
                         column_config={"file_row": "Row in file", "reason": "Why it was skipped", "content": "Content"})
    if not prepared.rows:
        st.error("No usable rows were found. Check the heading row and the column choices above.")
        return
    if st.button(f"Import {new:,} rows" if new else "Nothing new to import", type="primary", disabled=not new):
        result = importer.commit(path, prepared, upload.name, key, layout)
        importer.save_layout(path, layout, chosen, options)
        st.session_state["import_message"] = (f"{ui.safe_markdown(upload.name)}: {result.added:,} rows added, {result.duplicates:,} already there, "
                                              f"{result.skipped:,} skipped. The column choices are saved for next time.")
        st.session_state["just_imported"] = kind
        st.rerun()


def preview_items(prepared, layout, chosen, options) -> None:
    st.subheader("Preview")
    if not prepared.rows:
        st.error("No usable rows were found. Check the heading row and the column choices above.")
        return
    st.dataframe(pd.DataFrame(prepared.rows), hide_index=True, width="stretch")
    if prepared.skipped:
        st.caption("Skipped: " + ", ".join(f"{n} {reason}" for reason, n in prepared.skip_reasons.items()))
    st.caption("This updates the item list. Waste logged without a cost gets its rupee value. Waste that already has a value keeps it.")
    if st.button(f"Save {len(prepared.rows)} items", type="primary"):
        saved = importer.commit_items(path, prepared)
        importer.save_layout(path, layout, chosen, options)
        st.session_state["import_message"] = f"{saved} items saved. You can edit them on the Wastage page under 'Items and costs'."
        st.rerun()


def past_imports() -> None:
    history = db.query(path, "SELECT * FROM imports ORDER BY import_id DESC LIMIT 200")
    if history.empty:
        st.caption("Nothing has been imported yet.")
        return
    history["skip_reasons"] = [", ".join(f"{n} {r}" for r, n in json.loads(s or "{}").items()) for s in history["skip_reasons"]]
    st.dataframe(history, hide_index=True, width="stretch",
                 column_order=["imported_at", "kind", "file_name", "rows_read", "rows_added", "rows_duplicate", "rows_skipped", "skip_reasons"])
    labels = {int(r.import_id): f"{r.imported_at}: {r.file_name} ({r.rows_added:,} {r.kind} rows)" for r in history.itertuples()}
    columns = st.columns([3, 1], vertical_alignment="bottom")
    selected = columns[0].selectbox("Undo an import", list(labels), index=None, format_func=labels.get, placeholder="Choose an import")
    with columns[1].popover("Undo", disabled=selected is None, width="stretch"):
        st.write("This removes every row that this import added. You can import the file again afterwards.")
        if selected is not None and st.button("Yes, remove these rows", type="primary"):
            removed = importer.undo_import(path, selected)
            st.session_state["import_message"] = f"Import undone: {removed:,} rows removed."
            st.rerun()


new_tab, past_tab = st.tabs(["New import", "Past imports"])
with new_tab:
    import_panel()
with past_tab:
    past_imports()
