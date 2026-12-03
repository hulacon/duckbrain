"""SLURM queries that cannot run, or do not answer, read as no answer (audit 261202 F-38).

``known_partitions`` and ``_sacctmgr`` always had a timeout and an OSError
guard; ``list_jobs``, ``job_status`` and ``job_history`` had neither. A hung
controller froze every board refresh, and off the cluster ``list_jobs``
raised FileNotFoundError where its docstring promised ``[]``.
"""

import subprocess

import pytest

import duckbrain.slurm.monitor as M


def _hung(args, **kwargs):
    assert kwargs.get("timeout"), f"{args[0]} was run without a timeout"
    raise subprocess.TimeoutExpired(args, kwargs["timeout"])


def _absent(args, **kwargs):
    raise FileNotFoundError(2, "No such file or directory", args[0])


@pytest.mark.parametrize("failure", [_hung, _absent], ids=["hung", "absent"])
def test_queries_answer_nothing_rather_than_hang_or_raise(monkeypatch, failure):
    monkeypatch.setattr(M.subprocess, "run", failure)
    monkeypatch.setenv("USER", "someone")
    assert M.list_jobs() == []
    assert M.job_status("123") is None
    assert M.job_history() == []
