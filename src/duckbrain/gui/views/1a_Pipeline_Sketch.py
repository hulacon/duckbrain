"""SKETCH: the project's pipeline as a map you edit, with one step's settings below."""

from pathlib import Path

import streamlit as st

from duckbrain.config import (
    _load_toml,
    load_config,
    save_project_config,
    save_user_config,
    user_config_path,
)
from duckbrain.core.gnc import GncError, coefficient_file, gradunwarp_path
from duckbrain.core.pipeline import resolve_container
from duckbrain.core.qsiprep import output_resolution
from duckbrain.gui.components import flush_toasts, queue_toast, session_project
from duckbrain.gui.pipeline_map import STEPS, Folder, is_on, locations, pipeline_map
from duckbrain.gui.step_settings import FIELDS, SHARED, image_path, settings_form
from duckbrain.slurm.monitor import known_partitions

st.set_page_config(page_title="Pipeline — duckbrain", layout="wide")
flush_toasts()
project = session_project()
if not project:
    st.info("Open a project in Setup first.")
    st.stop()
config = load_config(project_dir=project)

ABOUT = {
    "ingested": "The scanner's own export. duckbrain copies it into your project and never "
    "changes the original.",
    "bids": "Your scans in the standard BIDS layout, at the top of the project folder. "
    "Every later step reads from here, and nothing after dcm2bids changes the images.",
    "converted": "Turns scanner files into BIDS, the folder layout every later step reads.",
    "mriqc": "Measures image quality on the raw scans, so you can spot bad runs before "
    "spending hours on fMRIPrep. Nothing waits for it.",
    "nordic": "Removes thermal noise before fMRIPrep. Add it only if your lab has decided to.",
    "gnc": "Corrects distortion from the scanner's gradients, for images the scanner "
    "saved uncorrected. It needs a coefficient file from your MR physicist.",
    "freesurfer": "Builds each brain's surfaces with FreeSurfer 8. Without it, fMRIPrep "
    "builds them itself, which suits most projects.",
    "fmriprep_fit": "Aligns all of a subject's sessions in one job. For studies that scan "
    "each person several times.",
    "fmriprep": "Corrects motion and distortion, and puts every brain in a common space.",
    "qsiprep": "The same job for diffusion scans. It runs only for sessions that have them, "
    "so leaving it in costs a study without diffusion nothing.",
    "review": "You look at each run and decide whether to keep it. The measures come from "
    "MRIQC, and the pictures from fMRIPrep and QSIPrep. No job waits for this, so MRIQC "
    "results are worth a look before you spend hours on fMRIPrep.",
}


def find_issues() -> dict[str, str]:
    out = {}
    external = config.get("project", {}).get("external_bids")
    if not external and not config.get("dcm_source", {}).get("dir"):
        out["ingested"] = "No DICOM folder chosen yet."
    has_diffusion = any(Path(config["paths"]["bids_dir"]).glob("sub-*/**/dwi"))
    for stage in ("converted", "mriqc", "fmriprep", "qsiprep"):
        if (external and stage == "converted") or not is_on(config, stage):
            continue
        if stage == "qsiprep" and not has_diffusion:
            continue  # it has nothing to run on, so it needs nothing
        section, key = STEPS[stage].version or ("", "")
        version = config.get(section, {}).get(key)
        if not version:
            out[stage] = "No version chosen, so it cannot run."
            continue
        image = resolve_container(config, stage)
        if image is None or not image.exists():
            out[stage] = f"Version {version} is not in the containers folder."
    if is_on(config, "qsiprep") and has_diffusion and "qsiprep" not in out:
        if output_resolution(config) is None:
            out["qsiprep"] = "Choose an output voxel size. QSIPrep has no default for it."
    if is_on(config, "gnc"):
        try:
            coefficient_file(config)
            gradunwarp_path(config)
        except GncError as exc:
            out["gnc"] = str(exc)
    if is_on(config, "nordic"):
        toolbox = config.get("paths", {}).get("nordic_toolbox_dir")
        if not toolbox or not Path(toolbox).is_dir():
            out["nordic"] = "The NORDIC toolbox folder is not set."
    return out


def save(section: str, key: str, value: object, said: str) -> None:
    save_project_config(project, {section: {key: value}}, owned={section: (key,)})
    queue_toast(said)
    st.rerun()


def shared_issues() -> list[str]:
    paths, slurm = config.get("paths", {}), config.get("slurm", {})
    out = []
    if not slurm.get("account"):
        out.append("No account is set, so jobs are charged to your default one.")
    known = known_partitions()
    for name in dict.fromkeys([slurm.get("partition"), slurm.get("partition_long")]):
        if name and known and name not in known:
            out.append(f"`{name}` is not a partition on this cluster.")
    if not paths.get("containers_dir") or not Path(paths["containers_dir"]).is_dir():
        out.append("The containers folder is not set, or does not exist.")
    if not paths.get("fs_license") or not Path(paths["fs_license"]).is_file():
        out.append("The FreeSurfer license is not set, or does not exist.")
    return out


issues, shared = find_issues(), shared_issues()
title, common = st.columns([4, 1.3], vertical_alignment="center")
title.title(config.get("project", {}).get("name") or "Pipeline")
with common.popover(
    f"Shared settings{f' ({len(shared)} to fix)' if shared else ''}",
    icon=":material/tune:",
    width="stretch",
):
    st.caption("Used by several steps, for everyone on this project.")
    for issue in shared:
        st.warning(issue)
    if settings_form(config, project, "shared", SHARED):
        queue_toast("Saved shared settings")
        st.rerun()
    st.divider()
    mine = str(_load_toml(user_config_path()).get("slurm", {}).get("email", ""))
    email = st.text_input("Email me about my jobs (only you)", mine, key="_map_email")
    if email != mine:
        changed = {"slurm": {"email": email}} if email else {}
        save_user_config(changed, owned={"slurm": ("email",)})
        queue_toast("Saved your email")
        st.rerun()

if issues:
    count = len(issues)
    st.markdown(f"**{count} step{'s need' if count > 1 else ' needs'} attention.** Click the red !")
elif shared:
    st.markdown("**Shared settings need attention**, at the top right.")
else:
    st.markdown("**Ready to run.** Click a step to see or change it.")

selected = st.session_state.get("_map_selected", "fmriprep")
picked, toggled = pipeline_map(config, selected, issues)
if toggled:
    switch = STEPS[toggled].switch
    if switch:
        turn_on = not is_on(config, toggled)
        st.session_state["_map_selected"] = toggled if turn_on else "fmriprep"
        verb = "Added" if turn_on else "Removed"
        save(*switch, turn_on, f"{verb} {STEPS[toggled].name}")
if picked and picked != selected:
    st.session_state["_map_selected"] = picked
    st.rerun()

#: Where the work of each step is done.
PAGES = {
    "ingested": ("2_Data_Ingestion.py", "Import scans"),
    "converted": ("3_BIDS_Conversion.py", "Convert scans"),
    "bids": ("3a_Project.py", "Manage the dataset"),
    "gnc": ("0_Project_Status.py", "Run it from Status"),
    "freesurfer": ("0_Project_Status.py", "Run it from Status"),
    "fmriprep_fit": ("0_Project_Status.py", "Run it from Status"),
    "review": ("5_QC_Overview.py", "Review runs"),
}


def show_folders(title: str, folders: list[Folder]) -> None:
    st.markdown(f"**{title}**")
    for folder in folders:
        st.caption(f"{folder.what} · {folder.summary()}")
        if folder.path:
            st.code(folder.path, language=None, wrap_lines=True)


step = STEPS[selected]
with st.container(border=True):
    head, go = st.columns([3, 1], vertical_alignment="center")
    head.subheader(step.name)
    page, label = PAGES.get(selected, ("4_Preprocessing.py", f"Run {step.name}"))
    with go:
        st.page_link(f"views/{page}", label=label, icon=":material/arrow_forward:")
    st.write(ABOUT[selected])
    if selected in issues:
        st.warning(issues[selected])
    if selected == "review" and not is_on(config, "mriqc"):
        st.info("Without MRIQC you review from fMRIPrep's pictures, with fewer measures.")
    reads, writes = locations(config)[selected]
    left, right = st.columns(2)
    with left:
        if reads:
            show_folders("Reads", reads)
    with right if reads else left:
        show_folders("Writes" if reads else "Lives in", writes)
    st.markdown("**Settings**")
    if selected == "fmriprep_fit":
        st.caption("It runs fMRIPrep, so its version and arguments are set there.")
    if settings_form(config, project, selected, FIELDS[selected]):
        queue_toast(f"Saved {step.name} settings")
        st.rerun()
    image = image_path(config, "fmriprep" if selected == "fmriprep_fit" else selected)
    if image:
        path, exists = image
        st.caption("Container" if exists else "Container · not found")
        st.code(path, language=None, wrap_lines=True)
    if step.switch and st.button(f"Remove {step.name}", icon=":material/close:"):
        st.session_state["_map_selected"] = "fmriprep"
        save(*step.switch, False, f"Removed {step.name}")
