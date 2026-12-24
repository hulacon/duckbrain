"""Page 2: Data Ingestion — import DICOMs from LCNI export into sourcedata."""

from pathlib import Path

import pandas as pd
import streamlit as st

st.set_page_config(page_title="Data Ingestion — duckbrain", layout="wide")
st.title("Data Ingestion")
st.markdown("Import DICOM sessions from the LCNI export directory into your BIDS sourcedata.")

# ---- Load config ----
try:
    from duckbrain.config import load_config
    from duckbrain.gui.components import session_project

    config = load_config(project_dir=session_project() or None)
except FileNotFoundError:
    st.error("Configuration not found. Please complete **Project Setup** first.")
    st.stop()

from duckbrain.config import external_bids
from duckbrain.gui.components import PIPELINE_PAGE, SETUP_PAGE, not_ready, require_project

require_project(config)
if external_bids(config):
    # The surveyor already marks ingestion n/a here; this page used to ask for
    # a DICOM source instead, which an existing-BIDS project will never have.
    not_ready(
        "This project started from BIDS data that already existed, so there are "
        "no DICOMs to import. Its next steps are on Status.",
        "views/0_Project_Status.py",
        "Go to Status",
    )

# ---- Show current paths ----
dcm_source = config.get("dcm_source", {})
paths = config.get("paths", {})
sourcedata_dir = paths.get("sourcedata_dir", "")

dcm_source_dir = None
try:
    from duckbrain.core.ingestion import build_dcm_source_path

    dcm_source_dir = build_dcm_source_path(config)
    st.info(f"DICOM source: `{dcm_source_dir}`")
except ValueError:
    not_ready(
        "This project doesn't say where its DICOMs are yet. Set the DICOM source "
        "directory (the scanner's export folder for your study) under Scanner files on the "
        "Pipeline page.",
        PIPELINE_PAGE,
        "Go to Pipeline",
    )

if not dcm_source_dir.is_dir():
    not_ready(
        f"The DICOM source directory, `{dcm_source_dir}`, can't be found. Check the "
        "path under Scanner files on the Pipeline page.",
        PIPELINE_PAGE,
        "Go to Pipeline",
    )

if not sourcedata_dir:
    not_ready(
        "This project has no sourcedata folder set. Open it once in Project Setup to create it.",
        SETUP_PAGE,
        "Go to Project Setup",
    )

# ---- Already ingested sessions ----
from duckbrain.core.ingestion import (
    BidsMapping,
    ImportStatus,
    IngestCollision,
    InvalidLabel,
    discover_sessions,
    ingest_session,
    list_ingested_sessions,
    match_imported_sources,
    plan_ingest,
    sub_ses_relpath,
)

ingested = list_ingested_sessions(sourcedata_dir)
if ingested:
    st.header("Already Ingested")
    ingested_df = pd.DataFrame(ingested)
    ingested_df["path"] = ingested_df["path"].astype(str)
    st.dataframe(ingested_df, width="stretch", hide_index=True)

# ---- Discover available sessions ----
st.header("Available DICOM Sessions")
sessions = discover_sessions(dcm_source_dir)

if not sessions:
    st.warning("No session folders found in the DICOM source directory.")
    st.stop()

# Badge each source folder with what sourcedata already holds, so a top-up
# ingest doesn't mean eyeballing two trees. Badge rather than filter: an
# imported folder that has since changed (re-export, added series) is the
# interesting case, and hiding imported rows would hide it.
import_status = match_imported_sources(sessions, sourcedata_dir)


def _import_badge(status: ImportStatus) -> str:
    if status.state == "imported":
        return f"✓ {status.where}"
    if status.state == "unverifiable":
        return f"? maybe — {status.where}"
    return ""


# Build the editable table once and keep it in session_state so programmatic
# edits (auto-assign) and manual edits survive reruns. Rebuild only when the
# set of discovered folders changes, so a rerun (e.g. ticking a checkbox)
# never wipes assigned subjects/sessions.
folder_key = tuple(s.folder_name for s in sessions)
if st.session_state.get("_ingest_folders") != folder_key:
    st.session_state["_ingest_folders"] = folder_key
    st.session_state["ingest_df"] = pd.DataFrame(
        [
            {
                "select": False,
                "folder_name": s.folder_name,
                "parsed_subject": s.parsed_subject,
                "parsed_session": s.parsed_session,
                "date": s.date,
                "series_count": s.series_count,
                "imported": "",
                "notes": s.notes,
                "bids_subject": "",
                "bids_session": "",
            }
            for s in sessions
        ]
    )
    st.session_state["_editor_rev"] = 0

# Refresh the badges every rerun: the table rebuilds only when the discovered
# folder set changes, and ingesting changes sourcedata without changing that
# set — a fresh ingest must not keep reading as not-imported. Safe for the
# typed-in mappings only because the editor below is keyed with fixed rows:
# from Streamlit 1.60 its identity is the key plus the schema, not the values,
# so changing a value here does not remount it (the floor in pyproject.toml).
st.session_state["ingest_df"]["imported"] = [
    _import_badge(import_status.get(f, ImportStatus("new")))
    for f in st.session_state["ingest_df"]["folder_name"]
]

# ---- Auto-assign ----
# Messages persist in session state until the folder set changes: written only
# on the click, they vanished on the next edit and the table jumped up under
# the pointer between two clicks (usability F27).
if st.session_state.get("_autoassign_folders") != folder_key:
    st.session_state["_autoassign_msgs"] = []
if st.button("Auto-assign subjects & sessions by date"):
    from duckbrain.core.ingestion import auto_assign_subjects, imported_labels

    imported = imported_labels(import_status)
    proposal = auto_assign_subjects(
        sessions,
        use_sessions=config.get("project", {}).get("use_sessions", "auto"),
        imported=imported,
        existing_subjects={str(d["subject"]) for d in ingested},
    )
    mapping_lookup = {m.folder_name: m for m in proposal.mappings}
    base = st.session_state["ingest_df"]
    by_folder = {s.folder_name: s for s in sessions}
    for i, row in base.iterrows():
        folder = row["folder_name"]
        m = mapping_lookup.get(folder)
        base.at[i, "bids_subject"] = m.bids_subject if m else ""
        base.at[i, "bids_session"] = m.bids_session if m else ""
        notes = [by_folder[folder].notes] if folder in by_folder else []
        if folder in proposal.held:
            notes.append(proposal.held[folder])
        base.at[i, "notes"] = " ".join(n for n in notes if n)
    # Bump the editor key so it reloads from the freshly-populated base.
    st.session_state["_editor_rev"] += 1

    subjects = sorted({m.bids_subject for m in proposal.mappings})
    kept = sorted({m.bids_subject for m in proposal.mappings if m.folder_name in imported})
    msg = f"Auto-assigned {len(subjects)} subject(s): " + ", ".join(f"sub-{s}" for s in subjects)
    if kept:
        msg += f". Already imported, so kept: {', '.join(f'sub-{s}' for s in kept)}"
    msg += "."
    if not any(m.bids_session for m in proposal.mappings):
        msg += " Single-session study, so BIDS Session is left blank (by design)."
    msgs = [("success", msg)]
    if proposal.held:
        msgs.append(
            (
                "warning",
                f"Left {len(proposal.held)} folder(s) blank because they look like a "
                "pilot or phantom scan (see Notes). Fill in BIDS Subject to ingest "
                "one anyway.",
            )
        )
    st.session_state["_autoassign_msgs"] = msgs
    st.session_state["_autoassign_folders"] = folder_key
for kind, text in st.session_state.get("_autoassign_msgs", []):
    (st.success if kind == "success" else st.warning)(text)

st.markdown(
    "Edit the **bids_subject** and **bids_session** columns to assign BIDS "
    "identifiers, then select sessions to ingest."
)

edited_df = st.data_editor(
    st.session_state["ingest_df"],
    column_config={
        "select": st.column_config.CheckboxColumn("Select", default=False),
        "folder_name": st.column_config.TextColumn("Folder Name", disabled=True),
        "parsed_subject": st.column_config.TextColumn("Parsed Subject", disabled=True),
        "parsed_session": st.column_config.TextColumn("Parsed Session", disabled=True),
        "date": st.column_config.TextColumn("Date", disabled=True),
        "series_count": st.column_config.NumberColumn("# Series", disabled=True),
        "imported": st.column_config.TextColumn(
            "Imported",
            disabled=True,
            help="Already in sourcedata? ✓ names the sub/ses this folder was "
            "ingested into (from the symlink target or the copy's source "
            "marker). ? means sourcedata holds sessions with no recorded "
            "source — copies made before duckbrain wrote markers — so this "
            "folder may be among them. Blank means not imported.",
        ),
        "notes": st.column_config.TextColumn(
            "Notes",
            disabled=True,
            help="Why this row may need attention — an unreadable folder, or a "
            "subject/session guess the heuristics don't trust.",
        ),
        "bids_subject": st.column_config.TextColumn("BIDS Subject", help="e.g., 01"),
        "bids_session": st.column_config.TextColumn("BIDS Session", help="e.g., 01"),
    },
    width="stretch",
    hide_index=True,
    key=f"session_editor_{st.session_state['_editor_rev']}",
)

# ---- Ingestion ----
# A cleared cell comes back from st.data_editor as None, not "". Left as None
# it passed the `!= ""` filter below and was ingested as sub-None.
for _col in ("bids_subject", "bids_session"):
    edited_df[_col] = edited_df[_col].map(
        lambda v: "" if v is None or (not isinstance(v, str) and pd.isna(v)) else str(v).strip()
    )
selected = edited_df[edited_df["select"] == True]  # noqa: E712

if not selected.empty:
    # Validate all selected rows have BIDS mappings
    missing_mapping = selected[selected["bids_subject"] == ""]
    if not missing_mapping.empty:
        st.warning("Some selected sessions are missing a BIDS subject assignment.")

    col1, col2 = st.columns(2)
    with col1:
        method = st.radio("Ingestion method", ["symlink", "copy"], index=0, horizontal=True)
    with col2:
        st.info(
            "**Symlink** saves disk space (recommended). "
            "**Copy** creates independent copies of DICOMs."
        )

    if st.button("Ingest Selected Sessions", type="primary"):
        valid = selected[selected["bids_subject"] != ""]
        _mappings = [
            BidsMapping(
                folder_name=r["folder_name"],
                bids_subject=r["bids_subject"],
                bids_session=r["bids_session"],
            )
            for _, r in valid.iterrows()
        ]
        # Preflight the whole selection before writing anything. ingest_session
        # also detects collisions, but only after the first of a colliding pair
        # is already on disk — and iteration order, not the user, decided which
        # folder won. Nothing is written until the mapping is unambiguous.
        _dupes = plan_ingest(_mappings, sourcedata_dir)
        if valid.empty:
            st.error("No sessions with a BIDS subject assignment selected.")
        elif _dupes:
            st.error(
                "**Two or more folders are mapped to the same subject/session.** "
                "Nothing was ingested — fix the mapping first, or only one of "
                "each pair would end up on disk:\n"
                + "\n".join(
                    f"- `{dest}` ← " + ", ".join(f"`{f}`" for f in folders)
                    for dest, folders in sorted(_dupes.items())
                )
            )
        else:
            progress = st.progress(0)
            results = []
            for i, (_, row) in enumerate(valid.iterrows()):
                # Find matching SessionInfo
                session = next(s for s in sessions if s.folder_name == row["folder_name"])
                mapping = BidsMapping(
                    folder_name=row["folder_name"],
                    bids_subject=row["bids_subject"],
                    bids_session=row["bids_session"],
                )
                # "success" used to cover the idempotent no-op too, so a session
                # that was never written reported green (TODO #17.9). The three
                # outcomes are now distinct, and a collision is called out below
                # the table because a green-looking row is exactly how the second
                # of two colliding folders went missing unnoticed.
                target_path = (
                    Path(sourcedata_dir)
                    / sub_ses_relpath(mapping.bids_subject, mapping.bids_session)
                    / "dicom"
                )
                already = target_path.exists()
                try:
                    target = ingest_session(session, mapping, sourcedata_dir, method=method)
                    results.append(
                        {
                            "folder": row["folder_name"],
                            "status": "already ingested" if already else "ingested",
                            "path": str(target),
                        }
                    )
                except IngestCollision as e:
                    results.append(
                        {
                            "folder": row["folder_name"],
                            "status": "NOT ingested — collision",
                            "path": str(e),
                        }
                    )
                except InvalidLabel as e:
                    results.append(
                        {
                            "folder": row["folder_name"],
                            "status": "NOT ingested — invalid label",
                            "path": str(e),
                        }
                    )
                except Exception as e:
                    results.append(
                        {"folder": row["folder_name"], "status": "error", "path": str(e)}
                    )
                progress.progress((i + 1) / len(valid))

            st.subheader("Ingestion Results")
            st.dataframe(pd.DataFrame(results), width="stretch", hide_index=True)
            # Collisions only: an invalid label is "NOT ingested" too, and was
            # reported under the banner saying another folder had its slot.
            _collisions = [r for r in results if r["status"] == "NOT ingested — collision"]
            _invalid = [r for r in results if r["status"] == "NOT ingested — invalid label"]
            _errors = [r for r in results if r["status"] == "error"]
            _written = [r for r in results if r["status"] == "ingested"]
            if _collisions:
                st.error(
                    f"**{len(_collisions)} session(s) were not ingested** because "
                    "another folder is already mapped to the same subject/session. "
                    "Their DICOMs are not in sourcedata:\n"
                    + "\n".join(f"- `{r['folder']}` — {r['path']}" for r in _collisions)
                )
            if _invalid:
                st.error(
                    f"**{len(_invalid)} session(s) were not ingested** because their "
                    "BIDS subject or session label is not valid:\n"
                    + "\n".join(f"- `{r['folder']}` — {r['path']}" for r in _invalid)
                )
            if _errors:
                st.error(
                    f"{len(_errors)} session(s) failed:\n"
                    + "\n".join(f"- `{r['folder']}` — {r['path']}" for r in _errors)
                )
            if not _collisions and not _errors:
                st.success(
                    f"{len(_written)} session(s) ingested"
                    + (
                        f", {len(results) - len(_written)} already present."
                        if len(results) - len(_written)
                        else "."
                    )
                )

# `participants.tsv` / `dataset_description.json` generation lives on the
# Project page with the rest of the dataset-management cluster; this page
# ingests, and the pointer below is so the next step is one click rather than
# a hunt through the nav.
st.divider()
try:
    st.page_link(
        "views/3a_Project.py",
        label="Generate `participants.tsv` / `dataset_description.json` on the Project page",
        icon=":material/folder_open:",
    )
except Exception:
    pass  # standalone (non-multipage) render — links are best-effort

# ---- DICOM Sorter (for non-LCNI data) ----
st.divider()
with st.expander("DICOM Sorter (for unsorted DICOM files)"):
    st.markdown(
        "If your DICOMs are not already organized into `Series_NN_Description/` directories "
        "(e.g., a flat dump from a CD or PACS export), use this tool to sort them first."
    )
    sort_input = st.text_input("Input directory (unsorted DICOMs)", key="sort_input")
    sort_output = st.text_input("Output directory (organized DICOMs)", key="sort_output")
    sort_col1, sort_col2 = st.columns(2)
    with sort_col1:
        sort_copy = st.checkbox("Copy files (instead of moving)", value=False, key="sort_copy")
        sort_study = st.checkbox("Group by StudyDescription", value=False, key="sort_study")
    with sort_col2:
        sort_dry_run = st.checkbox("Dry run (preview only)", value=True, key="sort_dry_run")

    if st.button("Sort DICOMs"):
        if not sort_input or not sort_output:
            st.error("Provide both input and output directories.")
        elif not Path(sort_input).is_dir():
            st.error(f"Input directory not found: `{sort_input}`")
        else:
            from duckbrain.core.dicom_sorter import sort_dicoms

            try:
                with st.spinner("Scanning DICOMs..."):
                    result = sort_dicoms(
                        sort_input,
                        sort_output,
                        include_study_dir=sort_study,
                        copy=sort_copy,
                        dry_run=sort_dry_run,
                    )
            except (ValueError, OSError) as exc:
                # UnsafeSortPaths (a ValueError) is a refusal written for the
                # user, and an OSError names the path it failed on; neither
                # should take the page down with a traceback.
                st.error(f"DICOM sort stopped: {exc}")
            else:
                action = "Would sort" if sort_dry_run else "Sorted"
                st.success(
                    f"{action} **{result.sorted_files}** of {result.total_files} files. "
                    f"Skipped: {result.skipped_files} (not DICOM). "
                    f"Duplicates: {result.duplicates}."
                )
                if result.errors:
                    with st.expander(f"{len(result.errors)} errors"):
                        for err in result.errors:
                            st.text(err)
