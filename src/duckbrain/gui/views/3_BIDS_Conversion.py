"""Page 3: BIDS Conversion — DICOM inspection + dcm2bids config generation + submission."""

from __future__ import annotations

import dataclasses
import json
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import streamlit as st

if TYPE_CHECKING:
    from duckbrain.core.dicom_inspect import SeriesInfo

st.set_page_config(page_title="BIDS Conversion — duckbrain", layout="wide")
st.title("BIDS Conversion")
st.markdown("Inspect DICOMs, generate dcm2bids config, and convert to BIDS format.")

# ---- Load config ----
try:
    from duckbrain.config import load_config
    from duckbrain.gui.components import session_project

    config = load_config(project_dir=session_project() or None)
except FileNotFoundError:
    st.error("Configuration not found. Please complete **Project Setup** first.")
    st.stop()

paths = config.get("paths", {})
sourcedata_dir = paths.get("sourcedata_dir", "")

from duckbrain.gui.components import not_ready, require_project, warn_unstated_versions

require_project(config)
warn_unstated_versions(config)
if not sourcedata_dir or not Path(sourcedata_dir).is_dir():
    not_ready(
        "No DICOMs have been imported into this project yet. Import them on "
        "the Ingestion page first.",
        "views/2_Data_Ingestion.py",
        "Go to Ingestion",
    )

# ---- Select subject + session from ingested sourcedata ----
from duckbrain.core.ingestion import list_ingested_sessions

ingested = list_ingested_sessions(sourcedata_dir)
if not ingested:
    st.warning("No ingested sessions found. Go to **Data Ingestion** first.")
    st.stop()

subjects = sorted(set(s["subject"] for s in ingested))
sessions_by_sub: dict[str, list[str]] = {}
for s in ingested:
    sessions_by_sub.setdefault(s["subject"], []).append(s["session"])

# ---- Bulk conversion (skips per-session review) ----
bids_dir = paths.get("bids_dir", "")
from duckbrain.core.conversion import (
    dcm2bids_config_write_path,
    get_container_path,
    is_unreviewed_config,
    resolve_dcm2bids_config_path,
    save_dcm2bids_config,
    session_bids_exists,
)
from duckbrain.core.dcm2niix_probe import probe_runtime
from duckbrain.core.ingestion import sub_ses_relpath
from duckbrain.core.pipeline import launch_block

# Compute conversion status once (rglob per session is not free on shared FS).
converted_map = {
    (s["subject"], s["session"]): session_bids_exists(bids_dir, s["subject"], s["session"])
    for s in ingested
}
# Sessions this project does not allow a conversion of, and why: a hold, or no
# reviewed config where one is required. `advance_one` refuses them too.
blocked_map = {
    (s["subject"], s["session"]): block.reason
    for s in ingested
    if (block := launch_block(config, "converted", s["subject"], s["session"])) is not None
}

with st.expander(
    f":material/bolt: Bulk convert all ingested sessions "
    f"({sum(not v for v in converted_map.values())} unconverted of {len(ingested)})"
):
    st.caption(
        "Submits one dcm2bids job per session using the **automatic** task/run "
        "mapping — no per-session review. A session that already has a saved "
        "`dcm2bids_config.json` reuses it (your review isn't overwritten). Good for "
        "dogfooding / large batches; for careful per-study work use the review flow below."
    )
    # Said once, before submitting, rather than per session after the fact —
    # this is a batch of up to 95 sessions and the honest moment to know a check
    # won't run is while deciding to submit. Costs one `which` and one `exists`;
    # no probing happens here.
    _bulk_runtime = probe_runtime(
        get_container_path(config) if paths.get("containers_dir") else None
    )
    if not _bulk_runtime.available:
        st.caption(
            ":material/warning: Phase-encoding checks will not run for these sessions: "
            f"{_bulk_runtime.reason}. "
            "Everything else in the preflight still applies."
        )
    st.dataframe(
        pd.DataFrame(
            [
                {
                    "subject": s["subject"],
                    "session": s["session"] or "(none)",
                    "converted": "✓" if converted_map[(s["subject"], s["session"])] else "",
                    "not submitted because": blocked_map.get((s["subject"], s["session"]), ""),
                }
                for s in ingested
            ]
        ),
        width="stretch",
        hide_index=True,
    )

    bulk_force = st.checkbox(
        "Reconvert already-converted sessions (overwrites their BIDS output)",
        value=False,
        key="bulk_force",
        help="Passes dcm2bids `--force_dcm2bids --clobber`, so existing NIfTIs "
        "and sidecars are rewritten rather than skipped.",
    )
    target = [
        s
        for s in ingested
        if (bulk_force or not converted_map[(s["subject"], s["session"])])
        and (s["subject"], s["session"]) not in blocked_map
    ]

    if st.button(
        f"Submit conversion for {len(target)} session(s)",
        type="primary",
        key="bulk_submit",
        disabled=not target,
    ):
        from duckbrain.core.pipeline import _resolve_log_dir, advance_one

        log_dir = _resolve_log_dir(config)
        results = []
        prog = st.progress(0.0)
        for i, s in enumerate(target):
            sub, ses = s["subject"], s["session"]
            try:
                job_id = advance_one(config, "converted", sub, ses, force=bulk_force)
                results.append(
                    {
                        "subject": sub,
                        "session": ses or "(none)",
                        "job_id": job_id,
                        "status": "submitted",
                    }
                )
            except Exception as e:
                results.append(
                    {
                        "subject": sub,
                        "session": ses or "(none)",
                        "job_id": "—",
                        "status": f"error: {e}",
                    }
                )
            prog.progress((i + 1) / len(target))

        st.dataframe(pd.DataFrame(results), width="stretch", hide_index=True)
        n_ok = sum(1 for r in results if r["status"] == "submitted")
        st.success(f"Submitted {n_ok}/{len(target)} job(s). Logs in `{log_dir}`.")

st.markdown("## Per-session review")
col1, col2 = st.columns(2)
with col1:
    subject = st.selectbox("Subject", subjects)
with col2:
    available_sessions = sorted(s for s in sessions_by_sub.get(subject, []) if s)
    if available_sessions:
        session = st.selectbox("Session", available_sessions)
    else:
        session = ""
        st.caption("Single-session study (no ses- entity)")

if not subject:
    st.stop()


# ---- DICOM Inspection ----
dicom_dir = Path(sourcedata_dir) / sub_ses_relpath(subject, session) / "dicom"

if not dicom_dir.is_dir():
    # A working link is a directory here already. One that is not is a link
    # to nothing, and resolving it and reading on ended the page with
    # FileNotFoundError from list_series.
    broken = (
        f" (a link to `{dicom_dir.resolve()}`, which does not exist)"
        if (dicom_dir.is_symlink())
        else ""
    )
    st.error(f"DICOM directory not found: `{dicom_dir}`{broken}")
    st.stop()

from duckbrain.core.dicom_inspect import (
    EMITTED_CLASSIFICATIONS,
    ND_POLICIES,
    classify_series,
    detect_fieldmaps,
    is_complete_group,
    is_reproin_name,
    list_series,
    nd_policy_from_config,
    nd_twin_bases,
)

try:
    series_list = list_series(dicom_dir)
except OSError as exc:
    # A series folder (or the session) you cannot read: converting without it
    # would be wrong, so this stops rather than skipping the folder.
    st.error(
        f"Cannot read `{exc.filename or dicom_dir}`: {exc.strerror or exc}. "
        "Ask whoever owns the DICOMs to give your group read access, then reload."
    )
    st.stop()
if not series_list:
    st.warning(
        "No series directories found. Check that DICOMs are organized as Series_NN_description/"
    )
    st.stop()

# ---- Which reconstruction to convert ----
# Shown only where the session actually holds both, so the control never appears
# as an abstract question about data that isn't there. Grouped under "both",
# which demotes nothing, so every series still carries the role the twin match
# is made on.
_project_nd_policy = nd_policy_from_config(config)
_nd_twins = nd_twin_bases(series_list)
nd_policy = _project_nd_policy

if _nd_twins:
    _ND_LABELS = {
        "corrected": "Distortion-corrected",
        "uncorrected": "Uncorrected (`_ND`)",
        "both": "Both, as `acq-dis` / `acq-nd`",
    }
    _twins = ", ".join(f"`{base}`" for base in _nd_twins)
    st.markdown("### Duplicate reconstructions")
    st.caption(
        f"This session saved {len(_nd_twins)} series twice — {_twins} — once "
        "distortion-corrected and once with `ND` (No Distortion correction) in "
        "the name. They are the same acquisition, so converting both needs an "
        "`acq-` entity to keep them off one filename."
    )
    nd_policy = st.radio(
        "Convert",
        ND_POLICIES,
        index=ND_POLICIES.index(_project_nd_policy),
        format_func=lambda p: _ND_LABELS[p],
        horizontal=True,
        key="nd_duplicates_choice",
    )
    if nd_policy != _project_nd_policy:
        # Otherwise this is a control that silently doesn't apply to the path
        # most conversions take — the divergence the project config exists to
        # close.
        st.caption(
            f":orange[Preview only.] Bulk convert and the cockpit build from the "
            f"**project** setting, still `{_project_nd_policy}`. Save it below to "
            "change what they do."
        )

# The editor's pending edits live in session_state *before* it renders, which is
# what lets `becomes` be computed from this run's edits rather than lagging a
# rerun behind them. Keyed per subject/session so switching units can't apply one
# unit's edits to another's rows.
EDITOR_KEY = f"conversion_editor_{subject}_{session}"
IMPORT_KEY = f"conversion_import_{subject}_{session}"
# The durable record of what the user has changed. EDITOR_KEY is *not* that
# record, however much it looks like one — see `_accumulate_edits`.
EDITS_KEY = f"conversion_edits_{subject}_{session}"
# The hand-edited JSON override (Advanced expander) and its text, keyed the same
# way. They were global once: an override switched on for one session stayed on
# for the next, and that session saved and submitted the first one's
# SeriesNumbers and B0FieldIdentifiers as its own config.
OVERRIDE_KEY = f"dcm2bids_json_override_{subject}_{session}"
OVERRIDE_TEXT_KEY = f"dcm2bids_config_editor_{subject}_{session}"


def _accumulate_edits(delta_key: str, store_key: str) -> dict[int, dict[str, Any]]:
    """Merge this run's editor delta into the durable per-session edit store.

    `st.data_editor`'s state does not belong to its `key`: the element id is
    computed from a hash of the dataframe handed in (streamlit passes
    `key_as_main_identity=False` and `data=arrow_bytes` when registering it), so
    handing back a frame with the edit baked in — which is exactly what makes
    `becomes` current rather than a rerun behind — remounts the table as a
    *different* widget, whose delta starts empty. The edit therefore survived
    precisely the one render that baked it: the next rerun rebuilt the row from
    the seed, so a fieldmap the user had just picked changed back on its own,
    and Save wrote the plan she had not reviewed. Reported by a beta tester as
    "it soon changes back"; the silent half was the save.

    Accumulating here makes the widget's delta a *message* about what changed
    rather than the system of record. Pinned by
    tests/test_conversion_page.py::test_a_row_edit_survives_a_later_rerun.
    """
    store = st.session_state.get(store_key)
    if store is None:
        store = {}
        st.session_state[store_key] = store
    delta = st.session_state.get(delta_key) or {}
    for row_idx, changes in (delta.get("edited_rows") or {}).items():
        store.setdefault(int(row_idx), {}).update(changes)
    return store


row_edits = _accumulate_edits(EDITOR_KEY, EDITS_KEY)


# ---- Declared series types ---------------------------------------------------
# A Type edit is read *here*, above classify_series, rather than written back onto
# series_list after the table is built. The write-back version is the bug TODO
# #13.1 warned about from the other side: everything downstream of the table
# (task/run seeding, the fieldmap column, generate_config's dispatch, and
# detect_fieldmaps itself, which reads `classification`) would be looking at the
# old datatype while the column showed the new one. Declaring the type before
# anything is derived from it means there is no second copy to keep in sync.
#
# The edit is keyed on the row's *description*, not its series number, because
# that is what a declaration is: the same protocol produces the same misread
# label for every subject, so the correction has to be sayable once. Two series
# sharing a description therefore move together, which is the same semantics
# [task_mapping] has had all along.
from duckbrain.core.series_types import (
    DECLARABLE_TYPES,
    TypeRule,
    format_type_token,
    parse_type_token,
    token_datatype,
    type_rules_from_config,
)

project_type_rules = type_rules_from_config(config)

# The project's standing "never convert this" list — [series_skip], the tier
# above the per-session `convert` checkbox in exactly the way [series_types] is
# the tier above the header and the name. Read here, applied at the `convert`
# seed below: a skipped series arrives unticked and a re-tick wins for this
# session only (the saved JSON is the record), because the per-session case is
# real — identical descriptions where only one run is the aborted one.
from duckbrain.core.series_skip import (
    SKIP_REASON as PROJECT_SKIP_REASON,
)
from duckbrain.core.series_skip import (
    skip_descriptions_from_config,
    skip_lookup,
)

project_skip = skip_descriptions_from_config(config)
_project_skip_keys = skip_lookup(project_skip)

session_type_rules = []
_unusable_types = {}
for _idx, _changes in list(row_edits.items()):
    if "Type" not in _changes or _idx >= len(series_list):
        continue
    try:
        _datatype, _suffix = parse_type_token(_changes["Type"])
    except ValueError as _exc:
        # The dropdown has to *offer* the classifications duckbrain inferred for
        # this session — a Selectbox cell can't render a value absent from its
        # options — and those include the ones no declaration can honour. So
        # picking `scout` or `fmap` lands here. Refused by name rather than
        # accepted and quietly ignored, and dropped from the store rather than
        # merely skipped: left there, `_apply_pending_edits` would keep painting
        # it into the column and the table would show a type nothing downstream
        # acts on.
        _unusable_types[str(_changes["Type"])] = str(_exc)
        _changes.pop("Type")
        continue
    session_type_rules.append(TypeRule(series_list[_idx].description, _datatype, _suffix))

if _unusable_types:
    st.warning(
        "**That Type can't be declared, so the rows concerned keep the type "
        "duckbrain read from their headers or names.**\n"
        + "\n".join(f"- `{tok}` — {why}" for tok, why in _unusable_types.items())
        + "\n\nTo leave a series out of the conversion, untick `convert` — "
        "that is a different question from what the series is."
    )

# Session edits go last so they win: type_rule_lookup is last-wins, and the row
# in front of you outranks the project default exactly as it does for task/run.
classify_series(
    series_list,
    nd_duplicates=nd_policy,
    type_rules=[*project_type_rules, *session_type_rules],
)

# ReproIn-named sequences carry their BIDS entities explicitly, so duckbrain uses
# those instead of inferring them. Worth saying out loud: it tells the user the
# mapping below is read from the protocol names rather than guessed.
_reproin_count = sum(1 for series in series_list if is_reproin_name(series.description))
if _reproin_count:
    st.info(
        f"**ReproIn naming detected** in {_reproin_count} of {len(series_list)} series. "
        "Datatype, task, run, acq and dir are read from the sequence names rather "
        "than inferred, so the mapping below should need little or no correction."
    )

# ---- Fieldmap Detection ----
# Each group gets a colour here and keeps it everywhere else on the page (the
# plan table, the grouped relation view). That shared colour is the whole point:
# which pair corrects which run is a *relation* spanning three surfaces, and one
# stable token per group is what lets the eye join them. See TODO #13.
from duckbrain.gui.components import (
    fmap_badge,
    fmap_group_detail,
    fmap_swatches,
    fmap_token,
    reported_save,
    show_error,
)

fieldmaps = detect_fieldmaps(series_list)
# Acquisition time per series, for the nearest-in-time fieldmap binding — so the
# seed column shows what generate_config will actually write.
series_times = {
    series.series_number: series.header.series_time
    for series in series_list
    if series.header is not None and series.header.series_time is not None
}
fmap_colors = fmap_swatches(fieldmaps.groups)

st.header("Fieldmap Detection")
if fieldmaps.strategy == "none":
    st.info("No fieldmaps detected — every run will convert without distortion correction.")
else:
    st.caption(
        f"Detected by **{fieldmaps.strategy}**. These colours identify each pair "
        "everywhere else on this page."
    )
    for group_name, dirs in fieldmaps.groups.items():
        detail = fmap_group_detail(dirs)
        if is_complete_group(dirs):
            st.markdown(f"{fmap_badge(group_name, fmap_colors)} &nbsp; {detail}")
        else:
            st.markdown(
                f"{fmap_badge(group_name, fmap_colors)} &nbsp; {detail} &nbsp; "
                ":material/warning: **incomplete** — a pair needs both halves, so this one "
                "can't correct anything and isn't offered below."
            )

if fieldmaps.warnings:
    with st.expander("Fieldmap warnings"):
        for message in fieldmaps.warnings:
            st.warning(message)

# ---- The single conversion table ----
# One row per DICOM series, carrying every decision that shapes the output *and*
# the output itself. This replaces three separate tables (DICOM Series, Task/Run
# Mapping, Fieldmap Binding) that shared a grain but not a surface, so the user
# had to join series numbers, task labels and group names by eye. See TODO #13 /
# docs/conversion-legibility.md.
from duckbrain.core.conversion import (
    compare_dcm2bids_configs,
    generate_session_config,
)
from duckbrain.core.conversion_plan import (
    plan_conversion,
    plan_warnings,
    read_config_into_table,
)
from duckbrain.core.dcm2bids_config import (
    # The opt-out sentinel, taken from the module that acts on it rather than
    # respelled here: this page writes the value, generate_config reads it, and a
    # second copy of the literal is a place for them to disagree quietly.
    _NO_FMAP,
    FmapRule,
    TaskRunEntry,
    anat_suffix_for,
    build_task_run_mapping,
    collapse_fmap_rules,
    config_to_json,
    fmap_rules_from_config,
    generate_config,
    resolve_fmap_assignments,
    task_rules_from_config,
    task_rules_from_mapping,
)
from duckbrain.core.dicom_inspect import sanitize_task_label
from duckbrain.gui.conversion_panels import probe_note, session_probes

# ---- A previously reviewed config on disk -----------------------------------
# `_build_dcm2bids` reuses <sourcedata>/sub-XX/[ses-YY]/dcm2bids_config.json when
# it exists and only auto-generates when it doesn't, so THAT file — not this
# table — is what a bulk or cockpit convert will consume. The page used to write
# it and never read it, so a reviewed session reopened showing heuristic values
# with nothing to say a saved review existed, and submitting overwrote it without
# a word (TODO #17.6).
_saved_config_path = resolve_dcm2bids_config_path(paths, subject, session)
if _saved_config_path.exists():
    _saved_when = datetime.fromtimestamp(_saved_config_path.stat().st_mtime).strftime(
        "%Y-%m-%d %H:%M"
    )
    _c_msg, _c_btn = st.columns([3, 1], vertical_alignment="center")
    with _c_msg:
        _saved_what = (
            "duckbrain generated a config for this session, and nobody has reviewed it"
            if is_unreviewed_config(_saved_config_path)
            else "A reviewed config for this session already exists"
        )
        st.info(
            f"**{_saved_what}** (saved "
            f"{_saved_when}). Bulk convert and the cockpit will use *that file*, "
            "not the table below — and submitting here overwrites it."
        )
    with _c_btn:
        if st.button(
            ":material/upload: Load the saved config",
            key="load_saved_config",
            width="stretch",
            help="Read the saved file into the table so you review what will actually run.",
        ):
            st.session_state["_pending_json_import"] = _saved_config_path.read_text()
            st.rerun()

    # Is that saved file still what duckbrain would produce for this session?
    # Reuse is right when the file records a review and wrong when the generator
    # has moved on, and the file says nothing about which it is. Silence defaults
    # to "the saved plan wins", which is how the B0 identifier fix failed to
    # reach any already-reviewed session: the stale plan kept re-supplying the
    # very identifier the fix corrected, and the reconvert reported success.
    #
    # Compared against generate_session_config — what the *bulk/cockpit* path
    # would build — rather than the edited table below, because that is the plan
    # this notice is about. So it uses the *project's* ND policy, not the radio
    # above: the radio is a preview, and this notice is about the other path.
    #
    # Copies of the series are handed in, not the list itself. That still costs
    # no second walk of the DICOM tree (the headers are already read), but
    # generate_session_config classifies in place — handing it the shared list
    # under a different policy would silently re-decide the table below.
    try:
        _fresh_config = generate_session_config(
            dicom_dir,
            subject,
            session,
            rules=task_rules_from_config(config),
            fmap_rules=fmap_rules_from_config(config),
            type_rules=project_type_rules,
            skip_descriptions=project_skip,
            series_list=[dataclasses.replace(series) for series in series_list],
            nd_duplicates=_project_nd_policy,
        )
        _drift = compare_dcm2bids_configs(json.loads(_saved_config_path.read_text()), _fresh_config)
    except Exception as _e:  # a broken saved file is a finding, not a crash
        st.warning(
            f"Couldn't compare the saved config with a freshly generated one: {_e}. "
            "It will still be used as-is by bulk convert and the cockpit."
        )
    else:
        if _drift:
            st.warning(
                "**The saved config no longer matches what duckbrain would "
                "generate for this session.** This is either a review you made "
                "on purpose or a change in duckbrain the saved file predates — "
                "nothing on disk distinguishes them, so it is reported rather "
                "than resolved. Until the file is replaced, *the saved plan is "
                "what runs*.\n\n"
                + "\n".join(f"- {line}" for line in _drift.describe(limit=8))
                + "\n\nTo take the newly generated plan, delete the saved file "
                "or press **Save Config** below to overwrite it with the table."
            )

st.header("Conversion Plan")
# The "source of truth" claim is only true while the hand-edited JSON is off, and
# stating it unconditionally was half of what made the override confusing — the
# page asserted the table drove the conversion at the exact moment it didn't.
if st.session_state.get(OVERRIDE_KEY):
    st.markdown(
        "One row per DICOM series. **The hand-edited JSON below is the source of "
        "truth right now**, so these rows show what it says. `becomes` is the "
        "BIDS file that will actually be written."
    )
else:
    st.markdown(
        "One row per DICOM series. **This table is the source of truth** — edit "
        "`Type`, `convert`, `task`, `run` or `fieldmap` and everything downstream "
        "regenerates from it. `becomes` is the BIDS file that will actually be "
        "written, or *not converted* for a series you have left out."
    )

template = st.text_input(
    "Naming template (optional)",
    value="",
    placeholder="e.g. {task}_r{run}",
    help="Glob-like seed for parsing: {task} and {run} placeholders. Leave blank "
    "to use the built-in heuristic. Editing the table always wins.",
)

project_rules = task_rules_from_config(config)
project_fmap_rules = fmap_rules_from_config(config)
if project_rules or project_fmap_rules or project_type_rules or project_skip:
    st.caption(
        ":material/subdirectory_arrow_right: "
        f"{len(project_type_rules)} project-wide type declaration(s), "
        f"{len(project_rules)} task rule(s), "
        f"{len(project_fmap_rules)} fieldmap binding(s) and "
        f"{len(project_skip)} skipped description(s) applied as defaults. "
        "Edit any row to override them for this session only."
    )

seed_mapping = build_task_run_mapping(series_list, template=template or None, rules=project_rules)
seed_by_series = {e.series_number: e for e in seed_mapping}

# Which pair each fieldmap series belongs to, so an fmap row shows its own group
# and the relation reads off a single row in both directions.
fmap_group_by_series = {
    num: group for group, dirs in fieldmaps.groups.items() for num in dirs.values()
}

complete_groups = [g for g, d in fieldmaps.groups.items() if is_complete_group(d)]
_NO_FMAP_TOKEN = fmap_token(None, fmap_colors)
_group_token = {g: fmap_token(g, fmap_colors) for g in fieldmaps.groups}
_token_group = {tok: g for g, tok in _group_token.items()}

# The automatic binding, used only to seed the column.
try:
    seed_binding = resolve_fmap_assignments(
        seed_mapping, fieldmaps, project_fmap_rules, series_times
    )
except ValueError as exc:
    # A project rule this session can't honor. Show it, then seed from the
    # automatic binding so the page stays usable and the row can be corrected
    # here rather than locking the user out.
    st.error(f"{exc}")
    seed_binding = resolve_fmap_assignments(seed_mapping, fieldmaps, None, series_times)


def _seed_fieldmap(series: SeriesInfo) -> str:
    """Seed value for the fieldmap cell of one series row."""
    if series.series_number in fmap_group_by_series:
        return _group_token[fmap_group_by_series[series.series_number]]
    entry = seed_by_series.get(series.series_number)
    if entry is None or entry.role not in ("bold", "sbref"):
        return ""
    # SBRefs included deliberately. They ARE bound (generate_config gives an SBRef
    # the same B0FieldSource as its BOLD, keyed on the same (task, run)), but this
    # column used to blank them, so the page said "unbound" about a scan that isn't
    # — the reported confusion. The cell is display-only for an SBRef; only a bold
    # row makes a binding, and an edit here is flagged below rather than obeyed.
    group = seed_binding.get((sanitize_task_label(entry.task), entry.run))
    if group is None or group == _NO_FMAP:
        return _NO_FMAP_TOKEN if fieldmaps.groups else ""
    return _group_token.get(group, "")


# ---- Consume a pending "load the JSON back into the table" request ----
# One-shot and explicit; see the Advanced expander below for why this is not
# continuous two-way sync.
_pending_import = st.session_state.pop("_pending_json_import", None)
if _pending_import is not None:
    try:
        _imported_config = json.loads(_pending_import)
    except json.JSONDecodeError as exc:
        st.error(f"Can't import — that JSON is invalid: {exc}")
    else:
        st.session_state[IMPORT_KEY] = read_config_into_table(_imported_config, series_list)
        # Stale row edits would fight the imported values, and leaving the
        # override on would mean the import had no visible effect. The store is
        # cleared *and* rebound, because `row_edits` above is the same object.
        st.session_state.pop(EDITOR_KEY, None)
        row_edits = {}
        st.session_state[EDITS_KEY] = row_edits
        st.session_state.pop(OVERRIDE_TEXT_KEY, None)
        st.session_state[OVERRIDE_KEY] = False

imported = st.session_state.get(IMPORT_KEY)
if imported is not None:
    st.info(
        "Values below were loaded from the hand-edited JSON. Edit any row to carry on from here."
    )
    if imported.unrepresentable:
        st.warning(
            "**The table can't represent everything that JSON contained.** These "
            "were left behind rather than dropped silently — turn the override "
            "back on if you need them:\n"
            + "\n".join(f"- {item}" for item in imported.unrepresentable)
        )

# ---- Your edits, and the way back out of them ----
# They persist now, which is the point — but it also removes the one accidental
# escape the old behaviour had: an edit that trips a hard stop below (a bold
# bound to a half pair) used to clear itself on the next rerun. So this control
# sits ABOVE every `st.stop()` in the table region. Whatever a row edit does to
# the rest of the page, the way back from it stays on screen.
if row_edits:
    _e_msg, _e_btn = st.columns([3, 1], vertical_alignment="center")
    with _e_msg:
        st.caption(
            f"✎ {len(row_edits)} row(s) below show your edits rather than duckbrain's "
            "heuristic. They hold until you change them again or discard them."
        )
    with _e_btn:
        if st.button(
            ":material/undo: Discard my row edits",
            key="reset_row_edits",
            width="stretch",
            help="Put every row back to the value duckbrain derived for it.",
        ):
            # Dropped before the rerun, so the delta that arrived with this
            # click cannot be re-accumulated on the way back — the discard has
            # to survive the very edit it is discarding.
            st.session_state.pop(EDITOR_KEY, None)
            st.session_state[EDITS_KEY] = {}
            st.rerun()

seed_rows = []
_unknown_groups: dict[str, list[int]] = {}
for series in series_list:
    entry = seed_by_series.get(series.series_number)
    task = entry.task if entry else ""
    run = entry.run if entry else None
    fieldmap = _seed_fieldmap(series)
    if imported is not None:
        task = imported.task_by_series.get(series.series_number, task)
        run = imported.run_by_series.get(series.series_number, run)
        group = imported.group_by_series.get(series.series_number)
        if group is not None:
            # A group the detector didn't produce (the JSON renamed a pair, or the
            # config came from another session) has no column value to land in.
            # Falling back to the seed silently reverted an edit the user watched
            # get imported, under a banner saying it had loaded — so collect it and
            # say so instead (TODO #17.5).
            if group in _group_token:
                fieldmap = _group_token[group]
            else:
                _unknown_groups.setdefault(group, []).append(series.series_number)
        elif series.series_number in imported.group_by_series and entry and entry.role == "bold":
            fieldmap = _NO_FMAP_TOKEN if fieldmaps.groups else ""
    # Ticked for anything duckbrain has an emission path for, so the box agrees
    # with `becomes` on first render rather than promising a file for a scout.
    # A [series_skip] description seeds unticked on top of that — the project's
    # standing decision, overridable per session by re-ticking the box.
    _emittable = series.classification in EMITTED_CLASSIFICATIONS
    convert = _emittable and series.description.strip().lower() not in _project_skip_keys
    if imported is not None and _emittable:
        # The one-shot import is an explicit review, so it wins over the project
        # seed in *both* directions — a JSON that converts a project-skipped
        # series re-ticks it. Guarded on emittability, not on the current tick,
        # or the import could never say so; a scout stays unticked either way.
        convert = series.series_number not in imported.skipped_series
    seed_rows.append(
        {
            "Series #": series.series_number,
            "Description": series.description,
            # An anatomical shows its suffix, because for anat alone the datatype
            # does not determine the output — and the suffix comes from the
            # emitter (anat_suffix_for calls it) rather than from a second
            # derivation, so the cell cannot claim a suffix the file won't carry.
            # A bare `anat` here means nothing pinned one, which is a series that
            # converts to nothing and the case the dropdown exists to fix.
            "Type": format_type_token(series.classification, anat_suffix_for(series)),
            "Type from": series.classified_by,
            "# Files": series.file_count,
            "convert": convert,
            "task": task,
            "run": run,
            "fieldmap": fieldmap,
            "becomes": "",
        }
    )
if _unknown_groups:
    st.warning(
        "**The fieldmap column can't show these bindings** — the JSON names a "
        "pair this session's DICOMs don't contain, so the rows below fall back to "
        "the automatic binding. Turn the override back on if you meant them:\n"
        + "\n".join(
            f"- `{g}` (series {', '.join(str(n) for n in nums)})"
            for g, nums in _unknown_groups.items()
        )
    )

seed_df = pd.DataFrame(seed_rows)


def _apply_pending_edits(df: pd.DataFrame, store: dict[int, dict[str, Any]]) -> pd.DataFrame:
    if not store:
        return df
    df = df.copy()
    for idx, changes in store.items():
        if idx >= len(df):
            continue
        for col, value in changes.items():
            if col in df.columns:
                df.iat[idx, df.columns.get_loc(col)] = value
    return df


effective_df = _apply_pending_edits(seed_df, row_edits)

# ---- The hand-edited JSON, resolved BEFORE anything reads the table ----------
# When the override is on, the JSON *is* the config, and the table has to describe
# it rather than describe the edits it has stopped receiving. Previously the table
# kept showing (and accepting edits to) its own state while the JSON shipped, so
# `task`/`run`/`fieldmap` were three controls that silently did nothing, the
# save-as-project-default buttons persisted the table's bindings rather than the
# reviewed ones, and the half-pair check could hard-stop the page over a binding
# that wasn't in the submitted config (TODO #17.5).
#
# Reconciling here — above `edited_mapping` — fixes all of those at once, because
# everything downstream is derived from `effective_df`. `read_config_into_table`
# is the same reader the explicit import uses; the difference is that this is a
# *display* reconciliation, and the JSON stays the thing that ships.
_override_on = bool(st.session_state.get(OVERRIDE_KEY))
_override_text = st.session_state.get(OVERRIDE_TEXT_KEY) or ""
_override_error = None
_override_config = None
if _override_on and _override_text.strip():
    # Valid JSON is not yet a config. `[]` or `{"descriptions": [123]}` used to
    # pass json.loads and then crash the readers below, above the editor and its
    # Revert button, so the page could not be recovered from the page. A
    # candidate is accepted only once both readers have taken it.
    try:
        _candidate = json.loads(_override_text)
        _descs = _candidate.get("descriptions", []) if isinstance(_candidate, dict) else None
        if not isinstance(_descs, list) or not all(isinstance(d, dict) for d in _descs):
            raise ValueError('expected a JSON object whose "descriptions" is a list of objects')
        read_config_into_table(_candidate, series_list)
        plan_conversion(_candidate, series_list, subject=subject, session=session)
    except (ValueError, TypeError, KeyError, AttributeError) as exc:
        # json.JSONDecodeError is a ValueError.
        _override_error = str(exc) or type(exc).__name__
    else:
        _override_config = _candidate

if _override_config is not None:
    _from_json = read_config_into_table(_override_config, series_list)
    _override_unknown: dict[str, list[int]] = {}
    for _i, _num in enumerate(effective_df["Series #"]):
        _num = int(_num)
        # Guarded on the row being emittable, not on its current tick: the JSON
        # is the source of truth here, so it must be able to *re-tick* a row the
        # project skip (or an earlier edit) seeded unticked, while a scout —
        # which no JSON can convert — stays as it is.
        if token_datatype(effective_df.iat[_i, effective_df.columns.get_loc("Type")]) in (
            EMITTED_CLASSIFICATIONS
        ):
            effective_df.iat[_i, effective_df.columns.get_loc("convert")] = (
                _num not in _from_json.skipped_series
            )
        if _num in _from_json.task_by_series:
            effective_df.iat[_i, effective_df.columns.get_loc("task")] = _from_json.task_by_series[
                _num
            ]
        if _num in _from_json.run_by_series:
            effective_df.iat[_i, effective_df.columns.get_loc("run")] = _from_json.run_by_series[
                _num
            ]
        if _num in _from_json.group_by_series:
            _g = _from_json.group_by_series[_num]
            # A group this session's DICOMs don't contain has no column value to
            # land in, and blanking the cell says nothing — while
            # `session_fmap_rules` below skips an empty token, so "Save fieldmap
            # bindings as project default" would drop the binding without a word.
            # The import path above already warns about exactly this; the
            # override path needs the same warning, not a silent blank.
            if _g is not None and _g not in _group_token:
                _override_unknown.setdefault(_g, []).append(_num)
            effective_df.iat[_i, effective_df.columns.get_loc("fieldmap")] = (
                _NO_FMAP_TOKEN if _g is None else _group_token.get(_g, "")
            )
    if _override_unknown:
        st.warning(
            "**The JSON binds a fieldmap pair this session doesn't have.** The "
            "conversion still runs from the JSON as written, but the rows below "
            "show an empty fieldmap and saving the bindings as a project default "
            "would omit them:\n"
            + "\n".join(
                f"- `{g}` (series {', '.join(str(n) for n in nums)})"
                for g, nums in _override_unknown.items()
            )
        )


def _row_run(value: Any) -> int | None:
    return int(value) if pd.notna(value) else None


def _row_text(value: Any) -> str:
    """A text cell; a cleared one (None, or NaN) is empty, never the text "None"."""
    if value is None or (not isinstance(value, str) and pd.isna(value)):
        return ""
    return str(value)


# ---- Series the user has told the page not to convert ----
# Only rows duckbrain would otherwise emit for: unticking a scout is a no-op, and
# collecting it here would put it in the skip set and have the plan announce a
# "deliberate" drop for a series that was never going to convert.
skipped_series = {
    int(row["Series #"])
    for _, row in effective_df.iterrows()
    if token_datatype(row["Type"]) in EMITTED_CLASSIFICATIONS and not row["convert"]
}

# Stamp the reason on the series themselves, which is what carries it into the
# plan: `plan_conversion` reads `drop_reason` off `series_list`, so without this
# the preflight would report each skipped run as a series nothing claimed —
# indistinguishable from the anat-suffix bug that warning exists to catch.
_SKIP_REASON = "you unticked `convert` for it on this page"
#
# One-way on purpose: there is no branch clearing a stale reason, because there
# is no state for one to survive in. `series_list` is rebuilt by `list_series`
# at the top of every rerun and nothing caches it, so a re-ticked series arrives
# as a fresh `SeriesInfo` with `drop_reason` already empty.
#
# A [series_skip] row carries the project's reason instead, so a study-wide
# decision doesn't read as something this session's reviewer did.
for _s in series_list:
    if _s.series_number in skipped_series:
        _s.drop_reason = (
            PROJECT_SKIP_REASON
            if _s.description.strip().lower() in _project_skip_keys
            else _SKIP_REASON
        )

edited_mapping = [
    TaskRunEntry(
        series_number=int(row["Series #"]),
        description=row["Description"],
        role="bold" if token_datatype(row["Type"]) == "func" else "sbref",
        task=_row_text(row["task"]),
        run=_row_run(row["run"]),
    )
    for _, row in effective_df.iterrows()
    if token_datatype(row["Type"]) in ("func", "sbref")
]

# A BOLD or SBRef is named by its task; with none it has no valid name. A
# cleared cell used to arrive as the text "None" and be written as task-None.
_untasked = [e.series_number for e in edited_mapping if not e.task.strip()]
if _untasked:
    st.error(
        f"Series {', '.join(str(n) for n in _untasked)}: the **task** cell is empty. "
        "A BOLD or SBRef needs a task label to be named; type one in the table above."
    )
    st.stop()

# Bindings come off the bold rows, one per run — the grain the table edits at.
# Non-func rows carry a fieldmap value too (an fmap row shows its own pair), but
# only a bold's is a *binding*, so the rest are read past rather than prevented:
# st.data_editor disables columns, not cells.
session_fmap_rules = []
for _, row in effective_df.iterrows():
    if token_datatype(row["Type"]) != "func":
        continue
    token = str(row["fieldmap"] or "")
    if not token:
        continue
    group = _NO_FMAP if token == _NO_FMAP_TOKEN else _token_group.get(token)
    if group is None:
        continue
    session_fmap_rules.append(
        FmapRule(task=_row_text(row["task"]), group=group, run=_row_run(row["run"]))
    )

# An SBRef's cell is seeded from its BOLD and is display-only — it inherits, it
# does not bind. st.data_editor disables columns rather than cells, so the cell is
# editable and an edit here would otherwise be dropped without a word. Say so
# instead: a silently-ignored control is the thing CLAUDE.md forbids, and this one
# would be ignored precisely where the user thought they were fixing a fieldmap.
_bold_group = {
    (_row_text(r["task"]), _row_run(r["run"])): _row_text(r["fieldmap"])
    for _, r in effective_df.iterrows()
    if token_datatype(r["Type"]) == "func"
}
_ignored_sbref = [
    int(r["Series #"])
    for _, r in effective_df.iterrows()
    if token_datatype(r["Type"]) == "sbref"
    and (key := (_row_text(r["task"]), _row_run(r["run"]))) in _bold_group
    and _row_text(r["fieldmap"]) != _bold_group[key]
]
if _ignored_sbref:
    st.warning(
        "Series "
        + ", ".join(f"`{n}`" for n in sorted(_ignored_sbref))
        + " are SBRefs, which always take the fieldmap of the BOLD run they "
        "reference — the edit to their fieldmap cell will be ignored. Change the "
        "BOLD row instead and the SBRef follows it."
    )

# A bold pointed at a half pair would hand fMRIPrep a correction it cannot run.
# generate_config raises on it, so this catches it first — but as a warning that
# leaves the table up, not st.error + st.stop(). The stop fires *above* the
# table, so it took away the cell that made the binding, which is the only place
# to undo it; the skipped-half case below learned that a commit after it shipped.
# Waiting no longer clears it either, now that a row edit is durable.
#
# Rewritten to `none` rather than dropped, and the difference is not cosmetic:
# with no rule at all, `_assign_fmap_group` falls back to automatic assignment
# and binds the run to whichever complete pair is nearest in time — a *different*
# pair than the user picked, chosen silently, while the warning below claimed the
# run was uncorrected. Stating `none` is what makes the warning true.
_half_bound = sorted(
    {r.group for r in session_fmap_rules if r.group not in complete_groups and r.group != _NO_FMAP}
)
if _half_bound:
    session_fmap_rules = [
        dataclasses.replace(r, group=_NO_FMAP) if r.group in _half_bound else r
        for r in session_fmap_rules
    ]
    st.warning(
        "These runs are bound to a fieldmap pair that holds only one "
        f"phase-encoding direction: {', '.join(f'`{g}`' for g in _half_bound)}. "
        "A half pair can't correct anything, so they will be **written without "
        f"distortion correction**. Pick a complete pair or `{_NO_FMAP_TOKEN}` in "
        "the table to change that."
    )

# Skipping one half of a pair takes the whole pair out — a field is estimated from
# both halves or not at all — so the runs bound to it lose their correction. Their
# fieldmap cell still shows the pair's token, because it *displays* a binding made
# before the untick; carrying it into generate_config would raise "this session has
# no such group", which is true and useless when the user removed the group
# themselves three rows up.
#
# Reported here rather than raised. This shipped as st.error + st.stop() for
# exactly one commit and that was a trap: st.stop() fires *above* the table, so
# unticking a fieldmap half made the whole table disappear — taking with it the
# checkbox needed to undo it. A control whose misuse hides the control leaves no
# way back, and the user cannot even see what they did.
#
# Bound to `none`, not dropped. Dropping looked equivalent and was not: with the
# rule gone, `_assign_fmap_group` fell through to automatic assignment, so in a
# session holding a second complete pair the run was silently corrected by *that*
# pair while this warning said it was written uncorrected. The message was the
# only place the substitution would have shown, and it said the opposite.
_skipped_groups = {g for g, dirs in fieldmaps.groups.items() if skipped_series & set(dirs.values())}
_orphaned = sorted({r.group for r in session_fmap_rules if r.group in _skipped_groups})
if _orphaned:
    session_fmap_rules = [
        dataclasses.replace(r, group=_NO_FMAP) if r.group in _skipped_groups else r
        for r in session_fmap_rules
    ]
    st.warning(
        "You have unticked `convert` for at least one half of "
        f"{', '.join(f'`{g}`' for g in _orphaned)}. A pair estimates the field from "
        "both halves, so skipping one takes the **whole pair** out, and the runs "
        "bound to it will be written without distortion correction. Re-tick that "
        "half to undo it."
    )

try:
    auto_config = generate_config(
        series_list,
        fieldmaps,
        subject=subject,
        session=session,
        mapping=edited_mapping,
        fmap_rules=session_fmap_rules,
        skip=skipped_series,
    )
except ValueError as exc:
    # Still a stop, and not the trap `:790`/`:823` were — because the cause that
    # made those a locked door can no longer arrive here. Both repair passes above
    # rewrite an unsatisfiable rule to `none`, so nothing the table can produce
    # reaches `_assign_fmap_group`'s raise; a bad binding is now a warning with the
    # table still up, which is where the fix is.
    #
    # What lands here is generate_config's *other* ValueError: two detected
    # fieldmap groups reducing to one B0 identifier once characters illegal in a
    # nipype node name are stripped (`2.5mm` and `25mm`). That depends on the
    # series descriptions alone, not on any binding, so no upstream pass repairs
    # it and no cell in the table can either — the fix is renaming a sequence on
    # the console. And the call raised, so there is no config to render the plan,
    # the relation view or `becomes` from. Stopping is the honest outcome.
    st.error(f"Cannot generate a config: {exc}")
    st.stop()
auto_json = config_to_json(auto_config)

# The hand-edited JSON override (in the Advanced expander below) is read out of
# widget state *before* that widget renders — up where the table is reconciled
# against it — so `becomes`, the preflight and the relation view all describe what
# will actually be submitted rather than what the table alone would produce. Same
# trick as the editor's pending edits above.
effective_config = auto_config if _override_config is None else _override_config

# `becomes` is filled from the plan, which reads the config dict dcm2bids will
# consume — so the column cannot promise a filename the tool won't write.
plan = plan_conversion(effective_config, series_list, subject=subject, session=session)
_planned = plan.by_series
effective_df["becomes"] = [
    " + ".join(f.filename for f in _planned[num]) if num in _planned else "— not converted"
    for num in effective_df["Series #"]
]

# ---- Preflight ----
# Above the table on purpose: this is the part that helps a user who doesn't yet
# know what to scan for, which is most of them.
#
# The probe runs here and not earlier: every `st.stop()` guarding this region is
# above (no ingested sessions, no DICOM directory, an ungeneratable config), so a
# session that renders no preflight never pays for a subprocess. 0.15 s warm,
# 0.7 s cold, and cached per session by `session_probes`.
#
# `containers_dir` defaults to "" and `get_container_path` returns its default
# pattern even when nothing exists, so an unconfigured project would otherwise be
# told "container image not found: dcm2bids-3.2.0.sif" — a bare filename naming
# nothing. Ask for a host dcm2niix instead by passing None.
_probe_container = get_container_path(config) if paths.get("containers_dir") else None
_runtime = probe_runtime(_probe_container)
_probe_result = session_probes(series_list, _runtime)
_probes = _probe_result.by_number

findings = plan_warnings(plan, fieldmaps, probes=_probes)
_blocking = [finding for finding in findings if finding.severity == "error"]
_suspect = [finding for finding in findings if finding.severity == "warning"]
_notes = [finding for finding in findings if finding.severity == "info"]

with st.container(border=True):
    st.markdown("**Preflight**")
    if _override_error:
        st.error(
            f"The hand-edited JSON is invalid, so the table below still "
            f"reflects the generated config: {_override_error}"
        )
    for finding in _blocking:
        st.error(finding.message)
    for finding in _suspect:
        st.warning(finding.message)
    # Green has to mean every check ran. The phase-encoding checks skip silently
    # without a probe (`plan_warnings` takes `probes` as optional on purpose), so
    # a success message gated on "no findings" alone would report a clean bill on
    # checks that never happened — the specific way this feature ships broken.
    # Hence a *replacement*, not a caveat appended underneath: an st.success with
    # a warning under it still reads as a pass.
    #
    # The gate is the probe result, not `_runtime.available`: a probe can time
    # out, exit non-zero or read a malformed sidecar with a perfectly available
    # runtime — and the first two used to return a bare empty map, which is
    # why the gate is `.ok` and not just "did anything come back".
    _clean = not _blocking and not _suspect and not _override_error
    if _clean and _probes and _probe_result.ok:
        st.success(
            f"{len(plan.files)} file(s) will be written, every filename is legal "
            "BIDS, nothing collides, every series is accounted for, and the "
            f"phase encoding of the {len(_probes)} series dcm2niix could read "
            "matches its label."
        )
    elif _clean:
        st.info(
            f"{len(plan.files)} file(s) will be written, every filename is legal "
            "BIDS, nothing collides, and every series is accounted for — but "
            "the phase-encoding checks did not run, so this is clean only as "
            "far as duckbrain could look."
        )
    # Unconditional, not folded into the clean branch: a session that also has a
    # collision must still say the phase encoding went unchecked, or the user
    # fixes the collision, reruns, and gets green from a check that never ran.
    if _probe_note := probe_note(_runtime, _probe_result):
        st.caption(_probe_note)
    for finding in _notes:
        st.caption(f":material/info: {finding.message}")

# Under an active override the JSON is the config, so the decision columns are
# read-only and show what the JSON says. Left editable they were three controls
# that silently did nothing, and the only notice sat inside a collapsed expander
# at the bottom of the page (TODO #17.5).
_locked = ["Series #", "Description", "Type from", "# Files", "becomes"]
if _override_config is not None:
    _locked += ["Type", "convert", "task", "run", "fieldmap"]
    st.info(
        "**The hand-edited JSON is driving this conversion.** The columns below "
        "show what that JSON says and are read-only — edit it in **Advanced** at "
        "the bottom, or use *Load the JSON into the table* there to go back to "
        "editing rows."
    )

# What the Type dropdown offers: every declaration duckbrain can honour, plus
# whatever it already inferred for a row in this session. The second half is not
# a second set of choices — a `SelectboxColumn` cell whose value is absent from
# the options has nothing to render, and most rows hold an inferred
# classification (`scout`, `fmap`, `unknown`) that is deliberately *not*
# declarable. Choosing one of those is refused above, by name, rather than
# accepted and ignored; core/series_types says why each is excluded.
_type_options = list(DECLARABLE_TYPES) + sorted(
    {str(t) for t in effective_df["Type"] if str(t) not in DECLARABLE_TYPES}
)

st.data_editor(
    effective_df,
    width="stretch",
    hide_index=True,
    disabled=_locked,
    column_config={
        "Type": st.column_config.SelectboxColumn(
            "Type",
            options=_type_options,
            help="What this series *is*. Change it when duckbrain read the "
            "datatype wrong — check `Type from` first, because a wrong `header` "
            "verdict is a bug to report rather than something to paper over. "
            "An anatomical names its BIDS suffix, because `anat` alone doesn't "
            "say which file to write. Not a way to drop a series: untick "
            "`convert` for that. `fmap` isn't offered, because a label alone "
            "can't write one — a fieldmap has to be *paired*, so a missed one "
            "needs a detection rule instead. Declaring a diffusion series `dwi` "
            "also reclaims its `_SBRef` sibling, so there's no separate value "
            "for that.",
            width="medium",
        ),
        "Type from": st.column_config.TextColumn(
            "Type from",
            help="Where the Type came from. `header` means the DICOM headers "
            "state it; `name` means it was inferred from the series description, "
            "which is a guess and the one worth checking — a study-specific name "
            "like `food` or `Whack` says nothing about datatype. `project` means "
            "a `[series_types]` declaration in the project config states it, and "
            "outranks both.",
            width="small",
        ),
        "convert": st.column_config.CheckboxColumn(
            "convert",
            help="Untick to leave this series out of the conversion — `becomes` "
            "then reads *not converted* and no file is written for it. Unticking "
            "one half of a fieldmap pair removes the whole pair, since a field is "
            "estimated from both halves or not at all. Rows duckbrain has no way "
            "to convert (scouts, physio logs, the scanner's derived maps) start "
            "unticked and ticking them changes nothing. A description the "
            "project config's `[series_skip]` names also starts unticked in "
            "every session; re-ticking it converts it for this session only.",
            width="small",
        ),
        "run": st.column_config.NumberColumn("run", min_value=1, step=1, format="%d"),
        "fieldmap": st.column_config.SelectboxColumn(
            "fieldmap",
            options=["", *_group_token.values(), _NO_FMAP_TOKEN],
            help="For a functional run: which pair corrects it. Bindings are "
            "per-run, so two runs of one task may differ — the case a fieldmap "
            "re-shot mid-task creates. Fieldmap rows show the pair they belong "
            "to. Everything else leaves this blank.",
        ),
        "becomes": st.column_config.TextColumn(
            "becomes",
            help="The BIDS file dcm2bids will write for this series.",
            width="large",
        ),
    },
    key=EDITOR_KEY,
)

# A BIDS task entity must be alphanumeric. The config generator sanitizes anyway
# (so no invalid filename ever ships), but surface it so the rewrite isn't silent.
fixups = {
    e.task: sanitize_task_label(e.task)
    for e in edited_mapping
    if e.task and e.task != sanitize_task_label(e.task)
}
if fixups:
    st.warning(
        "Some task labels aren't valid BIDS entities (must be alphanumeric — no "
        "`_`, space, or `-`). They'll be written as: "
        + ", ".join(f"`{k}` → `{v}`" for k, v in fixups.items())
    )

# ---- Promote this session's review to project-wide defaults ----
if _nd_twins:
    if st.button(
        ":material/star: Save duplicate-reconstruction choice as project default",
        key="save_project_nd_policy",
        width="stretch",
        disabled=nd_policy == _project_nd_policy,
        help="Writes [conversion] nd_duplicates to the project config, so bulk "
        "convert and the cockpit build the same image this page is previewing.",
    ):
        from duckbrain.config import resolve_project_dir, save_project_config

        project_dir = resolve_project_dir(session_project() or None) or paths.get("bids_dir", "")
        if not project_dir:
            st.error("No project directory resolved — can't save the default.")
        else:
            with reported_save(Path(project_dir) / "code" / "duckbrain.toml"):
                # owned= is mandatory: [conversion] also holds bids_validate, and a
                # section-wide write replaces the whole table (DB-001).
                save_project_config(
                    project_dir,
                    {"conversion": {"nd_duplicates": nd_policy}},
                    owned={"conversion": ("nd_duplicates",)},
                )
                st.success(
                    f'Saved `nd_duplicates = "{nd_policy}"` to '
                    f"`{project_dir}/code/duckbrain.toml`. Sessions already converted "
                    "keep whatever they were converted with — re-run them to change it."
                )

# What a save would write: the project's declarations with this session's edits
# layered on, deduped by description and last-wins — the same list handed to
# classify_series above, so the button persists exactly what the table is showing
# rather than a second reconstruction of it.
from duckbrain.core.series_types import type_rule_lookup

_effective_type_rules = list(type_rule_lookup([*project_type_rules, *session_type_rules]).values())

# What a skip save would write: the project list with this session's tick state
# layered on, same last-wins layering as the type rules. A description promotes
# only when *every* row carrying it is unticked — identical descriptions where
# one run is the aborted one are the case a description key cannot express, so
# a mixed description stays per-session and the save says so rather than
# silently dropping the ticked copy. A fully re-ticked description comes *off*
# the project list, which is how a skip is undone from the same table that
# created it. Descriptions this session doesn't contain are preserved: other
# sessions' protocols are not this session's to unsay.
_desc_ticks: dict[str, list[bool]] = {}
_desc_spelling: dict[str, str] = {}
for _, _row in effective_df.iterrows():
    if token_datatype(_row["Type"]) not in EMITTED_CLASSIFICATIONS:
        continue
    _key = str(_row["Description"]).strip().lower()
    _desc_spelling.setdefault(_key, str(_row["Description"]).strip())
    _desc_ticks.setdefault(_key, []).append(bool(_row["convert"]))
_mixed_skip_descs = [_desc_spelling[k] for k, t in _desc_ticks.items() if any(t) and not all(t)]
_effective_skip = [d for d in project_skip if d.strip().lower() not in _desc_ticks] + [
    _desc_spelling[k] for k, t in _desc_ticks.items() if not any(t)
]

_save_type_col, _save_task_col, _save_fmap_col, _save_skip_col = st.columns(4)

with _save_type_col:
    if st.button(
        ":material/star: Save series types as project default",
        key="save_project_series_types",
        width="stretch",
        disabled=_effective_type_rules == project_type_rules,
        help="Writes the Type column's corrections to the project config's "
        "[series_types], keyed on series description. Every other subject then "
        "classifies the same way, and so do bulk convert and the cockpit — a "
        "datatype duckbrain misreads it misreads for the whole study.",
    ):
        from duckbrain.config import resolve_project_dir, save_project_series_types

        project_dir = resolve_project_dir(session_project() or None) or paths.get("bids_dir", "")
        if not project_dir:
            st.error("No project directory resolved — can't save the default.")
        else:
            with reported_save(Path(project_dir) / "code" / "duckbrain.toml"):
                save_project_series_types(project_dir, _effective_type_rules)
                st.success(
                    f"Saved {len(_effective_type_rules)} type declaration(s) to "
                    f"`{project_dir}/code/duckbrain.toml`. Sessions already converted "
                    "keep what they were converted with — re-run them to change it."
                )

with _save_task_col:
    if st.button(
        ":material/star: Save task/run mapping as project default",
        key="save_project_task_map",
        width="stretch",
        help="Writes the BOLD task rows to the project config's [task_mapping]. "
        "Other subjects then seed from these instead of the heuristic. "
        "Per-session edits still override.",
    ):
        from duckbrain.config import resolve_project_dir, save_project_task_map

        project_dir = resolve_project_dir(session_project() or None) or paths.get("bids_dir", "")
        if not project_dir:
            st.error("No project directory resolved — can't save the default.")
        else:
            with reported_save(Path(project_dir) / "code" / "duckbrain.toml"):
                rules = task_rules_from_mapping(edited_mapping)
                save_project_task_map(project_dir, rules)
                st.success(
                    f"Saved {len(rules)} task rule(s) to `{project_dir}/code/duckbrain.toml`."
                )

with _save_fmap_col:
    if st.button(
        ":material/star: Save fieldmap bindings as project default",
        key="save_project_fmap_map",
        width="stretch",
        disabled=not session_fmap_rules,
        help="Writes these bindings to the project config's [fmap_mapping]. A "
        "task whose runs all use the same pair is saved as one task-wide rule; "
        "only a task that genuinely differs run to run keeps per-run rows.",
    ):
        from duckbrain.config import resolve_project_dir, save_project_fmap_map

        project_dir = resolve_project_dir(session_project() or None) or paths.get("bids_dir", "")
        if not project_dir:
            st.error("No project directory resolved — can't save the default.")
        else:
            with reported_save(Path(project_dir) / "code" / "duckbrain.toml"):
                collapsed = collapse_fmap_rules(session_fmap_rules)
                save_project_fmap_map(project_dir, collapsed)
                _per_run = sum(1 for r in collapsed if r.run is not None)
                st.success(
                    f"Saved {len(collapsed)} binding(s) to "
                    f"`{project_dir}/code/duckbrain.toml`"
                    + (f", {_per_run} of them run-specific." if _per_run else ".")
                    + " A group named here must exist in every session — one that's "
                    "missing it fails loudly rather than silently using a different "
                    "pair."
                )

with _save_skip_col:
    if st.button(
        ":material/star: Save skipped series as project default",
        key="save_project_series_skip",
        width="stretch",
        disabled=skip_lookup(_effective_skip) == _project_skip_keys,
        help="Writes the unticked descriptions to the project config's "
        "[series_skip], so every session — including bulk convert and the "
        "cockpit — leaves them out. Only descriptions with *no* ticked row are "
        "saved: where two runs share a description and you kept one, that stays "
        "a per-session decision. Re-ticking every row of a saved description "
        "and saving again removes it.",
    ):
        from duckbrain.config import resolve_project_dir, save_project_series_skip

        project_dir = resolve_project_dir(session_project() or None) or paths.get("bids_dir", "")
        if not project_dir:
            st.error("No project directory resolved — can't save the default.")
        else:
            with reported_save(Path(project_dir) / "code" / "duckbrain.toml"):
                save_project_series_skip(project_dir, _effective_skip)
                st.success(
                    f"Saved {len(_effective_skip)} skipped description(s) to "
                    f"`{project_dir}/code/duckbrain.toml`. Sessions already converted "
                    "keep what they were converted with — re-run them to change it."
                    + (
                        " Not saved, because at least one of their rows is still "
                        "ticked: " + ", ".join(f"`{d}`" for d in _mixed_skip_descs) + " — "
                        "a description-keyed skip cannot drop one copy and keep the "
                        "other, so those stay per-session."
                        if _mixed_skip_descs
                        else ""
                    )
                )

# ---- The relation, read the other way round: pair -> the runs it corrects ----
# A table can only show one direction of an edge. This is the direction the user
# actually asks about, and it was previously nowhere on the page.
if fieldmaps.groups:
    with st.expander(
        ":material/link: Which pair corrects which run", expanded=len(complete_groups) > 1
    ):
        for group_name, dirs in fieldmaps.groups.items():
            bound = plan.corrected_by(group_name)
            with st.container(border=True):
                st.markdown(
                    f"{fmap_badge(group_name, fmap_colors)} &nbsp; {fmap_group_detail(dirs)}"
                )
                if bound:
                    for f in bound:
                        st.markdown(f"&nbsp;&nbsp;↳ `{f.filename}`")
                elif not is_complete_group(dirs):
                    st.caption("Incomplete pair — corrects nothing.")
                else:
                    st.caption("No runs bound to this pair.")

        unbound = plan.corrected_by(None)
        if unbound:
            with st.container(border=True):
                st.markdown(f"{fmap_badge(None, fmap_colors)} &nbsp; no distortion correction")
                for f in unbound:
                    st.markdown(f"&nbsp;&nbsp;↳ `{f.filename}`")

# ---- Advanced: hand-edit the JSON ----
# Behind an explicit opt-in, because the text area keeps its *own* widget state:
# left always-on, it silently stopped tracking the table above the moment anyone
# typed in it, and nothing on the page said which of the two would be submitted.
# That is the silently-degrading behavior CLAUDE.md forbids, so the override is
# stated, visible, and revertible.
#
# Deliberately NOT two-way-synced with the table. Two editable representations of
# one thing means something has to lose when both change, and the table is *lossy*
# relative to the JSON — criteria beyond SeriesNumber, arbitrary sidecar_changes,
# custom ids and dcm2bids options have no column. A continuous round trip would
# drop them silently. The back-import below is the honest version: explicit,
# one-shot, and it reports what it could not represent.
with st.expander(":material/settings: Advanced — edit the dcm2bids config JSON by hand"):
    override_json = st.checkbox(
        "Edit the JSON directly instead of using the table above",
        value=False,
        key=OVERRIDE_KEY,
        help="While this is off, the config is regenerated from the Conversion "
        "Plan table on every change. Turn it on to hand-edit; the table then "
        "stops driving the config until you turn it back off or revert.",
    )
    if override_json:
        st.warning(
            "**The table above no longer drives the config.** Your edits below "
            "are what gets submitted."
        )
        edited_json = st.text_area(
            "dcm2bids config JSON",
            value=auto_json,
            height=400,
            key=OVERRIDE_TEXT_KEY,
        )
        if edited_json.strip() != auto_json.strip():
            st.caption(":material/edit: Edited — this differs from what the table would generate.")
            c_revert, c_import = st.columns(2)
            with c_revert:
                if st.button(
                    ":material/undo: Revert to the generated config",
                    key="revert_json",
                    width="stretch",
                ):
                    st.session_state.pop(OVERRIDE_TEXT_KEY, None)
                    st.rerun()
            with c_import:
                if st.button(
                    ":material/upload: Load these edits back into the table",
                    key="import_json",
                    width="stretch",
                    help="Reads task, run and fieldmap group back out of "
                    "the JSON and applies them to the table, then turns "
                    "the override off. Anything the table has no column "
                    "for is reported rather than dropped silently.",
                ):
                    st.session_state["_pending_json_import"] = edited_json
                    st.rerun()
    else:
        edited_json = auto_json
        st.caption("Generated from the table above. Read-only while the override is off.")
        st.code(auto_json, language="json")

# The config that actually gets saved and submitted.
parsed_config = None if _override_error else effective_config

# ---- Save config / Convert / Export ----
st.divider()

col1, col2, col3 = st.columns(3)

# Read from wherever the review actually is; save to where we can write.
# These differ only when [paths] dcm2bids_config_dir is set and a legacy config
# still sits beside the DICOMs, in which case saving migrates it.
config_json_path = dcm2bids_config_write_path(paths, subject, session)

with col1:
    save_config_btn = st.button("Save Config JSON")
    st.caption(f"This session's dcm2bids config, saved as `{config_json_path}`.")
with col2:
    convert_btn = st.button("Submit Conversion Job", type="primary")
with col3:
    export_btn = st.button("Export SBATCH Script")

force = st.checkbox(
    "Force overwrite existing BIDS output",
    value=False,
    help="Passes dcm2bids `--force_dcm2bids --clobber`. Without it dcm2bids "
    "skips every file that already exists, so re-running over a converted "
    "session leaves it exactly as it was.",
)

if parsed_config is None and (save_config_btn or convert_btn or export_btn):
    st.error("Fix the JSON errors above before proceeding.")
    st.stop()

# Save config (same file the "already reviewed" notice above reports on).

if save_config_btn and parsed_config:
    from duckbrain.core.conversion import save_dcm2bids_config

    # Its PermissionError names the fix ([paths] dcm2bids_config_dir); uncaught,
    # the page showed a traceback instead of that message.
    try:
        save_dcm2bids_config(parsed_config, config_json_path)
    except OSError as exc:
        st.error(str(exc))
    else:
        st.success(f"Config saved to: `{config_json_path}`")

# Logs + submitted scripts go to the project's shared log_dir (not node-local
# work_dir=/tmp), so a failed job's log stays reachable from the GUI/login node.
log_dir = paths.get("log_dir", "") or f"{paths.get('work_dir', '/tmp')}/logs"

# Submit and export both go through `advance_one`, the same controller the bulk
# button above and the cockpit use. This page used to render and submit its own
# sbatch, which meant the single most-used conversion path wrote no
# `record_submission` row at all: no provenance for the run, and no job id for
# the cockpit to hang a log or a cancel button off — its cells just said "No job
# id recorded for this unit/stage".
#
# No new controller parameter is needed for the reviewed JSON. `_build_dcm2bids`
# reads `<sourcedata>/<sub[/ses]>/dcm2bids_config.json` and only auto-generates
# when it is absent, and that is exactly the path saved just below.
if (convert_btn or export_btn) and parsed_config:
    from duckbrain.core.conversion import save_dcm2bids_config
    from duckbrain.core.pipeline import advance_one

    # Guarded as the save above is: its PermissionError names the fix, and a
    # config that was not written must not be converted from.
    try:
        save_dcm2bids_config(parsed_config, config_json_path)
    except OSError as exc:
        st.error(str(exc))
        st.stop()
    try:
        if convert_btn:
            job_id = advance_one(config, "converted", subject, session, force=force)
            st.success(f"Job submitted! Job ID: **{job_id}** — logs will appear in `{log_dir}`")
        else:
            export_path = advance_one(
                config, "converted", subject, session, export_only=True, force=force
            )
            st.success(f"Script exported to: `{export_path}`")
            with st.expander("View script"):
                st.code(Path(export_path).read_text(), language="bash")
    except Exception as e:
        show_error(f"{'Submission' if convert_btn else 'Export'} failed", e)
