"""Settings filed under pipeline steps: nothing listed twice, nothing lost on a save."""

import tomllib

import pytest

from duckbrain.config import load_config, project_config_path, scaffold_project
from duckbrain.gui.pipeline_map import STEPS
from duckbrain.gui.step_settings import (
    FIELDS,
    current,
    save_changes,
    stored,
    versions_found,
)


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.setenv("DUCKBRAIN_USER_CONFIG", str(tmp_path / "none.toml"))
    path = tmp_path / "proj"
    scaffold_project(path)
    return path


def _saved(project):
    return tomllib.loads(project_config_path(project).read_text())


def test_every_step_has_settings_and_no_setting_has_two_homes():
    # The processed T1ws are a setting of FreeSurfer's, drawn where they are read.
    assert set(FIELDS) == set(STEPS) - {"t1w"}
    keys = [f.key for fields in FIELDS.values() for f in fields]
    assert len(keys) == len(set(keys))


@pytest.mark.parametrize("field", [f for fs in FIELDS.values() for f in fs])
def test_a_value_survives_being_shown_and_saved(field, project):
    """Saving what a widget shows must leave what it shows unchanged."""
    shown = current(load_config(project_dir=project), field)
    value = stored(field, shown)
    if value is not None:
        save_changes(str(project), {field.key: value})
        assert current(load_config(project_dir=project), field) == shown


def test_a_save_touches_only_what_changed(project):
    """One stage's memory sits two tables deep, beside other stages' tuning."""
    path = project_config_path(project)
    path.write_text(
        '[slurm]\naccount = "lab"\n[slurm.overrides.fmriprep]\ntime = "72:00:00"\n'
        '[slurm.overrides.mriqc]\ncpus = "2"  # small nodes\n[task_mapping]\nrest = "rest"\n'
    )
    save_changes(str(project), {("slurm", "overrides", "mriqc", "memory"): "64G"})
    saved = _saved(project)
    assert saved["slurm"]["overrides"] == {
        "fmriprep": {"time": "72:00:00"},
        "mriqc": {"cpus": "2", "memory": "64G"},
    }
    assert saved["slurm"]["account"] == "lab" and saved["task_mapping"] == {"rest": "rest"}
    assert "# small nodes" in path.read_text()


def test_clearing_a_setting_takes_it_out(project):
    save_changes(str(project), {("fmriprep", "extra_flags"): "--dummy-scans 2"})
    save_changes(str(project), {("fmriprep", "extra_flags"): None})
    assert "extra_flags" not in _saved(project)["fmriprep"]


def test_versions_come_from_the_images_newest_first(tmp_path):
    for name in ("fmriprep-25.2.5.sif", "fmriprep-26.0.0rc1.sif", "fmriprep-26.0.0.sif"):
        (tmp_path / name).touch()
    for name in ("fmriprep_9.1.0.simg", "mriqc-24.0.2.sif", "fmriprep.sif", "license.txt"):
        (tmp_path / name).touch()
    config = {"paths": {"containers_dir": str(tmp_path)}}
    assert versions_found(config, "fmriprep") == ["26.0.0", "26.0.0rc1", "25.2.5", "9.1.0"]
