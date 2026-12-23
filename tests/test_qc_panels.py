"""Tests for duckbrain.gui.qc_panels — the reusable QC review panels.

Driven with ``AppTest.from_function`` rather than through a page, the same way
``tests/test_gui_components.py`` drives ``directory_picker``. That is the whole
reason these panels live in a module instead of in a page script: a page is not
imported by any test, so logic put there is logic nothing covers.
"""

from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from duckbrain.core import qc_report
from duckbrain.core.qc_domains import get_domain
from duckbrain.gui import qc_panels

FIGURE_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
    "<style>@keyframes flicker { 0% {opacity:1} 100% {opacity:0} }"
    ".f { animation: flicker 2s infinite; }</style>"
    '<rect class="f" width="10" height="10"/></svg>'
)

#: Shaped like what niworkflows really writes: the flicker ships *paused* and
#: only ``:hover`` sets it running. Copied structurally from a real
#: ``desc-sdc_bold.svg`` — the always-running ``FIGURE_SVG`` above models an
#: older reportlet style, and testing only that shape is exactly how the frozen
#: before/after figures shipped (an ``<img>`` runs an already-running animation
#: but can never deliver the hover that starts a paused one).
HOVER_SVG = (
    '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 10 10">'
    "<style>@keyframes flicker { 0% {opacity:1} 100% {opacity:0} }"
    ".foreground-svg { animation: 1s ease-in-out 0s alternate none infinite paused flicker;}"
    ".foreground-svg:hover { animation-play-state: running;}</style>"
    '<g class="background-svg"><rect width="10" height="10"/></g>'
    '<g class="foreground-svg"><rect width="10" height="10" fill="red"/></g></svg>'
)


@pytest.fixture
def fmriprep(tmp_path):
    figures = tmp_path / "fmriprep" / "sub-010" / "figures"
    figures.mkdir(parents=True)
    (figures / "sub-010_task-rest_run-1_desc-sdc_bold.svg").write_text(HOVER_SVG)
    for name in (
        "sub-010_task-rest_run-1_desc-coreg_bold.svg",
        "sub-010_dseg.svg",
    ):
        (figures / name).write_text(FIGURE_SVG)
    return tmp_path / "fmriprep"


def _script(root, run_key):
    """Run in a fresh module by AppTest, so it closes over nothing and imports its own."""
    from duckbrain.core.qc_domains import get_domain
    from duckbrain.gui import qc_panels

    qc_panels.evidence_viewer(root, get_domain("alignment"), run_key)


def _viewer(root: str, run_key: str = "sub-010_task-rest_run-1_bold"):
    return AppTest.from_function(
        _script, kwargs={"root": root, "run_key": run_key}, default_timeout=30
    ).run()


def _images(at: AppTest):
    """Every ``st.image`` element, whatever this AppTest build calls it.

    AppTest has no first-class image element, so ``st.image`` surfaces as an
    ``UnknownElement`` whose type is derived differently across Streamlit
    versions — ``"imgs"`` under 1.56 (the shared env), ``"image"`` under the
    newer builds CI resolves. Both carry the same ``ImageList`` proto.
    """
    return [e for e in at._tree if e.type in ("image", "imgs")]


def _switch_script():
    from duckbrain.gui import qc_panels

    qc_panels._switch_page("views/5a_QC_Inspect.py", "would have opened the Inspect page")


class TestOverviewClickThrough:
    """The overview's row-click, held at the seams a test can reach.

    ``AppTest`` models a dataframe as an element with no ``select_row``, so the
    click itself can only be eyeballed (``TODO.md`` ``#30``); what is testable
    is the row→run mapping, the defensive read of Streamlit's event shape, and
    the degradation outside ``st.navigation``.
    """

    RUNS = [
        {"run_key": "sub-010_task-rest_run-1_bold"},
        {"run_key": "sub-011_task-rest_run-1_bold"},
    ]

    def test_a_selected_row_maps_to_its_run_key(self):
        assert qc_panels.clicked_run_key(self.RUNS, [1]) == "sub-011_task-rest_run-1_bold"

    def test_no_selection_and_a_stale_index_both_read_as_no_click(self):
        """A row index can outlive the run list it indexed — never raise."""
        assert qc_panels.clicked_run_key(self.RUNS, []) == ""
        assert qc_panels.clicked_run_key(self.RUNS, [5]) == ""
        assert qc_panels.clicked_run_key([], [0]) == ""

    def test_selection_rows_reads_the_event_shape_and_shrugs_at_others(self):
        class Selection:
            rows = [1]

        class Event:
            selection = Selection()

        assert qc_panels._selection_rows(Event()) == [1]
        # Outside a session st.dataframe returns the element, not a state.
        assert qc_panels._selection_rows(object()) == []
        assert qc_panels._selection_rows(None) == []

    def test_a_selected_cell_counts_as_its_row(self):
        """F35: a click on the run name selects a cell, not the row."""

        class Selection:
            rows: list[int] = []
            cells = [(1, "Run")]

        class Event:
            selection = Selection()

        rows = qc_panels._selection_rows(Event())
        assert rows == [1]
        assert qc_panels.clicked_run_key(self.RUNS, rows) == "sub-011_task-rest_run-1_bold"

    def test_switch_page_degrades_to_a_caption_outside_the_app(self):
        at = AppTest.from_function(_switch_script, default_timeout=30).run()
        assert not at.exception
        assert any("would have opened" in c.value for c in at.caption)

    def test_the_run_travels_in_the_url_with_the_switch(self, monkeypatch):
        """The Inspect page used to add each parameter itself, one browser-history
        entry apiece, so Back took three presses to leave a run."""
        sent = {}
        monkeypatch.setattr(qc_panels.st, "switch_page", lambda path, **kw: sent.update(kw))
        monkeypatch.setattr(qc_panels.st, "session_state", {})
        qc_panels._open_in_inspector("sub-010_task-rest_run-1_bold", "bold")
        assert sent["query_params"] == {"run": "sub-010_task-rest_run-1_bold", "modality": "bold"}


class TestStripClickThrough:
    """The distribution strips' point-click, held at the same seams as the
    row-click above: the point→run mapping and the defensive event read are
    testable; the plotly render and the click itself are ``TODO.md`` ``#30``."""

    def test_a_clicked_point_maps_through_its_customdata(self):
        key = "sub-010_task-rest_run-1_bold"
        assert qc_panels.clicked_point_run_key([{"customdata": key}]) == key
        # Streamlit hands per-point customdata back wrapped in a list for some
        # trace declarations — both shapes must land on the same run.
        assert qc_panels.clicked_point_run_key([{"customdata": [key]}]) == key

    def test_a_point_without_a_run_key_reads_as_no_click(self):
        assert qc_panels.clicked_point_run_key([]) == ""
        assert qc_panels.clicked_point_run_key([{}]) == ""
        assert qc_panels.clicked_point_run_key([{"customdata": None}]) == ""
        assert qc_panels.clicked_point_run_key([{"customdata": []}]) == ""
        assert qc_panels.clicked_point_run_key([{"customdata": [3.5]}]) == ""

    def test_the_first_keyed_point_wins_a_multi_point_selection(self):
        """A box- or lasso-select hands back many points; opening one run is
        better than opening none, and the first with a key is as good as any."""
        points = [{"customdata": None}, {"customdata": "a_key"}, {"customdata": "b_key"}]
        assert qc_panels.clicked_point_run_key(points) == "a_key"

    def test_selection_points_reads_the_event_shape_and_shrugs_at_others(self):
        class Selection:
            points = [{"customdata": "k"}]

        class Event:
            selection = Selection()

        assert qc_panels._selection_points(Event()) == [{"customdata": "k"}]
        # Outside a session st.plotly_chart returns the element, not a state.
        assert qc_panels._selection_points(object()) == []
        assert qc_panels._selection_points(None) == []


class TestEvidenceViewer:
    def test_nothing_is_loaded_on_arrival(self, fmriprep):
        """Megabyte-scale figures are a cost the reviewer chooses to spend."""
        at = _viewer(str(fmriprep))
        assert not at.exception
        assert at.toggle, "no figures were offered"
        assert all(t.value is False for t in at.toggle)

    def test_the_size_is_named_before_it_is_spent(self, fmriprep):
        at = _viewer(str(fmriprep))
        assert any("MB" in c.value for c in at.caption)

    def test_a_present_figure_is_offered_and_an_absent_one_is_explained(self, fmriprep):
        at = _viewer(str(fmriprep))
        captions = " ".join(c.value for c in at.caption)
        assert "Susceptibility distortion correction" in captions
        # No fieldmap-estimation figure was written, so the panel must say so
        # rather than quietly listing one fewer figure than the domain declares.
        assert "Fieldmap estimation" in captions
        assert "not on disk" in captions

    def test_showing_a_figure_states_what_to_look_for(self, fmriprep):
        at = _viewer(str(fmriprep))
        at.toggle[0].set_value(True).run()
        assert not at.exception
        assert any("Look for:" in m.value for m in at.markdown)

    def test_a_missing_tree_explains_every_figure_rather_than_rendering_nothing(self, tmp_path):
        at = _viewer(str(tmp_path / "absent"))
        assert not at.exception
        assert not at.toggle
        declared = get_domain("alignment").evidence_for("bold")
        captions = " ".join(c.value for c in at.caption)
        assert captions.count("not on disk") == len(declared)

    def test_a_hover_gated_figure_is_shipped_as_a_document(self, fmriprep):
        """The claim the whole per-figure viewer rests on, checked at the exit.

        The real reportlets pause their flicker until ``:hover``, and an SVG
        inside an ``<img>`` can never be hovered — so the SDC figure must reach
        the browser as an iframe *document*, styles intact. This is the fix for
        the frozen before/after figures: an earlier version of this test decoded
        ``st.image``'s data URI, found ``@keyframes`` in it, and passed while
        every hover-gated figure sat still on its "before" frame.
        """
        at = _viewer(str(fmriprep))
        assert "distortion" in at.toggle[0].label, "toggle[0] is no longer the SDC figure"
        at.toggle[0].set_value(True).run()
        assert not at.exception

        (frame,) = at.get("iframe")
        assert ":hover" in frame.proto.srcdoc and "@keyframes" in frame.proto.srcdoc
        assert not _images(at), (
            "the hover-gated figure also went out as an <img>, which is the "
            "form that cannot animate"
        )

    def test_a_hover_gated_figure_cannot_run_its_own_scripts(self):
        """The SVG comes from a tree others may write, and st.iframe grants
        allow-scripts + allow-same-origin. Its markup must reach the browser
        only inside a frame sandboxed with no permissions."""
        from html.parser import HTMLParser

        hostile = (
            '<svg viewBox="0 0 800 200" onload="parent.document.title=1">'
            "<style>svg:hover{x:1}</style><script>parent.document.title=2</script></svg>"
        )
        tags: list[tuple[str, dict[str, str | None]]] = []

        class Outer(HTMLParser):
            def handle_starttag(self, tag, attrs):
                tags.append((tag, dict(attrs)))

        doc = qc_panels._figure_document(hostile)
        Outer().feed(doc)
        assert [t for t, _ in tags] == ["style", "iframe"]  # no svg, no script out here
        frame = tags[1][1]
        assert frame["sandbox"] == ""  # no allow-scripts, no allow-same-origin
        assert frame["srcdoc"] is not None and hostile in frame["srcdoc"]
        assert "aspect-ratio:800/200" in doc  # height from the viewBox

    def test_a_static_figure_stays_a_self_contained_image(self, fmriprep):
        """A figure with no hover gate keeps the data-URI ``<img>`` path.

        Self-containment is what it buys: a data URI has no URL to resolve, and
        under OnDemand's /node/<host>/<port>/ prefix a URL is a bug waiting.
        The decode also guards the file's own styles — an always-running
        animation does run inside an ``<img>``, but only if nothing on the way
        stripped it.
        """
        import base64

        at = _viewer(str(fmriprep))
        assert "coregistration" in at.toggle[1].label.lower(), (
            "toggle[1] is no longer the coregistration figure"
        )
        at.toggle[1].set_value(True).run()
        assert not at.exception
        assert not at.get("iframe"), "a static figure has no need of a document"

        images = _images(at)
        assert images, "the figure was toggled on but no image was emitted"
        url = images[0].proto.imgs[0].url
        assert url.startswith("data:image/svg+xml")
        payload = base64.b64decode(url.split(",", 1)[1]).decode("utf-8", "replace")
        assert "@keyframes" in payload and "animation:" in payload

    def test_it_reports_how_many_figures_it_found(self, fmriprep):
        """The return value is what a caller uses to decide whether to say more."""
        assert (
            qc_panels.evidence_viewer.__doc__
            and "Returns how many" in qc_panels.evidence_viewer.__doc__
        )

    def test_a_domain_with_no_figures_renders_nothing(self, fmriprep):
        def script():
            from duckbrain.core.qc_domains import get_domain
            from duckbrain.gui import qc_panels

            shown = qc_panels.evidence_viewer(
                "/nonexistent", get_domain("signal"), "sub-010_task-rest_bold"
            )
            import streamlit as st

            st.write(f"shown={shown}")

        at = AppTest.from_function(script, default_timeout=30).run()
        assert not at.exception
        assert not at.caption
        assert not at.toggle


@pytest.fixture
def reports(tmp_path):
    """An MRIQC report for one run and an fMRIPrep report for its subject.

    Both name a figure beside them, because the size the panel promises is the
    document *plus* what it draws on — a report counted at its own file size
    would understate the spend by an order of magnitude.
    """
    mriqc = tmp_path / "mriqc"
    (mriqc / "figures").mkdir(parents=True)
    (mriqc / "figures" / "carpet.svg").write_text(FIGURE_SVG)
    (mriqc / "sub-010_task-rest_run-1_bold.html").write_text(
        '<html><body><img src="./figures/carpet.svg"/></body></html>'
    )

    fmriprep = tmp_path / "fmriprep"
    (fmriprep / "sub-010" / "figures").mkdir(parents=True)
    (fmriprep / "sub-010" / "figures" / "dseg.svg").write_text(FIGURE_SVG)
    (fmriprep / "sub-010.html").write_text(
        '<html><body><object data="./sub-010/figures/dseg.svg"></object></body></html>'
    )
    return mriqc, fmriprep


def _reports_script(mriqc_dir, fmriprep_dir, run_key):
    import streamlit as st

    from duckbrain.gui import qc_panels

    st.write(f"offered={qc_panels.full_report_panel(mriqc_dir, fmriprep_dir, run_key)}")


def _report_panel(mriqc_dir, fmriprep_dir, run_key="sub-010_task-rest_run-1_bold"):
    return AppTest.from_function(
        _reports_script,
        kwargs={
            "mriqc_dir": str(mriqc_dir),
            "fmriprep_dir": str(fmriprep_dir),
            "run_key": run_key,
        },
        default_timeout=30,
    ).run()


class TestFullReportPanel:
    def test_nothing_is_loaded_on_arrival(self, reports):
        """~80 MB read into the server's RAM is a cost the reviewer chooses."""
        at = _report_panel(*reports)
        assert not at.exception
        assert at.toggle, "no report was offered"
        assert all(t.value is False for t in at.toggle)
        assert not at.get("iframe")

    def test_the_size_is_named_before_it_is_spent(self, reports):
        at = _report_panel(*reports)
        assert all("MB" in c.value for c in at.caption)

    def test_the_size_counts_the_figures_not_just_the_document(self, reports):
        """A report is small; what it draws on is not. Naming the file's own size
        would promise 0.0 MB and then spend fifteen."""
        mriqc, _ = reports
        report = mriqc / "sub-010_task-rest_run-1_bold.html"
        assert qc_panels._payload_bytes_cached.__wrapped__(str(report), (0.0, 0)) == (
            report.stat().st_size + len(FIGURE_SVG)
        )

    def test_both_tools_are_offered_for_one_run(self, reports):
        at = _report_panel(*reports)
        assert at.markdown[-1].value == "offered=2"
        labels = " ".join(t.label for t in at.toggle)
        assert "MRIQC" in labels and "fMRIPrep" in labels

    def test_the_session_report_beats_the_subject_one(self, reports):
        """fMRIPrep keys by subject *or* by subject and session. Matching the
        looser key when the tighter file exists hands over another session."""
        mriqc, fmriprep = reports
        (fmriprep / "sub-010_ses-02.html").write_text("<html><body>ses 2</body></html>")
        at = _report_panel(mriqc, fmriprep, run_key="sub-010_ses-02_task-rest_run-1_bold")
        assert any("sub-010_ses-02" in t.label for t in at.toggle)
        assert not any(t.label.endswith("sub-010") for t in at.toggle)

    def test_a_run_with_no_report_is_told_so(self, tmp_path):
        at = _report_panel(tmp_path / "mriqc", tmp_path / "fmriprep")
        assert not at.exception
        assert at.markdown[-1].value == "offered=0"
        assert not at.toggle
        assert any("Neither tool has written" in c.value for c in at.caption)

    def test_opening_one_embeds_the_report_with_its_figure_served(self, reports):
        """The point of the panel, end to end: the document reaches the browser
        and the figure it names is a URL the app really serves."""
        at = _report_panel(*reports)
        at.toggle[0].set_value(True).run()
        assert not at.exception
        (frame,) = at.get("iframe")
        assert "./figures/carpet.svg" not in frame.proto.srcdoc
        assert "/media/" in frame.proto.srcdoc


class TestFmriprepReportKeys:
    def test_a_sessionless_run_asks_only_for_the_subject(self):
        assert qc_panels._fmriprep_report_keys("sub-015_task-rest_run-1_bold") == ["sub-015"]

    def test_a_session_run_asks_for_both_most_specific_first(self):
        assert qc_panels._fmriprep_report_keys("sub-015_ses-01_task-rest_bold") == [
            "sub-015_ses-01",
            "sub-015",
        ]

    def test_a_key_with_no_subject_asks_for_nothing(self):
        """Rather than building ``sub-None`` and globbing for it."""
        assert qc_panels._fmriprep_report_keys("bold") == []


class TestSizeNote:
    @pytest.mark.parametrize("n,expected", [(1, "1 figure"), (2, "2 figures")])
    def test_it_agrees_with_itself_about_number(self, n, expected):
        assert expected in qc_panels._size_note(1_000_000, n)

    def test_bytes_are_reported_in_megabytes(self):
        assert "1.5 MB" in qc_panels._size_note(1_500_000, 1)


def test_the_panels_module_is_importable_without_a_runtime():
    """It must be safe to import from a test or a script, not only from a page."""
    assert Path(qc_panels.__file__).exists()


# ---------------------------------------------------------------------------
# The metrics cache
# ---------------------------------------------------------------------------

import json
import os


class TestMetricsCache:
    """A second MRIQC run into the same directory must reach the page.

    Driven by calling the cached function directly rather than under ``AppTest``:
    the staleness reproduces in bare Python, and putting a page in between only
    adds ways for this to pass for the wrong reason — ``scope_bar`` turns an empty
    frame into a warning path.
    """

    def test_a_rerun_of_mriqc_is_not_served_the_previous_numbers(self, tmp_path):
        mriqc = tmp_path / "mriqc"
        mriqc.mkdir()
        metrics = mriqc / "sub-010_task-rest_run-1_bold.json"
        metrics.write_text(json.dumps({"bids_name": metrics.stem, "tsnr": 40.0}))

        # The cache is process-wide, and tmp_path keys differ per test only by
        # accident of the path. Clearing makes that independent of luck.
        qc_panels._load_metrics.clear()
        before = qc_panels._fingerprint_of(mriqc, "*_bold.json")
        first = qc_panels._load_metrics(str(mriqc), "bold", before)
        assert first["tsnr"].tolist() == [40.0]

        metrics.write_text(json.dumps({"bids_name": metrics.stem, "tsnr": 41.0}))
        # Moved explicitly rather than left to the rewrite: an overwrite inside
        # the same second can leave st_mtime exactly where it was, and with the
        # file count unchanged the mtime is the only half of the fingerprint that
        # can move at all.
        moved = metrics.stat().st_mtime + 10
        os.utime(metrics, (moved, moved))

        after = qc_panels._fingerprint_of(mriqc, "*_bold.json")
        assert after != before, "the fingerprint did not move — this tests nothing"

        # The value and not the row count: a count survives every rewrite that
        # does not add a file, which is what an ordinary MRIQC re-run is.
        second = qc_panels._load_metrics(str(mriqc), "bold", after)
        assert second["tsnr"].tolist() == [41.0], (
            "served the previous MRIQC run: the fingerprint is not reaching the cache key"
        )


class TestMotionCache:
    """Motion sat uncached directly below the cached metrics load — `#42.1`.

    Same shape as ``TestMetricsCache`` above and for the same reason: the
    staleness reproduces in bare Python, and a page in between only adds ways to
    pass for the wrong reason.
    """

    @staticmethod
    def _confounds(fmriprep, fd):
        func = fmriprep / "sub-010" / "func"
        func.mkdir(parents=True, exist_ok=True)
        tsv = func / "sub-010_task-rest_run-1_desc-confounds_timeseries.tsv"
        tsv.write_text("framewise_displacement\tcsf\n" + "".join(f"{v}\t1.0\n" for v in fd))
        return tsv

    def test_a_rerun_of_fmriprep_is_not_served_the_previous_numbers(self, tmp_path):
        fmriprep = tmp_path / "fmriprep"
        tsv = self._confounds(fmriprep, [0.1, 0.1])

        qc_panels._load_motion.clear()
        before = qc_panels._fingerprint_of(fmriprep, qc_report.CONFOUNDS_GLOB)
        first = qc_panels._load_motion(str(fmriprep), 0.5, before)
        assert first["mean_fd"].tolist() == [pytest.approx(0.1)]

        self._confounds(fmriprep, [0.3, 0.3])
        moved = tsv.stat().st_mtime + 10
        os.utime(tsv, (moved, moved))

        after = qc_panels._fingerprint_of(fmriprep, qc_report.CONFOUNDS_GLOB)
        assert after != before, "the fingerprint did not move — this tests nothing"
        second = qc_panels._load_motion(str(fmriprep), 0.5, after)
        assert second["mean_fd"].tolist() == [pytest.approx(0.3)], (
            "served the previous fMRIPrep run: the fingerprint is not reaching the cache key"
        )

    def test_a_new_fd_threshold_is_not_served_the_old_percentage(self, tmp_path):
        """``fd_threshold`` decides ``pct_high_motion``, so it is a key and not
        a nuisance parameter — the QC settings expose it as a slider."""
        fmriprep = tmp_path / "fmriprep"
        self._confounds(fmriprep, [0.1, 0.9])

        qc_panels._load_motion.clear()
        fingerprint = qc_panels._fingerprint_of(fmriprep, qc_report.CONFOUNDS_GLOB)
        lenient = qc_panels._load_motion(str(fmriprep), 0.5, fingerprint)
        strict = qc_panels._load_motion(str(fmriprep), 0.05, fingerprint)

        assert lenient["pct_high_motion"].tolist() == [50.0]
        assert strict["pct_high_motion"].tolist() == [100.0]


class TestSmallBatchGate:
    """Below ``min_runs_for_flags`` the IQR fence stands down; diffusion's NDC rules do not."""

    @staticmethod
    def _flagged():
        import pandas as pd

        return pd.DataFrame(
            {
                "raw_neighbor_corr_outlier": [True, False],
                "snr_b0_min_outlier": [False, True],
                "is_outlier": [True, True],
            }
        )

    def test_diffusion_keeps_its_ndc_flags(self):
        out = qc_panels._clear_fence_flags(self._flagged(), "dwi")
        assert out["raw_neighbor_corr_outlier"].tolist() == [True, False]
        assert out["snr_b0_min_outlier"].tolist() == [False, False]
        assert out["is_outlier"].tolist() == [True, False]

    def test_other_modalities_clear_everything(self):
        out = qc_panels._clear_fence_flags(self._flagged(), "bold")
        assert not out["is_outlier"].any()
        assert not out["raw_neighbor_corr_outlier"].any()

    def test_the_input_is_not_modified(self):
        frame = self._flagged()
        qc_panels._clear_fence_flags(frame, "bold")
        assert frame["is_outlier"].all()
