"""The pipeline map draws what the jobs wait for, and nothing that isn't so."""

import pytest

from duckbrain.gui.pipeline_map import locations, map_data
from duckbrain.gui.tally import Tally

PATHS = {"bids_dir": "/p", "sourcedata_dir": "/p/sourcedata", "derivatives_dir": "/p/derivatives"}


def _edges(**config):
    data = map_data({"paths": PATHS, **config}, "fmriprep", {})
    return {tuple(edge) for edge in data["edges"]}


def _reads(stage, **config):
    return [f.path for f in locations({"paths": PATHS, **config})[stage][0]]


def test_the_scans_reach_fmriprep_directly_beside_an_external_recon():
    edges = _edges(freesurfer={"use_external": True})
    assert {("bids", "fmriprep"), ("freesurfer", "fmriprep")} <= edges


def test_an_fmriprep_in_two_passes_is_one_box_with_the_same_lines():
    on = {"fmriprep": {"subject_fit": True}, "freesurfer": {"use_external": True}}
    assert _edges(**on) == _edges(freesurfer={"use_external": True})
    steps = {s["key"]: s for s in map_data({"paths": PATHS, **on}, "fmriprep", {})["steps"]}
    assert "2 passes" in steps["fmriprep"]["version"] and "fmriprep_fit" not in steps


def test_optional_steps_join_in_order():
    edges = _edges(nordic={"use_nordic": True}, gnc={"use_gnc": True})
    assert {("bids", "nordic"), ("nordic", "gnc"), ("gnc", "fmriprep")} <= edges


@pytest.mark.parametrize("tool", ["mriqc", "qsiprep"])
def test_a_tool_left_out_has_no_lines(tool):
    assert (tool, "review") in _edges()
    assert not any(tool in edge for edge in _edges(**{tool: {f"use_{tool}": False}}))


def test_an_existing_bids_dataset_has_nothing_before_it():
    data = map_data({"paths": PATHS, "project": {"external_bids": True}}, "fmriprep", {})
    assert not {"ingested", "converted"} & {step["key"] for step in data["steps"]}
    assert not {"ingested", "converted"} & {end for edge in data["edges"] for end in edge}


def test_fmriprep_is_shown_reading_what_its_job_reads():
    """Against the builder's own answer, so a change there fails here."""
    from duckbrain.core.pipeline import _fmriprep_input

    assert _reads("fmriprep") == [_fmriprep_input({"paths": PATHS}, "01", "")[0]]


def test_what_a_step_reads_follows_the_optional_steps():
    nordic, gnc = {"use_nordic": True}, {"use_gnc": True, "unwarped_dir": "/scratch"}
    assert _reads("fmriprep", nordic=nordic) == ["/p/derivatives/nordic/bids_format"]
    assert _reads("gnc", nordic=nordic, gnc=gnc) == ["/p/derivatives/nordic"]
    assert _reads("fmriprep", nordic=nordic, gnc=gnc) == ["/scratch/gnc-nordic/bids_format"]
    assert _reads("mriqc", nordic=nordic, gnc=gnc) == ["/p"], "MRIQC grades the raw scans"


def test_the_review_reads_only_what_the_project_makes():
    assert _reads("review", mriqc={"use_mriqc": False}) == [
        "/p/derivatives/fmriprep",
        "/p/derivatives/qsiprep",
    ]


def test_the_jobs_under_a_box_fit_and_say_when_one_failed():
    """Both passes of fMRIPrep are one box, so their jobs are added up."""
    config = {"paths": PATHS, "fmriprep": {"subject_fit": True}}
    tallies = {
        "fmriprep_fit": Tally(done=1, running=1),
        "fmriprep": Tally(done=4, missing=2, running=2, queued=3, failed=1),
        "mriqc": Tally(done=8, running=2),
    }
    steps = {s["key"]: s for s in map_data(config, "", {}, tallies)["steps"]}
    assert steps["fmriprep"]["counts"] == "4 done, 2 missing"
    assert steps["fmriprep"]["jobs"] == "6 active, 1 failed"
    assert steps["fmriprep"]["inFull"] == "4 done, 2 missing, 2 running, 3 queued, 1 failed"
    assert steps["fmriprep"]["failed"] and not steps["mriqc"]["failed"]
    assert steps["qsiprep"]["counts"] == "n/a"
    assert (steps["mriqc"]["jobs"], steps["qsiprep"]["jobs"]) == ("2 running", "")


def test_processed_t1ws_are_drawn_between_the_dataset_and_the_surfaces():
    raw = {"freesurfer": {"use_external": True}}
    assert ("bids", "freesurfer") in _edges(**raw)
    assert "t1w" not in {s["key"] for s in map_data({"paths": PATHS, **raw}, "", {})["steps"]}
    copies = {"freesurfer": {"use_external": True, "t1w_dir": "denoised"}}
    edges = _edges(**copies)
    assert {("bids", "t1w"), ("t1w", "freesurfer"), ("freesurfer", "fmriprep")} <= edges
    assert ("bids", "freesurfer") not in edges
    assert _reads("freesurfer", **copies) == ["/p/derivatives/denoised", "/p"]
    off = {"freesurfer": {"use_external": False, "t1w_dir": "denoised"}}
    assert not any("t1w" in edge for edge in _edges(**off))


# ---- a project's own steps ----


def _own(**step):
    return {"script": "code/s.sh", "outputs": "mine/sub-{subject}/x", **step}


def _boxes(**config):
    data = map_data({"paths": PATHS, **config}, "", {})
    return {s["key"]: (s["col"], s["row"]) for s in data["steps"]}, data["rows"]


def test_a_step_before_the_surfaces_takes_the_place_of_the_images_it_makes():
    config = {
        "freesurfer": {"use_external": True, "t1w_dir": "mine"},
        "steps": {"clean": _own(before="freesurfer")},
    }
    boxes, _ = _boxes(**config)
    assert boxes["clean"] == (3, 2) and "t1w" not in boxes
    edges = _edges(**config)
    assert {("bids", "clean"), ("clean", "freesurfer")} <= edges
    assert ("bids", "freesurfer") not in edges, "it would run behind the step"
    assert _reads("freesurfer", **config) == ["/p/derivatives/mine", "/p"]


def test_yado_takes_the_place_of_the_images_it_makes():
    on = {"freesurfer": {"use_external": True}, "yado": {"use_yado": True}}
    boxes, _ = _boxes(**on)
    assert boxes["yado"] == (3, 2) and "t1w" not in boxes
    edges = _edges(**on)
    assert {("bids", "yado"), ("yado", "freesurfer")} <= edges
    assert ("bids", "freesurfer") not in edges
    assert _reads("freesurfer", **on) == ["/p/derivatives/yado", "/p"]
    both, _ = _boxes(**on, steps={"clean": _own(before="freesurfer")})
    assert len(set(both.values())) == len(both), "a step of the project's own goes elsewhere"


def test_every_step_has_a_place_of_its_own_right_of_what_it_waits_for():
    steps = {
        f"s{i}": {**_own(after="fmriprep"), "outputs": f"o{i}/sub-{{subject}}/x"}
        for i in range(10, 16)
    }
    steps["first"] = {**_own(before="fmriprep"), "outputs": "first/sub-{subject}/x"}
    boxes, rows = _boxes(steps=steps)
    assert len(set(boxes.values())) == len(boxes)
    assert all(boxes[s][0] > boxes["fmriprep"][0] for s in steps if s != "first")
    assert boxes["bids"][0] < boxes["first"][0] < boxes["fmriprep"][0]
    assert rows > 4, "more than fit beside duckbrain's own go below"
    assert boxes["first"] == _boxes(steps=steps, nordic={"use_nordic": True})[0]["first"]


def test_a_step_that_reads_results_says_so():
    config = {
        "steps": {"glm": _own(after="fmriprep", inputs="derivatives/fmriprep/sub-{subject}/x")}
    }
    assert _reads("glm", **config) == ["/p/derivatives/fmriprep"]
