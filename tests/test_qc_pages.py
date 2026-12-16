"""Interaction tests for the two QC pages: the Overview and the Inspect page.

The load-bearing case is :func:`test_evidence_survives_a_project_with_no_mriqc`,
carried forward from when QC was one page. fMRIPrep's figures must stay reachable
on a project where fMRIPrep ran and MRIQC did not. The old page guarded this by
ordering its fMRIPrep panel *above* its own ``st.stop()``; the domain pages guard
it by falling back to the run list in fMRIPrep's own figures. Nothing about the
viewer's code fails if that fallback goes — it just goes quiet on exactly the
projects that have a derivative to review, which is a failure this surface has
already shipped twice.

The pages themselves are near-empty declarations, so what is really under test
here is ``gui.qc_panels`` wired up the way the app wires it — including the parts
``AppTest.from_function`` cannot reach, like whether a page in the nav runs at all.
"""

import json
import os
from pathlib import Path

import pandas as pd
import pytest
from streamlit.testing.v1 import AppTest

from duckbrain.config import save_project_config, scaffold_project
from duckbrain.core.qc_guidance import get_guidance
from duckbrain.gui import qc_panels

#: Read from the registry rather than retyped, so a relabelled measure moves the
#: assertion with it instead of failing on prose.
TSNR = get_guidance("tsnr").label
FD_MEAN = get_guidance("fd_mean").label

from conftest import page_path

OVERVIEW = page_path("src/duckbrain/gui/views/5_QC_Overview.py")
INSPECT = page_path("src/duckbrain/gui/views/5a_QC_Inspect.py")
ALL_PAGES = [OVERVIEW, INSPECT]

FIXTURES = Path(__file__).parent / "fixtures" / "mriqc"

#: Shaped like fMRIPrep's animated reportlets — the before/after flicker is CSS
#: carried inside the file. Written as a *valid* SVG on purpose: a malformed one
#: does not match Streamlit's SVG detection, so the figure would never take the
#: rendering path the viewer exists to exercise.
FIGURE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
    "<style>@keyframes flicker { 0% {opacity:1} 100% {opacity:0} }"
    ".f { animation: flicker 2s infinite; }</style>"
    '<rect class="f" width="10" height="10"/></svg>'
)

FMRIPREP_HTML = (
    "<html><body>\n"
    '<img src="./{sub}/figures/{sub}_dseg.svg" />\n'
    '<img src="./{sub}/figures/{sub}_task-rest_run-1_desc-sdc_bold.svg" />\n'
    "</body></html>"
)


def _write_fmriprep(derivatives: Path, subjects=("sub-010", "sub-011")):
    """A minimal fMRIPrep derivative: a report per subject, figures beside it."""
    root = derivatives / "fmriprep"
    for sub in subjects:
        figures = root / sub / "figures"
        figures.mkdir(parents=True, exist_ok=True)
        for name in (
            f"{sub}_dseg.svg",
            f"{sub}_space-MNI152NLin2009cAsym_T1w.svg",
            f"{sub}_task-rest_run-1_desc-sdc_bold.svg",
        ):
            (figures / name).write_text(FIGURE_SVG)
        (root / f"{sub}.html").write_text(FMRIPREP_HTML.format(sub=sub))
    return root


def _write_mriqc(derivatives: Path):
    """Enough real MRIQC output that the pages have numbers to show."""
    mriqc = derivatives / "mriqc"
    mriqc.mkdir(parents=True, exist_ok=True)
    iqms = json.loads((FIXTURES / "bold.json").read_text())
    for sub in ("010", "011"):
        payload = dict(iqms)
        payload["bids_name"] = f"sub-{sub}_task-rest_run-1_bold"
        # Vary one measure so the cohort has a spread to place a run within.
        payload["tsnr"] = float(iqms.get("tsnr", 40)) + (10 if sub == "011" else 0)
        (mriqc / f"sub-{sub}_task-rest_run-1_bold.json").write_text(json.dumps(payload))
    return mriqc


def _write_anat_mriqc(derivatives: Path):
    """T1w IQMs beside the bold ones, for the anat-modality cases."""
    mriqc = derivatives / "mriqc"
    mriqc.mkdir(parents=True, exist_ok=True)
    iqms = json.loads((FIXTURES / "T1w.json").read_text())
    for sub in ("010", "011"):
        (mriqc / f"sub-{sub}_T1w.json").write_text(json.dumps(iqms))
    return mriqc


def _write_mriqc_html(derivatives: Path):
    """MRIQC's per-run HTML reports beside the IQM JSONs."""
    for sub in ("010", "011"):
        name = f"sub-{sub}_task-rest_run-1_bold.html"
        (derivatives / "mriqc" / name).write_text("<html><body>report</body></html>")


@pytest.fixture
def project(tmp_path):
    # The metrics cache is process-wide, and tmp_path keys differ per test only
    # by accident of the path. Relying on that is what hid a cache key Streamlit
    # was discarding — see tests/test_streamlit_caches.py.
    qc_panels._load_metrics.clear()
    qc_panels._load_dwi_sessions.clear()
    proj = tmp_path / "proj"
    scaffold_project(str(proj))
    save_project_config(str(proj), {"project": {"name": "qc test"}})
    os.environ["DUCKBRAIN_PROJECT_DIR"] = str(proj)
    yield proj
    os.environ.pop("DUCKBRAIN_PROJECT_DIR", None)


@pytest.fixture
def full(project):
    """A project with both derivatives — the ordinary case."""
    _write_fmriprep(project / "derivatives")
    _write_mriqc(project / "derivatives")
    return project


def _run(page, **params):
    at = AppTest.from_file(page, default_timeout=90)
    for key, value in params.items():
        at.query_params[key] = value
    return at.run()


def _decisions_dir(project: Path) -> Path:
    """Where decisions land, asked of the code rather than restated here."""
    from duckbrain.config import load_config
    from duckbrain.core import qc

    return qc.decisions_dir(load_config(project_dir=str(project)))


def _captions(at):
    return [c.value for c in at.caption]


def _selectbox(at, label):
    matches = [s for s in at.selectbox if s.label == label]
    return matches[0] if matches else None


# ---------------------------------------------------------------------------
# Every page, on every project shape
# ---------------------------------------------------------------------------


class TestEveryPageRenders:
    @pytest.mark.parametrize("page", ALL_PAGES)
    def test_a_complete_project_renders(self, full, page):
        assert not _run(page).exception

    @pytest.mark.parametrize("page", ALL_PAGES)
    def test_an_empty_project_says_so_rather_than_breaking(self, project, page):
        """No derivatives at all: a message, not a traceback and not a blank."""
        at = _run(page)
        assert not at.exception
        assert at.warning or at.info or at.error

    @pytest.mark.parametrize("page", ALL_PAGES)
    def test_the_scope_bar_is_on_every_page(self, full, page):
        """The pages must agree about what is being looked at.

        The overview is cohort-level since the rework — its table is the run
        picker — so it carries the modality control only.
        """
        at = _run(page)
        assert _selectbox(at, "Modality") is not None
        if page == OVERVIEW:
            assert _selectbox(at, "Run") is None
        else:
            assert _selectbox(at, "Run") is not None


# ---------------------------------------------------------------------------
# The load-bearing case
# ---------------------------------------------------------------------------


class TestSurvivesAMissingTool:
    def test_evidence_survives_a_project_with_no_mriqc(self, project):
        """fMRIPrep ran, MRIQC did not — the figures must still be reachable.

        Carried forward from the single-page era, where it pinned the panel's
        position above the page's stop. It now pins the fallback that replaced
        that ordering.
        """
        _write_fmriprep(project / "derivatives")
        at = _run(INSPECT)
        assert not at.exception
        assert any("No MRIQC metrics found" in w.value for w in at.warning), (
            "expected the page to notice MRIQC is missing — otherwise this test "
            "no longer pins what it claims to"
        )
        picker = _selectbox(at, "Run")
        assert picker is not None, "the fMRIPrep evidence was hidden by the MRIQC gap"
        assert list(picker.options) == [
            "sub-010_task-rest_run-1_bold",
            "sub-011_task-rest_run-1_bold",
        ]
        seg = [t for t in at.toggle if t.label == "Show Tissue segmentation on the T1w"]
        assert seg and seg[0].value

    def test_the_fallback_says_where_the_runs_came_from(self, project):
        _write_fmriprep(project / "derivatives")
        at = _run(INSPECT)
        assert any("read from fMRIPrep's own figures" in c for c in _captions(at))

    def test_a_project_with_neither_derivative_points_at_preprocessing(self, project):
        at = _run(INSPECT)
        assert not at.exception
        assert any("Run MRIQC first" in i.value for i in at.info)

    def test_the_missing_mriqc_note_shows_only_when_mriqc_is_missing(self, project):
        _write_fmriprep(project / "derivatives")
        assert any("measures need MRIQC" in c for c in _captions(_run(INSPECT)))

    def test_a_run_with_mriqc_measures_is_not_told_to_run_mriqc(self, full):
        """F30: a `for … else` printed the note under a full table of IQMs."""
        at = _run(INSPECT)
        assert at.dataframe, "no measure table rendered"
        assert not any("measures need MRIQC" in c for c in _captions(at))

    def test_measures_survive_a_project_with_no_fmriprep(self, project):
        """MRIQC ran, fMRIPrep did not — the numbers must still be reviewable."""
        _write_mriqc(project / "derivatives")
        at = _run(INSPECT)
        assert not at.exception
        assert _selectbox(at, "Run") is not None
        assert at.dataframe, "no measure table rendered"


# ---------------------------------------------------------------------------
# Scope travel — the mechanism the navigation rests on
# ---------------------------------------------------------------------------


class TestScopeTravel:
    def test_a_url_selects_the_run_it_names(self, full):
        """A sent inspection link is query parameters, so this is the hinge."""
        at = _run(INSPECT, run="sub-011_task-rest_run-1_bold")
        assert not at.exception
        assert _selectbox(at, "Run").value == "sub-011_task-rest_run-1_bold"

    def test_a_url_selects_the_modality_it_names(self, full):
        assert _selectbox(_run(INSPECT, modality="T1w"), "Modality").value == "T1w"

    def test_a_stale_url_falls_back_rather_than_raising(self, full):
        """A link to a run that has since been deleted must not break the page."""
        at = _run(INSPECT, run="sub-999_task-gone_run-9_bold")
        assert not at.exception
        assert _selectbox(at, "Run").value == "sub-010_task-rest_run-1_bold"

    def test_the_url_is_rewritten_to_match_the_selection(self, full):
        """So the page a reviewer is looking at is the page they can send."""
        at = _run(INSPECT)

        def param(name):
            # AppTest hands back the raw multi-value form; the browser sends one.
            value = at.query_params.get(name)
            return value[0] if isinstance(value, list) else value

        assert param("run") == "sub-010_task-rest_run-1_bold"
        assert param("modality") == "bold"


# ---------------------------------------------------------------------------
# The inspector: one run, every domain at once
# ---------------------------------------------------------------------------


class TestInspection:
    def test_every_domains_measures_share_one_table(self, full):
        """The four aspect tables concatenated — tSNR and motion side by side."""
        table = _run(INSPECT).dataframe[0].value
        rendered = table["Measure"].tolist()
        assert TSNR in rendered
        assert FD_MEAN in rendered
        # A bare IQM cannot be read; where it sits among these runs can.
        assert "Position in cohort" in table.columns

    def test_the_position_bars_are_a_neutral_colour(self, full):
        """F33: the theme's red filled the best tSNR's bar; a position is not a verdict."""
        config = json.loads(_run(INSPECT).dataframe[0].proto.columns)
        assert config["Position in cohort"]["type_config"]["color"] == "gray"

    def test_each_domains_review_question_is_stated(self, full):
        assert any("distortion corrected" in m.value for m in _run(INSPECT).markdown)

    def test_a_domain_with_nothing_for_this_modality_explains_itself(self, full):
        """Temporal has no number and no figure for a T1w — and says why."""
        _write_anat_mriqc(full / "derivatives")
        at = _run(INSPECT, modality="T1w")
        assert not at.exception
        assert any("single volume" in c for c in _captions(at))

    def test_the_verdict_is_not_gated_behind_reviewing_anything(self, full):
        """A reviewer seeing a wrecked run must be able to exclude it at once."""
        at = _run(INSPECT)
        exclude = [b for b in at.button if b.label == "Exclude"]
        assert exclude and not exclude[0].disabled

    def test_the_evidence_is_open_on_arrival(self, full):
        """Looking at the figures is this page's purpose, so they start shown."""
        at = _run(INSPECT)
        figure_toggles = [t for t in at.toggle if t.label.startswith("Show ")]
        assert figure_toggles, "no evidence toggles rendered"
        assert all(t.value for t in figure_toggles)
        # An open toggle really renders its figure's reading instructions.
        assert any(m.value.startswith("*Look for:*") for m in at.markdown)

    def test_the_tools_report_stays_gated_while_figures_are_open(self, full):
        """The 80 MB report embed must not inherit the figures' default-open."""
        at = _run(INSPECT, run="sub-010_task-rest_run-1_bold")
        report_toggles = [t for t in at.toggle if t.label.startswith("Open ")]
        assert report_toggles, "the tool's own report is not offered"
        assert all(t.value is False for t in report_toggles)
        assert not at.get("iframe")

    def test_a_report_opens_in_its_own_tab_when_the_route_is_mounted(self, full, monkeypatch):
        """F37: the embed was the only way to read a report."""
        from duckbrain.gui import report_route

        _write_mriqc_html(full / "derivatives")
        monkeypatch.setattr(report_route, "mounted", True)
        at = _run(INSPECT)
        assert not at.exception
        links = [b for b in at.get("link_button") if "in a new tab" in b.proto.label]
        assert links and f"/{report_route.PREFIX}/" in links[0].proto.url

    def test_no_new_tab_link_without_the_route(self, full):
        _write_mriqc_html(full / "derivatives")
        at = _run(INSPECT)
        assert not [b for b in at.get("link_button") if "in a new tab" in b.proto.label]

    def test_recording_a_verdict_writes_it(self, full):
        at = _run(INSPECT)
        [b for b in at.button if b.label == "Keep"][0].click().run()
        assert not at.exception
        written = list(_decisions_dir(full).glob("*_decision.json"))
        assert len(written) == 1
        record = json.loads(written[0].read_text())["decisions"][-1]
        assert record["decision"] == "keep"
        assert record["reviewer"]

    def test_a_record_that_cannot_be_read_is_reported_not_reset(self, full):
        """save_decision refuses to overwrite an unreadable record; the page
        says so, rather than crashing or silently resetting its history."""
        at = _run(INSPECT)
        [b for b in at.button if b.label == "Keep"][0].click().run()
        (written,) = _decisions_dir(full).glob("*_decision.json")
        written.write_text("{damaged")
        [b for b in at.button if b.label == "Exclude"][0].click().run()
        assert not at.exception
        assert any("not recorded" in e.value for e in at.error)
        assert written.read_text() == "{damaged"

    def test_a_note_alone_is_not_a_verdict(self, full):
        """#17.10, pinned again on the page that now owns the verdict."""
        at = _run(INSPECT)
        [i for i in at.text_input if i.label == "Reason"][0].set_value("just a note").run()
        assert not at.exception
        assert not list(_decisions_dir(full).glob("*_decision.json"))

    def test_no_per_aspect_sign_off_is_offered(self, full):
        """One review interface per run — the collapse the rework exists for."""
        labels = [b.label for b in _run(INSPECT).button]
        assert "Reviewed — no concerns" not in labels
        assert "Reviewed — concerns" not in labels

    def test_a_historical_aspect_review_is_shown_read_only(self, full):
        """Dogfooding-era domain entries stay visible; nothing writes new ones."""
        from duckbrain.core import qc

        qc.save_decision(
            _decisions_dir(full),
            "sub-010_task-rest_run-1_bold",
            "concerns",
            reason="ringing",
            reviewer="ben",
            domain="artifact",
        )
        at = _run(INSPECT, run="sub-010_task-rest_run-1_bold")
        assert any("per-aspect layout" in c and "concerns" in c for c in _captions(at))

    def test_reviewed_aspects_do_not_become_a_verdict(self, full):
        """Four reviewed aspects must prompt for a verdict, never stand in for one.

        The settled rule (docs/qc-review-domains.md): derived readiness may be
        displayed, never recorded, and the verdict buttons are never gated.
        """
        from duckbrain.core import qc

        decisions = _decisions_dir(full)
        for key in ("signal", "temporal", "alignment", "artifact"):
            qc.save_decision(
                decisions, "sub-010_task-rest_run-1_bold", "reviewed", reviewer="ben", domain=key
            )
        at = _run(INSPECT, run="sub-010_task-rest_run-1_bold")
        assert not at.exception
        assert any("no verdict recorded" in c for c in _captions(at))
        keep = [b for b in at.button if b.label == "Keep"]
        assert keep and not keep[0].disabled

    def test_the_glossary_leads_each_entry_with_its_bold_label(self, full):
        assert any(m.value.startswith(f"**{TSNR}**") for m in _run(INSPECT).markdown)

    def test_a_domain_caveat_rides_with_the_numbers(self, full):
        """The sentinel/-1 and noise-estimate warnings must not hide in the glossary."""
        assert any("noise estimate" in c for c in _captions(_run(INSPECT)))


# ---------------------------------------------------------------------------
# The overview
# ---------------------------------------------------------------------------


class TestOverview:
    def test_it_lists_every_run(self, full):
        at = _run(OVERVIEW)
        assert not at.exception
        assert len(at.dataframe[0].value) == 2

    def test_the_at_a_glance_columns_are_here(self, full):
        """Group-level scanning wants the eye-catchers in the table itself.

        The comma-joined flagged-names column is gone deliberately: with the
        full measure set loaded it wrecked row height, and the names are one
        click away on the Inspect page — the count is the eye-catcher.
        """
        columns = list(_run(OVERVIEW).dataframe[0].value.columns)
        for col in ("Mean FD", "% high motion", "tSNR", "Flags"):
            assert col in columns, col
        assert "Flagged" not in columns

    def test_an_anat_table_carries_no_motion_columns(self, full):
        """Mean FD and tSNR are BOLD facts; an anat row must not show blanks."""
        _write_anat_mriqc(full / "derivatives")
        columns = list(_run(OVERVIEW, modality="T1w").dataframe[0].value.columns)
        assert "Flags" in columns
        assert "Mean FD" not in columns
        assert "tSNR" not in columns

    def test_no_per_run_interface_remains(self, full):
        """Verdicts, the report embed and the run picker all moved to Inspect."""
        at = _run(OVERVIEW)
        labels = [b.label for b in at.button]
        assert not {"Keep", "Exclude", "Investigate"} & set(labels)
        assert not any("tool's own report" in e.label for e in at.expander)
        assert _selectbox(at, "Run") is None

    def test_the_table_click_invites_the_inspector(self, full):
        """AppTest cannot click a dataframe row, so the invitation is what is
        testable here; the click itself is in TODO.md #30's eyeball queue and
        clicked_run_key is unit-tested in tests/test_qc_panels.py."""
        assert any("Click anywhere in a run's row" in c for c in _captions(_run(OVERVIEW)))

    def test_the_strips_render_with_their_click_invitation(self, full):
        """The IQR strip plots live under the run table (#39). AppTest cannot
        see a plotly render or click a point — both are #30's eyeball, and
        clicked_point_run_key is unit-tested in tests/test_qc_panels.py — so
        what holds here is that the section arrives with its invitation."""
        at = _run(OVERVIEW)
        assert not at.exception
        assert any("Distributions" == s.value for s in at.header)
        assert any("Click a point" in c for c in _captions(at))

    def test_the_outlier_slider_is_here_and_only_here(self, full):
        assert [s for s in _run(OVERVIEW).slider if "IQR" in s.label]
        assert not [s for s in _run(INSPECT).slider if "IQR" in s.label]

    def test_the_export_is_still_offered(self, full):
        """Slice B was dropped, not the capability — the report still exports."""
        assert any("Export" in e.label for e in _run(OVERVIEW).expander)

    def test_the_export_is_not_built_until_it_is_asked_for(self, full):
        """An expander's body runs while collapsed, so this has to be explicit.

        Rendering the report inlines a ~5 MB Plotly bundle and took the overview
        from about a second to ten on a 65-run project — paid on every visit, for
        a file almost nobody exports.
        """
        at = _run(OVERVIEW)
        assert not [b for b in at.button if b.label == "Save to derivatives"]
        assert [t for t in at.toggle if t.label == "Prepare the report"]

    def test_preparing_the_report_then_offers_it(self, full):
        at = _run(OVERVIEW)
        [t for t in at.toggle if t.label == "Prepare the report"][0].set_value(True).run()
        assert not at.exception
        assert [b for b in at.button if b.label == "Save to derivatives"]


def _write_bold_cohort(derivatives: Path, n: int, outlier_tsnr: float | None = None):
    """*n* bold runs with a gentle tSNR spread; the last one optionally extreme."""
    mriqc = derivatives / "mriqc"
    mriqc.mkdir(parents=True, exist_ok=True)
    iqms = json.loads((FIXTURES / "bold.json").read_text())
    for i in range(n):
        payload = dict(iqms)
        name = f"sub-{100 + i:03d}_task-rest_run-1_bold"
        payload["bids_name"] = name
        payload["tsnr"] = 40.0 + i * 0.5
        if outlier_tsnr is not None and i == n - 1:
            payload["tsnr"] = outlier_tsnr
        (mriqc / f"{name}.json").write_text(json.dumps(payload))


class TestTooFewRunsToFlag:
    """Quartiles of a handful of runs move with every run added, so below
    [qc].min_runs_for_flags the pages flag nothing and say so. A course
    project (one subject, one or two sessions) was the case that asked."""

    def test_a_small_cohort_flags_nothing_and_says_why(self, project):
        _write_bold_cohort(project / "derivatives", 4, outlier_tsnr=400.0)
        at = _run(OVERVIEW)
        assert not at.exception
        assert any("too few to flag" in i.value for i in at.info)
        assert list(at.dataframe[0].value["Flags"]) == [0, 0, 0, 0]

    def test_the_motion_source_note_is_markdown_not_html(self, project):
        """describe_motion_source writes for the HTML report; on the page its
        <code> tags printed literally."""
        _write_bold_cohort(project / "derivatives", 4)
        at = _run(OVERVIEW)
        (note,) = [i.value for i in at.info if "has not run" in i.value]
        assert "<code>" not in note and "`fmriprep`" in note

    def test_a_cohort_at_the_floor_still_flags_an_outlier(self, project):
        _write_bold_cohort(project / "derivatives", 10, outlier_tsnr=400.0)
        at = _run(OVERVIEW)
        assert not at.exception
        assert not any("too few to flag" in i.value for i in at.info)
        assert at.dataframe[0].value["Flags"].max() >= 1

    def test_below_the_floor_the_fence_controls_stand_down(self, project):
        """F34: a live slider and fence wording with nothing flagged read as broken."""
        _write_bold_cohort(project / "derivatives", 4)
        at = _run(OVERVIEW)
        slider = [s for s in at.slider if s.label.startswith("IQR multiplier")]
        assert slider and slider[0].disabled
        assert not any("outlier fence is computed from" in c for c in _captions(at))
        assert any("nothing is flagged" in c for c in _captions(at))
        inspect = _run(INSPECT)
        assert "Flagged" not in inspect.dataframe[0].value.columns

    def test_at_the_floor_the_fence_controls_are_live(self, project):
        _write_bold_cohort(project / "derivatives", 10)
        at = _run(OVERVIEW)
        slider = [s for s in at.slider if s.label.startswith("IQR multiplier")]
        assert slider and not slider[0].disabled
        assert any("outlier fence is computed from" in c for c in _captions(at))
        assert "Flagged" in _run(INSPECT).dataframe[0].value.columns

    def test_the_floor_is_a_project_setting(self, project):
        save_project_config(str(project), {"qc": {"min_runs_for_flags": 3}})
        _write_bold_cohort(project / "derivatives", 4, outlier_tsnr=400.0)
        at = _run(OVERVIEW)
        assert not at.exception
        assert not any("too few to flag" in i.value for i in at.info)


# ---------------------------------------------------------------------------
# Diffusion: one row per session, QSIPrep's figures and report
# ---------------------------------------------------------------------------

DWI_IQMS = {
    "snr_cc_shell0": 8.0,
    "snr_cc_shell2_worst": 2.0,
    "efc_shell01": 0.52,
    "fber_shell01": 1000.0,
    "fa_nans": 0.0,
    "fa_degenerate": 0.0,
}

QSIPREP_QC = {
    "raw_neighbor_corr": 0.88,
    "t1_neighbor_corr": 0.96,
    "raw_num_bad_slices": 0.0,
    "mean_fd": 0.3,
    "max_rel_translation": 0.8,
    "max_rel_rotation": 0.003,
    "t1_dice_distance": 0.02,
}


def _write_diffusion(derivatives: Path):
    """Two sessions: one four-direction session QSIPrep has run, one AP/PA it has not."""
    mriqc = derivatives / "mriqc"
    mriqc.mkdir(parents=True, exist_ok=True)
    for sub, dirs in (("010", ("AP", "PA", "LR", "RL")), ("011", ("AP", "PA"))):
        for d in dirs:
            stem = f"sub-{sub}_ses-01_dir-{d}_dwi"
            target = mriqc / f"sub-{sub}" / "ses-01" / "dwi"
            target.mkdir(parents=True, exist_ok=True)
            (target / f"{stem}.json").write_text(json.dumps(DWI_IQMS))
            (mriqc / f"{stem}.html").write_text("<html><body>report</body></html>")

    session = derivatives / "qsiprep" / "sub-010" / "ses-01"
    (session / "dwi").mkdir(parents=True)
    header = "\t".join(QSIPREP_QC)
    values = "\t".join(str(v) for v in QSIPREP_QC.values())
    (session / "dwi" / "sub-010_ses-01_desc-image_qc.tsv").write_text(f"{header}\n{values}\n")
    (session / "figures").mkdir()
    for tail in (
        "dir-AP_desc-denoising_dwi.svg",
        "dir-PA_desc-denoising_dwi.svg",
        "dir-PAAP_desc-sdc_b0.svg",
        "dir-RLLR_desc-sdc_b0.svg",
    ):
        (session / "figures" / f"sub-010_ses-01_{tail}").write_text(FIGURE_SVG)
    (session / "sub-010_ses-01.html").write_text("<html><body>qsiprep</body></html>")


@pytest.fixture
def diffusion(project):
    _write_fmriprep(project / "derivatives")
    _write_diffusion(project / "derivatives")
    return project


DWI_SESSION = "sub-010_ses-01_dwi"


class TestDiffusion:
    def test_each_session_is_one_row(self, diffusion):
        at = _run(INSPECT, modality="dwi")
        assert not at.exception
        assert _selectbox(at, "Run").options == [DWI_SESSION, "sub-011_ses-01_dwi"]

    def test_the_page_says_the_unit_is_the_session(self, diffusion):
        assert any("per **session**" in c for c in _captions(_run(INSPECT, modality="dwi")))

    def test_qsiprep_figures_are_shown_and_fmriprep_figures_are_not(self, diffusion):
        at = _run(INSPECT, modality="dwi", run=DWI_SESSION)
        toggles = [t.label for t in at.toggle]
        assert "Show Diffusion denoising, before and after" in toggles
        assert "Show Diffusion distortion correction, before and after" in toggles
        assert "Show Tissue segmentation on the T1w" not in toggles

    def test_a_missing_qsiprep_figure_is_reported(self, diffusion):
        at = _run(INSPECT, modality="dwi", run=DWI_SESSION)
        assert any("Diffusion carpet plot" in c and "not on disk" in c for c in _captions(at))

    def test_every_direction_and_the_session_report_are_offered(self, diffusion):
        at = _run(INSPECT, modality="dwi", run=DWI_SESSION)
        labels = {t.label for t in at.toggle if t.label.startswith("Open ")}
        for d in ("AP", "PA", "LR", "RL"):
            assert f"Open MRIQC — dir-{d}" in labels
        assert "Open QSIPrep — this session" in labels

    def test_a_large_figure_set_starts_closed(self, diffusion, monkeypatch):
        monkeypatch.setattr(qc_panels, "AUTO_OPEN_MAX_BYTES", 1)
        at = _run(INSPECT, modality="dwi", run=DWI_SESSION)
        figure_toggles = [t for t in at.toggle if t.label.startswith("Show ")]
        assert figure_toggles and not any(t.value for t in figure_toggles)
        assert any("closed to begin with" in c for c in _captions(at))

    def test_a_verdict_is_filed_under_the_session(self, diffusion):
        at = _run(INSPECT, modality="dwi", run=DWI_SESSION)
        [b for b in at.button if b.label == "Keep"][0].click().run()
        assert not at.exception
        written = list(_decisions_dir(diffusion).glob("*_decision.json"))
        assert [p.name for p in written] == [f"{DWI_SESSION}_decision.json"]

    def test_the_overview_carries_diffusion_columns(self, diffusion):
        at = _run(OVERVIEW, modality="dwi")
        assert not at.exception
        columns = list(at.dataframe[0].value.columns)
        for col in ("NDC (raw)", "Max translation", "Mean FD (eddy)", "Flags"):
            assert col in columns, col
        assert "Mean FD" not in columns and "tSNR" not in columns

    def test_a_session_without_qsiprep_is_called_out(self, diffusion):
        at = _run(OVERVIEW, modality="dwi")
        assert any("1 of 2 sessions" in i.value for i in at.info)


# ---------------------------------------------------------------------------
# audit 261202 F-34
# ---------------------------------------------------------------------------

RUN_A, RUN_B = "sub-010_task-rest_run-1_bold", "sub-011_task-rest_run-1_bold"


class TestSelectionHolds:
    def test_a_second_change_in_a_row_does_not_snap_back(self, full):
        """A keyless selectbox's identity includes its index: the run that
        stored the first change drew the box under the old identity, so a
        second change made before any other rerun was lost."""
        at = _run(INSPECT)
        assert at.session_state["qc_run"] == RUN_A
        _selectbox(at, "Run").select(RUN_B).run()
        _selectbox(at, "Run").select(RUN_A).run()
        assert not at.exception
        assert at.session_state["qc_run"] == RUN_A

    def test_a_run_handed_over_through_session_state_still_wins(self, full):
        """`_open_in_inspector` moves the selection by writing qc_run; the box's
        own key must not override it."""
        at = _run(INSPECT)
        at.session_state["qc_run"] = RUN_B
        at.run()
        assert _selectbox(at, "Run").value == RUN_B

    def test_a_large_runs_figures_stay_closed_after_a_small_run(self, full, monkeypatch):
        """The figure toggles were keyed without the run: opened on a small run,
        the key stayed True and a run past AUTO_OPEN_MAX_BYTES loaded anyway."""
        figures = full / "derivatives" / "fmriprep" / "sub-011" / "figures"
        for svg in figures.glob("*.svg"):
            svg.write_text(FIGURE_SVG.replace("</svg>", "<!--" + "x" * 5000 + "--></svg>"))
        monkeypatch.setattr(qc_panels, "AUTO_OPEN_MAX_BYTES", 2000)
        at = _run(INSPECT, run=RUN_A)
        assert all(t.value for t in at.toggle if t.label.startswith("Show ")), "fixture sanity"
        _selectbox(at, "Run").select(RUN_B).run()
        assert not at.exception
        shown = [t for t in at.toggle if t.label.startswith("Show ")]
        assert shown and not any(t.value for t in shown)


# ---- audit 261202 F-52.1 ----


def test_the_overview_lists_the_fallback_runs(project):
    """scope_bar says the runs come from fMRIPrep's figures; the table was empty."""
    _write_fmriprep(project / "derivatives")
    at = _run(OVERVIEW)
    assert not at.exception
    assert list(at.dataframe[0].value["Run"]) == [
        "sub-010_task-rest_run-1_bold",
        "sub-011_task-rest_run-1_bold",
    ]


def test_a_configured_multiplier_above_three_does_not_end_the_page(project):
    save_project_config(
        str(project), {"project": {"name": "qc test"}, "qc": {"iqr_multiplier": 4.0}}
    )
    _write_fmriprep(project / "derivatives")
    _write_mriqc(project / "derivatives")
    at = _run(OVERVIEW)
    assert not at.exception
    assert at.slider[0].value == 4.0


def test_a_flag_below_the_floor_keeps_its_column():
    """Diffusion's NDC rules flag a small batch; the column hid those flags."""

    def page():
        from pathlib import Path

        from duckbrain.gui import qc_panels

        def row(sub, ndc, flagged):
            return {
                "run_key": f"sub-{sub}_ses-01_dwi",
                "iqms": {"raw_neighbor_corr": ndc},
                "flagged_metrics": ["raw_neighbor_corr"] if flagged else [],
                "motion": None,
            }

        runs = [row("01", 0.3, True), row("02", 0.9, False), row("03", 0.9, False)]
        here = Path(".")
        scope = qc_panels.Scope(
            config={},
            modality="dwi",
            iqm_cols=["raw_neighbor_corr"],
            runs=runs,
            run=runs[0],
            selected_key=runs[0]["run_key"],
            mriqc_dir=here,
            fmriprep_dir=here,
            qsiprep_dir=here,
            decisions_dir=here,
            decisions_read_dirs=[],
            settings={"min_runs_for_flags": 10},
            iqr_multiplier=1.5,
            motion_status=("complete", ""),
        )
        qc_panels.measure_table(scope, ["raw_neighbor_corr"])

    at = AppTest.from_function(page).run()
    assert not at.exception
    assert "Flagged" in at.dataframe[0].value.columns


# ---- audit 261202 F-59 ----


def test_sign_off_without_a_passwd_entry_records_the_uid(full, monkeypatch):
    """getpass.getuser() raises (KeyError on 3.11, OSError on 3.13) with no
    login variable and no passwd entry for the uid: the page crashed."""
    import getpass
    import os

    def no_user():
        raise KeyError("getpwuid(): uid not found")

    monkeypatch.setattr(getpass, "getuser", no_user)
    at = _run(INSPECT)
    assert not at.exception
    [b for b in at.button if b.label == "Keep"][0].click().run()
    assert not at.exception
    (written,) = _decisions_dir(full).glob("*_decision.json")
    assert json.loads(written.read_text())["decisions"][-1]["reviewer"] == f"uid-{os.getuid()}"


# ---------------------------------------------------------------------------
# MRIQC 26's parquet, alone and beside 24.x's json
# ---------------------------------------------------------------------------


def _write_mriqc_26(derivatives: Path):
    """The same runs as ``_write_mriqc``, in the files MRIQC 26 writes."""
    mriqc = derivatives / "mriqc"
    mriqc.mkdir(parents=True, exist_ok=True)
    iqms = json.loads((FIXTURES / "bold.json").read_text())
    row = {k: v for k, v in iqms.items() if not isinstance(v, (dict, list))}
    for sub in ("010", "011"):
        stem = f"sub-{sub}_task-rest_run-1_bold"
        pd.DataFrame([row]).to_parquet(mriqc / f"{stem}+iqms.parquet", index=False)
        (mriqc / f"{stem}+iqms.json").write_text(json.dumps({"mriqc_version": "26.1.1"}))


class TestMriqc26:
    @pytest.mark.parametrize("page", ALL_PAGES)
    def test_a_parquet_tree_renders_with_its_runs(self, project, page):
        _write_fmriprep(project / "derivatives")
        _write_mriqc_26(project / "derivatives")
        at = _run(page)
        assert not at.exception
        assert not [w.value for w in at.warning if "MRIQC" in w.value]

    def test_a_mixed_tree_says_what_it_left_out(self, full):
        _write_mriqc_26(full / "derivatives")
        at = _run(OVERVIEW)
        assert not at.exception
        assert any("2 file(s) written before 26.0" in w.value for w in at.warning)

    def test_a_file_that_cannot_be_read_is_named(self, full):
        (full / "derivatives" / "mriqc" / "sub-012_task-rest_run-1_bold.json").write_text("{")
        at = _run(OVERVIEW)
        assert any("sub-012_task-rest_run-1_bold.json" in w.value for w in at.warning)
