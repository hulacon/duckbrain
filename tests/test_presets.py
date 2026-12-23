"""Presets: what a file may hold, and what happens to one that is wrong."""

import tomllib

import pytest

from conftest import REPO_ROOT
from duckbrain.config import load_config, project_config_path, seed_project_config
from duckbrain.core.presets import PRESETS_ENV, list_presets, presets_dir, read_preset


@pytest.fixture
def folder(tmp_path, monkeypatch):
    path = tmp_path / "presets"
    path.mkdir()
    monkeypatch.setenv(PRESETS_ENV, str(path))
    monkeypatch.setenv("DUCKBRAIN_USER_CONFIG", str(tmp_path / "none.toml"))
    return path


def test_no_folder_is_no_presets_and_no_complaint(tmp_path, monkeypatch):
    monkeypatch.setenv(PRESETS_ENV, str(tmp_path / "absent"))
    assert list_presets() == ([], [])


def test_presets_sit_beside_the_shipped_defaults(monkeypatch):
    monkeypatch.delenv(PRESETS_ENV)
    assert presets_dir().parent.joinpath("base.toml").exists()


def test_the_documented_example_works_as_written(folder, tmp_path):
    """The README is where a preset is copied from, so it has to be a valid one."""
    readme = (REPO_ROOT / "config" / "presets" / "README.md").read_text(encoding="utf-8")
    example = readme.split("```toml\n")[1].split("```")[0]
    (folder / "lab.toml").write_text(example, encoding="utf-8")
    (preset,), problems = list_presets()
    assert not problems and preset.name == "Example lab" and preset.description

    seed_project_config(tmp_path / "study", preset.settings)
    stored = tomllib.loads(project_config_path(tmp_path / "study").read_text())
    given = tomllib.loads(example)
    given.pop("preset")
    for section, values in given.items():
        assert values.items() <= stored[section].items()
    assert stored["containers"]["mriqc_version"]  # left out, so the shipped default
    assert load_config(project_dir=tmp_path / "study")["slurm"]["account"] == "examplelab"


def test_seeding_does_not_change_the_preset(folder, tmp_path):
    (folder / "a.toml").write_text('[containers]\nmriqc_version = "1"\n')
    preset = read_preset(folder / "a.toml")
    assert preset.name == "a"  # unnamed: the file's own name
    seed_project_config(tmp_path / "study", preset.settings)
    assert preset.settings == {"containers": {"mriqc_version": "1"}}


@pytest.mark.parametrize(
    ("text", "says"),
    [
        ("[container]\n", "[container] is not a section"),
        ("account = 1\n", "[account] is not a section"),
        ('slurm = "x"\n', "slurm must be a section"),
        ('[project]\nname = "x"\n', "[project] name belongs to one study"),
        ('[paths]\nbids_dir = "/x"\n', "[paths] bids_dir belongs to one project"),
        ('[slurm]\nemail = "a@b.c"\n', "email is one person's"),
        ('preset = "x"\n', "preset must be a section"),
        ("[slurm\n", "Expected"),
    ],
)
def test_a_wrong_preset_is_left_out_and_named(folder, text, says):
    (folder / "good.toml").write_text("")
    (folder / "bad.toml").write_text(text)
    usable, (problem,) = list_presets()
    assert [p.name for p in usable] == ["good"]
    assert "bad.toml" in problem and says in problem


def test_two_presets_of_one_name_are_both_left_out(folder):
    for name in ("a", "b"):
        (folder / f"{name}.toml").write_text('[preset]\nname = "Same"\n')
    usable, (problem,) = list_presets()
    assert usable == [] and "a.toml" in problem and "b.toml" in problem
