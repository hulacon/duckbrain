"""Build the made-up projects ``scripts/dev.sh`` serves.

Each scenario puts the GUI in one state worth looking at: nobody has opened a
project yet, a project is missing its versions, a board of 110 subjects. All of
it is invented and nearly all of it is empty files, so it builds in seconds, a
screenshot of it can go anywhere, and clicking around in it can do no harm.

The Slurm and container commands are stubs that come first on ``PATH``. The
queue is a text file. ``sbatch`` adds a line to it and runs nothing, so a job
"submitted" here stays queued, and a dev session cannot start a job, cancel one,
or start a container.

Usage (``dev.sh`` calls these)::

    python scripts/dev_demo.py list
    python scripts/dev_demo.py build ROOT SCENARIO [--keep]
    python scripts/dev_demo.py env ROOT SCENARIO      # shell exports
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import shlex
import shutil
import subprocess
import sys
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import nibabel as nib
import numpy as np

from duckbrain.config import (
    load_config,
    project_job_comment,
    save_project_config,
    scaffold_project,
)
from duckbrain.core.pipeline import STAGE_SPECS, record_submission
from duckbrain.core.recipe import claim

REPO = Path(__file__).resolve().parent.parent
#: Only a directory holding this file is ever deleted from.
MARKER = ".duckbrain-dev"
VERSIONS = {
    "dcm2bids_version": "3.2.0",
    "fmriprep_version": "26.0.0",
    "mriqc_version": "24.0.2",
    "qsiprep_version": "26.0.0",
}
TEMPLATES = ("fsaverage", "fsaverage5", "fsaverage6")
PARTITIONS = ["compute*", "computelong", "gpu", "interactive", "memory"]


# ---- small writers -------------------------------------------------------


def _touch(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def _nifti(path: Path, shape: tuple[int, ...], series: int) -> None:
    """A tiny image and its sidecar: enough for the pages that read headers."""
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(np.zeros(shape, "i2"), np.eye(4)), path)
    sidecar = {
        "SeriesNumber": series,
        "RepetitionTime": 1.5,
        "EchoTime": 0.03,
        "Manufacturer": "Siemens",
    }
    path.with_name(path.name.removesuffix(".nii.gz") + ".json").write_text(json.dumps(sidecar))


def _session(project: Path, sub: str, ses: str = "", *, func: bool = True) -> None:
    """One converted session: a T1w, and a five-volume BOLD run."""
    folder = project / f"sub-{sub}" / (f"ses-{ses}" if ses else "")
    prefix = f"sub-{sub}" + (f"_ses-{ses}" if ses else "")
    _touch(folder / "anat" / f"{prefix}_T1w.nii.gz")
    if func:
        _nifti(folder / "func" / f"{prefix}_task-rest_bold.nii.gz", (2, 2, 2, 5), 7)


def _ingested(project: Path, sub: str, ses: str = "") -> None:
    _touch(project / "sourcedata" / f"sub-{sub}" / (f"ses-{ses}" if ses else "") / "dicom/0001.dcm")


# ---- what every scenario shares ------------------------------------------


def _stub(path: Path, body: str) -> None:
    _touch(path, "#!/bin/bash\n" + body)
    path.chmod(0o700)


def _build_shared(root: Path) -> None:
    refuse = 'echo "{0}: this is a duckbrain dev session, which runs nothing" >&2; exit 1\n'
    for name in ("scancel", "apptainer"):
        _stub(root / "bin" / name, refuse.format(name))
    # Before fMRIPrep's first job, duckbrain asks its image which surface templates it
    # carries. The answer is the one file `_ready` puts in the project.
    listing = json.dumps({space: ["LICENSE"] for space in TEMPLATES})
    # The BIDS validator is a container too. A report to look at, saying it is made up.
    report = json.dumps(
        {
            "issues": {
                "errors": [],
                "warnings": [
                    {
                        "key": "README_FILE_MISSING",
                        "reason": "Made up for this demo. A real check runs in your dcm2bids "
                        "container.",
                        "files": [{"file": {"relativePath": "/README"}}],
                    }
                ],
            },
            "summary": {"totalFiles": 12, "subjects": ["01", "02", "03", "04"]},
        }
    )
    _stub(
        root / "bin/singularity",
        f'case "$*" in "exec "*"json.dumps(out)"*) echo {shlex.quote(listing)}; exit 0;;\n'
        f'  "exec "*"bids-validator"*"--json"*) echo {shlex.quote(report)}; exit 0;; esac\n'
        + refuse.format("singularity"),
    )
    _stub(
        root / "bin/sbatch",
        f'q="$DUCKBRAIN_DEV_QUEUE"; [ -f "$1" ] && [ -n "$q" ] || {{ {refuse.format("sbatch")}}}\n'
        'of() { sed -n "s/^#SBATCH --$2=//p" "$1" | head -1 | tr -d "\'\\""; }\n'
        "id=$((90100 + RANDOM))\n"
        'echo "$id|$(of "$1" job-name)|PENDING|$(of "$1" partition)|0:00|$(of "$1" time)||'
        'Priority|$(id -un)|$(of "$1" comment)" >> "$q"\n'
        'echo "Submitted batch job $id"\n',
    )
    _stub(root / "bin/sacctmgr", "exit 0\n")
    _stub(root / "bin/sacct", 'h="$DUCKBRAIN_DEV_QUEUE.history"; [ -f "$h" ] && cat "$h"; exit 0\n')
    _stub(root / "bin/sinfo", f"printf '%s\\n' {' '.join(map(shlex.quote, PARTITIONS))}\n")
    # squeue honours -n (the pages ask for one job by name) and ignores the rest.
    _stub(
        root / "bin/squeue",
        'q="$DUCKBRAIN_DEV_QUEUE"; [ -f "$q" ] || exit 0\n'
        'n=""; while [ $# -gt 0 ]; do [ "$1" = "-n" ] && n="$2"; shift; done\n'
        'if [ -n "$n" ]; then grep -F "|$n|" "$q"; else cat "$q"; fi; exit 0\n',
    )
    for name, version in VERSIONS.items():
        tool = name.removesuffix("_version")
        _touch(root / "containers" / f"{tool}-{version}.sif")
    for older in ("fmriprep-25.2.5", "mriqc-24.0.0"):  # so there is a choice to make
        _touch(root / "containers" / f"{older}.sif")
    _touch(root / "license.txt")
    for sub in range(1, 7):
        _touch(root / "dicoms/example_study" / f"DEMO{sub:03d}_20260101" / "Series_1_T1w/0001.dcm")
    _touch(
        root / "presets/good/lab.toml",
        '[preset]\nname = "Example lab"\n'
        'description = "Shared containers, fMRIPrep and MRIQC, no NORDIC."\n'
        '[slurm]\naccount = "examplelab"\n'
        f'[paths]\ncontainers_dir = "{root}/containers"\nfs_license = "{root}/license.txt"\n',
    )
    _touch(
        root / "presets/good/course.toml",
        '[preset]\nname = "Example course"\n'
        'description = "One subject to convert and preprocess. For the class."\n'
        '[slurm]\naccount = "examplecourse"\n'
        f'[paths]\ncontainers_dir = "{root}/containers"\nfs_license = "{root}/license.txt"\n'
        f'[dcm_source]\ndir = "{root}/dicoms/example_study"\n',
    )
    shutil.copytree(root / "presets/good", root / "presets/broken", dirs_exist_ok=True)
    _touch(root / "presets/broken/typo.toml", '[containrs]\nfmriprep_version = "26.0.0"\n')


def _config(root: Path, name: str, **sections: Any) -> dict[str, Any]:
    """A complete project config, with *sections* merged over it."""
    config: dict[str, Any] = {
        "project": {"name": name},
        "slurm": {"account": "examplelab"},
        "paths": {
            "containers_dir": str(root / "containers"),
            "fs_license": str(root / "license.txt"),
        },
        "containers": dict(VERSIONS),
        "dcm_source": {"dir": str(root / "dicoms/example_study")},
    }
    for section, values in sections.items():
        config[section] = {**config.get(section, {}), **values}
    return config


# ---- the scenarios -------------------------------------------------------


def _nothing(root: Path, project: Path) -> None:
    """No project to build: the point is that there isn't one yet."""


def _empty_folder(root: Path, project: Path) -> None:
    project.mkdir()


def _ready(root: Path, project: Path) -> None:
    scaffold_project(project)
    save_project_config(
        project,
        _config(root, "Example study", project={"authors": ["Jane Doe", "Sam Roe"]}),
    )
    for i in range(1, 7):
        sub = f"{i:02d}"
        _ingested(project, sub)
        if i <= 4:
            _session(project, sub)
        out, stem = project / "derivatives", f"sub-{sub}_task-rest"
        if i <= 3:
            _touch(out / f"mriqc/sub-{sub}/func/{stem}_bold.json", "{}")
            _touch(out / f"mriqc/sub-{sub}/anat/sub-{sub}_T1w.json", "{}")
        if i <= 2:  # the second has no report yet: started, not finished
            fmriprep = out / "fmriprep"
            _touch(fmriprep / f"sub-{sub}/anat/sub-{sub}_desc-preproc_T1w.nii.gz")
            _touch(fmriprep / f"sub-{sub}/func/{stem}_desc-preproc_bold.nii.gz")
            _touch(fmriprep / f"sub-{sub}/func/{stem}_desc-confounds_timeseries.tsv")
            if i == 1:
                _touch(fmriprep / f"sub-{sub}.html")
    # Two people are not listed yet, and somebody has added a column and a field by hand.
    _touch(
        project / "participants.tsv",
        "participant_id\tsex\tage\thandedness\n"
        "sub-01\tF\t21\tright\nsub-02\tM\t24\tleft\nsub-03\tF\t19\tright\nsub-04\tn/a\tn/a\tright\n",
    )
    described = {"Name": "Example study", "BIDSVersion": "1.9.0", "License": "CC0"}
    _touch(project / "dataset_description.json", json.dumps(described, indent=2) + "\n")
    for space in TEMPLATES:
        _touch(project / "derivatives/fmriprep/sourcedata/freesurfer" / space / "LICENSE")
    # What a first launch leaves in a results folder, so that changing a version or
    # adding a step asks what to do with these.
    config = load_config(project_dir=project)
    for tree in ("fmriprep", "mriqc"):
        claim(config, tree, None, list)
    # The unfinished fMRIPrep failed, and the fourth MRIQC is running.
    tag, user = project_job_comment(config), os.environ.get("USER", "demo")
    record_submission(config, "fmriprep", "02", "", "90011")
    record_submission(config, "mriqc", "04", "", "90012")
    _touch(project / "code/logs/fmriprep_90011.out", "Exceeded memory limit\n")
    _touch(project / "code/logs/mriqc_90012.out", "working\n" * 40)
    _touch(
        root / "queue/ready.txt",
        f"90012|mriqc_04|RUNNING|compute|0:42:10|12:00:00|n0001|None|{user}|{tag}\n",
    )
    day = "2026-01-02T"
    _touch(
        root / "queue/ready.txt.history",
        f"90011|fmriprep_02|OUT_OF_MEMORY|compute|3:10:00|24:00:00|n0002|{day}08:00:00|"
        f"{day}08:01:00|{day}11:11:00|0:125|{user}|{tag}\n",
    )


def _unstated(root: Path, project: Path) -> None:
    """A project from before versions were the project's own to state."""
    scaffold_project(project)
    save_project_config(
        project,
        {"project": {"name": "Older study"}, "containers": {"mriqc_version": "24.0.2"}},
    )
    for sub in ("01", "02"):
        _ingested(project, sub)
        _session(project, sub, func=False)


def _problems(root: Path, project: Path) -> None:
    """Every warning the home page can raise about a saved config, at once."""
    scaffold_project(project)
    save_project_config(
        project,
        _config(
            root,
            "Misconfigured study",
            project={"use_sessions": "sometimes"},
            slurm={"partition": "medium"},
            containers={"fmriprep_version": "99.9.9"},
            paths={"fs_license": str(root / "moved/license.txt")},
        ),
    )
    _ingested(project, "01")
    _session(project, "01")


def _external(root: Path, project: Path) -> None:
    scaffold_project(project)
    config = _config(root, "Adopted dataset", project={"external_bids": True})
    del config["dcm_source"]
    save_project_config(project, config)
    description = {"Name": "Adopted dataset", "BIDSVersion": "1.8.0"}
    _touch(project / "dataset_description.json", json.dumps(description))
    for i in range(1, 7):
        _session(project, f"{i:02d}")


def _board(root: Path, project: Path) -> None:
    """A large study in every state the board draws, with two jobs in the queue."""
    scaffold_project(project)
    save_project_config(
        project,
        _config(
            root,
            "Large study",
            project={"use_sessions": "true"},
            gnc={"use_gnc": True},
            fmriprep={"subject_fit": True},
            freesurfer={
                "use_external": True,
                "seg_prior": "fastsurfer",
                "fastsurfer_version": "2.6.0",
                "t1w_dir": "denoised",
            },
            holds={
                "sub-005": "still collecting: two more sessions are booked",
                "sub-003/ses-02": "aborted session, never convert",
            },
        ),
    )
    for i in range(1, 111):
        sub = f"{i:03d}"
        for ses in ("01", "02", "03") if i <= 3 else ("01",):
            _ingested(project, sub, ses)
            if i <= 60 and (sub, ses) != ("003", "02"):
                _session(project, sub, ses)
            if i <= 40:  # processed T1ws made outside duckbrain, not for everyone yet
                name = f"sub-{sub}_ses-{ses}_desc-denoised_T1w.nii.gz"
                _touch(project / f"derivatives/denoised/sub-{sub}/ses-{ses}/anat" / name)
    _touch(root / "containers/fastsurfer-cpu-v2.6.0.sif")
    # One session whose BOLD runs are not what a converted run should be.
    func = project / "sub-002/ses-01/func"
    _nifti(func / "sub-002_ses-01_task-memory_run-1_bold.nii.gz", (2, 2, 2), 1007)
    _nifti(func / "sub-002_ses-01_task-memory_run-2_bold.nii.gz", (2, 2, 2, 1), 9)
    dwi = project / "sub-001/ses-01/dwi/sub-001_ses-01_dir-AP_dwi"
    _touch(dwi.with_name(dwi.name + ".nii.gz"))
    _touch(dwi.with_name(dwi.name + ".bval"), "0 1000")
    _touch(dwi.with_name(dwi.name + ".bvec"), "0 1\n0 0\n0 0")

    config = load_config(project_dir=project)
    spec, tag = STAGE_SPECS["mriqc"], project_job_comment(config)
    lines = []
    for job, sub, state in (("90001", "004", "RUNNING"), ("90002", "006", "PENDING")):
        name = f"{spec.job_prefix}_{spec.job_tag(sub, '01')}"
        reason = "None" if state == "RUNNING" else "Priority"
        user = os.environ.get("USER", "demo")
        lines.append(f"{job}|{name}|{state}|compute|1:02:03|12:00:00|n0001|{reason}|{user}|{tag}\n")
        record_submission(config, "mriqc", sub, "01", job, tool="mriqc", tool_version="24.0.2")
        _touch(project / f"code/logs/mriqc_{job}.out", "working\n" * 80)
    _touch(root / "queue/board.txt", "".join(lines))
    subprocess.run(
        [sys.executable, "-m", "duckbrain.core.conversion_check", "project"]
        + ["--project-dir", str(project)],
        check=False,  # it exits non-zero because it finds the bad runs above
        stdout=subprocess.DEVNULL,
    )


def _yado(root: Path, project: Path) -> None:
    """YADO on the map, half done, in a containers folder that no longer has its files.

    That is as far as a made-up project gets: its versions are pinned to the real ones.
    """
    _ready(root, project)
    shutil.rmtree(project / "derivatives/fmriprep")  # made with fMRIPrep's own surfaces
    on = {"freesurfer": {"use_external": True}, "yado": {"use_yado": True}}
    save_project_config(project, on)
    for sub in ("01", "02", "03"):
        stem = f"derivatives/yado/sub-{sub}/anat/sub-{sub}_desc-yado_T1w"
        _touch(project / f"{stem}.nii.gz")
        _touch(project / f"{stem}.json", "{}")


def _own_steps(root: Path, project: Path) -> None:
    """A project with two steps of its own: one before the surfaces, one after fMRIPrep."""
    code = project / "code/lab-scripts"
    scaffold_project(project)
    _touch(
        code / "denoise.sbatch",
        "#!/bin/bash\n#SBATCH --partition=gpu\n#SBATCH --gres=gpu:1\n#SBATCH --time=02:00:00\n"
        "#SBATCH --cpus-per-task=2\n#SBATCH --mem=16G\nset -e\n"
        'echo "Denoising the T1w scans of sub-$SUBJECT"\n',
    )
    _touch(code / "first_level.sh", '#!/bin/bash\necho "GLM for sub-$SUBJECT ses-$SESSION"\n')
    _touch(root / "models/denoiser.pth", "weights")
    who = ["-c", "user.name=demo", "-c", "user.email=demo@example.edu"]
    remote = ["remote", "add", "origin", "https://github.com/examplelab/lab-scripts.git"]
    for args in (["init", "-q"], remote, ["add", "-A"], ["commit", "-qm", "Lab scripts"]):
        subprocess.run(["git", *who, *args], cwd=code, check=True)
    steps = {
        "denoise": {
            "label": "Denoise T1w",
            "about": "Removes noise from each T1w scan before surfaces are built from it.",
            "script": "code/lab-scripts/denoise.sbatch",
            "unit": "subject",
            "before": "freesurfer",
            "inputs": "sub-{subject}/**/anat/*_T1w.nii.gz",
            "outputs": "denoised/sub-{subject}/**/anat/*_desc-denoised_T1w.nii.gz",
            "methods": "https://example.edu/lab/denoising",
            "uses": {
                "model": {
                    "path": str(root / "models/denoiser.pth"),
                    "sha256": hashlib.sha256(b"weights").hexdigest(),
                    "doi": "10.5281/zenodo.0000000",
                }
            },
        },
        "glm": {
            "label": "First-level GLM",
            "about": "Fits the lab's task model to each run fMRIPrep has finished.",
            "script": "code/lab-scripts/first_level.sh",
            "after": "fmriprep",
            "inputs": "sub-{subject}/func/*_bold.nii.gz",
            "outputs": "glm/sub-{subject}/func/*_statmap.nii.gz",
        },
    }
    save_project_config(
        project,
        _config(
            root,
            "Study with its own steps",
            freesurfer={"use_external": True, "t1w_dir": "denoised"},
            steps=steps,
        ),
    )
    out = project / "derivatives"
    for i in range(1, 7):
        sub = f"{i:02d}"
        _ingested(project, sub)
        _session(project, sub)
        if i <= 4:
            _touch(out / f"denoised/sub-{sub}/anat/sub-{sub}_desc-denoised_T1w.nii.gz")
        if i <= 2:
            _touch(out / f"fmriprep/sub-{sub}/anat/sub-{sub}_desc-preproc_T1w.nii.gz")
            func = out / f"fmriprep/sub-{sub}/func/sub-{sub}_task-rest"
            _touch(func.with_name(func.name + "_desc-preproc_bold.nii.gz"))
            _touch(func.with_name(func.name + "_desc-confounds_timeseries.tsv"))
            _touch(out / f"fmriprep/sub-{sub}.html")
        if i == 1:
            _touch(out / f"glm/sub-{sub}/func/sub-{sub}_task-rest_stat-t_statmap.nii.gz")


def _qc(root: Path, project: Path) -> None:
    """MRIQC measures for the QC pages: one real-shaped record, jittered."""
    scaffold_project(project)
    save_project_config(project, _config(root, "QC study"))
    mriqc = project / "derivatives/mriqc"
    _touch(
        mriqc / "dataset_description.json",
        json.dumps({"Name": "MRIQC", "BIDSVersion": "1.8.0", "DatasetType": "derivative"}),
    )
    template = json.loads((REPO / "tests/fixtures/mriqc/bold.json").read_text())
    rng = random.Random(0)
    for i in range(1, 13):
        sub = f"{i:02d}"
        _session(project, sub)
        for run in ("1", "2"):
            record = {
                k: v * rng.gauss(1, 0.08) if isinstance(v, float) else v
                for k, v in template.items()
            }
            record["bids_meta"] = {
                **template.get("bids_meta", {}),
                "subject_id": sub,
                "task_id": "rest",
                "run_id": int(run),
            }
            name = f"sub-{sub}_task-rest_run-{run}_bold.json"
            _touch(mriqc / f"sub-{sub}/func" / name, json.dumps(record))


@dataclass(frozen=True)
class Scenario:
    about: str
    build: Callable[[Path, Path], None]
    #: Named to the GUI at launch, as the OnDemand form does.
    at_launch: bool = True
    #: ``good``, ``broken`` (one file has a mistake) or ``none``.
    presets: str = "good"
    #: Extra text for this person's own config.
    user: str = '[slurm]\nemail = "me@example.edu"\n'
    #: Other scenarios whose projects this person opened lately.
    recents: tuple[str, ...] = ()


SCENARIOS = {
    "ready": Scenario("a small study, fully set up", _ready, recents=("board", "external", "qc")),
    "new-user": Scenario("first visit: no project, no history", _nothing, at_launch=False, user=""),
    "new-project": Scenario("an empty folder, with presets to start from", _empty_folder),
    "broken-preset": Scenario(
        "the same, and one preset file has a mistake", _empty_folder, presets="broken"
    ),
    "unstated": Scenario(
        "an older project that states no versions",
        _unstated,
        user='[slurm]\nemail = "me@example.edu"\naccount = "oldlab"\n'
        '[containers]\nfmriprep_version = "24.1.1"\n',
    ),
    "problems": Scenario("every settings warning at once", _problems),
    "external": Scenario("an existing BIDS dataset, nothing to convert", _external),
    "board": Scenario("110 subjects in every state, two jobs queued", _board),
    "yado": Scenario("YADO in the pipeline, and its files missing", _yado),
    "own-steps": Scenario(
        "a project with two steps of its own", _own_steps, recents=("ready", "board")
    ),
    "qc": Scenario("MRIQC measures for 12 subjects", _qc),
}


def claim_root(root: Path) -> None:
    """Make *root* a private directory of ours, or refuse.

    The default sits in ``/tmp``, where anyone can create the name first, and
    what is in it decides which ``squeue`` runs.
    """
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    if root.is_symlink() or root.stat().st_uid != os.getuid():
        raise SystemExit(f"{root} is not yours. Set DUCKBRAIN_DEV_DIR to another directory.")
    if any(root.iterdir()) and not (root / MARKER).exists():
        raise SystemExit(f"{root} holds something else. Set DUCKBRAIN_DEV_DIR to a new directory.")
    root.chmod(0o700)
    (root / MARKER).touch()


def build(root: Path, name: str, keep: bool = False) -> None:
    """Build scenario *name*, starting it over unless *keep*."""
    claim_root(root)
    _build_shared(root)
    # A recent project that isn't there is hidden from the list, so build those too.
    recents = SCENARIOS[name].recents
    for other in (name, *recents):
        project = root / "projects" / other
        if project.exists() and (keep or other != name):
            continue
        shutil.rmtree(project, ignore_errors=True)
        project.parent.mkdir(exist_ok=True)
        SCENARIOS[other].build(root, project)
    user = root / "user" / f"{name}.toml"
    if not (keep and user.exists()):
        text = SCENARIOS[name].user
        if recents:
            projects = json.dumps([str(root / "projects" / n) for n in recents])
            text += f"[recent]\nprojects = {projects}\n"
        _touch(user, text)


def environment(root: Path, name: str) -> dict[str, str]:
    scenario = SCENARIOS[name]
    return {
        "DUCKBRAIN_CONFIG_DIR": str(REPO / "config"),
        "DUCKBRAIN_USER_CONFIG": str(root / "user" / f"{name}.toml"),
        "DUCKBRAIN_PRESETS_DIR": str(root / "presets" / scenario.presets),
        "DUCKBRAIN_PROJECT_DIR": str(root / "projects" / name) if scenario.at_launch else "",
        "DUCKBRAIN_NO_UPDATE_CHECK": "1",
        "DUCKBRAIN_DEV_QUEUE": str(root / "queue" / f"{name}.txt"),
    }


def has_project(root: Path, name: str) -> bool:
    """Whether scenario *name* starts with a project already set up."""
    return (root / "projects" / name / "code/duckbrain.toml").exists()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("verb", choices=["list", "build", "env"])
    parser.add_argument("root", nargs="?", type=Path)
    parser.add_argument("scenario", nargs="?", choices=list(SCENARIOS))
    parser.add_argument("--keep", action="store_true", help="keep what the last session changed")
    args = parser.parse_args()
    if args.verb == "list":
        for name, scenario in SCENARIOS.items():
            print(f"{name:<14} {scenario.about}")
        return
    if not (args.root and args.scenario):
        parser.error(f"{args.verb} needs ROOT and SCENARIO")
    root = args.root.absolute()
    if args.verb == "build":
        build(root, args.scenario, args.keep)
    else:
        for key, value in environment(root, args.scenario).items():
            print(f"export {key}={shlex.quote(value)}")


if __name__ == "__main__":
    main()
