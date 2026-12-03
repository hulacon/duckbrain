"""Audit 261202 F-58: core.qc hardening (non-dict IQM JSON, infinite IQMs)."""

import json

import pandas as pd

from duckbrain.core.qc import detect_outliers, load_mriqc_metrics


def test_a_non_dict_iqm_file_is_skipped_not_fatal(tmp_path):
    good = tmp_path / "sub-01" / "func" / "sub-01_task-a_bold.json"
    good.parent.mkdir(parents=True)
    good.write_text(json.dumps({"tsnr": 50.0}))
    (good.parent / "sub-01_task-b_bold.json").write_text("[1, 2, 3]")
    df = load_mriqc_metrics(tmp_path)
    assert df["tsnr"].tolist() == [50.0]


def test_infinite_values_do_not_disable_a_column(tmp_path):
    """Three infs put the upper quartile at inf: the fence went infinite and
    the column flagged nothing, the 50 included."""
    inf = float("inf")
    df = pd.DataFrame({"snr": [0.9, 1.0, 1.0, 1.1, 1.2, 50.0, inf, inf, inf]})
    flags = detect_outliers(df, iqm_columns=["snr"])["snr_outlier"].tolist()
    assert flags == [False] * 5 + [True] * 4
