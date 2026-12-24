"""The made-up projects behind ``scripts/dev.sh``.

What matters is that each scenario still opens (they are written against the
config and pipeline code, and would rot unseen otherwise) and that a dev session
cannot reach the cluster or delete somebody's folder.
"""

import importlib.util
import os
import subprocess
import sys

import pytest
import streamlit as st
from streamlit.testing.v1 import AppTest

from conftest import REPO_ROOT, page_path

_spec = importlib.util.spec_from_file_location("dev_demo", REPO_ROOT / "scripts/dev_demo.py")
dev_demo = importlib.util.module_from_spec(_spec)
sys.modules["dev_demo"] = dev_demo  # its dataclass looks its own module up
_spec.loader.exec_module(dev_demo)


def _enter(monkeypatch, root, name):
    st.cache_data.clear()  # another test's partitions are not this cluster's
    for key, value in dev_demo.environment(root, name).items():
        monkeypatch.setenv(key, value)
    monkeypatch.setenv("PATH", f"{root / 'bin'}{os.pathsep}{os.environ['PATH']}")


@pytest.mark.parametrize("name", list(dev_demo.SCENARIOS))
def test_every_scenario_opens(name, tmp_path, monkeypatch):
    root = tmp_path / "dev"
    dev_demo.build(root, name)
    _enter(monkeypatch, root, name)
    page = "0a_Pipeline" if dev_demo.has_project(root, name) else "1_Project_Setup"
    at = AppTest.from_file(page_path(f"src/duckbrain/gui/views/{page}.py"))
    at.run(timeout=60)
    assert not at.exception


def test_problems_marks_a_box_for_each_kind_of_warning(tmp_path, monkeypatch):
    root = tmp_path / "dev"
    dev_demo.build(root, "problems")
    _enter(monkeypatch, root, "problems")
    shown = {}
    for step in ("bids", "fmriprep", "shared"):
        at = AppTest.from_file(page_path("src/duckbrain/gui/views/0a_Pipeline.py"))
        at.session_state["_map_selected"] = step
        shown[step] = " ".join(w.value for w in at.run(timeout=60).warning)
    assert "use_sessions" in shown["bids"]
    assert "not in the containers folder" in shown["fmriprep"]
    assert "not a partition" in shown["shared"] and "license" in shown["shared"]


@pytest.mark.parametrize("command", ["sbatch", "scancel", "singularity", "apptainer"])
def test_nothing_can_be_run_from_a_dev_session(command, tmp_path):
    root = tmp_path / "dev"
    dev_demo.build(root, "new-user")
    result = subprocess.run([str(root / "bin" / command)], capture_output=True, text=True)
    assert result.returncode != 0
    assert "runs nothing" in result.stderr


def test_a_job_submitted_in_a_dev_session_only_joins_the_made_up_queue(tmp_path, monkeypatch):
    from duckbrain.config import load_config
    from duckbrain.core.pipeline import advance_one, survey_live

    root = tmp_path / "dev"
    dev_demo.build(root, "ready")
    _enter(monkeypatch, root, "ready")
    config = load_config(project_dir=str(root / "projects/ready"))
    job = advance_one(config, "fmriprep", "03")
    assert job in (root / "queue/ready.txt").read_text()
    board = survey_live(config).set_index("subject")
    assert board["fmriprep_job"].to_dict() == {
        "01": "", "02": "failed", "03": "queued", "04": "", "05": "", "06": ""
    }  # fmt: skip
    assert board["mriqc_job"]["04"] == "running"


def test_a_folder_it_did_not_make_is_left_alone(tmp_path):
    (tmp_path / "projects/ready").mkdir(parents=True)
    with pytest.raises(SystemExit, match="something else"):
        dev_demo.build(tmp_path, "ready")
    assert (tmp_path / "projects/ready").exists()


def test_keep_leaves_the_last_session_s_changes(tmp_path):
    root = tmp_path / "dev"
    dev_demo.build(root, "external")
    mark = root / "projects/external/mark"
    mark.touch()
    dev_demo.build(root, "external", keep=True)
    assert mark.exists()
    dev_demo.build(root, "external")
    assert not mark.exists()
