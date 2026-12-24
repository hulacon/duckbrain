"""Page 4: Preprocessing — fMRIPrep, NORDIC, MRIQC, QSIPrep submission."""

from pathlib import Path

import streamlit as st

st.set_page_config(page_title="Preprocessing — duckbrain", layout="wide")
st.title("Preprocessing")

# ---- Load config ----
try:
    # get_slurm_resources is imported here, not in the fMRIPrep tab: all three
    # tabs read it, and a tab body that returns early would leave the others
    # with a NameError.
    from duckbrain.config import MEM_HEADROOM_GB, get_slurm_resources, load_config, uses_tool
    from duckbrain.core.pipeline import DEFAULT_OUTPUT_SPACES
    from duckbrain.gui import preproc_panels
    from duckbrain.gui.components import session_project

    config = load_config(project_dir=session_project() or None)
except FileNotFoundError:
    st.error("Configuration not found. Please complete **Project Setup** first.")
    st.stop()

paths = config.get("paths", {})
bids_dir = paths.get("bids_dir", "")
work_dir = paths.get("work_dir", "")
# Logs, submitted scripts, and BIDS filter files must be on shared FS (not
# node-local work_dir=/tmp): SLURM logs are read back from the login node, and
# a filter file passed to a compute-node job must be visible there.
log_dir = paths.get("log_dir", "") or f"{work_dir}/logs"

from duckbrain.gui.components import (
    SETUP_PAGE,
    memory_box_default,
    not_ready,
    require_project,
    warn_unstated_versions,
)

require_project(config)
warn_unstated_versions(config)
if not Path(bids_dir).is_dir():
    not_ready(
        f"This project's folder, `{bids_dir}`, can't be found. It may have moved; "
        "check the project folder in Project Setup.",
        SETUP_PAGE,
        "Go to Project Setup",
    )

# Made on load so it exists before any job writes into it. A project whose
# log_dir cannot be created (opened read-only, say) is still viewable: the
# error is named here, and submission raises it again if nothing changes.
try:
    Path(log_dir).mkdir(parents=True, exist_ok=True)
except OSError as exc:
    st.warning(
        f"The log directory `{log_dir}` cannot be created ({exc.strerror or exc}), so "
        "jobs cannot be submitted from this project until it can. Set "
        "`[paths] log_dir` to a directory you can write."
    )

# ---- Discover subjects/sessions ----
bids_path = Path(bids_dir)
subjects = preproc_panels.list_subjects(bids_path)

if not subjects:
    st.warning("No subjects found in BIDS directory.")
    st.stop()

# ---- Tabs ----
# Status marks NORDIC n/a without use_nordic and QSIPrep n/a on a unit with no
# dwi/. The tabs say the same, so a student who needs neither can see that
# before opening them (usability F18). They stay: NORDIC can still be launched
# deliberately, and a project may gain DWI later.
from duckbrain.core.qsiprep import has_dwi

uses_nordic = bool(config.get("nordic", {}).get("use_nordic", False))
any_dwi = any(
    has_dwi(bids_path, sub, ses)
    for sub in subjects
    for ses in (preproc_panels.get_sessions(bids_path, sub) or [""])
)
tab_fmriprep, tab_nordic, tab_mriqc, tab_qsiprep = st.tabs(
    [
        "fMRIPrep",
        "NORDIC" if uses_nordic else "NORDIC (n/a)",
        "MRIQC" if uses_tool(config, "mriqc") else "MRIQC (n/a)",
        "QSIPrep" if any_dwi and uses_tool(config, "qsiprep") else "QSIPrep (n/a)",
    ]
)

# ============================================================
# fMRIPrep Tab
# ============================================================
with tab_fmriprep:
    st.header("fMRIPrep")

    if config.get("nordic", {}).get("use_nordic", False):
        st.info(
            ":material/ac_unit: **use_nordic** is on for this project — fMRIPrep runs on the "
            "NORDIC-denoised input (`derivatives/nordic/bids_format`) and "
            "requires the NORDIC stage to be complete for each subject first."
        )

    if config.get("gnc", {}).get("use_gnc", False):
        st.info(
            ":material/grid_on: **use_gnc** is on for this project — fMRIPrep runs on "
            "gradient-corrected images and requires the Gradient correction stage "
            "to be complete for each session first. Launch it from Project Status."
        )

    if config.get("fmriprep", {}).get("subject_fit", False):
        st.info(
            ":material/join_inner: **subject_fit** is on for this project — each session is "
            "written from its subject's fMRIPrep fit, which must be complete first. Launch the "
            "fit from Project Status. Anat-only is refused, and the anatomy is always reused."
        )

    col1, col2 = st.columns(2)
    with col1:
        fp_subjects = st.multiselect("Subjects", subjects, key="fp_subjects")
    with col2:
        fp_study_sessions, fp_sessions = preproc_panels.session_picker(
            bids_path, fp_subjects, "fp_sessions"
        )

    st.markdown("**Options**")
    fp_slurm = get_slurm_resources(config, "fmriprep")
    col1, col2, col3 = st.columns(3)
    with col1:
        fp_spaces = st.text_input(
            "Output spaces",
            value=" ".join(config.get("fmriprep", {}).get("output_spaces", DEFAULT_OUTPUT_SPACES)),
            key="fp_spaces",
        )
    with col2:
        fp_nprocs = st.number_input(
            "CPUs",
            value=int(fp_slurm["cpus"]),
            min_value=1,
            key="fp_nprocs",
            help="The SLURM allocation for each job, and fMRIPrep's --nprocs — one "
            "number, since fMRIPrep counts --nprocs across all its processes. It "
            "picks its own per-process thread cap from that.",
        )
        # min_value is 1, not the headroom+1 the allocation actually has to clear:
        # the default comes from config, and a widget whose value starts below its
        # own minimum raises out of Streamlit rather than explaining itself. Too
        # small is caught once, at submission, where the message names the key.
        fp_mem = st.number_input(
            "Memory (GB)",
            value=memory_box_default(fp_slurm["memory"], "fMRIPrep"),
            min_value=1,
            key="fp_mem",
            help="The SLURM allocation for each job. fMRIPrep's own --mem-mb is "
            f"derived from it, {MEM_HEADROOM_GB} GB lower, so a node that overshoots "
            "its target still dies inside the allocation rather than being OOM-killed.",
        )
    with col3:
        fp_anat_only = st.checkbox("Anat-only mode", value=False, key="fp_anat_only")
        fp_use_derivatives = st.checkbox(
            "Reuse anat derivatives",
            value=False,
            key="fp_use_derivatives",
            help="Reuses preprocessed anatomicals instead of rebuilding them. The "
            "anat may come from any session of the subject — that is the point in a "
            "longitudinal study, where it is acquired once and shared. Requires a "
            "prior Anat-only run: any selected subject without one is reported as an "
            "error below rather than submitted. If you are re-running because the "
            "anat went wrong, leave this off.",
        )

    fp_extra_flags = st.text_input(
        "Custom fMRIPrep flags",
        value=config.get("fmriprep", {}).get("extra_flags", ""),
        key="fp_extra_flags",
        help="Extra flags appended verbatim to the fMRIPrep command, e.g. "
        "`--fs-no-reconall --dummy-scans 2 --bold2anat-dof 12`. Applied to every "
        "selected subject/session. Don't repeat flags duckbrain already sets "
        "(output spaces, nprocs, mem, -w, filter file).",
    )

    # SLURM resources. Memory is shown as the knob above sets it, not as the
    # config file has it — the expander is what an operator checks before hitting
    # submit, so it has to describe the job about to be sent.
    with st.expander("SLURM Resources"):
        st.json({**fp_slurm, "cpus": str(fp_nprocs), "memory": f"{fp_mem}G"})

    col1, col2 = st.columns(2)
    with col1:
        fp_submit = st.button("Submit fMRIPrep Jobs", type="primary", key="fp_submit")
    with col2:
        fp_export = st.button("Export Scripts", key="fp_export")

    if fp_submit or fp_export:
        preproc_panels.run_batch(
            config,
            "fmriprep",
            bids_path,
            fp_subjects,
            fp_sessions,
            fp_study_sessions,
            submit=fp_submit,
            export=fp_export,
            output_spaces=fp_spaces,
            anat_only=fp_anat_only,
            use_derivatives=fp_use_derivatives,
            extra_flags=fp_extra_flags,
            nprocs=fp_nprocs,
            mem_gb=fp_mem,
        )

# ============================================================
# NORDIC Tab
# ============================================================
with tab_nordic:
    st.header("NORDIC Denoising")
    if not uses_nordic:
        st.info(
            "Not used by this project: fMRIPrep reads the raw data, so Status marks "
            "NORDIC n/a. You can still run it here, or turn it on in Project Setup."
        )

    col1, col2 = st.columns(2)
    with col1:
        nd_subjects = st.multiselect("Subjects", subjects, key="nd_subjects")
    with col2:
        nd_study_sessions, nd_sessions = preproc_panels.session_picker(
            bids_path, nd_subjects, "nd_sessions"
        )

    # Show BOLD count per selection
    if nd_subjects and (nd_sessions or not nd_study_sessions):
        from duckbrain.core.nordic import get_bold_runs

        for sub in nd_subjects:
            for ses in preproc_panels.targets(bids_path, sub, nd_sessions):
                bolds = get_bold_runs(bids_dir, sub, ses)
                label = f"sub-{sub}/ses-{ses}" if ses else f"sub-{sub}"
                st.markdown(f"{label}: **{len(bolds)} BOLD runs**")

    nd_slurm = get_slurm_resources(config, "nordic")
    with st.expander("SLURM Resources"):
        st.json(nd_slurm)

    col1, col2 = st.columns(2)
    with col1:
        nd_submit = st.button("Submit NORDIC Jobs", type="primary", key="nd_submit")
    with col2:
        nd_export = st.button("Export Scripts", key="nd_export")

    if nd_submit or nd_export:
        preproc_panels.run_batch(
            config,
            "nordic",
            bids_path,
            nd_subjects,
            nd_sessions,
            nd_study_sessions,
            submit=nd_submit,
            export=nd_export,
        )

# ============================================================
# MRIQC Tab
# ============================================================
with tab_mriqc:
    st.header("MRIQC")

    col1, col2 = st.columns(2)
    with col1:
        mq_subjects = st.multiselect("Subjects", subjects, key="mq_subjects")
    with col2:
        mq_study_sessions, mq_sessions = preproc_panels.session_picker(
            bids_path, mq_subjects, "mq_sessions"
        )

    st.markdown("**Options**")
    mq_slurm = get_slurm_resources(config, "mriqc")
    col1, col2 = st.columns(2)
    with col1:
        mq_nprocs = st.number_input(
            "CPUs",
            value=int(mq_slurm["cpus"]),
            min_value=1,
            key="mq_nprocs",
            help="The SLURM allocation for each job, and both of MRIQC's --nprocs "
            "and --omp-nthreads. Setting them equal means the heavy nodes run one "
            "at a time on all these CPUs rather than N of them side by side, which "
            "is what keeps a job inside its memory. So raising this asks for speed "
            "and buys none of it on those nodes — raise Memory instead if a job "
            "was killed.",
        )
    with col2:
        mq_mem = st.number_input(
            "Memory (GB)",
            value=memory_box_default(mq_slurm["memory"], "MRIQC"),
            min_value=1,
            key="mq_mem",
            help="The SLURM allocation for each job. MRIQC's own --mem-gb is derived "
            f"from it, {MEM_HEADROOM_GB} GB lower. The number that has to fit is one "
            "synthstrip — 12.25 GB measured on a real T1w — plus the rest of the "
            "workflow, which 32 GB covers. Raise this if a job was killed for memory.",
        )

    with st.expander("SLURM Resources"):
        st.json({**mq_slurm, "cpus": str(mq_nprocs), "memory": f"{mq_mem}G"})

    col1, col2 = st.columns(2)
    with col1:
        mq_submit = st.button("Submit MRIQC Jobs", type="primary", key="mq_submit")
    with col2:
        mq_export = st.button("Export Scripts", key="mq_export")

    if mq_submit or mq_export:
        preproc_panels.run_batch(
            config,
            "mriqc",
            bids_path,
            mq_subjects,
            mq_sessions,
            mq_study_sessions,
            submit=mq_submit,
            export=mq_export,
            nprocs=mq_nprocs,
            mem_gb=mq_mem,
        )


# ============================================================
# QSIPrep Tab
# ============================================================
with tab_qsiprep:
    st.header("QSIPrep")
    if not any_dwi:
        st.info(
            "No subject in this project has diffusion (dwi) data, so QSIPrep has "
            "nothing to run and Status marks it n/a."
        )
    st.caption(
        "The diffusion branch — orthogonal to the BOLD pipeline, sharing only BIDS. "
        "It runs on units that have `dwi/` data; a session without diffusion has "
        "nothing here to run and reads **n/a** on the Project Status board."
    )

    col1, col2 = st.columns(2)
    with col1:
        qp_subjects = st.multiselect("Subjects", subjects, key="qp_subjects")
    with col2:
        qp_study_sessions, qp_sessions = preproc_panels.session_picker(
            bids_path, qp_subjects, "qp_sessions"
        )

    st.markdown("**Options**")
    qp_cfg = config.get("qsiprep", {})
    _configured_res = qp_cfg.get("output_resolution")
    qp_resolution = st.text_input(
        "Output resolution (mm)",
        value="" if _configured_res in (None, "") else str(_configured_res),
        key="qp_resolution",
        placeholder="Required",
        help="The isotropic voxel size everything is resampled to, in one "
        "interpolation. QSIPrep requires it and ships no default, and neither does "
        "duckbrain: a wrong value produces data that looks entirely usable and is "
        "wrongly sampled, so it is refused rather than guessed. Set "
        "[qsiprep] output_resolution in the project's code/duckbrain.toml to stop "
        "retyping it.",
    )

    qp_slurm = get_slurm_resources(config, "qsiprep")
    col1, col2 = st.columns(2)
    with col1:
        qp_nprocs = st.number_input(
            "CPUs",
            value=int(qp_slurm["cpus"]),
            min_value=1,
            key="qp_nprocs",
            help="The SLURM allocation for each job, and QSIPrep's --nprocs — one "
            "number, since --nprocs is the budget across all its processes.",
        )
    with col2:
        qp_mem = st.number_input(
            "Memory (GB)",
            value=memory_box_default(qp_slurm["memory"], "QSIPrep"),
            min_value=1,
            key="qp_mem",
            help="The SLURM allocation for each job. QSIPrep's own --mem-mb is "
            f"derived from it, {MEM_HEADROOM_GB} GB lower. These defaults are "
            "unmeasured — no real run has been watched yet — so raise this if a job "
            "is killed for memory rather than assuming the number was chosen.",
        )

    qp_flags = st.text_input(
        "Custom QSIPrep flags", value=qp_cfg.get("extra_flags", ""), key="qp_flags"
    )

    with st.expander("SLURM Resources"):
        st.json({**qp_slurm, "cpus": str(qp_nprocs), "memory": f"{qp_mem}G"})

    col1, col2 = st.columns(2)
    with col1:
        qp_submit = st.button("Submit QSIPrep Jobs", type="primary", key="qp_submit")
    with col2:
        qp_export = st.button("Export Scripts", key="qp_export")

    if qp_submit or qp_export:
        preproc_panels.run_batch(
            config,
            "qsiprep",
            bids_path,
            qp_subjects,
            qp_sessions,
            qp_study_sessions,
            submit=qp_submit,
            export=qp_export,
            output_resolution=qp_resolution,
            nprocs=qp_nprocs,
            mem_gb=qp_mem,
            extra_flags=qp_flags,
        )
