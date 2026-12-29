"""Page 3a: Project — the dataset-management surface.

Status and Setup used to straddle three concerns — machine/user *config*,
project *management*, and *orchestration* — and the seams showed as pages that
felt like they were about several things at once. This page is the management
concern on its own: the BIDS root's metadata files (`participants.tsv`,
`dataset_description.json`), the standard validator, and the study's declared
expectations. Setup keeps machine/user config and project creation; Status is
purely the cockpit + SLURM view.

The panels are on-demand on purpose: everything here that costs a subprocess or
opens data runs only inside its button, never on a plain render. The warnings
the expectation checks produce still render on **Status**, next to the board
they judge — this page is where the declaration is *made*, not where its
shortfall is read.
"""

from pathlib import Path

import streamlit as st

st.set_page_config(page_title="Project — duckbrain", layout="wide")
st.title("Project")
st.caption(
    "Your BIDS dataset: the files that describe it, a check against the BIDS standard, "
    "and what each session of this study should contain."
)

# ---- Load config ----
try:
    from duckbrain.config import load_config
    from duckbrain.gui.components import session_project

    config = load_config(project_dir=session_project() or None)
except FileNotFoundError:
    st.error("Configuration not found. Please complete **Project Setup** first.")
    st.stop()

from duckbrain.gui.components import require_project

require_project(config)
paths = config.get("paths", {})
bids_dir = paths.get("bids_dir", "")

from duckbrain.gui.components import flush_toasts, queue_toast, reported_save

# A save on the previous run confirms itself here; see `components.queue_toast`
# for why it cannot confirm itself next to the save.
flush_toasts()


def _unit_label(subject: str, session: str) -> str:
    return f"sub-{subject}" + (f" / ses-{session}" if session else "")


# ---- The dataset's own files ----
from duckbrain.gui import dataset_files

left, right = st.columns(2)
with left.container(border=True):
    dataset_files.participants(config)
with right.container(border=True):
    dataset_files.description(config)

#: Where the panel parks its last result. Not `st.cache_data`: a cache keyed on
#: the dataset path would serve a stale "clean" after a bad conversion, which is
#: the failure mode this whole item exists to remove.
_VALIDATION_STATE = "bids_validation"


def _bids_validation_section() -> None:
    """Run the BIDS validator on demand and show what it found.

    Its own panel rather than a `core/checks.py` REGISTRY entry, for three
    reasons and the first is decisive. (1) `run_checks` returns nothing when a
    project declares no `[expected]`, so registering here would make BIDS
    validation silently conditional on an opt-in that has nothing to do with it —
    the BIDS spec is not a project's declaration of intent. (2) `ConsistencyIssue`
    has no file list, and a validator finding is *about* files; flattening forty
    paths into a message destroys what makes it actionable. (3) It speaks a
    third-party vocabulary (code, helpUrl) and only when asked.

    The subprocess runs only inside the button — a render does a session-state
    lookup and a couple of `Path.exists()` calls, nothing more.
    """
    from duckbrain.core.pipeline import resolve_container
    from duckbrain.core.validation import validate_bids, validator_unavailable_reason

    try:
        container = resolve_container(config, "converted")
    except Exception:
        container = None
    reason = validator_unavailable_reason(container, bids_dir)

    result = st.session_state.get(_VALIDATION_STATE)
    if result is not None and result.bids_dir != str(bids_dir):
        result = None  # a different project's answer is not this project's
    state = result.headline() if result is not None else "not run this session"

    # Open once there is a result: the label is the expander's identity, so the new
    # one is drawn closed, and pressing the button looked as if it had done nothing.
    with st.expander(
        f":material/fact_check: BIDS validation — {state}", expanded=result is not None
    ):
        st.caption(
            "Checks that the dataset is well **formed** — structure, naming, required "
            "files. It does not check that the data means what you intended: run "
            "against a tree whose fieldmap intent was inverted, it reported zero "
            "fieldmap issues while fMRIPrep silently skipped distortion correction. "
            "A clean result here is a floor, not an all-clear."
        )
        if reason:
            st.info(f"Can't run the validator: {reason}")
        elif st.button(
            "Validate now", icon=":material/play_arrow:", key="validate_bids_btn", width="stretch"
        ):
            with st.spinner("Running bids-validator…"):
                st.session_state[_VALIDATION_STATE] = validate_bids(config)
            st.rerun()

        if result is None:
            return
        if not result.ran:
            st.warning(f"The validator did not run: {result.unavailable_reason}")
            return

        for issue in (*result.errors, *result.warnings):
            render = st.error if issue.severity == "error" else st.warning
            render(f"**{issue.code}** — {issue.reason}")
            if issue.files:
                shown = "\n".join(f"- `{p}`" for p in issue.files)
                extra = issue.n_files - len(issue.files)
                if extra > 0:
                    shown += f"\n- …and {extra} more"
                st.caption(shown)
            if issue.help_url:
                st.caption(issue.help_url)

        if not result.issues:
            st.success("No errors or warnings.")

        summary = result.summary or {}
        bits = [f"{summary.get('totalFiles', 0)} files"]
        for key, label in (("subjects", "subjects"), ("sessions", "sessions"), ("tasks", "tasks")):
            n = len(summary.get(key) or [])
            if n:
                bits.append(f"{n} {label}")
        st.caption(
            f"{' · '.join(bits)} — measured {result.ran_at:%Y-%m-%d %H:%M:%S} "
            f"in {result.duration_s:.1f}s"
        )


def _expectations_section() -> None:
    """Declare what a session of this study should contain — elicit, then freeze.

    The elicit-from-a-good-session flow is the whole usability argument for the
    feature: nobody hand-writes a declaration, so the draft has to come from data
    the user has already reviewed. What makes it worth anything is that it is then
    *frozen* — every later session is judged against that one instead of against
    itself, which is the circularity `core/expectations.py` exists to break.

    Deliberately not on the Setup page: this is a study-design statement made once
    you have seen a session convert correctly, not a machine setting. The warnings
    it drives render on **Status**, next to the board they judge — the declaration
    lives here, the *reading* stayed with the cockpit.
    """
    from duckbrain.config import resolve_project_dir, save_project_expectations
    from duckbrain.core.expectations import (
        SessionExpectation,
        declared,
        elicit,
        expected_participants,
        has_bids_unit,
    )
    from duckbrain.core.surveyor import discover_units

    current = declared(config) or {}
    label = ":material/target: Declared expectations" + (
        "" if current else " — none set (checks off)"
    )

    with st.expander(label):
        st.caption(
            "Every other expectation in duckbrain is re-derived from the data it "
            "judges, so a run that was never acquired shrinks the expectation to "
            "match and reads complete. This is the one declaration that can't. "
            "Absent means the checks don't run. Shortfalls against it appear as "
            "warnings on **Status**."
        )

        if current:
            want = SessionExpectation.from_config_section(current.get("session"))
            _, count = expected_participants(config)
            bits = []
            if count:
                bits.append(f"**{count}** participants")
            if want.anat:
                bits.append(", ".join(f"**{n}**× {s}" for s, n in sorted(want.anat.items())))
            if want.fmap_pairs:
                bits.append(f"**{want.fmap_pairs}** fieldmap pair(s)")
            if want.task:
                bits.append(
                    ", ".join(f"**{n}** run(s) of `{t}`" for t, n in sorted(want.task.items()))
                )
            st.markdown("Each session should have: " + " · ".join(bits) if bits else "_(empty)_")
            exceptions = current.get("exceptions") or {}
            if exceptions:
                st.caption(
                    f"{len(exceptions)} accepted deviation(s): "
                    + ", ".join(f"`{k}`" for k in sorted(exceptions))
                    + " — edit these in `code/duckbrain.toml`."
                )

        units = [
            (sub, ses) for sub, ses in discover_units(paths) if has_bids_unit(bids_dir, sub, ses)
        ]
        if not units:
            st.info("Nothing converted yet — there's no session to derive a declaration from.")
            return

        choice = st.selectbox(
            "Derive from a session you've reviewed and trust",
            units,
            format_func=lambda u: _unit_label(*u),
            key="expect_source",
        )
        draft = elicit(config, *choice)
        # Plain text: Python highlighting colours strings #09ab3b on the code
        # background, 2.88:1, under WCAG's 4.5:1 (usability F43).
        st.code(str(draft or "{}"), language="text")

        roster, roster_count = expected_participants(config)
        if roster:
            # A list of subject labels checks more than a count does (which
            # subject is missing, not only that one is), and a number box
            # cannot hold it. Freeze used to overwrite it with its length.
            st.caption(
                f"Participants: a roster of {roster_count} subject label(s) is declared in "
                "`code/duckbrain.toml`. Freezing keeps it as written; edit the file to change it."
            )
            n_participants = roster_count
        else:
            n_participants = st.number_input(
                "Participants this study plans to scan (0 = don't declare)",
                min_value=0,
                value=roster_count,
                key="expect_participants",
                help="The one thing the filesystem genuinely can't know — reading it "
                "back off disk would reproduce the circularity this exists to break. "
                "It's what catches a subject scanned but never ingested.",
            )

        st.caption(
            "Saved in duckbrain's settings for this project, `code/duckbrain.toml`, and not in "
            "the dataset's own files."
        )
        c_save, c_clear = st.columns(2)
        project_dir = resolve_project_dir(session_project() or None) or bids_dir
        with c_save:
            if st.button(
                ":material/star: Freeze this as the study's expectation",
                width="stretch",
                disabled=not (draft or n_participants),
            ):
                if not project_dir:
                    st.error("No project directory resolved — can't save.")
                else:
                    section = dict(current)
                    if draft:
                        section["session"] = draft
                    if roster:
                        pass  # the declared list stays as written
                    elif n_participants:
                        section["participants"] = int(n_participants)
                    else:
                        section.pop("participants", None)
                    with reported_save(Path(project_dir) / "code" / "duckbrain.toml"):
                        save_project_expectations(project_dir, section)
                        queue_toast(f"Saved to {project_dir}/code/duckbrain.toml")
                        st.rerun()
        with c_clear:
            if st.button(
                "Remove declaration",
                width="stretch",
                disabled=not current,
                help="Turns the expectation checks back off. Nothing else changes.",
            ):
                if not project_dir:
                    st.error("No project directory resolved — can't save.")
                else:
                    with reported_save(Path(project_dir) / "code" / "duckbrain.toml"):
                        save_project_expectations(project_dir, {})
                        queue_toast("Declaration removed — expectation checks are off.")
                        st.rerun()


_bids_validation_section()
_expectations_section()
