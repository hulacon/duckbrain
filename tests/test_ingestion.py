"""Tests for duckbrain ingestion module."""

from pathlib import Path

import pytest

from duckbrain.core.ingestion import (
    BidsMapping,
    SessionInfo,
    auto_number_sessions,
    discover_sessions,
    ingest_session,
    list_ingested_sessions,
)


@pytest.fixture
def mock_dcm_source(tmp_path):
    """Create a mock LCNI DICOM source directory."""
    dcm_dir = tmp_path / "dcm"
    dcm_dir.mkdir()

    # Create session folders
    for name in [
        "MMM_003_sess05_20250301_120000",
        "MMM_003_sess06_20250315_140000",
        "MMM_004_sess01_20250320_100000",
    ]:
        sess_dir = dcm_dir / name
        sess_dir.mkdir()
        # Create some Series directories
        for i in range(1, 6):
            series_dir = sess_dir / f"Series_{i:02d}_description_{i}"
            series_dir.mkdir()
            # Add a dummy file
            (series_dir / f"file_{i}.dcm").touch()

    return dcm_dir


@pytest.fixture
def mock_sourcedata(tmp_path):
    """Create a mock sourcedata directory."""
    sd = tmp_path / "sourcedata"
    sd.mkdir()
    return sd


def test_discover_sessions(mock_dcm_source):
    sessions = discover_sessions(mock_dcm_source)
    assert len(sessions) == 3
    assert sessions[0].parsed_subject == "003"
    assert sessions[0].parsed_session == "sess05"
    assert sessions[0].date == "20250301"
    assert sessions[0].series_count == 5


def test_discover_sessions_no_session_label(tmp_path):
    """DIVATTEN-style folders (PROJECT_SUBID_DATE_TIME, no session label) parse
    to a clean BIDS subject id with the project prefix dropped."""
    dcm_dir = tmp_path / "dcm"
    dcm_dir.mkdir()
    for name in ["DIVATTEN_001_20220408_100353", "DIVATTEN_017_20221104_142112"]:
        (dcm_dir / name).mkdir()
        (dcm_dir / name / "Series_01_mprage").mkdir()
        (dcm_dir / name / "Series_01_mprage" / "f.dcm").touch()

    sessions = discover_sessions(dcm_dir)
    subs = {s.folder_name: (s.parsed_subject, s.parsed_session) for s in sessions}
    assert subs["DIVATTEN_001_20220408_100353"] == ("001", "")
    assert subs["DIVATTEN_017_20221104_142112"] == ("017", "")
    # No underscores/invalid chars leak into the BIDS subject label
    assert all("_" not in s.parsed_subject for s in sessions)


def test_auto_number_no_session_label(tmp_path):
    """DIVATTEN: one session per subject -> 'auto' omits the ses- entity."""
    dcm_dir = tmp_path / "dcm"
    dcm_dir.mkdir()
    for name in ["DIVATTEN_001_20220408_100353", "DIVATTEN_002_20220425_100250"]:
        (dcm_dir / name).mkdir()
    sessions = discover_sessions(dcm_dir)
    mappings = auto_number_sessions(sessions)  # default "auto"
    assert {m.bids_subject for m in mappings} == {"001", "002"}
    assert all(m.bids_session == "" for m in mappings)  # single-session -> no ses-
    # Forcing sessions on still numbers them
    forced = auto_number_sessions(sessions, use_sessions=True)
    assert all(m.bids_session == "01" for m in forced)


def test_discover_sessions_gs_session_style(tmp_path):
    """mmmdata/LCNI 'G##_S##' folders: S## is recognized as the session and the
    paired G## token as the subject (the parser previously needed a 'ses' prefix)."""
    dcm_dir = tmp_path / "dcm"
    dcm_dir.mkdir()
    for name in ["MMM_G01_S01_20250301_120000", "MMM_G01_S02_20250315_140000"]:
        (dcm_dir / name).mkdir()
        (dcm_dir / name / "Series_01_mprage").mkdir()

    sessions = discover_sessions(dcm_dir)
    parsed = {s.folder_name: (s.parsed_subject, s.parsed_session) for s in sessions}
    assert parsed["MMM_G01_S01_20250301_120000"] == ("G01", "S01")
    assert parsed["MMM_G01_S02_20250315_140000"] == ("G01", "S02")


def test_bare_s_token_not_treated_as_session(tmp_path):
    """A bare 'S01'/'s01' subject id (no paired G## token) must NOT be read as a
    session — it stays the subject, matching the 'ses'-prefix safeguard."""
    dcm_dir = tmp_path / "dcm"
    dcm_dir.mkdir()
    (dcm_dir / "STUDY_S01_20250301_120000").mkdir()
    sessions = discover_sessions(dcm_dir)
    assert len(sessions) == 1
    assert sessions[0].parsed_subject == "S01"
    assert sessions[0].parsed_session == ""


def test_qualified_session_token_does_not_become_the_subject(tmp_path):
    """A session label with a qualifier after the number is still a session.

    Real folders in /projects/lcni/dcm/hulacon/mmmdata carry a condition tag
    ('sess04CR') or a rescan decimal ('sess3.2'). Neither matched the session
    pattern, so each was adopted as the *subject*: MMM03 and MMM_15 disappeared
    and their sessions became phantom subjects named after the label.
    """
    dcm_dir = tmp_path / "dcm"
    dcm_dir.mkdir()
    for name in [
        "MMM03_sess04CR_20241107_121725",
        "MMM04_Sess06CR_20241108_140007",
        "MMM_15_sess3.2_20250317_141709",
    ]:
        (dcm_dir / name).mkdir()

    parsed = {
        s.folder_name: (s.parsed_subject, s.parsed_session) for s in discover_sessions(dcm_dir)
    }
    assert parsed["MMM03_sess04CR_20241107_121725"] == ("MMM03", "sess04CR")
    assert parsed["MMM04_Sess06CR_20241108_140007"] == ("MMM04", "Sess06CR")
    assert parsed["MMM_15_sess3.2_20250317_141709"] == ("15", "sess32")


def test_unreadable_session_folder_is_kept_with_a_note(tmp_path):
    """A session folder the user cannot list stays in the table, annotated.

    Shared LCNI exports hold other people's sessions with no group read bit
    (e.g. AttTime/Att01_...). Listing one raised PermissionError and took down
    the whole ingestion page; dropping it instead would hide a real subject.
    """
    import os

    dcm_dir = tmp_path / "dcm"
    dcm_dir.mkdir()
    locked = dcm_dir / "STUDY_001_20250301_120000"
    locked.mkdir()
    (locked / "Series_01_mprage").mkdir()
    os.chmod(locked, 0o000)
    try:
        sessions = discover_sessions(dcm_dir)
    finally:
        os.chmod(locked, 0o755)

    assert len(sessions) == 1
    assert sessions[0].parsed_subject == "001"
    assert sessions[0].series_count == 0
    assert "unreadable" in sessions[0].notes


def test_discover_sessions_descends_into_protocol_folders(tmp_path):
    """A source that groups sessions by protocol one level down is discovered.

    mmmdata's export has anat_session/, func_session_localizers/, … each holding
    that study's MMM_003_sessNN_<date> folders. discover_sessions previously
    found nothing at all there, because none of the grouping folder names parse
    as a session.
    """
    dcm_dir = tmp_path / "mmmdata"
    layout = {
        "anat_session": ["MMM_003_sess01_20240227_104031"],
        "func_session_localizers": ["MMM_003_sess02_20240311_132343"],
        "func_session_cued_recall": ["MMM_004_sess05_20240725_095503"],
    }
    for group, folders in layout.items():
        for name in folders:
            (dcm_dir / group / name / "Series_01_mprage").mkdir(parents=True)

    sessions = discover_sessions(dcm_dir)
    assert len(sessions) == 3
    found = {(s.parsed_subject, s.parsed_session, s.source_group) for s in sessions}
    assert found == {
        ("003", "sess01", "anat_session"),
        ("003", "sess02", "func_session_localizers"),
        ("004", "sess05", "func_session_cued_recall"),
    }


def test_flat_layout_does_not_descend(tmp_path):
    """Descent is a fallback, so a flat export never picks up a deeper level.

    The flat LCNI path is the working one; a source folder that happens to hold
    a stray nested tree must not start reporting its contents as sessions.
    """
    dcm_dir = tmp_path / "dcm"
    (dcm_dir / "DIVATTEN_001_20220408_100353" / "Series_01_mprage").mkdir(parents=True)
    (dcm_dir / "notes" / "DIVATTEN_999_20990101_000000").mkdir(parents=True)

    sessions = discover_sessions(dcm_dir)
    assert [s.folder_name for s in sessions] == ["DIVATTEN_001_20220408_100353"]
    assert sessions[0].source_group == ""


def test_duplicate_subject_session_labels_are_flagged(tmp_path):
    """Two folders claiming one sub/ses are noted, not silently merged.

    Real in mmmdata: subject 003 has a sess04 under two protocol folders, and
    subject 005 has sess19 twice within one. Ingestion is idempotent, so the
    second would resolve to the first rather than fail.
    """
    dcm_dir = tmp_path / "dcm"
    for name in [
        "MMM_003_sess04_20240718_100500",
        "MMM_003_sess04_20240813_122815",
        "MMM_004_sess05_20240725_095503",
    ]:
        (dcm_dir / name / "Series_01_mprage").mkdir(parents=True)

    by_folder = {s.folder_name: s for s in discover_sessions(dcm_dir)}
    assert "also claimed by" in by_folder["MMM_003_sess04_20240718_100500"].notes
    assert "MMM_003_sess04_20240813_122815" in by_folder["MMM_003_sess04_20240718_100500"].notes
    assert by_folder["MMM_004_sess05_20240725_095503"].notes == ""


def test_discover_sessions_excludes_phantom_and_test_folders(tmp_path):
    """Phantom/QA/test/demo and whitespace-containing folders are skipped by
    default; real subject folders are kept."""
    dcm_dir = tmp_path / "dcm"
    dcm_dir.mkdir()
    for name in [
        "DIVATTEN_001_20220408_100353",  # real subject -> kept
        "DIVATTEN_phantom_20220408_090000",  # phantom -> skipped
        "QA_daily_20220408_080000",  # QA -> skipped
        "test_scan_20220408_070000",  # test -> skipped
        "DEMO_20220408_060000",  # demo -> skipped
        "some scratch folder",  # whitespace -> skipped
    ]:
        (dcm_dir / name).mkdir()

    sessions = discover_sessions(dcm_dir)
    assert [s.folder_name for s in sessions] == ["DIVATTEN_001_20220408_100353"]

    # Opt-in returns the folders that still parse (whitespace/no-date ones drop out)
    all_folders = {s.folder_name for s in discover_sessions(dcm_dir, include_excluded=True)}
    assert "DIVATTEN_phantom_20220408_090000" in all_folders
    assert "DIVATTEN_001_20220408_100353" in all_folders


def test_marker_prefix_with_numeric_subject_is_kept(tmp_path):
    """A study that legitimately uses a marker word as its project prefix (e.g.
    'TEST_01') resolves to a numeric subject and is kept; only marker folders
    with a non-numeric identity ('TEST_phantom') are dropped."""
    dcm_dir = tmp_path / "dcm"
    dcm_dir.mkdir()
    (dcm_dir / "TEST_01_20250301_120000").mkdir()
    (dcm_dir / "TEST_phantom_20250301_130000").mkdir()
    sessions = discover_sessions(dcm_dir)
    assert [s.parsed_subject for s in sessions] == ["01"]


def test_substring_not_mistaken_for_excluded_token(tmp_path):
    """A project whose name merely contains an excluded word as a substring
    (e.g. 'Detest') is not filtered — only whole tokens match."""
    dcm_dir = tmp_path / "dcm"
    dcm_dir.mkdir()
    (dcm_dir / "Detest_001_20250301_120000").mkdir()
    sessions = discover_sessions(dcm_dir)
    assert len(sessions) == 1
    assert sessions[0].parsed_subject == "001"


def test_discover_sessions_sorted_by_date(mock_dcm_source):
    sessions = discover_sessions(mock_dcm_source)
    dates = [s.date for s in sessions]
    assert dates == sorted(dates)


def test_discover_sessions_empty_dir(tmp_path):
    empty = tmp_path / "empty"
    empty.mkdir()
    sessions = discover_sessions(empty)
    assert sessions == []


def test_discover_sessions_nonexistent_dir(tmp_path):
    with pytest.raises(FileNotFoundError):
        discover_sessions(tmp_path / "nonexistent")


def test_ingest_session_symlink(mock_dcm_source, mock_sourcedata):
    sessions = discover_sessions(mock_dcm_source)
    mapping = BidsMapping(
        folder_name=sessions[0].folder_name,
        bids_subject="03",
        bids_session="05",
    )

    target = ingest_session(sessions[0], mapping, mock_sourcedata, method="symlink")
    assert target.exists()
    assert target.is_symlink()
    assert target == mock_sourcedata / "sub-03" / "ses-05" / "dicom"


def test_ingest_session_copy(mock_dcm_source, mock_sourcedata):
    sessions = discover_sessions(mock_dcm_source)
    mapping = BidsMapping(
        folder_name=sessions[0].folder_name,
        bids_subject="03",
        bids_session="05",
    )

    target = ingest_session(sessions[0], mapping, mock_sourcedata, method="copy")
    assert target.exists()
    assert not target.is_symlink()
    assert target.is_dir()


def test_ingest_session_idempotent(mock_dcm_source, mock_sourcedata):
    sessions = discover_sessions(mock_dcm_source)
    mapping = BidsMapping(
        folder_name=sessions[0].folder_name,
        bids_subject="03",
        bids_session="05",
    )

    target1 = ingest_session(sessions[0], mapping, mock_sourcedata)
    target2 = ingest_session(sessions[0], mapping, mock_sourcedata)
    assert target1 == target2


def test_ingest_and_list_no_session(mock_dcm_source, mock_sourcedata):
    """Empty bids_session -> dicom/ directly under sub-XX (no ses- level), and
    list_ingested_sessions reports session=''."""
    sessions = discover_sessions(mock_dcm_source)
    mapping = BidsMapping(folder_name=sessions[0].folder_name, bids_subject="01", bids_session="")
    target = ingest_session(sessions[0], mapping, mock_sourcedata, method="symlink")
    assert target == mock_sourcedata / "sub-01" / "dicom"
    assert target.exists()

    listed = list_ingested_sessions(mock_sourcedata)
    assert len(listed) == 1
    assert listed[0]["subject"] == "01"
    assert listed[0]["session"] == ""
    assert listed[0]["has_dicom"] is True


def test_build_dcm_source_path():
    from duckbrain.core.ingestion import build_dcm_source_path

    # Preferred: a single explicit directory
    assert build_dcm_source_path({"dcm_source": {"dir": "/projects/lcni/dcm/g/PI/study"}}) == Path(
        "/projects/lcni/dcm/g/PI/study"
    )
    # Legacy base/group/project still composes
    assert build_dcm_source_path(
        {"dcm_source": {"base_dir": "/b", "group": "g", "project": "PI/study"}}
    ) == Path("/b/g/PI/study")
    # dir wins over legacy fields when both present
    assert build_dcm_source_path(
        {"dcm_source": {"dir": "/x", "group": "g", "project": "p"}}
    ) == Path("/x")
    # Neither -> clear error
    with pytest.raises(ValueError):
        build_dcm_source_path({"dcm_source": {}})


def test_build_dcm2bids_command_omits_session():
    from duckbrain.core.conversion import build_dcm2bids_command

    with_ses = build_dcm2bids_command("01", "02", "/d", "/b", "/c.json", "/img.sif")
    assert "-s" in with_ses and "02" in with_ses
    no_ses = build_dcm2bids_command("01", "", "/d", "/b", "/c.json", "/img.sif")
    assert "-s" not in no_ses


def test_build_dcm2bids_command_resolves_symlink_dicom(tmp_path):
    """The -d arg and its bind use the resolved DICOM target, not the symlink,
    so containerized dcm2bids reads the real directory regardless of Singularity
    symlink-following behavior."""
    from duckbrain.core.conversion import build_dcm2bids_command

    real = tmp_path / "export" / "SESSION"
    real.mkdir(parents=True)
    link = tmp_path / "sourcedata" / "sub-01" / "dicom"
    link.parent.mkdir(parents=True)
    link.symlink_to(real)

    cmd = build_dcm2bids_command("01", "", link, tmp_path / "bids", tmp_path / "c.json", "/img.sif")
    d_arg = cmd[cmd.index("-d") + 1]
    assert d_arg == str(real.resolve())
    # the bind source (before the ':') is the resolved real dir, not the symlink
    binds = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-B"]
    assert any(b.split(":")[0] == str(real.resolve()) for b in binds)
    assert not any(str(link) in b for b in binds)


def test_list_ingested_sessions(mock_sourcedata):
    # Create some ingested sessions
    for sub, ses in [("03", "05"), ("03", "06"), ("04", "01")]:
        d = mock_sourcedata / f"sub-{sub}" / f"ses-{ses}" / "dicom"
        d.mkdir(parents=True)

    result = list_ingested_sessions(mock_sourcedata)
    assert len(result) == 3
    assert result[0]["subject"] == "03"
    assert result[0]["session"] == "05"
    assert result[0]["has_dicom"] is True


def test_auto_number_sessions(mock_dcm_source):
    sessions = discover_sessions(mock_dcm_source)
    mappings = auto_number_sessions(sessions)

    # Subject 003 has 2 sessions, subject 004 has 1
    assert len(mappings) == 3

    sub003 = [m for m in mappings if m.bids_subject == "003"]
    sub004 = [m for m in mappings if m.bids_subject == "004"]

    assert len(sub003) == 2
    assert len(sub004) == 1

    # Sessions numbered chronologically within each subject
    sub003.sort(key=lambda m: m.bids_session)
    assert sub003[0].bids_session == "01"  # sess05 (earlier date)
    assert sub003[1].bids_session == "02"  # sess06 (later date)
    assert sub004[0].bids_session == "01"


# ---- TODO #17.9: a no-op must not be reported as a write ---------------------


def _sess(path):

    return SessionInfo(
        folder_name=path.name, parsed_subject="", parsed_session="", date="", path=path
    )


def test_reingesting_the_same_folder_is_a_silent_noop(tmp_path):
    """Idempotent re-ingest of the SAME source stays a no-op, not an error."""
    from duckbrain.core.ingestion import BidsMapping, ingest_session

    src = tmp_path / "export" / "STUDY_001_20230101"
    (src / "Series_01").mkdir(parents=True)
    sess = _sess(src)
    mapping = BidsMapping(folder_name=src.name, bids_subject="01", bids_session="")

    first = ingest_session(sess, mapping, tmp_path / "sourcedata")
    again = ingest_session(sess, mapping, tmp_path / "sourcedata")
    assert first == again
    assert again.resolve() == src.resolve()


def test_two_folders_mapped_to_one_unit_raises_instead_of_reporting_success(tmp_path):
    """The collision `_flag_duplicate_labels` warns about, at ingest time.

    ingest_session returned the existing target for ANY existing path, so the
    caller reported two green rows for two distinct folders while only the first
    was ever linked — the second session's DICOMs were nowhere on disk.
    """
    from duckbrain.core.ingestion import (
        BidsMapping,
        IngestCollision,
        ingest_session,
    )

    a = tmp_path / "export" / "STUDY_001_sess04"
    b = tmp_path / "export" / "STUDY_001_sess04_repeat"
    for d in (a, b):
        (d / "Series_01").mkdir(parents=True)

    sourcedata = tmp_path / "sourcedata"
    ingest_session(_sess(a), BidsMapping(a.name, "003", "04"), sourcedata)

    with pytest.raises(IngestCollision) as exc:
        ingest_session(_sess(b), BidsMapping(b.name, "003", "04"), sourcedata)

    # The message must name both sides — which folder was refused, and what holds
    # the slot — or it can't be acted on.
    assert b.name in str(exc.value)
    assert a.name in str(exc.value)
    # And the first folder is still the one on disk, untouched.
    assert (sourcedata / "sub-003" / "ses-04" / "dicom").resolve() == a.resolve()


def test_copy_reingest_is_a_noop_not_a_collision(tmp_path):
    """A copied target must not read as a collision against its own source.

    The collision check compared ``target.resolve()`` to the source, which is
    right for a symlink and meaningless for a copy: a real directory resolves to
    itself, so every copy-mode re-ingest reported "NOT ingested — collision"
    against the folder it had just been made from.
    """
    from duckbrain.core.ingestion import BidsMapping, ingest_session

    src = tmp_path / "export" / "STUDY_001_20230101"
    (src / "Series_01").mkdir(parents=True)
    (src / "Series_01" / "0001.dcm").write_bytes(b"x")
    mapping = BidsMapping(folder_name=src.name, bids_subject="01", bids_session="")
    sourcedata = tmp_path / "sourcedata"

    first = ingest_session(_sess(src), mapping, sourcedata, method="copy")
    again = ingest_session(_sess(src), mapping, sourcedata, method="copy")

    assert first == again
    assert (again / "Series_01" / "0001.dcm").read_bytes() == b"x"


def test_copy_collision_from_a_different_source_still_raises(tmp_path):
    """Fixing the copy no-op must not blind the check to a real collision."""
    from duckbrain.core.ingestion import (
        BidsMapping,
        IngestCollision,
        ingest_session,
    )

    a = tmp_path / "export" / "STUDY_001_sess04"
    b = tmp_path / "export" / "STUDY_001_sess04_repeat"
    for d in (a, b):
        (d / "Series_01").mkdir(parents=True)

    sourcedata = tmp_path / "sourcedata"
    ingest_session(_sess(a), BidsMapping(a.name, "003", "04"), sourcedata, method="copy")

    with pytest.raises(IngestCollision) as exc:
        ingest_session(_sess(b), BidsMapping(b.name, "003", "04"), sourcedata, method="copy")

    # The message names the recorded source, not just the destination path.
    assert str(a) in str(exc.value)
    assert b.name in str(exc.value)


def test_copied_target_without_a_marker_is_not_a_collision(tmp_path):
    """A copy ingested before the marker existed must not start erroring.

    Unknown provenance is not the same answer as "a different folder": treating
    it as a collision would break re-ingest for every project already on disk.
    """
    from duckbrain.core.ingestion import BidsMapping, ingest_session

    src = tmp_path / "export" / "STUDY_001_20230101"
    (src / "Series_01").mkdir(parents=True)
    sourcedata = tmp_path / "sourcedata"

    # A pre-existing copied target, as an older duckbrain would have left it.
    legacy = sourcedata / "sub-01" / "dicom" / "Series_01"
    legacy.mkdir(parents=True)

    mapping = BidsMapping(folder_name=src.name, bids_subject="01", bids_session="")
    target = ingest_session(_sess(src), mapping, sourcedata, method="copy")
    assert target == sourcedata / "sub-01" / "dicom"


# ---- #38: the source table shows what sourcedata already holds --------------


def test_symlink_ingested_source_reports_where_it_went(tmp_path):
    """A folder ingested by symlink badges as imported, naming its sub/ses."""
    from duckbrain.core.ingestion import ImportStatus, match_imported_sources

    src_a = tmp_path / "export" / "STUDY_001_20230101"
    src_b = tmp_path / "export" / "STUDY_002_20230102"
    for d in (src_a, src_b):
        (d / "Series_01").mkdir(parents=True)
    sourcedata = tmp_path / "sourcedata"
    ingest_session(_sess(src_a), BidsMapping(src_a.name, "01", "01"), sourcedata)

    status = match_imported_sources([_sess(src_a), _sess(src_b)], sourcedata)
    assert status[src_a.name] == ImportStatus("imported", "sub-01/ses-01")
    assert status[src_b.name] == ImportStatus("new")


def test_copied_source_with_marker_reports_imported(tmp_path):
    """A copy's marker file answers the join just like a symlink target does."""
    from duckbrain.core.ingestion import match_imported_sources

    src = tmp_path / "export" / "STUDY_001_20230101"
    (src / "Series_01").mkdir(parents=True)
    sourcedata = tmp_path / "sourcedata"
    ingest_session(_sess(src), BidsMapping(src.name, "01", ""), sourcedata, method="copy")

    status = match_imported_sources([_sess(src)], sourcedata)
    assert status[src.name].state == "imported"
    assert status[src.name].where == "sub-01"


def test_unmarked_copy_makes_unmatched_sources_unverifiable_not_new(tmp_path):
    """A pre-marker copy's unknown provenance must not read as "not imported".

    The unmarked copy could have come from any source folder, so the folders it
    does NOT definitely match get the third state — while a folder a symlink
    definitely accounts for still badges as imported.
    """
    from duckbrain.core.ingestion import match_imported_sources

    src_a = tmp_path / "export" / "STUDY_001_20230101"
    src_b = tmp_path / "export" / "STUDY_002_20230102"
    for d in (src_a, src_b):
        (d / "Series_01").mkdir(parents=True)
    sourcedata = tmp_path / "sourcedata"
    # A copied target as an older duckbrain would have left it: no marker.
    (sourcedata / "sub-99" / "dicom" / "Series_01").mkdir(parents=True)
    ingest_session(_sess(src_a), BidsMapping(src_a.name, "01", ""), sourcedata)

    status = match_imported_sources([_sess(src_a), _sess(src_b)], sourcedata)
    assert status[src_a.name].state == "imported"
    assert status[src_b.name].state == "unverifiable"
    assert "sub-99" in status[src_b.name].where


def test_ingested_dirs_without_dicom_do_not_count(tmp_path):
    """A sub/ses directory with no dicom/ payload attributes nothing."""
    from duckbrain.core.ingestion import ImportStatus, match_imported_sources

    src = tmp_path / "export" / "STUDY_001_20230101"
    (src / "Series_01").mkdir(parents=True)
    sourcedata = tmp_path / "sourcedata"
    (sourcedata / "sub-01" / "ses-01").mkdir(parents=True)

    status = match_imported_sources([_sess(src)], sourcedata)
    assert status[src.name] == ImportStatus("new")


# ---- DB-003 residue: labels and duplicate destinations ----------------------


@pytest.mark.parametrize("subject", ["../../escape", "01/junk", "..", "", "sub 01", "a-b"])
def test_invalid_subject_labels_are_rejected(tmp_path, subject):
    """`_sanitize_label` only ever ran on the heuristic's guesses; the mapping
    table's columns are free text and the only gate was emptiness, so a label
    like `../../x` built a directory outside the tree it named."""
    from duckbrain.core.ingestion import BidsMapping, InvalidLabel, ingest_session

    src = tmp_path / "export" / "STUDY_001"
    (src / "Series_01").mkdir(parents=True)

    with pytest.raises(InvalidLabel):
        ingest_session(_sess(src), BidsMapping(src.name, subject, ""), tmp_path / "sourcedata")


def test_invalid_session_labels_are_rejected(tmp_path):
    from duckbrain.core.ingestion import BidsMapping, InvalidLabel, ingest_session

    src = tmp_path / "export" / "STUDY_001"
    (src / "Series_01").mkdir(parents=True)

    with pytest.raises(InvalidLabel):
        ingest_session(_sess(src), BidsMapping(src.name, "01", "../.."), tmp_path / "sourcedata")


def test_a_rejected_label_writes_nothing(tmp_path):
    """The point of rejecting is that nothing lands, not that it lands elsewhere."""
    from duckbrain.core.ingestion import BidsMapping, InvalidLabel, ingest_session

    src = tmp_path / "export" / "STUDY_001"
    (src / "Series_01").mkdir(parents=True)
    sourcedata = tmp_path / "sourcedata"

    with pytest.raises(InvalidLabel):
        ingest_session(_sess(src), BidsMapping(src.name, "../evil", ""), sourcedata)

    assert not (tmp_path / "evil").exists()
    assert not list(tmp_path.glob("sub-*"))


def test_plan_ingest_flags_two_folders_claiming_one_destination(tmp_path):
    """Preflight, because ingest_session's own check is reactive: it fires only
    once the first of a colliding pair is on disk, and iteration order — not the
    user — decided which folder won."""
    from duckbrain.core.ingestion import BidsMapping, plan_ingest

    dupes = plan_ingest(
        [
            BidsMapping("STUDY_001_a", "003", "04"),
            BidsMapping("STUDY_001_b", "003", "04"),
            BidsMapping("STUDY_002", "004", "04"),
        ],
        tmp_path / "sourcedata",
    )

    assert list(dupes) == ["sub-003/ses-04"]
    assert sorted(dupes["sub-003/ses-04"]) == ["STUDY_001_a", "STUDY_001_b"]


def test_plan_ingest_is_empty_for_a_clean_mapping(tmp_path):
    from duckbrain.core.ingestion import BidsMapping, plan_ingest

    assert (
        plan_ingest(
            [BidsMapping("a", "001", ""), BidsMapping("b", "002", "")],
            tmp_path / "sourcedata",
        )
        == {}
    )


# ---- nii_glob: both NIfTI spellings, one answer (#41.4) ----------------------


def _touch_files(root, *names):
    root.mkdir(parents=True, exist_ok=True)
    for n in names:
        (root / n).write_text("x")


def test_nii_glob_matches_both_spellings_sorted(tmp_path):
    from duckbrain.core.ingestion import nii_glob

    _touch_files(
        tmp_path / "func",
        "sub-01_task-b_bold.nii",
        "sub-01_task-a_bold.nii.gz",
        "sub-01_task-a_bold.json",  # not a NIfTI
    )
    names = [p.name for p in nii_glob(tmp_path / "func", "*_bold")]
    assert names == ["sub-01_task-a_bold.nii.gz", "sub-01_task-b_bold.nii"]


def test_nii_glob_dedupes_a_double_spelled_image_preferring_gz(tmp_path):
    """Two spellings are one acquisition — returning both would invent a run,
    and every run count downstream (NORDIC arrays, surveyor expectations) keys
    off this list."""
    from duckbrain.core.ingestion import nii_glob

    _touch_files(tmp_path, "sub-01_bold.nii", "sub-01_bold.nii.gz")
    assert [p.name for p in nii_glob(tmp_path, "*_bold")] == ["sub-01_bold.nii.gz"]


def test_nii_glob_recursive_and_missing_root(tmp_path):
    from duckbrain.core.ingestion import nii_glob

    _touch_files(tmp_path / "sub-01" / "ses-01" / "anat", "sub-01_T1w.nii")
    assert [p.name for p in nii_glob(tmp_path, "sub-01/**/*")] == ["sub-01_T1w.nii"]
    assert nii_glob(tmp_path / "absent", "*") == []


# ---- auto_assign_subjects: the GUI's Auto-assign (usability F27) -------------


def _info(folder, subject, date, series=10):
    from duckbrain.core.ingestion import SessionInfo

    return SessionInfo(folder, subject, "", date, Path("/x") / folder, series_count=series)


def _labels(proposal):
    return {m.folder_name: (m.bids_subject, m.bids_session) for m in proposal.mappings}


def test_auto_assign_numbers_subjects_from_01_in_scan_order():
    from duckbrain.core.ingestion import auto_assign_subjects

    sessions = [_info("p_007_b", "007", "20240102"), _info("p_003_a", "003", "20240101")]
    proposal = auto_assign_subjects(sessions)
    assert _labels(proposal) == {"p_003_a": ("01", ""), "p_007_b": ("02", "")}
    assert proposal.held == {}


def test_a_thin_lone_folder_is_held_as_a_possible_pilot():
    """PSY607's shape: a 9-series pilot beside a 19-series participant."""
    from duckbrain.core.ingestion import auto_assign_subjects

    sessions = [_info("c_000", "000", "20241002", 9), _info("c_001", "001", "20241007", 19)]
    proposal = auto_assign_subjects(sessions)
    assert _labels(proposal) == {"c_001": ("01", "")}
    assert "Pilot or phantom" in proposal.held["c_000"]


def test_a_short_session_of_a_real_participant_is_not_held():
    from duckbrain.core.ingestion import auto_assign_subjects

    sessions = [
        _info("s_001_a", "001", "20240101", 20),
        _info("s_001_b", "001", "20240108", 4),
        _info("s_002_a", "002", "20240102", 20),
    ]
    proposal = auto_assign_subjects(sessions)
    assert proposal.held == {}
    assert _labels(proposal)["s_001_b"] == ("01", "02")


def test_imported_folders_keep_their_labels_and_new_subjects_take_the_next_free():
    """A top-up ingest must never hand out a label sourcedata already uses."""
    from duckbrain.core.ingestion import auto_assign_subjects

    sessions = [
        _info("m_003_a", "003", "20240101"),
        _info("m_003_b", "003", "20240201"),
        _info("m_009_a", "009", "20240301"),
    ]
    proposal = auto_assign_subjects(
        sessions,
        imported={"m_003_a": ("03", "01")},
        existing_subjects={"03", "07"},
    )
    labels = _labels(proposal)
    assert labels["m_003_a"] == ("03", "01")
    assert labels["m_003_b"] == ("03", "02")  # its subject's label, next session
    assert labels["m_009_a"] == ("08", "01")


def test_the_padding_follows_existing_three_digit_labels():
    from duckbrain.core.ingestion import auto_assign_subjects

    proposal = auto_assign_subjects([_info("d_1", "x", "1")], existing_subjects={"017"})
    assert _labels(proposal) == {"d_1": ("018", "")}


def test_imported_labels_reads_the_import_badges():
    from duckbrain.core.ingestion import ImportStatus, imported_labels

    status = {
        "a": ImportStatus("imported", "sub-03/ses-02"),
        "b": ImportStatus("imported", "sub-04"),
        "c": ImportStatus("unverifiable", "sub-05/ses-01"),
        "d": ImportStatus("new"),
    }
    assert imported_labels(status) == {"a": ("03", "02"), "b": ("04", "")}


def _first(mock_dcm_source):
    sessions = discover_sessions(mock_dcm_source)
    return sessions[0], BidsMapping(sessions[0].folder_name, "03", "05")


def test_a_link_whose_source_moved_is_a_collision_not_a_crash(
    mock_dcm_source, mock_sourcedata, tmp_path
):
    """A dangling link does not `exists()`, so ingest went on to os.symlink and
    failed with a bare FileExistsError (audit 261202 F-28)."""
    from duckbrain.core.ingestion import IngestCollision

    session, mapping = _first(mock_dcm_source)
    target = mock_sourcedata / "sub-03" / "ses-05" / "dicom"
    target.parent.mkdir(parents=True)
    target.symlink_to(tmp_path / "moved_away")
    with pytest.raises(IngestCollision):
        ingest_session(session, mapping, mock_sourcedata)


def test_a_read_only_source_copies_and_is_marked(mock_dcm_source, mock_sourcedata):
    """LCNI exports are 0555. copytree kept that, the marker could not be
    written, and an unmarked copy stayed on disk."""
    session, mapping = _first(mock_dcm_source)
    for d in [session.path, *Path(session.path).iterdir()]:
        d.chmod(0o555)
    try:
        target = ingest_session(session, mapping, mock_sourcedata, method="copy")
        assert (target / ".duckbrain-source").is_file()
        assert ingest_session(session, mapping, mock_sourcedata, method="copy") == target
        assert [p.name for p in target.parent.iterdir()] == ["dicom"]  # no staging left
    finally:
        for d in [session.path, *Path(session.path).iterdir()]:
            d.chmod(0o755)


# ---- audit 261202 F-48.1 ----


def test_a_new_folder_skips_a_session_number_its_subject_already_holds():
    """Numbered by position, a new folder earlier in date than the imported
    one took its "01"."""
    from duckbrain.core.ingestion import auto_assign_subjects

    sessions = [_info("m_003_new", "003", "20240101"), _info("m_003_old", "003", "20240201")]
    proposal = auto_assign_subjects(sessions, imported={"m_003_old": ("03", "01")})
    labels = _labels(proposal)
    assert labels["m_003_old"] == ("03", "01")
    assert labels["m_003_new"] == ("03", "02")


def test_a_hand_numbered_import_is_not_reused():
    from duckbrain.core.ingestion import auto_assign_subjects

    sessions = [_info("m_003_a", "003", "20240101"), _info("m_003_b", "003", "20240201")]
    proposal = auto_assign_subjects(sessions, imported={"m_003_a": ("03", "02")})
    assert _labels(proposal)["m_003_b"] == ("03", "01")


def test_a_folder_for_a_sessionless_subject_is_held_not_mixed_in():
    """A second folder would become ses-02 beside sub-03/anat (invalid BIDS)."""
    from duckbrain.core.ingestion import auto_assign_subjects

    sessions = [_info("m_003_a", "003", "20240101"), _info("m_003_b", "003", "20240201")]
    proposal = auto_assign_subjects(sessions, imported={"m_003_a": ("03", "")})
    assert _labels(proposal) == {"m_003_a": ("03", "")}
    assert "without sessions" in proposal.held["m_003_b"]


def test_a_sessioned_subject_stays_sessioned_when_sessions_are_switched_off():
    from duckbrain.core.ingestion import auto_assign_subjects

    sessions = [_info("m_003_a", "003", "20240101"), _info("m_003_b", "003", "20240201")]
    proposal = auto_assign_subjects(
        sessions, use_sessions=False, imported={"m_003_a": ("03", "01")}
    )
    assert _labels(proposal)["m_003_b"] == ("03", "02")


# ---- audit 261202 F-59 ----


def test_same_day_sessions_are_numbered_by_scan_time(tmp_path):
    """Only the date was kept: same-day sessions came out in grouping-folder
    order, so the afternoon scan became ses-01."""
    dcm_dir = tmp_path / "dcm"
    for group, name in [
        ("a_func", "MMM_004_20250301_150000"),
        ("b_anat", "MMM_004_20250301_090000"),
    ]:
        (dcm_dir / group / name).mkdir(parents=True)
    sessions = discover_sessions(dcm_dir)
    assert [s.folder_name for s in sessions] == [
        "MMM_004_20250301_090000",
        "MMM_004_20250301_150000",
    ]
    numbered = {m.folder_name: m.bids_session for m in auto_number_sessions(sessions)}
    assert numbered["MMM_004_20250301_090000"] == "01"


@pytest.mark.parametrize("label", ["café", "٣", "01²"])
def test_a_non_ascii_alphanumeric_label_is_refused(label):
    from duckbrain.core.ingestion import InvalidLabel, validate_label

    with pytest.raises(InvalidLabel):
        validate_label(label, "subject")


def test_every_dcm2bids_bind_is_absolute_from_relative_paths(tmp_path, monkeypatch):
    """Singularity refuses a relative bind destination."""
    from duckbrain.core.conversion import build_dcm2bids_command

    monkeypatch.chdir(tmp_path)
    (tmp_path / "dicom").mkdir()
    cmd = build_dcm2bids_command(
        "01", "01", "dicom", "bids", "code/config.json", "containers/dcm2bids.sif"
    )
    binds = [cmd[i + 1] for i, a in enumerate(cmd) if a == "-B"]
    assert binds and all(Path(part).is_absolute() for b in binds for part in b.split(":")[:2])
    for flag in ("-o", "-c"):
        assert Path(cmd[cmd.index(flag) + 1]).is_absolute()
