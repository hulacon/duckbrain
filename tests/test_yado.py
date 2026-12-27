"""YADO, the step duckbrain ships: what turns it on, when it refuses, what it records.

The rendered job is run with bash. YADO, its weights and the containers are stand-ins
with pins of their own; the checks around them are duckbrain's.
"""

import hashlib
import json
import shutil
import subprocess
from pathlib import Path

import nibabel as nib
import numpy as np
import pytest

from duckbrain.config import _find_config_dir, _load_toml
from duckbrain.core import yado
from duckbrain.core.freesurfer import t1w_source_dir
from duckbrain.core.pipeline import (
    PipelineError,
    effective_dependencies,
    launch_block,
    preview_script,
    run_provenance,
    slurm_stages,
)
from duckbrain.core.project_steps import StepError, parse_steps
from duckbrain.core.recipe import claim, conflict, recipe
from duckbrain.core.surveyor import Status, unit_status
from test_project_steps import _commit, _run, _touch

APPTAINER = r"""#!/bin/bash
# Just enough of each command for the job to go on.
out() { while [ $# -gt 0 ]; do [ "$1" = "$flag" ] && { echo x > "$2"; return; }; shift; done; }
case "$*" in
    *mri_synthstrip*) flag=-m; out "$@" ;;
    *mri_binarize*) flag=--o; out "$@" ;;
    *wrapper.py*) flag=-o; out "$@"; echo ran >> "$CALLS" ;;
    *yado_paste.py*)
        a=("$@"); n=$#
        echo pasted > "${a[n-2]}"; echo "{}" > "${a[n-1]}" ;;
esac
"""
SMI = (
    '#!/bin/bash\necho "GPU 0: Card (UUID: G-0)"\necho "  MIG 3g.40gb     Device  0: (UUID: M-0)"\n'
)


def _scan(path, size=1.0):
    path.parent.mkdir(parents=True, exist_ok=True)
    nib.save(nib.Nifti1Image(np.zeros((4, 4, 4), np.uint8), np.diag([size] * 3 + [1])), path)


@pytest.fixture
def config(tmp_path, monkeypatch):
    """One subject with two sessions, and everything YADO needs in place."""
    bids, home = tmp_path / "study", tmp_path / "images/yado"
    for ses in ("1", "2"):
        _scan(bids / f"sub-01/ses-{ses}/anat/sub-01_ses-{ses}_T1w.nii.gz")
    _touch(home / "repo/wrapper.py")
    run = home / "weights" / yado.MODEL / yado.MODEL
    _touch(run / "config.yml")
    _touch(run / "ckpt/last.pth", "weights")
    _touch(home / "dagobah.sif", "image")
    _touch(tmp_path / "fs/8.2.0/freesurfer-8.2.0.sif")
    _touch(tmp_path / "license.txt")
    monkeypatch.setattr(yado, "COMMIT", _commit(home / "repo"))
    monkeypatch.setattr(yado, "REPO", "https://github.com/lab/code")
    monkeypatch.setattr(yado, "WEIGHTS_SHA256", hashlib.sha256(b"weights").hexdigest())
    monkeypatch.setattr(yado, "IMAGE_SHA256", hashlib.sha256(b"image").hexdigest())
    # A copy that is committed, whatever state this checkout is in.
    ours = tmp_path / "duckbrain/steps"
    shutil.copytree(yado._script_dir(), ours, ignore=shutil.ignore_patterns("__pycache__"))
    _commit(ours)
    monkeypatch.setattr(yado, "_script_dir", lambda: ours)
    for name, body in {"apptainer": APPTAINER, "nvidia-smi": SMI}.items():
        _touch(tmp_path / "bin" / name, body)
        (tmp_path / "bin" / name).chmod(0o755)
    shipped = _load_toml(_find_config_dir() / "base.toml")
    return {
        "project": {"external_bids": True},
        "slurm": {
            "account": "lab",
            "partition": "compute",
            "email": "",
            "overrides": {"yado": shipped["slurm"]["overrides"]["yado"]},
        },
        "paths": {
            "bids_dir": str(bids),
            "sourcedata_dir": str(bids / "sourcedata"),
            "derivatives_dir": str(bids / "derivatives"),
            "log_dir": str(bids / "code/logs"),
            "work_dir": str(tmp_path / "work"),
            "containers_dir": str(tmp_path / "images"),
            "fs_license": str(tmp_path / "license.txt"),
        },
        "freesurfer": {
            "use_external": True,
            "version": "8.2.0",
            "install_root": str(tmp_path / "fs"),
        },
        "yado": {**shipped["yado"], "use_yado": True},
    }


def _with(config, section, **changes):
    return {**config, section: {**config[section], **changes}}


def _job(config, tmp_path):
    path = f"{tmp_path}/bin:/usr/bin:/bin"
    git = shutil.which("git")
    assert git
    return _run(
        preview_script(config, "yado", "01", ""),
        PATH=f"{path}:{Path(git).parent}",
        CALLS=str(tmp_path / "calls"),
        TMPDIR=str(tmp_path),
    )


def test_it_is_off_until_a_project_turns_it_on(config):
    shipped = _load_toml(_find_config_dir() / "base.toml")
    assert not yado.use_yado(shipped)
    off = _with(config, "yado", use_yado=False)
    assert "yado" not in slurm_stages(off) and t1w_source_dir(off) is None
    assert "yado" not in effective_dependencies(off, "freesurfer")


def test_freesurfer_reads_its_images_and_waits_for_them(config):
    assert t1w_source_dir(config) == Path(config["paths"]["derivatives_dir"]) / "yado"
    assert effective_dependencies(config, "freesurfer") == ("converted", "yado")
    block = launch_block(config, "freesurfer", "01", "")
    assert block and block.reason == "YADO is not finished for sub-01."
    assert launch_block(config, "yado", "01", "") is None


def test_two_sources_for_freesurfer_stop_everything(config):
    same = _with(config, "freesurfer", t1w_dir="yado")
    assert [s.name for s in parse_steps(same)] == ["yado"]
    with pytest.raises(StepError, match="Take one of the two out"):
        parse_steps(_with(config, "freesurfer", t1w_dir="denoised"))


@pytest.mark.parametrize(
    ("missing", "said"),
    [
        ("images/yado/repo/wrapper.py", "not installed"),
        ("images/yado/dagobah.sif", "not installed"),
        ("fs/8.2.0/freesurfer-8.2.0.sif", "FreeSurfer's own image"),
        ("license.txt", "license"),
    ],
)
def test_it_says_what_is_missing(config, tmp_path, monkeypatch, missing, said):
    for name in ("FREESURFER_HOME", "FS_LICENSE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    (tmp_path / missing).unlink()
    with pytest.raises(PipelineError, match=said):
        preview_script(config, "yado", "01", "")


def test_nothing_but_freesurfer_would_read_its_images(config):
    with pytest.raises(PipelineError, match="Add FreeSurfer 8, or take YADO out"):
        preview_script(_with(config, "freesurfer", use_external=False), "yado", "01", "")


def test_a_scan_the_model_is_not_for_is_refused(config):
    scan = Path(config["paths"]["bids_dir"]) / "sub-01/ses-2/anat/sub-01_ses-2_T1w.nii.gz"
    _scan(scan, 0.8)
    with pytest.raises(PipelineError, match="0.8 x 0.8 x 0.8 mm voxels.*is for 1 mm"):
        preview_script(config, "yado", "01", "")


def test_the_job_asks_for_the_projects_gpu(config):
    script = preview_script(config, "yado", "01", "")
    assert "#SBATCH --gres=gpu:nvidia_a100_80gb_pcie_3g.40gb:1\n" in script
    assert "#SBATCH --partition=gpu,preempt\n" in script and "#SBATCH --requeue\n" in script
    assert "#SBATCH --gres=gpu:1\n" in preview_script(
        _with(config, "yado", gpu=""), "yado", "01", ""
    )


def test_the_job_makes_every_image_and_records_what_made_it(config, tmp_path):
    done = _job(config, tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    assert unit_status(config, "yado", "01", "1") is Status.COMPLETE
    out = Path(config["paths"]["derivatives_dir"]) / "yado"
    image = out / "sub-01/ses-1/anat/sub-01_ses-1_desc-yado_T1w.nii.gz"
    assert image.read_text() == "pasted\n"
    said = json.loads(Path(str(image).replace(".nii.gz", ".json")).read_text())
    assert said["YADORepoCommit"] == yado.COMMIT
    assert said["YADOWeights"]["SHA256"] == yado.WEIGHTS_SHA256
    assert said["GPU"] == "GPU 0: Card MIG 3g.40gb"
    assert said["Sources"] == ["bids::sub-01/ses-1/anat/sub-01_ses-1_T1w.nii.gz"]
    tree = json.loads((out / "dataset_description.json").read_text())
    assert [g["Name"] for g in tree["GeneratedBy"]] == ["YADO", "duckbrain", "FreeSurfer"]
    record = json.loads((out / "provenance/sub-01_77.json").read_text())
    assert record["uses"]["code"]["commit"] == yado.COMMIT
    assert [Path(c["path"]).name for c in record["code"]] == ["yado.sh", "yado_paste.py"]
    assert run_provenance(config, "yado")["tool_version"] == yado.COMMIT[:12]


def test_a_stopped_job_picks_up_and_never_mixes(config, tmp_path):
    assert _job(config, tmp_path).returncode == 0
    anat = Path(config["paths"]["derivatives_dir"]) / "yado/sub-01/ses-2/anat"
    said = anat / "sub-01_ses-2_desc-yado_T1w.json"
    said.unlink()
    again = _job(config, tmp_path)
    assert again.returncode == 0 and again.stdout.count("Done already") == 1
    assert (tmp_path / "calls").read_text().count("ran") == 3
    said.write_text(said.read_text().replace(yado.WEIGHTS_SHA256, "other"))
    mixed = _job(config, tmp_path)
    assert mixed.returncode != 0 and "was made another way" in mixed.stdout


def test_its_folder_is_held_to_what_matters(config):
    claim(config, "yado", {}, list)
    _touch(Path(config["paths"]["derivatives_dir"]) / "yado/sub-01/x")
    ours = yado._script_dir()
    _touch(ours / "yado.sh", (ours / "yado.sh").read_text() + "# a remark\n")
    assert conflict(config, "yado") is None, "duckbrain moving on is not another recipe"
    found = conflict(_with(config, "yado", gpu="other"), "yado")
    assert found and "The type of GPU was nvidia_a100" in found.message()
    assert "yado" in recipe(config, "yado")


def test_a_changed_script_is_a_new_method_or_deliberately_not():
    """Changed a file below? If its images would differ, raise ``yado.METHOD``: folders
    that already have subjects then take no more. Either way, update the sum."""
    files = [yado._script_dir() / n for n in ("yado.sh", "yado_paste.py")]
    text = b"".join(f.read_bytes() for f in files)
    assert (yado.METHOD, hashlib.sha256(text).hexdigest()[:16]) == ("1", "dbf596eb2501ae91")


def test_the_job_is_valid_bash():
    for f in yado._script_dir().glob("*.sh"):
        subprocess.run(["bash", "-n", str(f)], check=True)
