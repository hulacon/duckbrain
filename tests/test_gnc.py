"""Gradient-nonlinearity correction: refusals, records, staging, and fMRIPrep's side."""

import json
import os
import re
import subprocess
from pathlib import Path

import nibabel as nb
import numpy as np
import pytest

import duckbrain.core.gnc as G
import duckbrain.core.gnc_job as J
from duckbrain.core.consistency import _check_config_vs_provenance, recorded_arm
from duckbrain.core.fmriprep import output_arm_conflict
from duckbrain.core.pipeline import (
    PipelineError,
    advance_one,
    effective_dependencies,
    run_provenance,
)
from duckbrain.core.surveyor import Status, run_progress, survey_project

REPO = Path(__file__).resolve().parents[1]
SHAPE, ZOOMS = (6, 5, 4), (1.8, 1.8, 2.0)
AFFINE = np.diag([-ZOOMS[0], ZOOMS[1], ZOOMS[2], 1.0])
UNIT = "sub-01/ses-02"
BOLDS = [f"func/sub-01_ses-02_task-x_run-0{i}_bold" for i in (1, 2)]
SHORT = [
    "func/sub-01_ses-02_task-x_run-01_sbref",
    "fmap/sub-01_ses-02_dir-AP_epi",
    "fmap/sub-01_ses-02_dir-PA_epi",
]


def fsl_warp(shift, flip=False):
    """An FSL absolute-mm warp that moves every voxel by `shift` array voxels."""
    src = np.stack(np.meshgrid(*map(np.arange, SHAPE), indexing="ij"), -1) + np.asarray(
        shift, float
    )
    if flip:
        src[..., 0] = SHAPE[0] - 1 - src[..., 0]
    return (src * ZOOMS).astype("f4")


def image(path, shape=SHAPE, value=1.0, affine=AFFINE):
    path.parent.mkdir(parents=True, exist_ok=True)
    nb.save(nb.Nifti1Image(np.full(shape, value, "f4"), affine), path)


@pytest.fixture
def project(tmp_path):
    """A one-session project with the correction on, and a stand-in unwarp script."""
    bids = tmp_path / "bids"
    for name in BOLDS + SHORT:
        image(bids / UNIT / f"{name}.nii.gz", (*SHAPE, 3) if name in BOLDS else SHAPE)
        sidecar = {"RepetitionTime": 1.5, "NonlinearGradientCorrection": False}
        (bids / UNIT / f"{name}.json").write_text(json.dumps(sidecar))
    (bids / UNIT / "func" / "sub-01_ses-02_task-x_run-01_events.tsv").write_text("onset\n")
    (bids / UNIT / "func" / "sub-01_ses-02_task-x_run-01_physio.tsv.gz").write_text("p")
    image(bids / "sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz")
    (bids / "dataset_description.json").write_text('{"Name": "d"}')
    grad = tmp_path / "coeff.grad"
    grad.write_text("coefficients")
    gradunwarp = tmp_path / "env" / "bin" / "gradient_unwarp.py"
    gradunwarp.parent.mkdir(parents=True)
    gradunwarp.write_text("#!/bin/sh\n")
    gradunwarp.chmod(0o755)
    return {
        "paths": {
            "bids_dir": str(bids),
            "sourcedata_dir": str(tmp_path / "src"),
            "derivatives_dir": str(bids / "derivatives"),
            "log_dir": str(tmp_path / "logs"),
            "work_dir": str(tmp_path / "work"),
        },
        "containers": {"fmriprep_version": "26.0.0"},
        "gnc": {
            "use_gnc": True,
            "coefficients": str(grad),
            "gradunwarp": str(gradunwarp),
            "unwarped_dir": str(tmp_path / "scratch"),
        },
    }


def correct_all(config, tmp_path, images=None):
    """Run the array job's code with a script that doubles the image and writes a warp."""
    nb.save(nb.Nifti1Image(fsl_warp((0, 0, 0.5)), AFFINE), tmp_path / "w.nii.gz")
    nb.save(nb.Nifti1Image(np.full(SHAPE, 0.9, "f4"), AFFINE), tmp_path / "j.nii.gz")
    script = tmp_path / "fake_unwarp.sh"
    script.write_text(
        f'set -e; mkdir -p "$8"; cp "$2" "$6"; echo "$2" >> {tmp_path}/calls\n'
        f'cp {tmp_path}/w.nii.gz "$8/fullWarp_abs.nii.gz"\n'
        f'cp {tmp_path}/j.nii.gz "$8/jacobian.nii.gz"\n'
    )
    images = G.gnc_images(config, "01", "02") if images is None else images
    plan = G.write_plan(
        tmp_path / "plan.json",
        G.plan_tasks(images),
        coefficients=config["gnc"]["coefficients"],
        gradunwarp=config["gnc"]["gradunwarp"],
        unwarp_script=str(script),
    )
    for task in range(1, len(G.plan_tasks(images)) + 1):
        J.main(str(plan), str(task), str(tmp_path / "wd"))
    return images


def states(config):
    sha = G.file_sha256(config["gnc"]["coefficients"])
    return [G.image_state(i, sha) for i in G.gnc_images(config, "01", "02")]


# ---- the warp ---------------------------------------------------------------


@pytest.mark.parametrize("sign, flip", [(-1, False), (1, True)])
def test_displacement_in_array_voxels(sign, flip):
    """FSL flips its first axis for neurological affines; the displacement must not."""
    affine = np.diag([sign * ZOOMS[0], ZOOMS[1], ZOOMS[2], 1.0])
    shift = (0.5, -0.25, 1.0)
    out = J.voxel_displacement(fsl_warp(shift, flip), affine, ZOOMS)
    np.testing.assert_allclose(out, np.broadcast_to(shift, out.shape), atol=1e-5)


def test_a_warp_on_another_grid_is_refused(project, tmp_path):
    img = G.gnc_images(project, "01", "02")[0]
    image(Path(img.source), (7, 5, 4, 3))
    with pytest.raises(RuntimeError, match="not on the grid"):
        correct_all(project, tmp_path, [img])
    assert not Path(img.unwarped).exists() and not Path(img.record).exists()


# ---- the job ----------------------------------------------------------------


def test_the_job_writes_images_warps_and_records(project, tmp_path):
    images = correct_all(project, tmp_path)
    assert states(project) == [G.CURRENT] * 5
    warp, jacobian = G.warp_files(images[0])
    np.testing.assert_allclose(nb.load(warp).get_fdata()[..., 2], 0.5, atol=1e-5)
    assert nb.load(jacobian).shape == SHAPE
    # Only BOLD warps are kept: nothing downstream reads the others.
    assert len(list(G.gnc_dir(project).rglob("*_warp.nii.gz"))) == 2
    record = json.loads(Path(images[0].record).read_text())
    assert record["CoefficientsSHA256"] == G.file_sha256(project["gnc"]["coefficients"])
    assert not [p for p in Path(project["gnc"]["unwarped_dir"]).rglob(".*")]


def test_a_second_run_redoes_only_what_changed(project, tmp_path):
    images = correct_all(project, tmp_path)
    os.utime(images[1].source, ns=(1, 1))
    (tmp_path / "calls").unlink()
    correct_all(project, tmp_path)
    assert (tmp_path / "calls").read_text().split() == [images[1].source]


def test_a_failed_unwarp_leaves_no_record(project, tmp_path):
    images = correct_all(project, tmp_path)
    os.utime(images[0].source, ns=(1, 1))
    plan = json.loads((tmp_path / "plan.json").read_text())
    (tmp_path / "fake_unwarp.sh").write_text("exit 3\n")
    with pytest.raises(subprocess.CalledProcessError):
        J.correct_image(images[0], plan, tmp_path / "wd")
    assert states(project)[0] == G.MISSING


def test_a_task_outside_the_plan_fails(project, tmp_path):
    correct_all(project, tmp_path)
    for task in ("0", "4"):
        with pytest.raises(SystemExit, match="outside 1-3"):
            J.main(str(tmp_path / "plan.json"), task, str(tmp_path))


def test_what_makes_an_image_stale_or_purged(project, tmp_path):
    images = correct_all(project, tmp_path)
    os.utime(images[0].source, ns=(1, 1))  # re-denoised or re-converted
    Path(images[1].unwarped).unlink()  # scratch purge
    Path(images[2].unwarped).write_bytes(b"truncated")
    Path(images[3].record).write_text("[]")
    assert states(project) == [G.STALE, G.PURGED, G.STALE, G.STALE, G.CURRENT]
    Path(project["gnc"]["coefficients"]).write_text("another scanner's")
    assert states(project)[4] == G.STALE


def test_a_lost_warp_is_missing_not_purged(project, tmp_path):
    images = correct_all(project, tmp_path)
    G.warp_files(images[0])[1].unlink()
    assert states(project)[0] == G.MISSING


# ---- launching the stage ----------------------------------------------------


def launch(config, stage="gnc"):
    """Build *stage* as a launch does and return the script it would submit."""
    return Path(advance_one(config, stage, "01", "02", export_only=True)).read_text()


def test_one_task_per_run_and_one_for_the_short_images(project, monkeypatch):
    text = launch(project)
    assert "#SBATCH --array=1-3" in text
    plan = json.loads((Path(project["paths"]["log_dir"]) / "gnc_plan_01_02.json").read_text())
    assert [len(t) for t in plan["tasks"]] == [1, 1, 3]
    assert f"export PYTHONPATH={REPO / 'src'}" in text


def test_nothing_left_to_do_is_said(project, monkeypatch, tmp_path):
    correct_all(project, tmp_path)
    with pytest.raises(PipelineError, match="nothing to do"):
        launch(project)


@pytest.mark.parametrize("value", [True, None, "false"])
def test_an_image_not_marked_uncorrected_is_refused(project, monkeypatch, value):
    sidecar = Path(project["paths"]["bids_dir"]) / UNIT / f"{SHORT[0]}.json"
    content = {} if value is None else {"NonlinearGradientCorrection": value}
    sidecar.write_text(json.dumps(content))
    with pytest.raises(PipelineError, match="NonlinearGradientCorrection: false"):
        launch(project)


@pytest.mark.parametrize(
    "key, value, message",
    [
        ("coefficients", "", "coefficients is not set"),
        ("coefficients", "/nonexistent/coeff.grad", "no file at"),
        ("gradunwarp", "", "gradunwarp is not set"),
        ("gradunwarp", "/nonexistent/g.py", "nothing executable"),
        ("unwarped_dir", "", "unwarped_dir is not set"),
        ("unwarped_dir", "scratch", "must be an absolute path"),
    ],
)
def test_incomplete_settings_are_refused(project, monkeypatch, key, value, message):
    project["gnc"][key] = value
    with pytest.raises(PipelineError, match=message):
        launch(project)


@pytest.mark.parametrize(
    "name, message",
    [
        ("func/sub-01_ses-02_task-x_echo-1_bold", "single-echo magnitude"),
        ("func/sub-01_ses-02_task-x_part-phase_bold", "single-echo magnitude"),
        ("fmap/sub-01_ses-02_phasediff", "EPI .* fieldmaps only"),
    ],
)
def test_images_it_cannot_correct_are_refused(project, monkeypatch, name, message):
    image(Path(project["paths"]["bids_dir"]) / UNIT / f"{name}.nii.gz")
    with pytest.raises(PipelineError, match=message):
        launch(project)


def test_nordic_runs_are_the_source_when_the_project_denoises(project, monkeypatch):
    project["nordic"] = {"use_nordic": True}
    with pytest.raises(PipelineError, match="Run the NORDIC stage"):
        launch(project)
    for name in BOLDS:
        image(Path(project["paths"]["derivatives_dir"]) / "nordic" / UNIT / f"{name}.nii.gz")
    launch(project)
    images = G.gnc_images(project, "01", "02")
    assert ["/nordic/" in i.source for i in images] == [True, True, False, False, False]
    assert "/gnc-nordic/bids_format/" in images[0].unwarped


def test_an_unreadable_sidecar_is_refused(project, monkeypatch):
    (Path(project["paths"]["bids_dir"]) / UNIT / f"{BOLDS[0]}.json").write_text("{")
    with pytest.raises(PipelineError, match="run-01_bold"):
        launch(project)


def test_the_toggle_must_be_a_boolean(project):
    project["gnc"]["use_gnc"] = "yes"
    with pytest.raises(PipelineError, match="must be true or false"):
        effective_dependencies(project, "fmriprep")


# ---- fMRIPrep's input -------------------------------------------------------


def test_the_staged_tree_and_map(project, tmp_path):
    images = correct_all(project, tmp_path)
    tree, gnc_map = G.build_fmriprep_input(project, "01", "02")
    sidecar = json.loads((tree / UNIT / f"{BOLDS[0]}.json").read_text())
    assert sidecar == {"RepetitionTime": 1.5, "NonlinearGradientCorrection": True}
    assert (tree / UNIT / "func" / "sub-01_ses-02_task-x_run-01_events.tsv").is_file()
    assert not list(tree.rglob("*_physio*"))
    assert (tree / "sub-01/ses-01/anat/sub-01_ses-01_T1w.nii.gz").is_file()
    assert (tree / "dataset_description.json").is_file()
    entries = json.loads(gnc_map.read_text())
    assert sorted(entries) == [f"{UNIT}/{b}.nii.gz" for b in BOLDS]
    first = entries[images[0].key]
    # The series from BEFORE unwarping: the patch resamples this one.
    assert first["source"] == images[0].source
    assert all(Path(p).is_file() for p in first.values())


def test_staging_converges_on_the_raw_tree(project, tmp_path):
    correct_all(project, tmp_path)
    tree, _ = G.build_fmriprep_input(project, "01", "02")
    raw = Path(project["paths"]["bids_dir"]) / UNIT
    for suffix in (".nii.gz", ".json"):
        (raw / f"{BOLDS[1]}{suffix}").unlink()
    (raw / f"{BOLDS[0]}.json").write_text('{"NonlinearGradientCorrection": false, "New": 1}')
    _, gnc_map = G.build_fmriprep_input(project, "01", "02")
    assert not list(tree.rglob("*run-02*"))
    assert json.loads((tree / UNIT / f"{BOLDS[0]}.json").read_text())["New"] == 1
    assert len(json.loads(gnc_map.read_text())) == 1


@pytest.mark.parametrize(
    "spoil, message",
    [
        (lambda i: os.utime(i.source, ns=(1, 1)), "older image"),
        (lambda i: Path(i.unwarped).unlink(), "no longer on scratch"),
        (lambda i: Path(i.record).unlink(), "not corrected yet"),
    ],
)
def test_fmriprep_is_refused_until_every_image_is_current(project, tmp_path, spoil, message):
    images = correct_all(project, tmp_path)
    spoil(images[-1])
    with pytest.raises(G.GncError, match=f"1 of 5 .*{message}"):
        G.build_fmriprep_input(project, "01", "02")


def fmriprep_ready(project, monkeypatch, tmp_path):
    import duckbrain.core.fmriprep as F
    import duckbrain.core.pipeline as P

    monkeypatch.setattr(P, "_fsaverage_preflight", lambda *a: None)
    licence = tmp_path / "license.txt"
    licence.write_text("x")
    monkeypatch.setattr(F, "get_container_path", lambda c: tmp_path / "fmriprep-26.0.0.sif")
    monkeypatch.setattr(F, "find_fs_license", lambda c: licence)


def test_the_fmriprep_job_mounts_the_patch_and_names_the_map(project, monkeypatch, tmp_path):
    fmriprep_ready(project, monkeypatch, tmp_path)
    correct_all(project, tmp_path)
    text = launch(project, "fmriprep")
    run = text[text.index("singularity run") :]
    gnc_map = G.map_path(project, "01", "02")
    assert f"--env FMRIPREP_GNC_MAP={gnc_map}" in run
    for f in G.FMRIPREP_PATCH_FILES["26.0.0"]:
        assert f"/{f}:{G.FMRIPREP_SITE_PACKAGES['26.0.0']}/{f}:ro" in run
    assert f"-B {G.gnc_dir(project)}:{G.gnc_dir(project)}:ro" in run
    assert f"{G.gnc_bids_input_dir(project)} {project['paths']['derivatives_dir']}/fmriprep" in run
    # The image is checked before anything is mounted over it.
    assert text.index("sha256sum --check") < text.index("singularity run")
    assert subprocess.run(["bash", "-n"], input=text, text=True).returncode == 0


def test_without_the_toggle_the_fmriprep_job_is_unpatched(project, monkeypatch, tmp_path):
    fmriprep_ready(project, monkeypatch, tmp_path)
    project["gnc"] = {"use_gnc": False}
    text = launch(project, "fmriprep")
    assert "GNC" not in text and "sha256sum" not in text
    assert f"{project['paths']['bids_dir']} {project['paths']['derivatives_dir']}/fmriprep" in text


def test_an_unpatched_fmriprep_version_is_refused(project, monkeypatch, tmp_path):
    fmriprep_ready(project, monkeypatch, tmp_path)
    correct_all(project, tmp_path)
    for version in ("26.0.1", "25.2.5", ""):
        project["containers"]["fmriprep_version"] = version
        with pytest.raises(PipelineError, match="no gradient-correction patch"):
            launch(project, "fmriprep")


# ---- the patch --------------------------------------------------------------


def test_an_incomplete_patch_is_refused(project, monkeypatch, tmp_path):
    (tmp_path / "26.0.0").mkdir()
    monkeypatch.setattr(G, "_patches_dir", lambda: tmp_path)
    with pytest.raises(G.GncError, match="is incomplete"):
        G.patch_binds(project)


def test_an_install_without_patches_is_refused(monkeypatch, tmp_path):
    monkeypatch.setattr(G, "__file__", str(tmp_path / "duckbrain" / "core" / "gnc.py"))
    with pytest.raises(G.GncError, match="git checkout"):
        G._patches_dir()


@pytest.mark.parametrize("version", sorted(G.FMRIPREP_SITE_PACKAGES))
def test_the_shipped_patch_is_whole_and_consistent(version):
    """The mounted files, the diff and the checksums must describe one change."""
    root = REPO / "patches" / "fmriprep" / version
    files = set(G.FMRIPREP_PATCH_FILES[version])
    diff = (root / "gnc.diff").read_text()
    assert set(re.findall(r"^\+\+\+ b/(\S+)", diff, re.M)) == files
    site = G.FMRIPREP_SITE_PACKAGES[version]
    sums = dict(line.split()[::-1] for line in (root / "SHA256SUMS").read_text().splitlines())
    assert set(sums) == {f"{site}/{f}" for f in files}
    reverse = subprocess.run(
        ["patch", "--dry-run", "--reverse", "--fuzz=0", "-p1", "-d", str(root)],
        input=diff,
        text=True,
        capture_output=True,
    )
    assert reverse.returncode == 0, reverse.stdout
    assert all(G.file_sha256(root / f) != sums[f"{site}/{f}"] for f in files)
    assert "FMRIPREP_GNC_MAP has no entry for" in diff


# ---- the board, dependencies and provenance ---------------------------------


def test_board_status_and_progress(project, tmp_path):
    def cell():
        return survey_project(project).set_index("session").loc["02", "gnc"]

    assert cell() == Status.MISSING
    images = correct_all(project, tmp_path, G.gnc_images(project, "01", "02")[:2])
    assert cell() == Status.PARTIAL and run_progress(project, "gnc", "01", "02") == (2, 5)
    correct_all(project, tmp_path)
    assert cell() == Status.COMPLETE
    # A purge before fMRIPrep is work owed. After it, the copies have no reader.
    Path(images[0].unwarped).unlink()
    assert cell() == Status.PARTIAL
    out = Path(project["paths"]["derivatives_dir"]) / "fmriprep" / UNIT
    (out / "anat").mkdir(parents=True)
    for name in BOLDS:
        for tail in ("space-T1w_desc-preproc_bold.nii.gz", "desc-confounds_timeseries.tsv"):
            f = out / f"{name.removesuffix('_bold')}_{tail}"
            f.parent.mkdir(exist_ok=True)
            f.write_text("x")
    (out / "anat" / "sub-01_ses-02_desc-preproc_T1w.nii.gz").write_text("x")
    (out.parents[1] / "sub-01.html").write_text("x")
    row = survey_project(project).set_index("session").loc["02"]
    assert row["fmriprep"] == Status.COMPLETE and row["gnc"] == Status.COMPLETE


def test_not_applicable_without_the_toggle(project):
    project["gnc"] = {}
    assert set(survey_project(project)["gnc"]) == {Status.NA}


def test_the_correction_slots_between_fmriprep_and_its_source(project):
    assert effective_dependencies(project, "fmriprep") == ("gnc",)
    assert effective_dependencies(project, "gnc") == ("converted",)
    project["nordic"] = {"use_nordic": True}
    assert effective_dependencies(project, "fmriprep") == ("gnc",)
    assert effective_dependencies(project, "gnc") == ("nordic",)


@pytest.mark.parametrize(
    "link, arm",
    [
        ("/p/study", "raw"),
        ("/p/study/derivatives/nordic/bids_format", "nordic"),
        ("/scratch/x/gnc-raw/bids_format", "raw+gnc"),
        ("/scratch/x/gnc-nordic/bids_format/", "nordic+gnc"),
        ("/p/gnc-raw/study", "raw"),
    ],
)
def test_recorded_arm(link, arm):
    assert recorded_arm(link) == arm


def test_a_tree_built_without_the_correction_is_not_overwritten(project):
    tree = Path(project["paths"]["derivatives_dir"]) / "fmriprep"
    tree.mkdir(parents=True)

    def record(link):
        (tree / "dataset_description.json").write_text(
            json.dumps({"Name": "fMRIPrep", "DatasetLinks": {"raw": str(link)}})
        )

    record(project["paths"]["bids_dir"])
    assert "[gnc] use_gnc is on" in output_arm_conflict(project)
    assert "use_nordic" not in output_arm_conflict(project)
    assert "use_gnc on" in _check_config_vs_provenance(project)[0].message
    record(G.gnc_bids_input_dir(project))
    assert output_arm_conflict(project) == "" and not _check_config_vs_provenance(project)
    assert run_provenance(project, "fmriprep")["input_variant"] == "raw+gnc"


def test_gradunwarp_is_identified_by_commit_not_version(tmp_path):
    info = tmp_path / "lib/python3.12/site-packages/gradunwarp-1.2.3.dist-info"
    info.mkdir(parents=True)
    script = tmp_path / "bin" / "gradient_unwarp.py"
    assert G.gradunwarp_version(script) == "1.2.3"
    url = {"url": "https://github.com/O/gradunwarp", "vcs_info": {"commit_id": "89bf8e8abcdef"}}
    (info / "direct_url.json").write_text(json.dumps(url))
    assert G.gradunwarp_version(script) == "https://github.com/O/gradunwarp@89bf8e8"
    assert G.gradunwarp_version(tmp_path / "none" / "bin" / "x") == ""


# ---- the shell script -------------------------------------------------------


def unwarp(*args, **env):
    script = REPO / "scripts" / "gnc" / "unwarp_series.sh"
    return subprocess.run(
        ["bash", str(script), *map(str, args)],
        capture_output=True,
        text=True,
        env={**{k: v for k, v in os.environ.items() if k != "BASH_ENV"}, **env},
    ).stderr


def test_unwarp_series_refuses_bad_arguments(tmp_path):
    img, grad, out = tmp_path / "in.nii.gz", tmp_path / "c.grad", tmp_path / "out.nii.gz"
    for p in (img, grad, out):
        p.touch()
    common = ("--in", img, "--grad", grad, "--workdir", tmp_path / "w")
    assert "need --in" in unwarp("--in", img)
    assert "overwrite --in" in unwarp(*common, "--out", img)
    assert "output exists" in unwarp(*common, "--out", out)


# ---- beside the whole-subject fit ----------------------------------------------


def test_purged_copies_are_owed_again_while_a_fit_is(project, tmp_path, monkeypatch):
    """A fit reads every session's unwarped images, so a session finished long ago has to
    be corrected again when its subject needs a new fit; otherwise the board would show it
    complete, offer no launch, and the fit would refuse for want of it."""
    import duckbrain.core.surveyor as V

    images = correct_all(project, tmp_path)
    for i in images:
        Path(i.unwarped).unlink()
    monkeypatch.setattr(V, "_fmriprep_status", lambda *a, **k: Status.COMPLETE)
    assert V._gnc_coverage(project, "01", "02") == (5, 5)
    project["fmriprep"] = {"subject_fit": True}
    assert V._gnc_coverage(project, "01", "02") == (0, 5)
    monkeypatch.setattr(V, "_fmriprep_fit_status", lambda *a: Status.COMPLETE)
    assert V._gnc_coverage(project, "01", "02") == (5, 5)


def test_the_fit_reads_the_unwarped_tree_without_the_patch(project, tmp_path, monkeypatch):
    fmriprep_ready(project, monkeypatch, tmp_path)
    project["fmriprep"] = {"subject_fit": True}
    with pytest.raises(PipelineError, match="5 of 5 image"):
        launch(project, "fmriprep_fit")
    correct_all(project, tmp_path)
    text = launch(project, "fmriprep_fit")
    assert f"{G.gnc_bids_input_dir(project)} {project['paths']['derivatives_dir']}/fmriprep" in text
    assert "FMRIPREP_GNC_MAP" not in text and "sha256sum" not in text
