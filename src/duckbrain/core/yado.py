"""YADO: denoise each T1w before FreeSurfer builds surfaces from it.

A step like the ones a project adds itself (``core/project_steps.py``), except that
duckbrain states it: ``[yado] use_yado = true`` turns it on, and FreeSurfer then reads
its images. It is run as its authors released it. Their code, weights and container are
pinned here, checked at the launch and again by the job, and named in each image's
``.json``. ``templates/steps/yado.sh`` is the job, and ``docs/yado.md`` says what is
YADO's default there and what is not.

**The pins are duckbrain's and not a setting.** Another model or another commit is
another way of making the images, and somebody has to have looked at the result first.
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

from .project_steps import ProjectStep, Use

if TYPE_CHECKING:
    from ..config import Config

REPO = "https://github.com/Deep-MI/YADO"
COMMIT = "86f9d1a0baf3b3a130f25d5ae8cfbfcff526917c"  # their tag publication-version
MODEL = "oasis_t1w_1p0_u-ReN2N"
WEIGHTS_DOI = "10.5281/zenodo.21065203"
WEIGHTS_SHA256 = "511083acb46dbc7c34c1a2ce0dfd661969b749b32856e833c0a5f719d271e896"
IMAGE_DOI = "10.5281/zenodo.19088324"
IMAGE_SHA256 = "a22dd5482e52e320c383e45887d7b67e56e25621bc115b160726f727272cb36a"

#: What the model was trained on, and how far from it a scan's voxels may be (mm).
#: YADO's authors say to use the model that matches the scan's resolution.
VOXEL_MM, VOXEL_TOLERANCE_MM = 1.0, 0.1

#: How the job makes an image, apart from what is pinned above. Raise it when a change
#: to ``templates/steps/yado*`` changes what an image holds, and only then: folders
#: that already have subjects take no more after it.
METHOD = "1"

FOLDER = "yado"
DOCS = "https://github.com/hulacon/duckbrain/blob/main/docs/yado.md"


def use_yado(config: Config) -> bool:
    return bool(config.get("yado", {}).get("use_yado", False))


def yado_dir(config: Config) -> Path:
    """Where YADO's three downloads are: ``repo/``, ``weights/`` and ``dagobah.sif``."""
    stated = str(config.get("yado", {}).get("dir", "") or "").strip()
    return Path(stated or Path(str(config.get("paths", {}).get("containers_dir", ""))) / "yado")


def _run_dir(config: Config) -> Path:
    """The model's folder. Its zip holds a folder of its own name, which unzipping
    into another of that name doubles."""
    outer = yado_dir(config) / "weights" / MODEL
    return outer / MODEL if (outer / MODEL).is_dir() else outer


def freesurfer_image(config: Config) -> Path:
    """The image behind the system FreeSurfer: its wrappers leave SynthStrip out."""
    from .freesurfer import fs_bin_dir, fs_version

    return fs_bin_dir(config).parent / f"freesurfer-{fs_version(config)}.sif"


def _script_dir() -> Path:
    from ..slurm.templates import _get_templates_dir

    return _get_templates_dir().parent / "steps"


def step(config: Config) -> ProjectStep:
    """The step as the project has it set."""
    from .containers import isolation_flags_sh
    from .fmriprep import find_fs_license
    from .freesurfer import fs_version

    paths = config.get("paths", {})
    home, run = yado_dir(config), _run_dir(config)
    gpu = str(config.get("yado", {}).get("gpu", "") or "").strip()
    fs = fs_version(config)
    return ProjectStep(
        name="yado",
        label="YADO",
        about="Denoises each T1w scan. FreeSurfer builds its surfaces from the result.",
        script=str(_script_dir() / "yado.sh"),
        helpers=(str(_script_dir() / "yado_paste.py"),),
        unit="subject",
        before=("freesurfer",),
        inputs=("sub-{subject}/**/anat/*_T1w.nii.gz",),
        outputs=(FOLDER + "/sub-{subject}/**/anat/*_desc-yado_T1w.nii.gz",),
        env={
            "BIDS_DIR": str(paths.get("bids_dir", "")),
            "OUT_DIR": str(Path(str(paths.get("derivatives_dir", ""))) / FOLDER),
            "YADO_REPO": str(home / "repo"),
            "YADO_RUN": str(run),
            "YADO_IMAGE": str(home / "dagobah.sif"),
            "YADO_MODEL": MODEL,
            "YADO_COMMIT": COMMIT,
            "WEIGHTS_DOI": WEIGHTS_DOI,
            "WEIGHTS_SHA256": WEIGHTS_SHA256,
            "IMAGE_DOI": IMAGE_DOI,
            "IMAGE_SHA256": IMAGE_SHA256,
            "FS_IMAGE": str(freesurfer_image(config)),
            "FS_VERSION": fs,
            "FS_LICENSE": str(find_fs_license(config) or ""),
            "APPTAINER_FLAGS": isolation_flags_sh(),
        },
        slurm={"gres": f"gpu:{gpu}:1" if gpu else "gpu:1", "requeue": ""},
        uses=(
            Use("code", path=str(home / "repo"), repo=REPO, commit=COMMIT),
            Use(
                "weights",
                path=str(run / "ckpt" / "last.pth"),
                sha256=WEIGHTS_SHA256,
                doi=WEIGHTS_DOI,
            ),
            Use(
                "container",
                path=str(home / "dagobah.sif"),
                sha256=IMAGE_SHA256,
                doi=IMAGE_DOI,
            ),
            Use("mask", module=f"freesurfer/{fs}"),
        ),
        methods=DOCS,
        # A type of GPU is in it: the same code on another moves voxels by a grey level,
        # which is enough to move a surface.
        recipe={
            "yado": f"{COMMIT[:12]}, {MODEL}",
            "yado_method": METHOD,
            "yado_mask": f"FreeSurfer {fs}",
            "gpu": gpu or "any",
        },
    )


def clash(config: Config) -> str:
    """Two settings that name different T1ws for FreeSurfer, or ``""``."""
    from .freesurfer import fs_config

    stated = str(fs_config(config).get("t1w_dir", "") or "").strip()
    out = Path(str(config.get("paths", {}).get("derivatives_dir", "")))
    if not stated or out / stated == out / FOLDER:
        return ""
    return (
        f"[yado] use_yado is on, so FreeSurfer reads YADO's images, and [freesurfer] t1w_dir "
        f"names others ({stated}). Take one of the two out."
    )


def unready(config: Config, subject: str = "") -> str:
    """Why YADO cannot run, for anyone or for *subject*, or ``""``."""
    from .fmriprep import find_fs_license
    from .freesurfer import use_external_fs

    if not use_external_fs(config):
        return (
            "Only the FreeSurfer 8 step reads YADO's images, and this project does not run it. "
            "Add FreeSurfer 8, or take YADO out."
        )
    home, run = yado_dir(config), _run_dir(config)
    needed = (home / "repo/wrapper.py", run / "config.yml", run / "ckpt/last.pth")
    for path in (*needed, home / "dagobah.sif"):
        if not path.is_file():
            return f"YADO is not installed: {path} is missing. {DOCS} says how to get it."
    if not (image := freesurfer_image(config)).is_file():
        return f"YADO's brain mask needs FreeSurfer's own image, and {image} does not exist."
    if not find_fs_license(config):
        return "FreeSurfer license not found. Set it under Shared settings on the Pipeline page."
    return _voxel_problem(config, subject) if subject else ""


def _voxel_problem(config: Config, subject: str) -> str:
    import nibabel as nib

    from .freesurfer import t1w_inputs

    for path in t1w_inputs(config["paths"]["bids_dir"], subject):
        try:
            size = [float(z) for z in nib.load(path).header.get_zooms()[:3]]  # type: ignore[attr-defined]
        except Exception as exc:  # nibabel raises many kinds for a broken file
            return f"{path.name} cannot be read: {exc}"
        if any(abs(z - VOXEL_MM) > VOXEL_TOLERANCE_MM for z in size):
            return (
                f"{path.name} has {' x '.join(f'{z:.2g}' for z in size)} mm voxels, and the YADO "
                f"model duckbrain runs is for {VOXEL_MM:g} mm."
            )
    return ""
