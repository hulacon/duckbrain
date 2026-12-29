"""The project folder as text."""

from duckbrain.core import dataset_tree


def _touch(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("x")


def test_the_overview_counts_scans_and_leaves_scanner_files_alone(tmp_path):
    root = tmp_path / "study"
    for ses, runs in (("01", 2), ("02", 1)):
        for run in range(runs):
            stem = f"sub-01/ses-{ses}/func/sub-01_ses-{ses}_task-a_run-{run}_bold"
            _touch(root / f"{stem}.nii.gz")
            _touch(root / f"{stem}.json")
    _touch(root / "sub-02/anat/sub-02_T1w.nii")
    _touch(root / "sourcedata/sub-01/dicom/1.dcm")
    _touch(root / "derivatives/mriqc/sub-01/x.json")
    _touch(root / "participants.tsv")
    (tmp_path / "elsewhere").mkdir()
    (root / "linked").symlink_to(tmp_path / "elsewhere")
    assert dataset_tree.overview(root).splitlines() == [
        "study/",
        "├── derivatives/",
        "│   └── mriqc/  1 subject",
        f"├── linked/  → {tmp_path / 'elsewhere'}",
        "├── sourcedata/  1 subject",
        "├── sub-01/  2 sessions · func 3",
        "├── sub-02/  anat 1",
        "└── participants.tsv",
    ]
    assert dataset_tree.folders(root) == ["sub-01", "sub-02", "derivatives/mriqc"]


def test_a_tree_lists_files_and_does_not_follow_links(tmp_path):
    _touch(tmp_path / "sub-01/anat/a.nii.gz")
    (tmp_path / "sub-01/loop").symlink_to(tmp_path / "sub-01")
    text, cut = dataset_tree.tree(tmp_path / "sub-01")
    assert text.splitlines() == [
        "sub-01/",
        "├── anat/",
        "│   └── a.nii.gz",
        f"└── loop/ → {tmp_path / 'sub-01'}",
    ]
    assert not cut


def test_a_long_tree_stops_and_says_so(tmp_path):
    for i in range(9):
        _touch(tmp_path / f"sub-01/{i}")
    text, cut = dataset_tree.tree(tmp_path / "sub-01", limit=5)
    assert cut and len(text.splitlines()) == 6
    assert dataset_tree.tree(tmp_path / "sub-01", limit=9)[1] is False


def test_a_folder_that_is_not_there_is_said(tmp_path):
    assert "can't be read" in dataset_tree.overview(tmp_path / "none")
    assert "can't be read" in dataset_tree.tree(tmp_path / "none")[0]
