"""The pipeline map draws what the jobs wait for, and nothing that isn't so."""

import pytest

from duckbrain.gui.pipeline_map import map_data


def _edges(**config):
    return {tuple(edge) for edge in map_data(config, "fmriprep", {})["edges"]}


def test_the_scans_reach_fmriprep_directly_beside_an_external_recon():
    edges = _edges(freesurfer={"use_external": True})
    assert {("converted", "fmriprep"), ("freesurfer", "fmriprep")} <= edges


def test_a_subject_fit_takes_over_what_fmriprep_waited_for():
    edges = _edges(fmriprep={"subject_fit": True}, freesurfer={"use_external": True})
    assert {("converted", "fmriprep_fit"), ("freesurfer", "fmriprep_fit")} <= edges
    assert {a for a, b in edges if b == "fmriprep"} == {"fmriprep_fit"}


def test_optional_steps_join_in_order():
    edges = _edges(nordic={"use_nordic": True}, gnc={"use_gnc": True})
    assert {("converted", "nordic"), ("nordic", "gnc"), ("gnc", "fmriprep")} <= edges


@pytest.mark.parametrize("tool", ["mriqc", "qsiprep"])
def test_a_tool_left_out_has_no_lines(tool):
    assert (tool, "review") in _edges()
    assert not any(tool in edge for edge in _edges(**{tool: {f"use_{tool}": False}}))
