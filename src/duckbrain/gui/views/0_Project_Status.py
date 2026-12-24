"""Page 0: Project Status — the pipeline cockpit.

Answers "what's done, what's half-done, what's running, what's left" across the
whole project *and* lets you launch the next step per unit from one place.

Two truths are fused (see ``core.pipeline.survey_live``): filesystem completion
(graded by expected outputs, so a crashed run reads *partial* not done) and live
SLURM state (so a job running *right now* reads *running*, never re-runnable).
Run controls are dependency-gated by ``stage_runnable``. Ingestion is intentionally
not launchable here (synchronous, maps raw folders → units); use Data Ingestion.

The board *is* the launch surface: each SLURM cell is a status icon that opens a
popover — ▶ to launch (params inline), or, when a job exists, a reference to that
exact job (id + live squeue/sacct detail + log tail, and re-run when failed).
The former separate Job Monitor is folded in as the "All SLURM jobs" panel (the
catch-all for jobs not tied to a board cell) fed from the same single SLURM pull.
"""

from __future__ import annotations

from collections import defaultdict
from typing import TYPE_CHECKING, Any

import pandas as pd
import streamlit as st

if TYPE_CHECKING:
    from streamlit.delta_generator import DeltaGenerator
    from streamlit.elements.lib.mutable_popover_container import PopoverContainer

    from duckbrain.config import Config
    from duckbrain.core.pipeline import JobIndex
    from duckbrain.slurm.monitor import JobInfo

st.set_page_config(page_title="Project Status — duckbrain", layout="wide")
st.title("Project Status")
st.caption(
    "Completion by expected outputs (not folder presence) fused with live SLURM "
    "state — a crashed run shows *partial*, a live one shows *running*."
)

# ---- Load config (outside the refreshing fragment) ----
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

project_name = config.get("project", {}).get("name", "")
if project_name:
    st.caption(f"Project: **{project_name}** — `{paths['bids_dir']}`")

if config.get("nordic", {}).get("use_nordic", False):
    st.caption(
        ":material/ac_unit: **use_nordic** on — fMRIPrep reads NORDIC-denoised input and is "
        "gated on the `nordic` stage."
    )

if config.get("gnc", {}).get("use_gnc", False):
    st.caption(
        ":material/grid_on: **use_gnc** on — fMRIPrep corrects gradient nonlinearity in its "
        "own resampling and is gated on the `gnc` stage."
    )

if config.get("fmriprep", {}).get("subject_fit", False):
    st.caption(
        ":material/join_inner: **subject_fit** on — the fMRIPrep fit aligns all of a subject's "
        "sessions in one job, and each session's fMRIPrep writes its data from it. Run the fit "
        "again after adding a session."
    )

if config.get("freesurfer", {}).get("use_external", False):
    st.caption(
        ":material/neurology: **use_external** FreeSurfer on — fMRIPrep imports the external "
        "recon (`--fs-no-resume`) and is gated on the `freesurfer` stage, "
        "which runs once per subject."
    )

from duckbrain.core.checks import run_checks
from duckbrain.core.consistency import check_consistency
from duckbrain.core.pipeline import (
    DEFAULT_OUTPUT_SPACES,
    SLURM_STAGES,
    STAGE_SPECS,
    LaunchBlock,
    advance_one,
    launch_block,
    read_submissions,
    stage_ready,
    stage_runnable,
    survey_live,
)
from duckbrain.core.surveyor import Status, stage_columns, summarize
from duckbrain.gui.components import flush_toasts, queue_toast, show_error

# A launch or cancel on the previous run confirms itself here; see
# `components.queue_toast` for why it cannot confirm itself at the call site.
flush_toasts()

# ---- Refresh controls ----
#
# Two cadences, not one (`#42.6`). A refresh is a full survey plus a squeue and a
# sacct call, and the only thing that can change between two of them without
# anyone touching the GUI is a job's state — so 30 s is right while something is
# in the queue and wasteful for the hours a board spends showing a finished
# project. The interval is fixed when the fragment is decorated, i.e. at page
# level, so a change of cadence needs a full rerun; `dashboard` asks for one at
# the moment the queue empties or fills, which is exactly as often as the answer
# changes.
_FAST_REFRESH = "30s"
_SLOW_REFRESH = "5m"

#: Whether this project had a job in the queue at the last render. Absent means
#: "not yet known", and the fast cadence is the safe assumption there: it costs
#: one extra refresh, where guessing idle would leave a live board stale for
#: five minutes.
_LIVE_KEY = "cockpit_jobs_live"


c_refresh, c_auto = st.columns([1, 3])
with c_refresh:
    if st.button(
        "Refresh", icon=":material/refresh:", help="Re-scan the filesystem and re-query SLURM"
    ):
        st.rerun()
with c_auto:
    auto = st.checkbox(
        "Auto-refresh",
        value=False,
        key="auto_refresh",
        help="Re-surveys the project and re-queries SLURM (squeue/sacct) every "
        f"{_FAST_REFRESH} while this project has jobs in the queue, every "
        f"{_SLOW_REFRESH} when it does not. Off by default to avoid load on the "
        "scheduler.",
    )

_FS_ICON = {
    Status.COMPLETE.value: ":green[:material/check_circle:] complete",
    Status.PARTIAL.value: ":orange[:material/contrast:] partial",
    Status.MISSING.value: ":gray[:material/radio_button_unchecked:] missing",
    Status.NA.value: "— n/a",
}
_JOB_ICON = {
    "running": ":blue[:material/progress_activity:] running",
    "queued": ":gray[:material/schedule:] queued",
    "failed": ":red[:material/error:] failed",
}

# A cell the project itself holds back, by `LaunchBlock.kind`.
_BLOCK_ICON = {
    "held": ":gray[:material/pause_circle:] held",
    "unreviewed": ":orange[:material/rate_review:] no reviewed config",
    "unset": ":orange[:material/tune:] no version set",
    "recipe": ":orange[:material/call_split:] settings changed",
}

# Stage keys are lowercase identifiers; what a user reads is the tool's own
# spelling. `.capitalize()` produced "Fmriprep" and "Mriqc", which a student
# learning these tools would take as the names.
_STAGE_TITLES = {
    "ingested": "Ingested",
    "converted": "Converted",
    "nordic": "NORDIC",
    "gnc": "Gradient correction",
    "freesurfer": "FreeSurfer",
    "fmriprep_fit": "fMRIPrep fit",
    "fmriprep": "fMRIPrep",
    "mriqc": "MRIQC",
    "qsiprep": "QSIPrep",
}


def _stage_title(stage: str) -> str:
    if stage not in _STAGE_TITLES and stage.startswith("fmriprep"):
        return "fMRIPrep " + stage.removeprefix("fmriprep").lstrip("_-")  # another folder of it
    return _STAGE_TITLES.get(stage, stage.capitalize())


def _job_title(stage: str) -> str:
    """The stage as a thing to run. "Converted" names a state, not a job."""
    return "BIDS conversion" if stage == "converted" else _stage_title(stage)


def _cell(fs_val: str, job_val: str) -> str:
    """A live job overlay (running/queued/failed) wins the icon; else filesystem."""
    return _JOB_ICON.get(job_val) or _FS_ICON.get(fs_val, fs_val)


def _unit_label(subject: str, session: str) -> str:
    return f"sub-{subject}" + (f" / ses-{session}" if session else "")


def _emoji(icon: str) -> str:
    """First token of a '<icon> <word>' status label, for a compact cell trigger.

    Icons are Material Symbols, which Streamlit serves itself: emoji render as
    empty boxes on a browser with no emoji font, such as a compute node's.
    """
    return icon.split(" ", 1)[0] if icon else "·"


def _latest_jobs(config: Config) -> dict[tuple[str, str, str], str]:
    """Map (subject, session, stage) -> most-recent job id from the durable log.

    The submission log is written in chronological (append) order, so a later row
    for the same unit/stage wins. This is the durable source for a failed cell's
    job id — it outlives sacct's window, and the log file it names is still on disk.
    """
    subs = read_submissions(config, limit=1_000_000)
    out: dict[tuple[str, str, str], str] = {}
    if subs.empty:
        return out
    for _, r in subs.iterrows():
        sub = "" if pd.isna(r["subject"]) else str(r["subject"])
        ses = "" if pd.isna(r["session"]) else str(r["session"])
        stage = "" if pd.isna(r["stage"]) else str(r["stage"])
        job = "" if pd.isna(r["job_id"]) else str(r["job_id"])
        if job:
            out[(sub, ses, stage)] = job
    return out


def _stage_params(
    stage: str, config: Config, key_prefix: str, subject: str = "", session: str = ""
) -> dict[str, Any]:
    """Render (and return) the per-stage launch parameters. Same knobs the old
    single-launch control exposed, now scoped to one cell's popover via key_prefix.

    subject/session gate options that only make sense given what is already on
    disk for that unit (currently anat reuse)."""
    params: dict[str, Any] = {}
    if stage == "fmriprep":
        fp = config.get("fmriprep", {})
        params["output_spaces"] = st.text_input(
            "Output spaces",
            value=" ".join(fp.get("output_spaces", DEFAULT_OUTPUT_SPACES)),
            key=f"{key_prefix}_spaces",
        )
        # Both knobs name the SLURM allocation, not the fMRIPrep flags: --nprocs is
        # the allocation's CPUs outright and --mem-mb is derived from its memory
        # (config.tool_mem_gb), so raising either moves both of its numbers.
        from duckbrain.config import MEM_HEADROOM_GB, get_slurm_resources
        from duckbrain.gui.components import memory_box_default

        fp_slurm = get_slurm_resources(config, "fmriprep")
        params["nprocs"] = st.number_input(
            "CPUs",
            value=int(fp_slurm["cpus"]),
            min_value=1,
            key=f"{key_prefix}_nprocs",
            help="The SLURM allocation, and fMRIPrep's --nprocs — one number, since "
            "fMRIPrep counts --nprocs across all its processes.",
        )
        params["mem_gb"] = st.number_input(
            "Memory (GB)",
            value=memory_box_default(fp_slurm["memory"], "fMRIPrep"),
            min_value=1,
            key=f"{key_prefix}_mem",
            help="The SLURM allocation. fMRIPrep is told "
            f"{MEM_HEADROOM_GB} GB less, so a node overshooting its target stays "
            "inside the allocation instead of being OOM-killed.",
        )
        params["anat_only"] = st.checkbox("Anat-only", key=f"{key_prefix}_anat")
        # Reuse needs preprocessed anatomicals already on disk for this SUBJECT —
        # any session, since the anat is typically acquired once and shared. Offering
        # it otherwise submits a job that silently rebuilds the anat.
        from duckbrain.core.fmriprep import anat_derivative_session, has_anat_derivatives

        deriv_dir = config["paths"]["derivatives_dir"]
        reusable = has_anat_derivatives(deriv_dir, subject) if subject else False
        anat_ses = anat_derivative_session(deriv_dir, subject) if reusable else ""
        # Name the source session: reusing another session's anat is the intended
        # longitudinal behaviour, but silently is how it reads as a bug.
        source = f"ses-{anat_ses}" if anat_ses else "this subject"
        params["use_derivatives"] = st.checkbox(
            "Reuse anat derivatives",
            key=f"{key_prefix}_deriv",
            disabled=not reusable,
            help=f"Skips anat preprocessing and reuses the anatomicals already on disk "
            f"for {source}. If you are re-running because the anat stage itself went "
            "wrong, leave this off — it would reuse the bad anat."
            if reusable
            else f"No preprocessed anatomicals for sub-{subject} in any session yet — "
            "run fMRIPrep with Anat-only first.",
        )
        params["extra_flags"] = st.text_input(
            "Custom fMRIPrep flags", value=fp.get("extra_flags", ""), key=f"{key_prefix}_flags"
        )
    elif stage == "qsiprep":
        from duckbrain.config import MEM_HEADROOM_GB, get_slurm_resources
        from duckbrain.core.qsiprep import QsiprepConfigError, output_resolution
        from duckbrain.gui.components import memory_box_default

        qp = config.get("qsiprep", {})
        # No default, on purpose: --output-resolution is a single interpolation
        # and a study-level scientific choice, so an unset project gets an empty
        # box and a submission that refuses rather than a number nobody chose.
        # See config/base.toml's [qsiprep].
        # A set value that is not a number raises; shown, not a crash of the
        # board. The box starts empty, which submission refuses with its fix.
        try:
            resolution = output_resolution(config)
        except QsiprepConfigError as exc:
            st.error(str(exc))
            resolution = None
        params["output_resolution"] = st.text_input(
            "Output resolution (mm)",
            value="" if resolution is None else str(resolution),
            key=f"{key_prefix}_res",
            placeholder="Required",
            help="The isotropic voxel size everything is resampled to. QSIPrep "
            "requires it and has no default — a wrong value gives data that looks "
            "usable and is wrongly sampled, so duckbrain will not guess one. Set it "
            "once in the project's code/duckbrain.toml to stop retyping it.",
        )
        qp_slurm = get_slurm_resources(config, "qsiprep")
        params["nprocs"] = st.number_input(
            "CPUs",
            value=int(qp_slurm["cpus"]),
            min_value=1,
            key=f"{key_prefix}_nprocs",
            help="The SLURM allocation, and QSIPrep's --nprocs — one number.",
        )
        params["mem_gb"] = st.number_input(
            "Memory (GB)",
            value=memory_box_default(qp_slurm["memory"], "QSIPrep"),
            min_value=1,
            key=f"{key_prefix}_mem",
            help=f"The SLURM allocation. QSIPrep is told {MEM_HEADROOM_GB} GB less.",
        )
        params["extra_flags"] = st.text_input(
            "Custom QSIPrep flags", value=qp.get("extra_flags", ""), key=f"{key_prefix}_flags"
        )
    elif stage == "converted":
        params["force"] = st.checkbox(
            "Force re-convert (dcm2bids --force)", key=f"{key_prefix}_force"
        )
    return params


def _launch(
    stage: str,
    sub: str,
    ses: str,
    config: Config,
    params: dict[str, Any],
    *,
    verb: str = "Submitted",
) -> None:
    """Submit one stage for one unit, queue a confirmation, and rerun the fragment."""
    try:
        job_id = advance_one(config, stage, sub, ses, **params)
        queue_toast(f"{verb} {_stage_title(stage)} for {_unit_label(sub, ses)} — job {job_id}")
        st.rerun()
    except Exception as e:
        show_error("Could not launch", e)


def _conversion_problems(config: Config, sub: str, ses: str) -> None:
    """Why the conversion check failed this unit, file by file."""
    from duckbrain.core.conversion_check import FAILED, UNCHECKED, unit_state

    state = unit_state(config, sub, ses)
    for finding in state.failures:
        st.error(finding.message)
    if state.status == FAILED:
        st.caption(
            "The conversion check found this. Correct the reviewed config if it is wrong, "
            "delete the files named here, then convert again with Force re-convert ticked."
        )
    elif state.status == UNCHECKED:
        st.caption("The converted BOLD files have not been checked.")


def _run_popover(row: pd.Series, stage: str, config: Config) -> None:
    from duckbrain.core.surveyor import run_progress

    sub, ses = str(row["subject"]), str(row["session"])
    st.markdown(f"**Run {_job_title(stage)}** — {_unit_label(sub, ses)}")
    # A partial cell has to say how partial. Without the count it reads as an
    # unexplained "not done" and the operator goes and counts files by hand.
    if row.get(stage) == "partial":
        progress = run_progress(config, stage, sub, ses)
        if progress:
            done, total = progress
            st.warning(
                f"{done} of {total} expected outputs present — {total - done} still missing."
            )
        if stage == "converted":
            _conversion_problems(config, sub, ses)
    params = _stage_params(
        stage, config, key_prefix=f"run_{stage}_{sub}_{ses}", subject=sub, session=ses
    )
    if st.button(
        f"Run {_job_title(stage)}",
        icon=":material/play_arrow:",
        type="primary",
        key=f"runbtn_{stage}_{sub}_{ses}",
    ):
        _launch(stage, sub, ses, config, params)


def _job_popover(
    row: pd.Series,
    stage: str,
    config: Config,
    latest_jobs: dict[tuple[str, str, str], str],
    log_dir: str,
    jobs_by_id: dict[str, JobInfo],
    runnable: bool,
    job_state: str,
    blocked: LaunchBlock | None = None,
) -> None:
    """A cell with a SLURM job (running / queued / failed) — a reference to the
    exact job: its id + live squeue/sacct detail (state, node, elapsed, reason,
    exit) + the log tail, and a re-run for a failed stage. Running/queued show the
    *live* partial log, so a "pending"/"running" cell answers "what is it doing?"."""
    from duckbrain.slurm.monitor import find_job_logs, job_log

    sub, ses = str(row["subject"]), str(row["session"])
    state = _JOB_ICON.get(job_state, job_state)
    st.markdown(f"**{state}** — {_stage_title(stage)} · {_unit_label(sub, ses)}")

    # A subject-level stage (FreeSurfer) is recorded under an empty session,
    # because advance_one drops it; looked up under the row's session it was
    # never found, so the cell had no job id, log or Cancel.
    record_ses = "" if STAGE_SPECS[stage].unit == "subject" else ses
    job_id = latest_jobs.get((sub, record_ses, stage), "")
    info = jobs_by_id.get(job_id) if job_id else None
    if not job_id:
        st.caption("No job id recorded for this unit/stage.")
    else:
        bits = [f"job `{job_id}`"]
        if info is not None:
            for label, val in (
                ("by", info.user),
                ("state", info.state),
                ("node", info.nodes),
                ("elapsed", info.time_used),
                ("reason", info.reason),
                ("exit", info.exit_code),
            ):
                if val and str(val) not in ("None", ""):
                    bits.append(f"{label} {val}")
        st.caption(" · ".join(bits))
        if not log_dir:
            st.caption("No log directory configured.")
        else:
            files = find_job_logs(job_id, log_dir)
            logs = job_log(job_id, log_dir)
            if files:
                st.caption("log: " + ", ".join(f"`{p.name}`" for p in files))
            # Both streams, stderr first for a failed job. This used to be
            # `stdout or stderr`, so stderr appeared only when stdout was
            # entirely empty — and fMRIPrep always writes a stdout banner, which
            # made the traceback unreachable from the cell that was reporting the
            # failure. The Job Monitor tab below has always shown both.
            order = ("stderr", "stdout") if job_state == "failed" else ("stdout", "stderr")
            shown = False
            for stream in order:
                text = logs[stream]
                if not text:
                    continue
                shown = True
                st.caption(f"**{stream}**")
                st.code(text[-4000:], language="text")
                st.download_button(
                    f":material/download: Download {stream} tail",
                    data=text,
                    file_name=f"{stage}_{job_id}.{stream}.log",
                    key=f"dl_{stream}_{stage}_{sub}_{ses}",
                )
            if not shown:
                st.caption(f"No log file yet in `{log_dir}` for job {job_id}.")
    if stage == "converted" and job_state == "failed":
        # The job fails when its conversion check does; the log tail names the
        # files too, but among everything else the job printed.
        _conversion_problems(config, sub, ses)
    if runnable:  # a failed stage is re-runnable; running/queued are gated
        st.divider()
        params = _stage_params(
            stage, config, key_prefix=f"re_{stage}_{sub}_{ses}", subject=sub, session=ses
        )
        if st.button(
            f"Re-run {stage}",
            icon=":material/refresh:",
            type="primary",
            key=f"rerun_{stage}_{sub}_{ses}",
        ):
            _launch(stage, sub, ses, config, params, verb="Re-submitted")
    elif blocked is not None:
        st.divider()
        st.info(blocked.reason)
    elif job_state in ("running", "queued") and job_id and _someone_elses(info):
        # The board shows every project member's jobs, but scancel only works on
        # your own: say whose it is instead of offering a button that fails.
        st.divider()
        st.caption(f"Submitted by {info.user}. Only they can cancel it." if info else "")
    elif job_state in ("running", "queued") and job_id:
        # An in-flight job can be cancelled here (scancel), behind a confirm tick.
        st.divider()
        confirm = st.checkbox("Confirm cancel", key=f"cancelchk_{stage}_{sub}_{ses}")
        if st.button(
            f"Cancel job {job_id}",
            icon=":material/cancel:",
            disabled=not confirm,
            key=f"cancel_{stage}_{sub}_{ses}",
        ):
            from duckbrain.slurm.monitor import cancel_job

            try:
                cancel_job(job_id)
                queue_toast(
                    f"Cancelled job {job_id} — {_stage_title(stage)} {_unit_label(sub, ses)}",
                    icon=":material/stop_circle:",
                )
                st.rerun()
            except Exception as e:
                show_error("Could not cancel", e)


def _someone_elses(info: JobInfo | None) -> bool:
    """Whether a job on the board was submitted by another user."""
    from duckbrain.slurm.monitor import current_user

    return info is not None and bool(info.user) and info.user != current_user()


def _queue_headroom(config: Config, n: int, queued: int) -> str:
    """Empty unless SLURM would refuse some of *n* submissions for a full queue.

    A ceiling nobody has met here — Talapas allows 30001 submitted jobs — and one
    that is ordinary at 100 or 500 elsewhere, where a 200-unit bulk run walks
    into it halfway and reports as a pile of identical rejections. ``None`` from
    ``submit_limit`` means the question could not be asked, which is not the same
    as no headroom: say nothing rather than refuse a submission the cluster would
    have taken.

    *queued* comes from the render's own squeue pull rather than a fresh one —
    the cockpit makes exactly one squeue and one sacct call per render on
    purpose (``docs/pipeline-cockpit.md``), and this is a bulk popover per stage.
    """
    from duckbrain.slurm.monitor import submit_limit

    limit = submit_limit(account=config.get("slurm", {}).get("account", ""))
    if limit is None:
        return ""
    if queued + n <= limit:
        return ""
    return (
        f"SLURM allows you {limit} submitted job(s) at once and {queued} are already "
        f"queued, so at most {max(limit - queued, 0)} of these {n} would be accepted. "
        "Submit in batches, or wait for the queue to drain."
    )


def _describe_units(units: list[pd.Series]) -> tuple[str, str]:
    """What a bulk run covers: a short scope for its title, and the list under it.

    The list names every unit, unless subjects have several sessions each, where
    it runs to hundreds and hides what matters: which subjects, and how much of
    each.
    """
    per_subject: dict[str, int] = {}
    for r in units:
        per_subject[str(r["subject"])] = per_subject.get(str(r["subject"]), 0) + 1
    if len(per_subject) == 1:
        scope = f"1 subject (sub-{next(iter(per_subject))})"
    else:
        scope = f"{len(per_subject)} subjects"
    if any(r["session"] for r in units):
        scope += f", {len(units)} session(s)"
    if 1 < len(per_subject) < len(units):
        return scope, ", ".join(
            f"sub-{s} × {n}" if n > 1 else f"sub-{s}" for s, n in per_subject.items()
        )
    return scope, ", ".join(_unit_label(str(r["subject"]), str(r["session"])) for r in units)


def _bulk_popover(
    stage: str,
    units: list[pd.Series],
    config: Config,
    queued: int,
    *,
    place: str = "",
    filters: str = "",
) -> None:
    """Run every currently-runnable unit in *units* for one stage (guarded).

    Opened from a column header, or from a subject's own label (*place* is then
    the subject, which keeps the two popovers' widgets apart). *filters*
    describes the board's filters, empty when there are none.

    Submission is a blocking sequential loop — one sbatch per unit, ~0.2-1 s each
    — so at 100 subjects the GUI would sit dead for a minute or more with nothing
    on screen. It reports like the Conversion page's bulk path instead: a
    progress bar while it runs and one row per unit when it is done, so a
    submission that half-worked says *which* half (`#42.4`).
    """
    n = len(units)
    scope, listing = _describe_units(units)
    at = f"{stage}_{place}" if place else stage
    st.markdown(f"**Run all {_job_title(stage)}** — {scope}")
    if filters:
        st.caption(f":material/filter_alt: Limited to the board's filters: {filters}.")
    st.caption(f"{n} ready: {listing}")
    st.caption("Bulk runs use config-default parameters. For per-unit knobs, open a cell.")
    too_many = _queue_headroom(config, n, queued)
    if too_many:
        st.error(too_many)
    # Per-stage confirm key so ticking one column can't arm another; and per
    # filter, so a tick given for one subject isn't still set when the filter is
    # cleared and the same button means every subject.
    confirm = st.checkbox(
        f"Yes — submit {n} {_job_title(stage)} job(s)",
        key=f"bulk_confirm_{at}" + (f"_{filters}" if filters else ""),
    )
    if st.button(
        f":material/fast_forward: Run all {n} {_job_title(stage)}",
        type="primary",
        disabled=not confirm or bool(too_many),
        key=f"bulk_run_{at}",
    ):
        _bulk_submit(stage, units, config, place=place)
    last = st.session_state.get(_bulk_results_key(stage, place))
    if last:
        st.caption("Last bulk run of this stage: not every unit was submitted.")
        st.dataframe(pd.DataFrame(last), width="stretch", hide_index=True)
        if st.button("Dismiss", key=f"bulk_dismiss_{at}"):
            st.session_state.pop(_bulk_results_key(stage, place), None)
            st.rerun()


def _bulk_submit(stage: str, units: list[pd.Series], config: Config, *, place: str = "") -> None:
    """Submit every unit, reporting progress and one result row each."""
    from duckbrain.slurm.monitor import is_submit_limit_rejection

    n = len(units)
    progress = st.progress(0.0, text=f"Submitting {n} {_job_title(stage)} job(s)…")
    results: list[dict[str, str]] = []
    ok = 0
    for i, r in enumerate(units):
        sub, ses = str(r["subject"]), str(r["session"])
        label = _unit_label(sub, ses)
        try:
            job_id = advance_one(config, stage, sub, ses)
            results.append({"unit": label, "job": job_id, "result": "submitted"})
            ok += 1
        except Exception as e:
            results.append({"unit": label, "job": "—", "result": f"error: {e}"})
            # A full queue rejects every job still to come, so continuing turns
            # one fact into 200 copies of itself. Stop and say what was skipped.
            if is_submit_limit_rejection(str(e)):
                for skipped in units[i + 1 :]:
                    results.append(
                        {
                            "unit": _unit_label(str(skipped["subject"]), str(skipped["session"])),
                            "job": "—",
                            "result": "not attempted — SLURM refused the one before it",
                        }
                    )
                break
        progress.progress((i + 1) / n, text=f"Submitting {_job_title(stage)}: {i + 1}/{n}")
    progress.empty()

    # Kept in session state and drawn by _bulk_popover, not here: the rerun
    # that refreshes the board after any success threw away a table drawn in
    # this run, so a partial submission lost the rows saying which units
    # failed. Kept only when something failed, and replaced by the next bulk
    # run of this stage.
    if ok < n:
        st.session_state[_bulk_results_key(stage, place)] = results
    else:
        st.session_state.pop(_bulk_results_key(stage, place), None)
    queue_toast(f"Submitted {ok}/{n} {_job_title(stage)} job(s)")
    if ok:
        st.rerun()


def _bulk_results_key(stage: str, place: str = "") -> str:
    return f"bulk_results_{stage}" + (f"_{place}" if place else "")


def _subject_popover(
    subject: str, by_stage: dict[str, list[pd.Series]], config: Config, queued: int, filters: str
) -> None:
    """Run one stage for every ready session of one subject, from its label."""
    stage = st.selectbox(
        f"Stage to run for sub-{subject}",
        list(by_stage),
        format_func=_stage_title,
        key=f"subjstage_{subject}",
    )
    _bulk_popover(stage, by_stage[stage], config, queued, place=subject, filters=filters)


#: Cell popover keys. Their real job is to be the *open-state* handle: a
#: state-tracking popover parks its open/closed flag in ``st.session_state`` under
#: this key, which is how a test opens one and how the state survives the
#: fragment's next auto-refresh.
def _cell_popover_key(stage: str, subject: str, session: str) -> str:
    return f"cellpop_{stage}_{subject}_{session}"


def _lazy_popover(
    col: DeltaGenerator, label: str, stage: str, sub: str, ses: str
) -> PopoverContainer:
    """A cell popover that computes its body only while it is open."""
    return col.popover(
        label,
        width="stretch",
        on_change="rerun",
        key=_cell_popover_key(stage, sub, ses),
    )


def _render_cell(
    col: DeltaGenerator,
    row: pd.Series,
    stage: str,
    config: Config,
    runnable_map: dict[tuple[str, str, str], bool],
    latest_jobs: dict[tuple[str, str, str], str],
    log_dir: str,
    jobs_by_id: dict[str, JobInfo],
    blocked_map: dict[tuple[str, str, str], LaunchBlock],
) -> None:
    """One matrix cell: status icon, upgraded to a popover when there's an action.

    - running / queued / failed -> job-reference popover (id + live detail + log;
      re-run when the stage is failed/runnable). A "pending" cell thus links to
      the exact SLURM job instead of being a dead badge.
    - runnable (missing, deps met) -> ▶ popover with the stage's launch params
    - held back by the project -> static "held" icon, with the reason on hover
    - otherwise (complete / gated) -> static icon, in place (never vanishes).

    **The body runs only while the popover is open**, which is not Streamlit's
    default: an ``on_change="ignore"`` popover computes its whole content on
    every render and ships it to the browser closed. That is affordable for one
    cell and not for a board — a running cell globs and reads its SLURM logs, a
    runnable fMRIPrep cell walks the derivatives tree twice asking whether this
    subject has anatomicals to reuse, and the board redraws inside a 30 s
    fragment. At 100 subjects it was doing all of that ~200 times a refresh for
    content nobody had asked to see. ``on_change="rerun"`` makes opening and
    closing a state change, so ``.open`` can be read and the work deferred to
    the one cell the operator actually clicked (`#42.2`, and the half of DB-010
    that never shipped).
    """
    fs = row.get(stage, "")
    job = row.get(f"{stage}_job", "")
    icon = _cell(fs, job)
    if stage not in SLURM_STAGES:
        col.markdown(icon)
        return
    sub, ses = str(row["subject"]), str(row["session"])
    runnable = runnable_map.get((sub, ses, stage), False)
    blocked = blocked_map.get((sub, ses, stage))
    if job in ("running", "queued", "failed"):
        pop = _lazy_popover(col, _emoji(icon), stage, sub, ses)
        if pop.open:
            with pop:
                _job_popover(
                    row, stage, config, latest_jobs, log_dir, jobs_by_id, runnable, job, blocked
                )
    elif blocked is not None:
        col.markdown(_BLOCK_ICON[blocked.kind], help=blocked.reason)
    elif runnable:
        pop = _lazy_popover(col, f":material/play_arrow: {_emoji(icon)}", stage, sub, ses)
        if pop.open:
            with pop:
                _run_popover(row, stage, config)
    else:
        col.markdown(icon)


def _blocked_cells(matrix: pd.DataFrame, config: Config) -> dict[tuple[str, str, str], LaunchBlock]:
    """Cells the project holds back, over the whole board.

    A hold shows whatever the cell is waiting for. A missing review shows only
    once the cell would otherwise be launchable: before that it is not what
    stands in the way.
    """
    out: dict[tuple[str, str, str], LaunchBlock] = {}
    for _, row in matrix.iterrows():
        sub, ses = str(row["subject"]), str(row["session"])
        for stage in SLURM_STAGES:
            if stage not in matrix.columns or row[stage] in _DONE:
                continue
            if row.get(f"{stage}_job", "") in ("running", "queued"):
                continue
            block = launch_block(config, stage, sub, ses)
            if block and (block.kind == "held" or stage_ready(row, stage, config)):
                out[(sub, ses, stage)] = block
    return out


#: Nothing left to do: the stage is complete, or does not apply to the project.
_DONE = (Status.COMPLETE.value, Status.NA.value)


def _filter_choice(label: str, options: list[str], key: str, **kwargs: Any) -> list[str]:
    """A multiselect where an empty choice means everything.

    Streamlit raises on a remembered value that is no longer an option, which is
    what opening another project with a filter set would give it.
    """
    kept = [v for v in st.session_state.get(key, []) if v in options]
    if kept != st.session_state.get(key, []):
        st.session_state[key] = kept
    return st.multiselect(label, options, key=key, **kwargs)


#: Rows per board page. A row is one `st.columns` of popovers, so the cost of a
#: page is linear in this — and past about this many the operator is scrolling
#: rather than reading anyway.
_PAGE_SIZE = 50


def _paginate(view: pd.DataFrame) -> pd.DataFrame:
    """One page of the board, with a picker above it — or the whole thing.

    Below :data:`_PAGE_SIZE` rows there is no control at all, which is every
    project duckbrain has been dogfooded on. Above it the alternative is
    rendering several hundred rows of widgets per refresh, and the
    `only_incomplete` filter is no help precisely mid-study, when most rows *are*
    incomplete (`#42.6`).

    Bulk submission is unaffected by design: `runnable_by_stage` is built from
    every filtered row before this, so a column's "run all" never means "run
    this page".
    """
    pages = (len(view) + _PAGE_SIZE - 1) // _PAGE_SIZE
    if pages <= 1:
        return view
    # Clamp before the widget exists: a remembered page above the new maximum —
    # the filter was ticked, or a stage finished — is an error from Streamlit,
    # not a silent fallback.
    if int(st.session_state.get("board_page", 1)) > pages:
        st.session_state["board_page"] = 1
    page = int(
        st.number_input(
            "Page",
            min_value=1,
            max_value=pages,
            step=1,
            key="board_page",
            width=160,
            help=f"{len(view)} units to show, {_PAGE_SIZE} per page.",
        )
    )
    start = (page - 1) * _PAGE_SIZE
    shown = view.iloc[start : start + _PAGE_SIZE]
    st.caption(
        f"Units {start + 1}–{start + len(shown)} of {len(view)} — page {page} of {pages}. "
        "Run all, under a stage's name, covers every page of what the filters show."
    )
    return shown


def _deep_links() -> None:
    st.caption("Need advanced params or per-session review? Open the full pages:")
    # Every grouped page has a link here: a top-bar dropdown's items come last
    # in the Tab order (streamlit/streamlit#17339), so for a keyboard user
    # these are the short route, and for Ingestion the only in-page one.
    for path, label, icon in [
        ("views/2_Data_Ingestion.py", "Data Ingestion", ":material/move_to_inbox:"),
        ("views/3_BIDS_Conversion.py", "BIDS Conversion", ":material/genetics:"),
        ("views/4_Preprocessing.py", "Preprocessing", ":material/neurology:"),
        (
            "views/3a_Project.py",
            "Project (metadata, validation, expectations)",
            ":material/folder_open:",
        ),
        ("views/5_QC_Overview.py", "QC (review each run's quality)", ":material/search:"),
        ("views/5a_QC_Inspect.py", "QC Inspect (one run in depth)", ":material/troubleshoot:"),
    ]:
        _link(path, label, icon)


def _link(path: str, label: str, icon: str) -> None:
    """``st.page_link``, degrading to a caption in a standalone render.

    ``st.page_link`` raises outside ``st.navigation`` (every page test, any
    one-page debug run); a caption naming the target keeps the render alive
    and keeps the link visible to a test.
    """
    try:
        st.page_link(path, label=label, icon=icon)
    except Exception:
        st.caption(label)


def _outcome_checks_section(config: Config) -> None:
    """The cached outcome checks (L3, `docs/sanity-checks.md` Slice C).

    These open tool reports and image data, so they never run on the render
    path — this body reads one small JSON (`code/logs/checks.json`) and a
    fingerprint of stats, and the measurement itself runs only inside the
    button. What makes rendering a *cached* verdict honest is the staleness
    marker: the snapshot carries a fingerprint of the inputs it measured, and
    a changed fingerprint is shown rather than silently serving an old "clean"
    as current — the exact failure the validation panel refused a cache over.
    """
    from duckbrain.core.checks import (
        EXPENSIVE,
        REGISTRY,
        read_checks_snapshot,
        run_expensive_checks,
        snapshot_is_stale,
    )
    from duckbrain.core.conversion_check import FAILED, UNCHECKED, check_project, project_states

    snapshot = read_checks_snapshot(config)
    stale = snapshot is not None and snapshot_is_stale(config, snapshot)
    if snapshot is None:
        state = "not measured yet"
    else:
        n = len(snapshot.issues)
        state = ("clean" if not n else f"{n} issue(s)") + f", measured {snapshot.ran_at}"
        if stale:
            state += " — :material/warning: inputs changed since"

    # The conversion checks are saved per unit and by the jobs too, so they are
    # read live rather than from the snapshot (core/conversion_check.py).
    conversions = project_states(config)
    bad = [u for u in conversions if u.state.status == FAILED]
    unchecked = [u for u in conversions if u.state.status == UNCHECKED]
    if bad:
        state += f" · {len(bad)} conversion(s) failed their check"
    if unchecked:
        state += f" · {len(unchecked)} conversion(s) not checked"

    # The label changes once a run lands ("not measured yet" → "clean, …"), and
    # Streamlit treats a relabelled expander as a new one, which opens closed.
    # So the run's own result was hidden behind a click until it was reopened.
    just_ran = bool(st.session_state.pop("_outcome_checks_ran", False))
    with st.expander(f":material/biotech: Outcome checks — {state}", expanded=just_ran):
        st.caption(
            "These open the tools' own output to confirm the work really happened, "
            "which the board can't tell from file names alone: that fMRIPrep "
            "corrected distortion on each run that has a fieldmap, that NORDIC "
            "actually changed the data it denoised, and that each converted BOLD file "
            "is a whole run (a conversion job checks its own). They take a while, so they run "
            "only when you press the button, and the result is kept until the data "
            "change."
        )
        if st.button(
            "Run outcome checks now",
            icon=":material/play_arrow:",
            key="outcome_checks_btn",
            width="stretch",
        ):
            with st.spinner("Reading tool reports and image data…"):
                run_expensive_checks(config)
                try:
                    not_run = [f"{u.label}: {u.error}" for u in check_project(config) if u.error]
                except ValueError as exc:  # a setting that means nothing
                    not_run = [str(exc)]
            st.session_state["_conversion_checks_not_run"] = not_run
            st.session_state["_outcome_checks_ran"] = True
            st.rerun()

        for reason in st.session_state.pop("_conversion_checks_not_run", []):
            st.error(f"Could not check a conversion. {reason}")
        if conversions:
            st.markdown(
                f"- **Converted BOLD files:** {len(conversions) - len(unchecked)} of "
                f"{len(conversions)} session(s) checked, {len(bad)} failed"
            )
        for unit in bad:
            st.warning(f"**{unit.label}** — " + " ".join(f.message for f in unit.state.failures))
        if unchecked:
            st.caption(
                "Not checked, so graded on the number of files only: "
                + ", ".join(u.label for u in unchecked[:10])
                + (f", and {len(unchecked) - 10} more" if len(unchecked) > 10 else "")
            )

        if snapshot is None:
            return
        if stale:
            st.warning(
                "Inputs have changed since this was measured — a new run, a fixed "
                "sidecar, or deleted files. The findings below describe the state at "
                "measurement time; re-run to refresh."
            )
        # What each check examined, so a clean result is distinguishable from
        # one with nothing to look at (usability F32).
        coverage = []
        for check in REGISTRY:
            if check.cost != EXPENSIVE or check.slug not in snapshot.checked:
                continue
            n = snapshot.checked[check.slug]
            flagged = sum(i.check == check.slug for i in snapshot.issues)
            if not n:
                line = f"nothing to check yet (no {check.examines})"
            elif not flagged:
                line = f"{n} {check.examines} checked, none flagged"
            else:
                line = f"{n} {check.examines} checked, {flagged} finding(s) below"
            coverage.append(f"- **{check.label}:** {line}")
        if coverage:
            st.markdown("\n".join(coverage))
        labels = {c.slug: c.label for c in REGISTRY if c.label}
        for issue in snapshot.issues:
            text = f"**{labels.get(issue.check, issue.check)}** — {issue.message}"
            if issue.severity == "note":
                st.info(text)
            elif issue.severity == "error":
                st.error(text)
            else:
                st.warning(text)
        if not snapshot.issues:
            if snapshot.checked and not any(snapshot.checked.values()):
                st.info("Nothing flagged, because there was nothing to check yet.")
            else:
                st.success("Nothing flagged.")


def _submission_log(config: Config) -> None:
    with st.expander("Recent submissions (durable log)"):
        subs = read_submissions(config, limit=25)
        if subs.empty:
            st.caption(
                "No submissions recorded yet. Jobs launched here (and from the "
                "stage pages) are appended to `code/logs/submissions.tsv` — a record "
                "that outlives sacct's ~7-day window."
            )
        else:
            st.dataframe(subs.iloc[::-1], width="stretch", hide_index=True)  # newest first


def _all_jobs_section(jobs: JobIndex, config: Config) -> None:
    """The folded-in Job Monitor: every SLURM job (active + 7-day history) — the
    catch-all the unit×stage board can't hold (orphan/manual/other-tool jobs) —
    plus an arbitrary-job-id log viewer. Fed from survey_live's single pull."""
    active, history = jobs["active"], jobs["history"]
    with st.expander(
        f":material/terminal: All SLURM jobs — {len(active)} active · "
        f"{len(history)} recent (+ log lookup)"
    ):
        st.caption(
            "The board is organized by unit × stage; this catches every job — "
            "including ones not tied to a cell — and looks up any job's log. "
            "It lists this project's jobs from everyone on its Slurm account, "
            "plus your own jobs from anywhere."
        )
        st.markdown("**Active** (squeue)")
        if active:
            st.dataframe(
                pd.DataFrame(
                    [
                        {
                            "Job ID": j.job_id,
                            "Name": j.name,
                            "User": j.user,
                            "State": j.state,
                            "Partition": j.partition,
                            "Time": j.time_used,
                            "Limit": j.time_limit,
                            "Nodes": j.nodes,
                            "Reason": j.reason,
                        }
                        for j in active
                    ]
                ),
                width="stretch",
                hide_index=True,
            )
        else:
            st.caption("No active jobs.")

        st.markdown("**Recent history** (sacct, 7 days)")
        if history:
            hist_df = pd.DataFrame(
                [
                    {
                        "Job ID": j.job_id,
                        "Name": j.name,
                        "User": j.user,
                        "State": j.state,
                        "Elapsed": j.time_used,
                        "Start": j.start_time,
                        "End": j.end_time,
                        "Exit": j.exit_code,
                    }
                    for j in history
                ]
            )
            states = sorted(hist_df["State"].unique())
            sel = st.multiselect("Filter by state", states, default=states, key="jm_states")
            st.dataframe(hist_df[hist_df["State"].isin(sel)], width="stretch", hide_index=True)
        else:
            st.caption("No job history in the last 7 days.")

        st.markdown("**Log viewer** — any job id")
        c1, c2 = st.columns(2)
        jid = c1.text_input("Job ID", key="jm_jobid", placeholder="e.g. 45452962")
        ld = c2.text_input(
            "Log directory", value=config.get("paths", {}).get("log_dir", ""), key="jm_logdir"
        )
        if jid and ld:
            from duckbrain.slurm.monitor import job_log

            logs = job_log(jid, ld)
            if logs["stdout"]:
                st.code(logs["stdout"][-5000:], language="text")
            if logs["stderr"]:
                st.caption("stderr:")
                st.code(logs["stderr"][-5000:], language="text")
            if not logs["stdout"] and not logs["stderr"]:
                st.info(f"No log found for job `{jid}` in `{ld}`.")


def _has_live_jobs(matrix: pd.DataFrame) -> bool:
    """Whether any cell on the board is running or queued *for this project*.

    Read off the board's own job columns rather than off squeue, deliberately:
    the question is whether what is on screen can change by itself, and another
    project's jobs cannot change it.
    """
    return any(
        matrix[col].isin(("running", "queued")).any()
        for stage in SLURM_STAGES
        if (col := f"{stage}_job") in matrix.columns
    )


@st.fragment(
    run_every=(_FAST_REFRESH if st.session_state.get(_LIVE_KEY, True) else _SLOW_REFRESH)
    if auto
    else None
)
def dashboard() -> None:
    with st.spinner("Surveying project & querying SLURM…"):
        matrix, jobs = survey_live(config, with_jobs=True)

    # The cadence is baked into the decorator above, so switching it needs a
    # rerun of the page and not of this fragment. Asked for only on the
    # transition, which happens when the last job lands or the first is
    # submitted — not every 30 s.
    live = _has_live_jobs(matrix)
    if auto and live != st.session_state.get(_LIVE_KEY, True):
        st.session_state[_LIVE_KEY] = live
        st.rerun()

    if matrix.empty:
        st.info(
            "No subjects found yet. Ingest DICOMs on the **Data Ingestion** page, "
            "or point Project Setup at a directory that already contains BIDS data."
        )
        return

    # Stage columns are per-project: one carrying more than one fMRIPrep tree
    # gets a column per variant (`#5b` Case 2). Taken from the surveyor rather
    # than laid out from STAGES here, so the board draws exactly what was graded
    # — the two lists disagreeing is how a surveyed variant goes undrawn.
    stages = stage_columns(config)
    # A stage no unit needs gets a line, not a column: most projects use neither
    # NORDIC, gradient correction, an external recon nor diffusion, and four
    # empty columns squeezed the ones in use. A job there still brings it back
    # (NORDIC can be launched from its own page while the project has it off).
    unused = [
        s
        for s in stages
        if (matrix[s] == Status.NA.value).all()
        and not (f"{s}_job" in matrix.columns and matrix[f"{s}_job"].astype(bool).any())
    ]
    stages = tuple(s for s in stages if s not in unused)

    # ---- Per-stage rollup ----
    summary = summarize(matrix)
    blocked_map = _blocked_cells(matrix, config)
    held_cells = {key for key, block in blocked_map.items() if block.kind == "held"}
    st.header("Overview")
    cols = st.columns(len(stages))
    for col, stage in zip(cols, stages, strict=True):
        counts = summary[stage]
        # A stage that applies to no unit reads "—", not "0/N": 0-of-N is a
        # progress claim, and it was the headline number telling a finished
        # non-NORDIC project it had N units of work left (TODO #17.4).
        if counts.get(Status.NA.value, 0) == len(matrix) and len(matrix):
            col.metric(_stage_title(stage), "—", help="does not apply to this project")
            continue
        col.metric(
            _stage_title(stage),
            f"{counts[Status.COMPLETE.value]}/{len(matrix)}",
            help="complete / total",
        )
        bits = []
        job_col = f"{stage}_job"
        # A unit with a live job is reported once, by its job state. Its outputs
        # are still missing (or half-written) on disk, and counting it there too
        # made one queued unit read "1 running · 1 missing" — two claims about
        # one unit, one of them wrong — while its own cell said queued.
        in_flight = pd.Series(False, index=matrix.index)
        if job_col in matrix.columns:
            running = int((matrix[job_col] == "running").sum())
            queued = int((matrix[job_col] == "queued").sum())
            failed = int((matrix[job_col] == "failed").sum())
            in_flight = matrix[job_col].isin(("running", "queued"))
            if running:
                bits.append(f"{_JOB_ICON['running'].split()[0]} {running} running")
            if queued:
                bits.append(f"{_JOB_ICON['queued'].split()[0]} {queued} queued")
            if failed:
                bits.append(f"{_JOB_ICON['failed'].split()[0]} {failed} failed")
        # Held is not work owed, so it is counted apart from missing.
        held = pd.Series(
            [
                (str(s), str(ses), stage) in held_cells
                for s, ses in zip(matrix["subject"], matrix["session"], strict=True)
            ],
            index=matrix.index,
        )
        counted = ~in_flight & ~held
        partial = int(((matrix[stage] == Status.PARTIAL.value) & counted).sum())
        missing = int(((matrix[stage] == Status.MISSING.value) & counted).sum())
        if partial:
            bits.append(f"{_emoji(_FS_ICON[Status.PARTIAL.value])} {partial} partial")
        if missing:
            bits.append(f"{_emoji(_FS_ICON[Status.MISSING.value])} {missing} missing")
        if held.any():
            bits.append(f"{_emoji(_BLOCK_ICON['held'])} {int(held.sum())} held")
        col.caption(
            " · ".join(bits) if bits else f"{_emoji(_FS_ICON[Status.COMPLETE.value])} all complete"
        )

    if unused:
        st.caption("Not used in this project: " + ", ".join(map(_stage_title, unused)) + ".")

    # ---- Provenance consistency (warnings) ----
    # On-disk provenance is authoritative; the submission log is an overlay that
    # catches cross-subject mixing on-disk can't represent. Silent when clean.
    # `run_checks` is folded into the same panel on purpose: it asks a different
    # question (did we get what the study DECLARED, per core/expectations.py) but
    # a reader shouldn't have to know which module noticed. It is silent unless
    # the project declares `[expected]`, so this adds nothing for projects that
    # haven't opted in.
    # `matrix` and not a second survey: four of these checks want the completion
    # matrix, and the one above is the same survey they would each go and take
    # (`#42.3` — five surveys per 30 s refresh, ~25 s of them at 100 subjects).
    issues = check_consistency(config, matrix=matrix) + run_checks(config)
    if issues:
        warnings = [i for i in issues if i.severity != "note"]
        st.header(":material/warning: Warnings" if warnings else "Notes")
        st.caption(
            "Self-contradictory pipeline state — config vs. what's on disk, mixed "
            "provenance/versions across subjects, staleness, or a missing input — "
            "plus any shortfall against this project's declared expectations."
        )
        for issue in issues:
            where = f" *(sub-{issue.subject})*" if issue.subject else ""
            text = f"**{issue.check}** — {issue.message}{where}"
            # A note is worth knowing, not a contradiction to fix — keep it
            # visually distinct so it can't dilute the real warnings. An error
            # means a downstream stage will fail or quietly do the wrong thing.
            if issue.severity == "note":
                st.info(text)
            elif issue.severity == "error":
                st.error(text)
            else:
                st.warning(text)

    # Adjacent to the warnings panel, not inside it: the same on-demand-and-cached
    # question — what did the tools actually *do* — but these findings are
    # duckbrain's own, so they wear the panel's severity vocabulary. The other
    # dataset-level panels (BIDS validation, the expectations declaration) live
    # on the Project page; the warnings their checks produce still land above,
    # next to the board they judge.
    _outcome_checks_section(config)

    # ---- Actionable status board ----
    # One board instead of three blocks: the matrix cells ARE the launch controls.
    # A cell upgrades to a popover when it has an action (run / failed: log + re-run);
    # a gated cell keeps its icon in place rather than vanishing from a dropdown.
    st.header("Subjects")
    only_incomplete = st.checkbox(
        "Show only units with unfinished stages",
        value=True,
        help="Hide subject/sessions where every stage is complete, or held by the "
        "project. On by default so the board stays focused on what needs action.",
    )
    c_subjects, c_stages = st.columns(2)
    with c_subjects:
        only_subjects = _filter_choice(
            "Subjects",
            sorted({str(s) for s in matrix["subject"]}),
            "board_subjects",
            format_func=lambda s: f"sub-{s}",
            placeholder="All subjects",
            help="Limits the rows below, and every **Run all**, to these subjects.",
        )
    with c_stages:
        only_stages = _filter_choice(
            "Unfinished in",
            list(stages),
            "board_stages",
            format_func=_stage_title,
            placeholder="Any stage",
            disabled=not only_incomplete,
            help="Limits the rows below, and every **Run all**, to units with work left "
            "in one of these stages.",
        )

    view = matrix
    filters: list[str] = []
    if only_subjects:
        view = view[view["subject"].astype(str).isin(only_subjects).values]
        filters.append(", ".join(f"sub-{s}" for s in only_subjects))
    n_held_only = 0
    if only_incomplete:
        # "Unfinished" means there is work left, so a stage that does not apply to
        # this project (NORDIC without use_nordic) must not keep a finished unit on
        # the board — that is what made this filter hide nothing, ever, and the
        # all-complete message unreachable (TODO #17.4). Same for a held stage: an
        # aborted session held for good would otherwise never leave.
        judged = only_stages or list(stages)
        if only_stages:
            filters.append("unfinished in " + ", ".join(_stage_title(s) for s in only_stages))
        keep = []
        for _, row in view.iterrows():
            sub, ses = str(row["subject"]), str(row["session"])
            open_stages = [s for s in judged if row[s] not in _DONE]
            work = any((sub, ses, s) not in held_cells for s in open_stages)
            keep.append(work)
            n_held_only += bool(open_stages) and not work
        view = view[pd.Series(keep, index=view.index, dtype=bool)]
    filtered = "; ".join(filters)

    # Runnable (unit, stage) universe — computed over every row the filters show,
    # on every page, so a column's bulk run covers what the board shows and
    # nothing it hides. Indexed for O(1) per-cell lookup. stage_runnable enforces
    # deps + no-double-submit, so a running/queued/complete cell is never offered.
    runnable_map: dict[tuple[str, str, str], bool] = {}
    runnable_by_stage: defaultdict[str, list[pd.Series]] = defaultdict(list)
    seen_subject_units: set[tuple[str, str]] = set()
    for _, row in view.iterrows():
        for stage in SLURM_STAGES:
            if stage in matrix.columns and stage_runnable(row, stage, config):
                runnable_map[(str(row["subject"]), str(row["session"]), stage)] = True
                # A subject-level stage (freesurfer) covers every session row of
                # the subject with one job, so the bulk list takes one entry per
                # subject — otherwise "run all" submits one duplicate recon per
                # session. Per-cell launches stay offered on every row; the
                # duplicates there are absorbed by advance_one dropping the
                # session and the job overlay marking all rows once one runs.
                if STAGE_SPECS[stage].unit == "subject":
                    key = (stage, str(row["subject"]))
                    if key in seen_subject_units:
                        continue
                    seen_subject_units.add(key)
                runnable_by_stage[stage].append(row)

    if n_held_only:
        st.caption(
            f"{_emoji(_BLOCK_ICON['held'])} {n_held_only} unit(s) hidden: all their unfinished "
            "stages are held by the project. Untick the box above to see them."
        )

    if view.empty and filtered:
        st.info(f"No unit to show for {filtered}.")
    elif view.empty and n_held_only:
        st.success(
            "Every subject/session is complete, or held by the project.",
            icon=":material/task_alt:",
        )
    elif view.empty:
        st.success(
            "Every subject/session is complete across all stages.", icon=":material/task_alt:"
        )
        # The board has nothing left to offer, so say where the work goes next
        # rather than leaving the student to find the QC menu (F31).
        _link(
            "views/5_QC_Overview.py",
            "Next: review each run's quality in QC",
            ":material/arrow_forward:",
        )
    else:
        # The user's own jobs: the limit is per user, and with a project account
        # the active list holds labmates' too, which refused a bulk run there was
        # room for.
        from duckbrain.slurm.monitor import own_jobs

        n_queued = len(own_jobs(jobs["active"]))
        # A subject's label launches in bulk only where it saves something: some
        # stage has more than one of its sessions ready.
        by_subject: defaultdict[str, dict[str, list[pd.Series]]] = defaultdict(dict)
        for stage, ready in runnable_by_stage.items():
            for r in ready:
                by_subject[str(r["subject"])].setdefault(stage, []).append(r)

        view = _paginate(view)
        latest_jobs = _latest_jobs(config)
        log_dir = paths.get("log_dir", "")
        spec = [1.3, 0.8] + [1.15] * len(stages)

        # Header: labels + a per-column bulk popover where the stage has runnable units.
        head = st.columns(spec)
        head[0].markdown("**sub**")
        head[1].markdown("**ses**")
        for i, stage in enumerate(stages):
            hc = head[2 + i]
            units = runnable_by_stage.get(stage)
            if stage in SLURM_STAGES and units:
                # Lazy for the same reason as the cells (`#42.2`), and with a new
                # one of its own: the headroom preflight below asks sacctmgr, and
                # an eager body would ask once per stage on every 30 s refresh.
                pop = hc.popover(
                    _stage_title(stage),
                    width="stretch",
                    on_change="rerun",
                    key=f"bulkpop_{stage}",
                )
                if pop.open:
                    with pop:
                        _bulk_popover(stage, units, config, n_queued, filters=filtered)
            else:
                hc.markdown(f"**{_stage_title(stage)}**")

        # One row per unit; each SLURM cell becomes a popover when it has an action.
        labelled: set[str] = set()
        for _, row in view.iterrows():
            rc = st.columns(spec)
            sub = str(row["subject"])
            ready_here = by_subject.get(sub, {})
            if sub not in labelled and any(len(u) > 1 for u in ready_here.values()):
                pop = rc[0].popover(
                    f"sub-{sub}", width="stretch", on_change="rerun", key=f"subjpop_{sub}"
                )
                if pop.open:
                    with pop:
                        _subject_popover(sub, ready_here, config, n_queued, filtered)
            else:
                rc[0].markdown(f"sub-{sub}")
            labelled.add(sub)
            rc[1].markdown(row["session"] or "—")
            for i, stage in enumerate(stages):
                _render_cell(
                    rc[2 + i],
                    row,
                    stage,
                    config,
                    runnable_map,
                    latest_jobs,
                    log_dir,
                    jobs["by_id"],
                    blocked_map,
                )

        st.caption(
            f"{_FS_ICON[Status.COMPLETE.value]} · "
            f"{_FS_ICON[Status.PARTIAL.value]} (crashed/half-done) · "
            f"{_JOB_ICON['running']} · {_JOB_ICON['queued']} · {_JOB_ICON['failed']} · "
            f"{_FS_ICON[Status.MISSING.value]}.  :material/play_arrow: = launch (opens params) · "
            "a running, queued or failed cell opens the "
            "SLURM job (id, live detail, log; cancel in-flight / re-run failed) · "
            "a stage name that opens = run the stage for every row shown · a subject that "
            "opens = run a stage for that subject's sessions · "
            f"{_BLOCK_ICON['held']} = held by the project (hover for why)."
        )

    _all_jobs_section(jobs, config)
    _deep_links()
    _submission_log(config)


dashboard()
