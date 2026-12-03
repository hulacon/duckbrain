"""Tests for duckbrain DICOM inspection module."""

import pytest

from duckbrain.core.dicom_inspect import (
    classify_series,
    detect_fieldmaps,
    extract_task_label,
    get_bold_series,
    list_series,
    parse_task_run,
    reproin_entities,
)


@pytest.fixture
def mock_dicom_session(tmp_path):
    """Create a mock DICOM session directory with various series."""
    session_dir = tmp_path / "session"
    session_dir.mkdir()

    series = [
        ("Series_01_AAhead_scout", 3),
        ("Series_02_ABCD_T1w_MPR_vNav", 176),
        ("Series_03_ABCD_T2w_SPC_vNav", 176),
        ("Series_04_se_epi_ap_encoding", 3),
        ("Series_05_se_epi_pa_encoding", 3),
        ("Series_06_cmrr_mbep2d_bold_task-encoding_run-1_SBRef", 1),
        ("Series_07_cmrr_mbep2d_bold_task-encoding_run-1", 300),
        ("Series_08_cmrr_mbep2d_bold_task-encoding_run-2_SBRef", 1),
        ("Series_09_cmrr_mbep2d_bold_task-encoding_run-2", 300),
        ("Series_10_cmrr_mbep2d_bold_task-rest", 200),
        ("Series_11_PhysioLog", 1),
        ("Series_12_se_epi_ap_retrieval", 3),
        ("Series_13_se_epi_pa_retrieval", 3),
        ("Series_14_cmrr_mbep2d_bold_task-retrieval_run-1", 250),
    ]

    for name, file_count in series:
        d = session_dir / name
        d.mkdir()
        for i in range(file_count):
            (d / f"file_{i:04d}.dcm").touch()

    return session_dir


def test_list_series(mock_dicom_session):
    series = list_series(mock_dicom_session)
    assert len(series) == 14
    assert series[0].series_number == 1
    assert series[0].description == "AAhead_scout"
    assert series[-1].series_number == 14


def test_classify_series(mock_dicom_session):
    series = list_series(mock_dicom_session)
    classify_series(series)

    classifications = {s.description: s.classification for s in series}
    assert classifications["AAhead_scout"] == "scout"
    assert classifications["ABCD_T1w_MPR_vNav"] == "anat"
    assert classifications["ABCD_T2w_SPC_vNav"] == "anat"
    assert classifications["se_epi_ap_encoding"] == "fmap"
    assert classifications["cmrr_mbep2d_bold_task-encoding_run-1"] == "func"
    assert classifications["cmrr_mbep2d_bold_task-encoding_run-1_SBRef"] == "sbref"
    assert classifications["PhysioLog"] == "physio"


@pytest.fixture
def descriptive_naming_session(tmp_path):
    """A session whose BOLD runs use study-specific names with no 'bold'/'task-'
    marker, but each has a matching _SBRef sibling (DIVATTEN-style)."""
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    series = [
        ("Series_1_AAHead_Scout_64ch-head-coil", 128),
        ("Series_5_mprage_p2_64ch", 176),
        ("Series_6_se_epi_2.5mm_ap", 1),
        ("Series_7_se_epi_2.5mm_pa", 1),
        ("Series_8_div_perFace_perTone_r1_SBRef", 1),
        ("Series_9_div_perFace_perTone_r1", 332),
        ("Series_10_single_retScene_r2_SBRef", 1),
        ("Series_11_single_retScene_r2", 332),
    ]
    for name, file_count in series:
        d = session_dir / name
        d.mkdir()
        for i in range(file_count):
            (d / f"file_{i:04d}.dcm").touch()
    return session_dir


def test_classify_recovers_func_via_sbref(descriptive_naming_session):
    series = classify_series(list_series(descriptive_naming_session))
    by_desc = {s.description: s.classification for s in series}

    # Runs with no 'bold'/'task-' marker but a matching _SBRef -> func
    assert by_desc["div_perFace_perTone_r1"] == "func"
    assert by_desc["single_retScene_r2"] == "func"
    # SBRefs, anat, fmap, scout unchanged
    assert by_desc["div_perFace_perTone_r1_SBRef"] == "sbref"
    assert by_desc["mprage_p2_64ch"] == "anat"
    assert by_desc["se_epi_2.5mm_ap"] == "fmap"
    assert by_desc["AAHead_Scout_64ch-head-coil"] == "scout"

    bolds = get_bold_series(series, min_volumes=20)
    assert {b.description for b in bolds} == {
        "div_perFace_perTone_r1",
        "single_retScene_r2",
    }


def test_classify_no_sbref_never_promotes_on_volume_count(tmp_path):
    """A high-volume series is not a functional run just because it is long.

    The rule this guards is that nothing is promoted to ``func`` from volume
    count alone, which would mislabel DWI and ASL. A diffusion series now
    classifies as ``dwi`` rather than ``unknown`` — duckbrain still cannot
    convert it, but naming it is what lets the plan say *why* it was dropped
    instead of reporting it as an unrecognised name the user could fix.
    """
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    for name, _n in [("Series_1_diff_mb3_98dir", 98), ("Series_2_mprage", 176)]:
        d = session_dir / name
        d.mkdir()
        (d / "f.dcm").touch()
    series = classify_series(list_series(session_dir))
    by_desc = {s.description: s.classification for s in series}
    assert by_desc["diff_mb3_98dir"] == "dwi"
    assert by_desc["mprage"] == "anat"


@pytest.fixture
def mmm_localizer_session(tmp_path):
    """MMM origin-study naming: functional *localizer* tasks (not scanner
    localizers) with SBRef + PhysioLog siblings, plus a real AAHead scout."""
    session_dir = tmp_path / "session"
    session_dir.mkdir()
    series = [
        ("Series_01_AAhead_scout", 3),
        ("Series_02_AAhead_scout_MPR_sag", 3),
        ("Series_05_se_epi_ap", 3),
        ("Series_07_localizer_prf_run1_SBRef", 1),
        ("Series_08_localizer_prf_run1", 300),
        ("Series_10_localizer_prf_run1_PhysioLog", 1),
        ("Series_35_localizer_tone_SBRef", 1),
        ("Series_36_localizer_tone", 200),
        ("Series_38_localizer_tone_PhysioLog", 1),
    ]
    for name, n in series:
        d = session_dir / name
        d.mkdir()
        for i in range(n):
            (d / f"f_{i:04d}.dcm").touch()
    return session_dir


def test_functional_localizer_not_scout(mmm_localizer_session):
    series = classify_series(list_series(mmm_localizer_session))
    by_desc = {s.description: s.classification for s in series}

    # Functional localizer runs -> func (rescued by SBRef pairing), not scout
    assert by_desc["localizer_prf_run1"] == "func"
    assert by_desc["localizer_tone"] == "func"
    # Their SBRef / PhysioLog siblings keep their definitive class, not scout
    assert by_desc["localizer_prf_run1_SBRef"] == "sbref"
    assert by_desc["localizer_prf_run1_PhysioLog"] == "physio"
    # The *actual* scanner scout is still scout
    assert by_desc["AAhead_scout"] == "scout"
    assert by_desc["AAhead_scout_MPR_sag"] == "scout"
    assert by_desc["se_epi_ap"] == "fmap"

    bolds = get_bold_series(series, min_volumes=20)
    assert {b.description for b in bolds} == {"localizer_prf_run1", "localizer_tone"}


def test_standalone_localizer_and_scout_are_scout(tmp_path):
    session_dir = tmp_path / "s"
    session_dir.mkdir()
    for name in ["Series_1_localizer", "Series_2_scout", "Series_3_AAHead_Scout_64ch"]:
        (session_dir / name).mkdir()
        (session_dir / name / "f.dcm").touch()
    series = classify_series(list_series(session_dir))
    assert all(s.classification == "scout" for s in series), {
        s.description: s.classification for s in series
    }


def test_detect_fieldmaps(mock_dicom_session):
    series = list_series(mock_dicom_session)
    classify_series(series)
    fmaps = detect_fieldmaps(series)

    assert fmaps.strategy == "series_description"
    assert "encoding" in fmaps.groups
    assert "retrieval" in fmaps.groups
    assert fmaps.groups["encoding"]["ap"] == 4
    assert fmaps.groups["encoding"]["pa"] == 5
    assert fmaps.groups["retrieval"]["ap"] == 12
    assert fmaps.groups["retrieval"]["pa"] == 13


def _fmap_series(pairs):
    """Build classified fmap SeriesInfo from (series_number, description) tuples."""
    from duckbrain.core.dicom_inspect import SeriesInfo

    out = []
    for num, desc in pairs:
        s = SeriesInfo(series_number=num, description=desc, path=None, file_count=3)
        s.classification = "fmap"
        out.append(s)
    return out


def test_detect_fieldmaps_single_unnamed_pair_unchanged():
    """A lone unnamed AP/PA pair keeps the historical empty-name group and adds
    no distinguishing entity."""
    series = _fmap_series([(6, "se_epi_ap"), (7, "se_epi_pa")])
    fmaps = detect_fieldmaps(series)
    assert list(fmaps.groups) == [""]
    assert fmaps.groups[""] == {"ap": 6, "pa": 7}
    assert fmaps.group_entities == {}
    assert not any("Duplicate" in w for w in fmaps.warnings)


def test_detect_fieldmaps_multiple_unnamed_pairs_split_by_order():
    """Two reacquired plain AP/PA pairs become two run-numbered groups instead of
    collapsing into one 'Duplicate AP' warning."""
    series = _fmap_series(
        [(6, "se_epi_ap"), (7, "se_epi_pa"), (20, "se_epi_ap"), (21, "se_epi_pa")]
    )
    fmaps = detect_fieldmaps(series)
    assert fmaps.groups == {"1": {"ap": 6, "pa": 7}, "2": {"ap": 20, "pa": 21}}
    assert fmaps.group_entities == {"1": "run-1", "2": "run-2"}
    assert not any("Duplicate" in w for w in fmaps.warnings)


def test_detect_fieldmaps_named_pairs_get_acq_entities():
    """Two named pairs each get an acq- entity so their dir-AP files stay distinct."""
    series = _fmap_series(
        [
            (4, "se_epi_ap_encoding"),
            (5, "se_epi_pa_encoding"),
            (12, "se_epi_ap_retrieval"),
            (13, "se_epi_pa_retrieval"),
        ]
    )
    fmaps = detect_fieldmaps(series)
    assert fmaps.group_entities == {"encoding": "acq-encoding", "retrieval": "acq-retrieval"}


def test_detect_fieldmaps_reacquired_named_pair_is_kept():
    """A named group reshot mid-session yields one pair per acquisition.

    Modeled on MMM_005_sess19 in /projects/lcni/dcm/hulacon/mmmdata, which shoots
    se_epi_*_encoding three times and retrieval once. This used to warn
    "Duplicate AP in group 'encoding'" and keep only the last pair — two thirds
    of the fieldmaps were silently discarded.
    """
    series = _fmap_series(
        [
            (5, "se_epi_ap_encoding"),
            (7, "se_epi_pa_encoding"),
            (21, "se_epi_ap_encoding"),
            (23, "se_epi_pa_encoding"),
            (33, "se_epi_ap_encoding"),
            (35, "se_epi_pa_encoding"),
            (45, "se_epi_ap_retrieval"),
            (47, "se_epi_pa_retrieval"),
        ]
    )
    fmaps = detect_fieldmaps(series)
    assert fmaps.groups == {
        "encoding": {"ap": 5, "pa": 7},
        "encoding-2": {"ap": 21, "pa": 23},
        "encoding-3": {"ap": 33, "pa": 35},
        "retrieval": {"ap": 45, "pa": 47},
    }
    assert fmaps.group_entities == {
        "encoding": "acq-encoding_run-1",
        "encoding-2": "acq-encoding_run-2",
        "encoding-3": "acq-encoding_run-3",
        "retrieval": "acq-retrieval",
    }
    assert not any("Duplicate" in w for w in fmaps.warnings)


def test_detect_fieldmaps_aborted_ap_leaves_an_incomplete_group():
    """A repeated opening AP (an aborted scan) is reported, not folded away.

    Modeled on MMM_003_sess18: se_epi_ap, se_epi_ap, se_epi_pa, then a later pair.
    """
    series = _fmap_series(
        [
            (5, "se_epi_ap"),
            (6, "se_epi_ap"),
            (7, "se_epi_pa"),
            (12, "se_epi_ap"),
            (14, "se_epi_pa"),
        ]
    )
    fmaps = detect_fieldmaps(series)
    assert fmaps.groups == {"1": {"ap": 5}, "2": {"ap": 6, "pa": 7}, "3": {"ap": 12, "pa": 14}}
    assert any("missing PA" in w for w in fmaps.warnings)


# ---- ReproIn console naming convention -------------------------------------


def _named(descriptions):
    """Classified SeriesInfo for a list of descriptions, numbered in order."""
    from duckbrain.core.dicom_inspect import SeriesInfo

    series = [
        SeriesInfo(series_number=i, description=d, path=None, file_count=200)
        for i, d in enumerate(descriptions, start=1)
    ]
    classify_series(series)
    return series


def test_reproin_entities_parses_the_full_spec():
    assert reproin_entities("func-bold_ses-pre_task-rest_acq-1mm_run-01_dir-AP") == {
        "seqtype": "func",
        "suffix": "bold",
        "ses": "pre",
        "task": "rest",
        "acq": "1mm",
        "run": "01",
        "dir": "AP",
    }


def test_reproin_custom_suffix_is_dropped():
    """Everything after __ is console-only free text, never BIDS."""
    assert reproin_entities("func-bold_task-nback__whatever_note")["task"] == "nback"


def test_reproin_requires_more_than_a_seqtype_word():
    """A legacy name that merely opens with a seqtype word is not ReproIn.

    Without this guard, `func_run1` would be read as a ReproIn name and bypass
    the heuristics that actually understand it.
    """
    assert reproin_entities("func_run1") == {}
    assert reproin_entities("anat_scan") == {}
    assert reproin_entities("se_epi_ap") == {}


def test_reproin_seqtype_drives_classification():
    """The seqtype states the datatype; _SBRef still wins, as Siemens appends it."""
    series = _named(
        [
            "anat-T1w",
            "func-bold_task-faces_run-01",
            "func-bold_task-faces_run-01_SBRef",
            "fmap-epi_dir-AP",
            "dwi-dwi_dir-AP",
        ]
    )
    assert [s.classification for s in series] == ["anat", "func", "sbref", "fmap", "dwi"]


def test_reproin_explicit_runs_survive_direction_grouped_acquisition():
    """All APs then all PAs — the order the acquisition heuristic cannot read.

    Pairing by acquisition order would give {ap,ap} and {pa,pa}; the console's
    explicit run- says which AP goes with which PA.
    """
    series = _named(
        [
            "fmap-epi_dir-AP_run-1",
            "fmap-epi_dir-AP_run-2",
            "fmap-epi_dir-PA_run-1",
            "fmap-epi_dir-PA_run-2",
        ]
    )
    fmaps = detect_fieldmaps(series)
    assert fmaps.groups == {"1": {"ap": 1, "pa": 3}, "2": {"ap": 2, "pa": 4}}
    assert fmaps.group_entities == {"1": "run-1", "2": "run-2"}
    assert fmaps.warnings == []


def test_reproin_acq_label_is_the_fieldmap_group():
    series = _named(
        [
            "fmap-epi_acq-encoding_dir-AP",
            "fmap-epi_acq-encoding_dir-PA",
            "fmap-epi_acq-retrieval_dir-AP",
            "fmap-epi_acq-retrieval_dir-PA",
        ]
    )
    fmaps = detect_fieldmaps(series)
    assert fmaps.groups == {
        "encoding": {"ap": 1, "pa": 2},
        "retrieval": {"ap": 3, "pa": 4},
    }
    assert fmaps.group_entities == {"encoding": "acq-encoding", "retrieval": "acq-retrieval"}


def test_reproin_single_pair_keeps_the_bare_dir_entity():
    """One ReproIn pair converts as dir-AP/dir-PA, same as any other lone pair."""
    fmaps = detect_fieldmaps(_named(["fmap-epi_dir-AP", "fmap-epi_dir-PA"]))
    assert list(fmaps.groups) == [""]
    assert fmaps.group_entities == {}


def test_reproin_run_is_read_when_other_entities_follow_it():
    """run- sits mid-name in ReproIn, so the trailing-token heuristic misses it."""
    assert parse_task_run("func-bold_ses-pre_task-rest_acq-1mm_run-01_dir-AP") == ("rest", 1)
    assert parse_task_run("func-bold_task-faces_run-02") == ("faces", 2)
    assert parse_task_run("func-bold_task-nback") == ("nback", None)


def test_detect_fieldmaps_none(tmp_path):
    session_dir = tmp_path / "no_fmaps"
    session_dir.mkdir()
    (session_dir / "Series_01_T1w").mkdir()
    (session_dir / "Series_01_T1w" / "file.dcm").touch()

    series = list_series(session_dir)
    classify_series(series)
    fmaps = detect_fieldmaps(series)
    assert fmaps.strategy == "none"


def test_extract_task_label():
    assert extract_task_label("cmrr_mbep2d_bold_task-encoding_run-1") == "encoding"
    assert extract_task_label("task_rest_bold") == "rest"
    assert extract_task_label("cmrr_mbep2d_bold_task-retrieval_run-2") == "retrieval"


def test_get_bold_series(mock_dicom_session):
    series = list_series(mock_dicom_session)
    classify_series(series)
    bolds = get_bold_series(series, min_volumes=20)

    # Should exclude SBRef, PhysioLog, scout, and low-volume series
    # Includes: encoding run-1 (300), encoding run-2 (300), rest (200), retrieval run-1 (250)
    assert len(bolds) == 4

    # Higher threshold excludes rest (200 < 250)
    bolds_high = get_bold_series(series, min_volumes=250)
    assert len(bolds_high) == 3  # encoding run-1, encoding run-2, retrieval run-1


# ---- audit 261202 F-48.2 ----


def test_a_non_numeric_reproin_run_is_paired_by_order_not_a_crash():
    """The entity pattern admits letters, and int("01a") ended detection."""
    series = _named(["fmap-epi_dir-AP_run-01a", "fmap-epi_dir-PA_run-01a"])
    fmaps = detect_fieldmaps(series)
    assert fmaps.groups == {"": {"ap": 1, "pa": 2}}
    assert any("run-01a" in w and "not a number" in w for w in fmaps.warnings)


def test_an_unnamed_pair_and_a_group_named_like_its_key_both_survive():
    """Unnamed pairs are keyed by run label ("1"), and ReproIn acq-1 names a
    group "1"; the later silently replaced the earlier."""
    series = _named(
        [
            "fmap-epi_dir-AP_run-1",
            "fmap-epi_dir-PA_run-1",
            "fmap-epi_dir-AP_run-2",
            "fmap-epi_dir-PA_run-2",
            "fmap-epi_acq-1_dir-AP",
            "fmap-epi_acq-1_dir-PA",
        ]
    )
    fmaps = detect_fieldmaps(series)
    assert sorted(fmaps.groups.values(), key=lambda d: d["ap"]) == [
        {"ap": 1, "pa": 2},
        {"ap": 3, "pa": 4},
        {"ap": 5, "pa": 6},
    ]
