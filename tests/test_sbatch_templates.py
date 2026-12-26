"""sbatch template rendering — session handling and shared-FS log paths."""

import pytest

from duckbrain.slurm.templates import build_context, render_sbatch

BASE_PATHS = {
    "work_dir": "/tmp",
    "log_dir": "/projects/study/logs",
    "bids_dir": "/projects/study",
    "derivatives_dir": "/projects/study/derivatives",
}


def _cfg():
    return {
        "paths": dict(BASE_PATHS, nordic_toolbox_dir="/projects/study/NORDIC"),
        "slurm": {},
        "containers": {},
        "fmriprep": {"nprocs": 8, "mem_gb": 32},
        "nordic": {"matlab_module": "matlab/R2024a", "excluded_nodes": ""},
    }


# What the dcm2bids job needs for the conversion check it ends with.
_CHECK = dict(
    min_bold_volumes=2,
    check_results_dir="/l/conversion_checks",
    src_dir="/s/src",
    python_cmd="/usr/bin/python3",
)

# A minimal valid context per template, for tests that vary one toggle at a time.
_TEMPLATE_DEFAULTS = {
    "project_step": dict(
        subject="01",
        session="1",
        step_name="clean",
        step_label="Clean",
        options={"partition": "gpu", "requeue": ""},
        script_path="/data/my study/code/clean.sh",
        in_bash=True,
        step_args=["sub-01"],
        step_env={"WORD": "a b"},
        code_files=[("/data/my study/code/clean.sh", "0" * 64)],
        checkouts=[("tool", "/shared/a tool", "0" * 40)],
        files=[("model", "/shared/a model.pth", "0" * 64)],
        record="{}",
        record_file="/data/my study/derivatives/clean/provenance/sub-01",
        output_dir="/data/my study/derivatives/clean",
    ),
    "dcm2bids": dict(
        subject="04",
        session="01",
        dicom_dir="/d",
        config_json="/c.json",
        config_json_dir="/",
        container_path="/x.sif",
        force=False,
        **_CHECK,
    ),
    "fmriprep": dict(
        subject="04",
        session="01",
        bids_dir="/b",
        output_dir="/projects/study/derivatives/fmriprep",
        container_path="/x.sif",
        fs_license="/l",
        fs_license_dir="/",
        output_spaces=["func"],
        filter_file="",
        anat_only=False,
        derivatives="",
        mem_gb=40,
    ),
    "mriqc": dict(subject="04", session="01", container_path="/x.sif", mem_gb=8),
    "qsiprep": dict(
        subject="04",
        session="01",
        bids_dir="/b",
        output_dir="/projects/study/derivatives/qsiprep",
        container_path="/x.sif",
        fs_license="/l",
        fs_license_dir="/",
        output_resolution=2.0,
        anatomical_reference="sessionwise",
        mem_gb=40,
    ),
    "nordic_denoise": dict(
        subject="04",
        session="01",
        bold_files=["/b/sub-04/ses-01/func/a_bold.nii.gz", "/b/sub-04/ses-01/func/b_bold.nii.gz"],
        scripts_dir="/s",
    ),
    "nordic_bids_input": dict(subject="04", session="01", python_cmd="/usr/bin/python3"),
    "gnc": dict(
        subject="04",
        session="01",
        tasks=[["a"], ["b", "c"]],
        plan_file="/l/plan.json",
        fsl_module="fsl",
        src_dir="/s/src",
        python_cmd="/usr/bin/python3",
    ),
    "freesurfer_recon": dict(
        subject="04",
        session="",
        fs_bin_dir="/packages/freesurfer/8.2.0/bin",
        fs_version="8.2.0",
        fs_license_file="/l",
        subjects_dir="/projects/study/derivatives/fmriprep/sourcedata/freesurfer/.recon-staging/sub-04",
        import_dir="/projects/study/derivatives/fmriprep/sourcedata/freesurfer",
        t1w_files=["/projects/study/sub-04/ses-01/anat/sub-04_ses-01_T1w.nii.gz"],
        t2w_file="",
        seg_prior="synthseg",
        t1w_dir="",
        fastsurfer_container="",
        fastsurfer_version="",
    ),
}


def _dcm2bids(session, force=False):
    ctx = build_context(
        _cfg(),
        "dcm2bids",
        subject="04",
        session=session,
        dicom_dir="/projects/study/sourcedata/sub-04/dicom",
        config_json="/projects/study/sourcedata/sub-04/dcm2bids_config.json",
        config_json_dir="/projects/study/sourcedata/sub-04",
        container_path="/c/dcm2bids.sif",
        force=force,
        **_CHECK,
    )
    return render_sbatch("dcm2bids", ctx)


def test_dcm2bids_force_passes_clobber_so_it_overwrites_bids_output():
    """force has to carry --clobber, not just --force_dcm2bids.

    The two flags clobber different things: --force_dcm2bids overwrites the
    temporary dcm2niix output, --clobber overwrites the BIDS output. dcm2bids
    skips any destination file that already exists unless --clobber is given, so
    with only the first flag a reconvert re-ran dcm2niix, wrote nothing, and
    exited 0 — the checkbox said "Force overwrite existing BIDS output" and
    overwrote none of it.
    """
    script = _dcm2bids("", force=True)
    assert "--clobber" in script, (
        "without --clobber dcm2bids skips existing outputs and the reconvert is a no-op"
    )
    assert "--force_dcm2bids" in script


def test_dcm2bids_without_force_clobbers_nothing():
    script = _dcm2bids("", force=False)
    assert "--clobber" not in script
    assert "--force_dcm2bids" not in script


def test_dcm2bids_omits_session_flag_when_single_session():
    # Regression: an empty -s value makes dcm2bids exit 2 (argparse error).
    script = _dcm2bids("")
    assert " -s " not in script
    assert "\n  -s" not in script
    assert "--job-name=dcm2bids_04\n" in script


def test_dcm2bids_includes_session_flag_when_multi_session():
    script = _dcm2bids("01")
    assert "-s 01" in script
    assert "--job-name=dcm2bids_04_01" in script


@pytest.mark.parametrize(
    "step,ctx_extra",
    [
        (
            "dcm2bids",
            dict(
                subject="04",
                session="",
                dicom_dir="/d",
                config_json="/c.json",
                config_json_dir="/",
                container_path="/x.sif",
                force=False,
                **_CHECK,
            ),
        ),
        (
            "fmriprep",
            dict(
                subject="04",
                session="",
                bids_dir="/b",
                output_dir="/o",
                container_path="/x",
                fs_license="/l",
                fs_license_dir="/",
                output_spaces=["func"],
                filter_file="",
                anat_only=False,
                derivatives="",
                mem_gb=40,
            ),
        ),
        ("mriqc", dict(subject="04", session="", container_path="/x", mem_gb=8)),
        (
            "qsiprep",
            dict(
                subject="04",
                session="",
                bids_dir="/b",
                output_dir="/o",
                container_path="/x",
                fs_license="/l",
                fs_license_dir="/",
                output_resolution=2.0,
                anatomical_reference="first-lex",
                mem_gb=40,
            ),
        ),
    ],
)
def test_logs_go_to_shared_log_dir_not_tmp(step, ctx_extra):
    ctx = build_context(_cfg(), step, **ctx_extra)
    script = render_sbatch(step, ctx)
    out_line = next(line for line in script.splitlines() if "--output" in line)
    assert "/projects/study/logs/" in out_line
    assert "/tmp/logs" not in out_line


def _fmriprep(**extra):
    kwargs = dict(
        subject="04",
        session="",
        bids_dir="/b",
        output_dir="/projects/study/derivatives/fmriprep",
        container_path="/x",
        fs_license="/l",
        fs_license_dir="/",
        output_spaces=["func"],
        filter_file="",
        anat_only=False,
        derivatives="",
        mem_gb=40,
    )
    kwargs.update(extra)
    return render_sbatch("fmriprep", build_context(_cfg(), "fmriprep", **kwargs))


def test_fmriprep_creates_output_dir_before_bind():
    # Regression: Singularity requires the bind source to pre-exist, so the
    # output dir must be mkdir'd before `singularity run`.
    script = _fmriprep()
    lines = script.splitlines()
    mkdir_i = next(
        i
        for i, line in enumerate(lines)
        if "mkdir" in line and "/projects/study/derivatives/fmriprep" in line
    )
    run_i = next(i for i, line in enumerate(lines) if line.startswith("singularity run"))
    assert mkdir_i < run_i


def test_fmriprep_templateflow_home_is_per_job():
    # Regression: a shared node-local TemplateFlow home races when two jobs land
    # on the same node. It must live under the per-job WORK_DIR.
    script = _fmriprep()
    tf_line = next(line for line in script.splitlines() if "TEMPLATEFLOW_HOME=" in line)
    assert "$WORK_DIR/templateflow" in tf_line


def test_fmriprep_custom_flags_appended():
    script = _fmriprep(extra_flags="--fs-no-reconall --dummy-scans 2")
    assert "--fs-no-reconall --dummy-scans 2" in script


def test_fmriprep_no_custom_flags_when_absent():
    # StrictUndefined must not trip when extra_flags is omitted entirely.
    script = _fmriprep()
    assert "--skip-bids-validation --notrack" in script


def _binds(script, path):
    return [line for line in script.splitlines() if line.strip().startswith(f"-B {path}:")]


def test_fmriprep_anat_reuse_does_not_rebind_output_dir():
    # Regression: --derivatives points at the output dir itself, which line 30
    # already binds read-write. Binding it again read-only made Singularity warn
    # ("destination is already in the mount point list") and drop one of the two;
    # had it dropped the read-write bind, fMRIPrep could not write its outputs.
    out = "/projects/study/derivatives/fmriprep"
    script = _fmriprep(derivatives=out)
    assert len(_binds(script, out)) == 1
    assert ":ro" not in _binds(script, out)[0]
    assert f"--derivatives {out}" in script  # the flag itself still goes out


def test_fmriprep_binds_derivatives_when_distinct_from_output():
    # A genuinely separate derivatives tree still needs its own read-only bind.
    script = _fmriprep(derivatives="/projects/study/derivatives/anat_only")
    binds = _binds(script, "/projects/study/derivatives/anat_only")
    assert len(binds) == 1
    assert binds[0].endswith(":ro \\")


# ---- DB-011: paths are shell arguments, and users pick the paths -------------
#
# Not hypothetical: /projects/lcni/dcm/hulacon/Hutchinson/New Program is a real
# LCNI export with a space in its name, one Setup form away from a rendered
# sbatch. Unquoted it becomes two arguments and the job fails obscurely.

import shlex

#: A path exercising everything bash treats specially, plus a space.
NASTY = "/projects/My Study (v2)/it's here/$HOME`x`/data*"


def _nasty_cfg():
    return {
        "paths": {
            "work_dir": f"{NASTY}/work",
            "log_dir": f"{NASTY}/logs",
            "bids_dir": f"{NASTY}/bids",
            "derivatives_dir": f"{NASTY}/derivatives",
            "nordic_toolbox_dir": f"{NASTY}/NORDIC",
        },
        "slurm": {},
        "containers": {},
        "fmriprep": {"nprocs": 8, "mem_gb": 32},
        "nordic": {"matlab_module": "matlab/R2024a", "excluded_nodes": ""},
    }


def _singularity_argv(script):
    """argv of the singularity invocation, as bash would split it."""
    joined = script.replace("\\\n", " ")
    line = next(line for line in joined.splitlines() if line.startswith("singularity run"))
    return shlex.split(line)


def test_dcm2bids_survives_a_path_with_spaces_and_metacharacters():
    ctx = build_context(
        _nasty_cfg(),
        "dcm2bids",
        subject="04",
        session="01",
        dicom_dir=f"{NASTY}/sourcedata/sub-04/dicom",
        config_json=f"{NASTY}/cfg.json",
        config_json_dir=NASTY,
        container_path=f"{NASTY}/dcm2bids.sif",
        force=False,
        **_CHECK,
    )
    argv = _singularity_argv(render_sbatch("dcm2bids", ctx))

    # Each path is exactly ONE argument, with its metacharacters intact.
    assert f"{NASTY}/sourcedata/sub-04/dicom" in argv
    assert f"{NASTY}/bids" in argv
    assert f"{NASTY}/cfg.json" in argv
    # A bind spec is one argument, not three.
    assert f"{NASTY}/bids:{NASTY}/bids" in argv


def test_fmriprep_survives_a_path_with_spaces_and_metacharacters():
    ctx = build_context(
        _nasty_cfg(),
        "fmriprep",
        subject="04",
        session="01",
        bids_dir=f"{NASTY}/bids",
        output_dir=f"{NASTY}/out",
        container_path=f"{NASTY}/fmriprep.sif",
        fs_license=f"{NASTY}/license.txt",
        fs_license_dir=NASTY,
        output_spaces=["MNI152NLin2009cAsym:res-2", "func"],
        filter_file=f"{NASTY}/filter.json",
        anat_only=False,
        derivatives="",
        mem_gb=40,
    )
    argv = _singularity_argv(render_sbatch("fmriprep", ctx))

    assert f"{NASTY}/bids" in argv
    assert f"{NASTY}/out" in argv
    assert f"{NASTY}/license.txt" in argv
    assert f"{NASTY}/filter.json" in argv
    assert argv[argv.index("--output-spaces") + 1] == "MNI152NLin2009cAsym:res-2"


def _bind_sources(argv):
    return [argv[i + 1].split(":")[0] for i, a in enumerate(argv) if a == "-B"]


def _visible(path, argv):
    """Whether *path* exists inside the container: some bind covers it."""
    return any(path == src or path.startswith(src.rstrip("/") + "/") for src in _bind_sources(argv))


@pytest.mark.parametrize("step", ["fmriprep", "qsiprep"])
def test_the_bids_filter_file_is_visible_inside_the_container(step):
    """duckbrain writes the filter into <project>/code/logs. Nothing else binds
    that (under use_nordic, bids_dir is the nordic input tree), so the
    container could not open the file it was told to read."""
    filt = "/projects/study/code/logs/bids_filter_04_01.json"
    ctx = build_context(
        _cfg(),
        step,
        **dict(
            _TEMPLATE_DEFAULTS[step],
            bids_dir="/projects/study/derivatives/nordic/bids_format",
            filter_file=filt,
            # The defaults' "/" would bind the whole filesystem and hide the gap.
            fs_license="/opt/fs/license.txt",
            fs_license_dir="/opt/fs",
        ),
    )
    argv = _singularity_argv(render_sbatch(step, ctx))
    assert filt in argv
    assert _visible(filt, argv)


def test_build_fmriprep_command_binds_a_callers_filter_file():
    from duckbrain.core.fmriprep import build_fmriprep_command

    cmd = build_fmriprep_command(
        "/b", "/o", "/w", "04", "/c/f.simg", "/opt/lic.txt", bids_filter_file="/elsewhere/f.json"
    )
    assert _visible("/elsewhere/f.json", cmd)


def test_mriqc_survives_a_path_with_spaces_and_metacharacters():
    ctx = build_context(
        _nasty_cfg(),
        "mriqc",
        subject="04",
        session="01",
        container_path=f"{NASTY}/mriqc.sif",
        mem_gb=8,
    )
    argv = _singularity_argv(render_sbatch("mriqc", ctx))
    assert f"{NASTY}/bids" in argv


def _flag_lines_outside_a_command(script):
    """Logical lines that begin with a flag, i.e. flags that fell out of a command.

    Splices the backslash continuations the way bash does, so what comes back is
    the list of commands the shell would actually run.
    """
    spliced = script.replace("\\\n", " ").splitlines()
    return [line.strip() for line in spliced if line.strip().startswith("-")]


@pytest.mark.parametrize(
    "step,extra",
    [
        # Both toggles that gate a comment-adjacent branch, in both positions.
        ("dcm2bids", dict(force=True)),
        ("dcm2bids", dict(force=False)),
        ("dcm2bids", dict(force=True, bids_validate=False)),
        ("fmriprep", dict(derivatives="/projects/study/derivatives/fmriprep")),
        ("fmriprep", dict(derivatives="/projects/study/derivatives/anat", anat_only=True)),
        ("fmriprep", dict(derivatives="", extra_flags="--use-syn-sdc")),
        ("fmriprep", dict(derivatives="/d", extra_flags="--use-syn-sdc")),
        (
            "fmriprep",
            dict(
                gnc_map="/d/gnc/map.json",
                gnc_binds=["/p/a.py:/app/a.py:ro", "/d/gnc:/d/gnc:ro"],
                gnc_checksums="/p/SHA256SUMS",
            ),
        ),
        ("gnc", {}),
        ("mriqc", {}),
        # Both sides of qsiprep's two mid-command branches (session, extra_flags).
        ("qsiprep", {}),
        ("qsiprep", dict(session="")),
        ("qsiprep", dict(extra_flags="--separate-all-dwis")),
        ("qsiprep", dict(session="", extra_flags="--dwi-only")),
        ("nordic_denoise", {}),
        ("nordic_bids_input", {}),
        # Both sides of the recon template's T2 branch, which sits mid-command.
        ("freesurfer_recon", {}),
        ("freesurfer_recon", dict(t2w_file="/projects/study/sub-04/anat/sub-04_T2w.nii.gz")),
    ],
)
def test_no_comment_breaks_a_line_continuation(step, extra):
    """A flag can never be a command, so a flag starting a line means the command
    above it ended early.

    A Jinja comment renders to nothing but still emits its own trailing newline.
    Parked between two continued lines that blank line terminates the command at
    the backslash above it, and every flag after it becomes a separate command
    that bash reports as "not found". It cost fMRIPrep `--skip-bids-validation
    --notrack` on exactly the anat-reuse job — the comment sat inside the
    `derivatives` branch, so ses-01 was fine and ses-02+ failed BIDS validation —
    and cost dcm2bids `--bids_validate --force_dcm2bids --clobber` on every job.

    Keep template comments above `singularity run`, never inside it.
    """
    ctx = build_context(_cfg(), step, **dict(_TEMPLATE_DEFAULTS[step], **extra))
    assert _flag_lines_outside_a_command(render_sbatch(step, ctx)) == []


@pytest.mark.parametrize(
    "step,extra",
    [
        (
            "dcm2bids",
            dict(
                subject="04",
                session="01",
                dicom_dir=NASTY,
                config_json=f"{NASTY}/c.json",
                config_json_dir=NASTY,
                container_path=f"{NASTY}/x.sif",
                force=False,
                min_bold_volumes=2,
                check_results_dir=f"{NASTY}/checks",
                src_dir=f"{NASTY}/src",
                python_cmd=f"{NASTY}/python",
            ),
        ),
        (
            "fmriprep",
            dict(
                subject="04",
                session="01",
                bids_dir=NASTY,
                output_dir=NASTY,
                container_path=NASTY,
                fs_license=NASTY,
                fs_license_dir=NASTY,
                output_spaces=["func"],
                filter_file="",
                anat_only=False,
                derivatives="",
                mem_gb=40,
            ),
        ),
        ("mriqc", dict(subject="04", session="01", container_path=NASTY, mem_gb=8)),
        (
            "qsiprep",
            dict(
                subject="04",
                session="01",
                bids_dir=NASTY,
                output_dir=NASTY,
                container_path=NASTY,
                fs_license=NASTY,
                fs_license_dir=NASTY,
                output_resolution=2.0,
                anatomical_reference="sessionwise",
                mem_gb=40,
            ),
        ),
        (
            "nordic_denoise",
            dict(
                subject="04", session="01", bold_files=[f"{NASTY}/a_bold.nii.gz"], scripts_dir=NASTY
            ),
        ),
        ("nordic_bids_input", dict(subject="04", session="01", python_cmd="/usr/bin/python3")),
        (
            "freesurfer_recon",
            dict(
                subject="04",
                session="",
                fs_bin_dir="/packages/freesurfer/8.2.0/bin",
                fs_version="8.2.0",
                fs_license_file=NASTY,
                subjects_dir=f"{NASTY}/.recon-staging/sub-04",
                import_dir=NASTY,
                t1w_files=[f"{NASTY}/sub-04_T1w.nii.gz"],
                t2w_file=f"{NASTY}/sub-04_T2w.nii.gz",
            ),
        ),
    ],
)
def test_rendered_scripts_are_parseable_shell(step, extra):
    """Every shell command line must tokenize.

    An apostrophe in a path leaves an unbalanced quote, and bash then fails on a
    line unrelated to the one at fault. `#SBATCH` directives are excluded on
    purpose: Slurm parses those, not bash, so metacharacters there are fine and
    quoting them would put literal quotes in the value.
    """
    script = render_sbatch(step, build_context(_nasty_cfg(), step, **extra))
    # Tokenize the remainder whole rather than line by line: a quoted heredoc-ish
    # block (the Python snippet in nordic_bids_input) legitimately spans lines.
    body = "\n".join(
        line for line in script.replace("\\\n", " ").splitlines() if not line.startswith("#")
    )
    shlex.split(body, comments=False)


def test_nordic_bids_input_does_not_interpolate_into_the_python_literal():
    """It rendered into a bash-double-quoted string holding Python single-quoted
    literals — two layers, so an apostrophe broke out of the Python string and a
    $ was expanded by bash before Python saw it. Values go via the environment."""
    script = render_sbatch(
        "nordic_bids_input",
        build_context(
            _nasty_cfg(),
            "nordic_bids_input",
            subject="04",
            session="01",
            python_cmd="/usr/bin/python3",
        ),
    )

    assert f"bids_dir='{NASTY}/bids'" not in script
    assert 'os.environ["DUCKBRAIN_BIDS_DIR"]' in script
    # The path appears exactly once, in a quoted export.
    export = next(
        line for line in script.splitlines() if line.startswith("export DUCKBRAIN_BIDS_DIR")
    )
    assert shlex.split(export)[1] == f"DUCKBRAIN_BIDS_DIR={NASTY}/bids"


def test_nordic_denoise_does_not_interpolate_into_the_matlab_literal():
    script = render_sbatch(
        "nordic_denoise",
        build_context(
            _nasty_cfg(),
            "nordic_denoise",
            subject="04",
            session="01",
            bold_files=["/b/a_bold.nii.gz", "/b/b_bold.nii.gz"],
            scripts_dir=NASTY,
        ),
    )

    assert f"addpath('{NASTY}/NORDIC')" not in script
    assert "getenv('DUCKBRAIN_NORDIC_TOOLBOX')" in script


def test_nordic_denoise_fails_when_matlab_fails_or_writes_nothing():
    """Under ``matlab -r "...; exit;"`` an error() skipped the exit, MATLAB read
    EOF at its prompt and returned 0, so a failed denoise reported success.
    ``-batch`` exits non-zero on an uncaught error, and a zero exit still has to
    leave the output file behind."""
    script = render_sbatch(
        "nordic_denoise",
        build_context(
            _cfg(),
            "nordic_denoise",
            subject="04",
            session="01",
            bold_files=["/b/a_bold.nii.gz"],
            scripts_dir="/s",
        ),
    )
    matlab = next(ln for ln in script.splitlines() if ln.lstrip().startswith("matlab "))
    assert " -batch " in matlab and " -r " not in matlab
    assert '[ ! -s "${OUT_DIR}/${BOLD_BASENAME}" ]' in script
    assert script.rstrip().endswith("exit $EXIT_CODE")


def test_extra_flags_stays_an_unquoted_shell_fragment():
    """The one deliberately trusted field: quoting it would collapse several
    flags into a single argument."""
    ctx = build_context(
        _nasty_cfg(),
        "fmriprep",
        subject="04",
        session="",
        bids_dir="/b",
        output_dir="/o",
        container_path="/x",
        fs_license="/l",
        fs_license_dir="/",
        output_spaces=["func"],
        filter_file="",
        anat_only=False,
        derivatives="",
        mem_gb=40,
        extra_flags="--use-syn-sdc --fd-spike-threshold 0.5",
    )
    argv = _singularity_argv(render_sbatch("fmriprep", ctx))
    assert "--use-syn-sdc" in argv
    assert argv[argv.index("--fd-spike-threshold") + 1] == "0.5"


def test_mriqc_reads_raw_bids_even_when_the_project_uses_nordic():
    """MRIQC grades the acquisition, not fMRIPrep's input — see
    ``pipeline.effective_dependencies`` for why that asymmetry is deliberate.

    Unpinned until now: the only MRIQC/NORDIC assertion anywhere was on the
    *dependency*, so a change to the input path would have gone unnoticed. The
    template hardcodes ``paths.bids_dir``, which is the behaviour worth holding —
    pointing MRIQC at denoised data would make its noise IQMs describe the
    denoiser rather than the scan.
    """
    cfg = _cfg()
    cfg["nordic"] = {"use_nordic": True}
    ctx = build_context(cfg, "mriqc", subject="04", session="", container_path="/x", mem_gb=8)
    script = render_sbatch("mriqc", ctx)

    assert "bids_format" not in script
    # The positional BIDS root MRIQC is handed, and the bind that backs it.
    assert '/projects/study "$OUTPUT_DIR" participant' in script
    assert "-B /projects/study:/projects/study:ro" in script


# --- node-local scratch: qualified per project, and cleared when it is done ---
#
# `work_dir` is node-local (/tmp) and every study's subject labels restart at 01,
# so the bare `/tmp/sub-<label>` these templates used to build was one nipype
# cache shared by every project with that label that landed on the same node —
# and nipype serves a cache hit indistinguishably from a computation. Nothing
# removed it either, so it grew until an eviction nobody asked for took it.

import os
import stat
import subprocess
from pathlib import Path

from duckbrain.config import unit_work_dir

SBATCH_TEMPLATES = ["dcm2bids", "fmriprep", "mriqc", "nordic_denoise", "nordic_bids_input"]


def test_no_template_builds_a_scratch_path_out_of_paths_work_dir():
    """The derivation lives in one place (``config.unit_work_dir``, reached via
    ``build_context``), so a template cannot reintroduce the unqualified path.

    A text sweep and not a rendering assertion on purpose: the bug was two
    templates independently spelling ``paths.work_dir ~ "/sub-"``, and a new
    template spelling it a third time is exactly what no per-template test would
    catch.
    """
    from duckbrain.slurm.templates import _get_templates_dir

    for path in sorted(_get_templates_dir().glob("*.sbatch.j2")):
        assert "paths.work_dir" not in path.read_text(), path.name


def _work_dir_line(script):
    return next(line for line in script.splitlines() if line.startswith("WORK_DIR="))


def test_two_projects_sharing_a_subject_label_get_different_scratch():
    """The collision this item exists for: sub-010 in two studies, one node."""
    a, b = _cfg(), _cfg()
    a["paths"]["bids_dir"] = "/projects/hulacon/bhutch/divatten_beta_v2"
    b["paths"]["bids_dir"] = "/projects/hulacon/shared/mmmduck"
    kw = dict(subject="010", session="01", container_path="/x", mem_gb=8)
    first = _work_dir_line(render_sbatch("mriqc", build_context(a, "mriqc", **kw)))
    second = _work_dir_line(render_sbatch("mriqc", build_context(b, "mriqc", **kw)))
    assert first != second
    # ...and each is still recognisable as its project on the node.
    assert "divatten_beta_v2" in first and "mmmduck" in second


def test_scratch_is_stable_across_attempts_of_the_same_unit():
    """Stable per (project, step, unit), never per attempt — a re-run after a
    walltime kill resumes from the cache the killed attempt left behind, which is
    the only reason the tree is worth keeping instead of always wiping it."""
    kw = dict(subject="04", session="01", container_path="/x", mem_gb=8)
    one = _work_dir_line(render_sbatch("mriqc", build_context(_cfg(), "mriqc", **kw)))
    two = _work_dir_line(render_sbatch("mriqc", build_context(_cfg(), "mriqc", **kw)))
    assert one == two


def test_each_step_and_unit_gets_its_own_scratch():
    cfg = _cfg()
    seen = {
        unit_work_dir(cfg, step, subject, session)
        for step in ("fmriprep", "mriqc")
        for subject, session in (("04", "01"), ("04", "02"), ("05", "01"))
    }
    assert len(seen) == 6


def test_a_nordic_fmriprep_run_shares_scratch_with_its_raw_twin():
    """``_build_fmriprep`` hands the template a *derivative* as ``bids_dir`` when
    ``use_nordic`` is on. The scratch qualifier reads the project directory from
    config instead, so flipping the toggle does not silently give one unit two
    caches (nor point two projects' NORDIC runs at one)."""
    cfg = _cfg()
    common = dict(
        subject="04",
        session="01",
        output_dir="/projects/study/derivatives/fmriprep",
        container_path="/x",
        fs_license="/l",
        fs_license_dir="/",
        output_spaces=["func"],
        filter_file="",
        anat_only=False,
        derivatives="",
        mem_gb=40,
    )
    raw = build_context(cfg, "fmriprep", bids_dir="/projects/study", **common)
    nordic = build_context(
        cfg, "fmriprep", bids_dir="/projects/study/derivatives/nordic/bids_format", **common
    )
    assert raw["work_dir"] == nordic["work_dir"]


def _run_rendered(script, tmp_path, *, exit_code=0, crash=None):
    """Execute a rendered sbatch with `singularity` stubbed out.

    Returns the WORK_DIR the script chose, so the caller can ask whether it
    survived. The stub, not the test, writes any crash file — it has to land
    *after* the attempt stamp, the way a real crash does.
    """
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    stub = bindir / "singularity"
    body = "#!/bin/bash\n"
    if crash:
        body += f'mkdir -p "$(dirname {crash})" && touch {crash}\n'
    body += f"exit {exit_code}\n"
    stub.write_text(body)
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

    path = tmp_path / "job.sh"
    path.write_text(script)
    env = {**os.environ, "PATH": f"{bindir}:{os.environ['PATH']}"}
    proc = subprocess.run(["bash", str(path)], env=env, capture_output=True, text=True)
    assert proc.returncode == exit_code, proc.stderr
    return _work_dir_line(script).split("=", 1)[1].strip("'")


#: The two nipype stages that keep a work dir. Both are exercised, because the
#: cleanup guard is duplicated in both templates and a shell conjunction that
#: drifts in one of them fails silently in the direction of never cleaning up.
NIPYPE_STAGES = ["fmriprep", "mriqc", "qsiprep"]


def _stage_script(tmp_path, stage):
    """A rendered script for *stage*, with every path it touches under tmp_path.

    Returns ``(script, derivative_root)`` — the derivative is where the crash
    record goes, since that is where the tool writes it.
    """
    cfg = _cfg()
    cfg["paths"]["work_dir"] = str(tmp_path / "scratch")
    cfg["paths"]["derivatives_dir"] = str(tmp_path / "derivatives")
    out = f"{tmp_path}/derivatives/{stage}"
    extra = dict(subject="04", session="01", container_path="/x", mem_gb=8)
    if stage == "fmriprep":
        extra.update(
            bids_dir="/b",
            output_dir=out,
            fs_license="/l",
            fs_license_dir="/",
            output_spaces=["func"],
            filter_file="",
            anat_only=False,
            derivatives="",
        )
    elif stage == "qsiprep":
        extra.update(
            bids_dir="/b",
            output_dir=out,
            fs_license="/l",
            fs_license_dir="/",
            output_resolution=2.0,
            anatomical_reference="sessionwise",
        )
    return render_sbatch(stage, build_context(cfg, stage, **extra)), out


@pytest.mark.parametrize("stage", NIPYPE_STAGES)
def test_a_finished_run_clears_its_own_scratch(tmp_path, stage):
    """Nothing else ever removed it. It is node-local, nothing downstream reads
    it (the FreeSurfer tree lives under the output dir), and it grew until some
    eviction nobody asked for took it."""
    script, _ = _stage_script(tmp_path, stage)
    work = _run_rendered(script, tmp_path)
    assert not Path(work).exists()


@pytest.mark.parametrize("stage", NIPYPE_STAGES)
def test_a_failed_run_keeps_its_scratch_for_the_next_attempt(tmp_path, stage):
    script, _ = _stage_script(tmp_path, stage)
    work = _run_rendered(script, tmp_path, exit_code=1)
    assert Path(work).is_dir()


@pytest.mark.parametrize("stage", NIPYPE_STAGES)
def test_a_crash_record_keeps_the_scratch_even_though_the_job_exited_zero(tmp_path, stage):
    """The reason cleanup is not keyed on the exit code. A nipype tool runs some
    nodes on the master thread, where a crash never reaches the not-run report —
    the workflow prints success, the process returns 0, and the crash file it
    wrote is the only artifact that disagrees (``consistency._check_tool_crashes``
    has the full mechanism). Wiping the work dir on exit 0 would be trusting
    exactly the signal that lies."""
    script, out = _stage_script(tmp_path, stage)
    work = _run_rendered(script, tmp_path, exit_code=0, crash=f"{out}/logs/crash-x.txt")
    assert Path(work).is_dir()


@pytest.mark.parametrize("stage", ["fmriprep", "qsiprep"])
def test_a_subject_level_crash_record_keeps_the_scratch(tmp_path, stage):
    """Both tools dump a subject workflow's crashes into
    ``<output>/sub-<id>/log/<run_uuid>/``, four levels down: the
    ``-maxdepth 2`` search of the output dir never reached them, so a crashed
    subject node still had its work dir deleted on exit 0."""
    script, out = _stage_script(tmp_path, stage)
    crash = f"{out}/sub-04/log/20261202-120000_0a1b2c3d/crash-x.txt"
    work = _run_rendered(script, tmp_path, exit_code=0, crash=crash)
    assert Path(work).is_dir()


@pytest.mark.parametrize("stage", NIPYPE_STAGES)
def test_a_superseded_crash_record_does_not_block_cleanup(tmp_path, stage):
    """A crash file outlives the attempt that wrote it — it lives in the
    derivative, not the work dir, so an in-place re-run inherits the last one.
    Same staleness problem ``consistency._is_current_crash`` has, answered here
    with -newer against a stamp this attempt touched: only a crash from THIS run
    keeps the tree. Without it the first crash a project ever recorded would
    switch cleanup off for good."""
    script, out = _stage_script(tmp_path, stage)
    stale = Path(out) / "logs" / "crash-old.txt"
    stale.parent.mkdir(parents=True)
    stale.touch()
    os.utime(stale, (0, 0))
    work = _run_rendered(script, tmp_path)
    assert not Path(work).exists()


# ---- freesurfer_recon: stage-then-import, version-gated -----------------------


def _recon_script(**extra):
    ctx = build_context(
        _cfg(), "freesurfer", **dict(_TEMPLATE_DEFAULTS["freesurfer_recon"], **extra)
    )
    return render_sbatch("freesurfer_recon", ctx)


def test_recon_job_name_carries_no_session():
    # Subject-level stage: the name must match what advance_one submits
    # (freesurfer_<sub>) or the cockpit's live-state join goes blind.
    assert "#SBATCH --job-name=freesurfer_04\n" in _recon_script()


def test_recon_inputs_one_i_flag_per_t1w_and_optional_t2():
    script = _recon_script(
        t1w_files=["/p/a_T1w.nii.gz", "/p/b_T1w.nii.gz"], t2w_file="/p/c_T2w.nii.gz"
    )
    assert script.count("-i '") == 0  # sh filter only quotes when needed
    assert script.count("-i /p/a_T1w.nii.gz") == 1
    assert script.count("-i /p/b_T1w.nii.gz") == 1
    assert "-T2 /p/c_T2w.nii.gz -T2pial" in script
    assert "-T2 " not in _recon_script()  # no T2w → no flag at all


def test_recon_verifies_before_importing_and_never_imports_unverified():
    """The import rename must be unreachable except through recon_ok, whose
    conditions mirror core.freesurfer.recon_complete. Existence of
    recon-all.done is NOT one of them: FS8 writes that file on failure too
    (content "1"), which is how pilot job 46358868 imported an OOM-killed
    stub. The gate must read the success format (END_TIME), refuse an error
    file, pin the build-stamp, and see the surfaces fMRIPrep consumes."""
    script = _recon_script()
    assert 'recon_ok "$STAGED"' in script
    assert 'recon_ok "$FINAL"' in script
    assert 'grep -q "^END_TIME" "$1/scripts/recon-all.done"' in script
    assert '[ ! -e "$1/scripts/recon-all.error" ]' in script
    assert "grep -qE -- '-v?8\\.2\\.0([-[:space:]]|$)'" in script
    assert '[ -f "$1/surf/lh.white" ]' in script
    assert '[ -f "$1/mri/aparc+aseg.mgz" ]' in script
    # mv appears once, after the verification gates.
    assert script.count('mv -T "$STAGED" "$FINAL"') == 1
    assert script.index("recon_ok()") < script.index('mv -T "$STAGED" "$FINAL"')


def _staged_complete_recon(staged):
    """A tree recon_ok accepts, so the script takes the import-only branch."""
    for rel in ("surf/lh.white", "surf/rh.white", "surf/lh.pial", "surf/rh.pial"):
        (staged / rel).parent.mkdir(parents=True, exist_ok=True)
        (staged / rel).write_text("x")
    (staged / "mri").mkdir()
    (staged / "mri" / "aparc+aseg.mgz").write_text("x")
    (staged / "scripts").mkdir()
    (staged / "scripts" / "recon-all.done").write_text("END_TIME now\n")
    (staged / "scripts" / "build-stamp.txt").write_text("freesurfer-linux-x86_64-8.2.0\n")


@pytest.mark.skipif(os.geteuid() == 0, reason="root ignores the read-only import dir")
def test_recon_keeps_the_finished_recon_when_the_import_rename_fails(tmp_path):
    """Run for real: the import dir refuses the rename. The script used to
    rm -rf staging anyway and exit 0, destroying a 12-36 h recon."""
    staging, import_dir = tmp_path / "staging", tmp_path / "import"
    staged = staging / "sub-04"
    _staged_complete_recon(staged)
    import_dir.mkdir()
    script = tmp_path / "recon.sbatch"
    script.write_text(
        _recon_script(
            subjects_dir=str(staging), import_dir=str(import_dir), fs_bin_dir="/nonexistent"
        )
    )
    import_dir.chmod(0o555)
    try:
        done = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=60)
    finally:
        import_dir.chmod(0o755)
    assert done.returncode != 0, done.stdout
    assert (staged / "mri" / "aparc+aseg.mgz").is_file()
    assert not (import_dir / "sub-04").exists()


def test_recon_imports_by_renaming_and_clears_staging(tmp_path):
    """The happy path of the same run, so the test above is not vacuous."""
    staging, import_dir = tmp_path / "staging", tmp_path / "import"
    _staged_complete_recon(staging / "sub-04")
    script = tmp_path / "recon.sbatch"
    script.write_text(
        _recon_script(
            subjects_dir=str(staging), import_dir=str(import_dir), fs_bin_dir="/nonexistent"
        )
    )
    done = subprocess.run(["bash", str(script)], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0, done.stdout + done.stderr
    assert (import_dir / "sub-04" / "mri" / "aparc+aseg.mgz").is_file()
    assert not staging.exists()


def test_recon_runs_under_staging_never_the_import_dir():
    script = _recon_script()
    # -sd on the command line is the load-bearing half: the site wrapper is a
    # bare `apptainer exec` and the image's own environment beats a host
    # SUBJECTS_DIR export — pilot job 46350602 proved it by dying on the
    # container's read-only default subjects dir. The export alone is not
    # enough and must never again be the only statement of where to write.
    assert '-sd "$SUBJECTS_DIR_STAGING"' in script
    assert 'export SUBJECTS_DIR="$SUBJECTS_DIR_STAGING"' in script
    # recon-all is invoked from the pinned install, not bare PATH.
    assert "/packages/freesurfer/8.2.0/bin/recon-all" in script


# ---- umask: output a project's other members can still write -----------------


def _first_command(script):
    """The first line bash executes: not blank, not a comment, not a directive."""
    return next(
        line.strip()
        for line in script.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )


def test_every_template_has_a_default_context():
    """The umask sweep below renders each template; a new one must join it."""
    from duckbrain.slurm.templates import _get_templates_dir

    stems = {p.name.removesuffix(".sbatch.j2") for p in _get_templates_dir().glob("*.sbatch.j2")}
    assert stems == set(_TEMPLATE_DEFAULTS)


@pytest.mark.parametrize("step", sorted(_TEMPLATE_DEFAULTS))
def test_a_job_sets_a_group_writable_umask_before_anything_else(step):
    """Under the common umask 022, everything a second project member's job
    writes is read-only to the rest of the group. The umask must be the first
    command: after the #SBATCH block (sbatch stops reading directives at the
    first command), before anything creates a file.
    """
    ctx = build_context(_cfg(), step, **_TEMPLATE_DEFAULTS[step])
    assert _first_command(render_sbatch(step, ctx)) == "umask 0002"


@pytest.mark.parametrize("launcher", ["scripts/launch.sh", "ondemand/template/script.sh.erb"])
def test_the_gui_launchers_set_a_group_writable_umask_before_serving(launcher):
    """The GUI writes into the project itself (project config, QC decisions,
    submitted sbatch scripts), and Slurm creates each job's --output log with
    the submitting process's umask, before the job script's own umask runs.
    """
    from pathlib import Path

    text = (Path(__file__).resolve().parent.parent / launcher).read_text()
    lines = [line.strip() for line in text.splitlines()]
    assert "umask 0002" in lines
    serve = next(i for i, line in enumerate(lines) if line.startswith("streamlit run"))
    assert lines.index("umask 0002") < serve


@pytest.mark.parametrize("step", sorted(_TEMPLATE_DEFAULTS))
def test_every_job_carries_the_projects_tag(step):
    """The Status board picks a project's jobs out of a whole Slurm account by
    this comment, so a template without it is a job no other member can see."""
    from duckbrain.config import project_job_comment

    ctx = build_context(_cfg(), step, **_TEMPLATE_DEFAULTS[step])
    assert f"#SBATCH --comment={project_job_comment(_cfg())}\n" in render_sbatch(step, ctx)


# ---- nordic_denoise: the run list is Python's, and the job is run for real -----


def _run_nordic_task(tmp_path, bold_files, task_id, matlab_writes=True):
    """Render nordic_denoise for *bold_files* and run array task *task_id* with
    a stub ``matlab`` that records which run it was handed."""
    bindir = tmp_path / "bin"
    bindir.mkdir(exist_ok=True)
    stub = bindir / "matlab"
    write = (
        'gz=$(basename "$DUCKBRAIN_BOLD_IN"); gz="${gz%.gz}"; '
        'echo denoised > "$DUCKBRAIN_OUT_DIR/${gz%.nii}.nii.gz"'
    )
    stub.write_text(
        "#!/bin/bash\n"
        f'echo "$DUCKBRAIN_BOLD_IN" >> {tmp_path / "handled.txt"}\n'
        + (write + "\n" if matlab_writes else "")
        + "exit 0\n"
    )
    stub.chmod(0o755)
    cfg = _cfg()
    cfg["paths"] = dict(cfg["paths"], derivatives_dir=str(tmp_path / "derivatives"))
    ctx = build_context(
        cfg, "nordic_denoise", subject="04", session="01", bold_files=bold_files, scripts_dir="/s"
    )
    script = tmp_path / "nordic.sbatch"
    script.write_text(render_sbatch("nordic_denoise", ctx))
    # `module` is a stub too: on a cluster login node the real one would load
    # the real MATLAB ahead of the stub on PATH (and run it).
    (bindir / "module").write_text("#!/bin/bash\nexit 0\n")
    (bindir / "module").chmod(0o755)
    # Lmod reaches a non-interactive bash through BASH_ENV as well as exported
    # functions, so both go.
    env = {
        k: v
        for k, v in os.environ.items()
        if not k.startswith("BASH_FUNC_") and k not in ("BASH_ENV", "ENV")
    }
    env.update(PATH=f"{bindir}:{os.environ['PATH']}", SLURM_ARRAY_TASK_ID=str(task_id))
    done = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, env=env, timeout=60
    )
    handled = tmp_path / "handled.txt"
    return done, handled.read_text().splitlines() if handled.exists() else []


def test_nordic_array_task_n_denoises_the_nth_listed_run_even_with_spaces(tmp_path):
    func = tmp_path / "my study" / "func"
    func.mkdir(parents=True)
    runs = [func / "sub-04_task-a_bold.nii.gz", func / "sub-04_task-b_bold.nii"]
    for r in runs:
        r.write_text("x")
    # A twin get_bold_runs deduplicates is on disk too; the job must not see it.
    (func / "sub-04_task-b_bold.nii.gz").write_text("x")
    done, handled = _run_nordic_task(tmp_path, [str(r) for r in runs], 2)
    assert done.returncode == 0, done.stdout + done.stderr
    assert handled == [str(runs[1])]


def test_nordic_array_task_outside_the_list_fails(tmp_path):
    run = tmp_path / "a_bold.nii.gz"
    run.write_text("x")
    done, handled = _run_nordic_task(tmp_path, [str(run)], 2)
    assert done.returncode != 0 and handled == []


def test_nordic_zero_exit_without_output_fails(tmp_path):
    """F-02's second half, run for real: MATLAB exits 0 and writes nothing."""
    run = tmp_path / "a_bold.nii.gz"
    run.write_text("x")
    done, handled = _run_nordic_task(tmp_path, [str(run)], 1, matlab_writes=False)
    assert handled == [str(run)]
    assert done.returncode == 1
    assert "wrote no" in done.stderr


# ---- audit 261202 F-42 ------------------------------------------------------


@pytest.mark.parametrize(
    "stamp",
    [
        "freesurfer-linux-rocky8_x86_64-8.2.0-20260314-d932c45",  # the real FS8 shape
        "freesurfer-linux-rocky8_x86_64-v8.2.0-20260314-d932c45",
        "freesurfer-linux-rocky8_x86_64-8.2.0beta-20260314-d932c45",
        "freesurfer-linux-centos7_x86_64-7.4.1-20230614-7eb8460",
        "freesurfer-linux-rocky8_x86_64-8.2.0",
    ],
)
def test_the_jobs_stamp_check_agrees_with_recon_complete(tmp_path, stamp):
    """`grep -F -- -8.2.0` accepted 8.2.0beta and refused v8.2.0; recon_complete
    (through stamp_version) does the reverse. The two gates must give one
    answer, or a recon the job imports is one the launcher refuses."""
    import re
    import subprocess

    from duckbrain.core.freesurfer import recon_complete

    recon = tmp_path / "sub-04"
    recon.mkdir()
    _staged_complete_recon(recon)
    (recon / "scripts" / "recon-all.done").write_text("END_TIME x\n")
    (recon / "scripts" / "build-stamp.txt").write_text(stamp + "\n")
    func = re.search(r"^recon_ok\(\) \{.*?^\}", _recon_script(), re.S | re.M).group(0)
    job = subprocess.run(
        ["bash", "-c", f'{func}\nrecon_ok "$1"', "-", str(recon)],
        env={"PATH": "/usr/bin:/bin"},
    )
    python = recon_complete({"freesurfer": {"version": "8.2.0"}}, recon)
    assert (job.returncode == 0) == python


def test_no_version_pin_and_no_stamp_is_not_complete(tmp_path):
    """With no pin and no build stamp, both sides read as "" and compared
    equal, so a recon of unknown version graded complete."""
    from duckbrain.core.freesurfer import recon_complete

    recon = tmp_path / "sub-04"
    recon.mkdir()
    _staged_complete_recon(recon)
    (recon / "scripts" / "build-stamp.txt").unlink()
    assert not recon_complete({"freesurfer": {"version": ""}}, recon)


# ---- audit 261202 F-53 ----


@pytest.mark.parametrize(
    "typed, expected",
    [
        ("~/duckbrain", "{home}/duckbrain"),
        ("/gpfs/%{ENV:USER}/duckbrain", "/gpfs/someone/duckbrain"),
        ("/gpfs/$USER/x", "/gpfs/someone/x"),
        ("/gpfs/${HOME}/x", "/gpfs/{home}/x"),
        ("/gpfs/two  spaces/x", "/gpfs/two  spaces/x"),
        ('/gpfs/it\'s "quoted"/x', '/gpfs/it\'s "quoted"/x'),
        ("/gpfs/$(touch {marker})/x", "/gpfs/$(touch {marker})/x"),
    ],
)
def test_the_ondemand_form_path_is_read_as_data(typed, expected, tmp_path):
    """script.sh.erb used `eval echo` on the form value: spaces collapsed, a
    quote broke the line, and a $(...) ran."""
    import subprocess
    from pathlib import Path

    home, marker = tmp_path / "home", tmp_path / "ran"
    typed = typed.replace("{marker}", str(marker))
    expected = expected.replace("{home}", str(home)).replace("{marker}", str(marker))
    text = (Path(__file__).resolve().parent.parent / "ondemand/template/script.sh.erb").read_text()
    head = text.split('echo "=== duckbrain OOD session ==="')[0]
    script = head.replace("<%= context.duckbrain_dir %>", typed) + 'printf "%s" "$DUCKBRAIN_DIR"\n'
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "USER": "someone"}
    out = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, env=env, cwd=tmp_path, check=False
    )
    assert out.stdout == expected
    assert not marker.exists(), "a command typed into the form ran"


def test_the_recon_all_path_is_one_shell_word():
    ctx = build_context(
        _cfg(),
        "freesurfer_recon",
        **{**_TEMPLATE_DEFAULTS["freesurfer_recon"], "fs_bin_dir": "/opt/free surfer/bin"},
    )
    assert "'/opt/free surfer/bin/recon-all' \\\n" in render_sbatch("freesurfer_recon", ctx)


def test_a_patch_bind_is_echoed_as_data():
    ctx = build_context(
        _cfg(),
        "qsiprep",
        **{**_TEMPLATE_DEFAULTS["qsiprep"], "patch_binds": ["/x/$(id) y:/z:ro"]},
    )
    assert "echo \"duckbrain patch mounted:\" '/x/$(id) y:/z:ro'\n" in render_sbatch("qsiprep", ctx)


def test_a_sessionless_nordic_input_job_has_no_trailing_separator():
    ctx = build_context(
        _cfg(), "nordic_bids_input", **{**_TEMPLATE_DEFAULTS["nordic_bids_input"], "session": ""}
    )
    script = render_sbatch("nordic_bids_input", ctx)
    assert "#SBATCH --job-name=nordic_bids_04\n" in script
    assert 'echo "=== NORDIC BIDS input tree: sub-04 ==="\n' in script


# ---- freesurfer_recon: seg_prior, t1w_dir and the recon's record -------------

_RECORDS = {
    "none": None,
    "default": "seg_prior=synthseg\nt1w_dir=\n",
    "fastsurfer-yado": "seg_prior=fastsurfer\nt1w_dir=/projects/p/derivatives/yado\n",
    "fastsurfer-raw": "seg_prior=fastsurfer\nt1w_dir=\n",
}
_ASKS = {
    "default": dict(),
    "fastsurfer-yado": dict(seg_prior="fastsurfer", t1w_dir="yado"),
    "fastsurfer-raw": dict(seg_prior="fastsurfer"),
}


@pytest.mark.parametrize("record", sorted(_RECORDS))
@pytest.mark.parametrize("ask", sorted(_ASKS))
def test_the_jobs_inputs_check_agrees_with_recon_complete(tmp_path, record, ask):
    """The job's gate and the launcher's must give one answer on how a recon
    was built, or a recon the job imports is one fMRIPrep's launch refuses."""
    import re

    from duckbrain.core.freesurfer import RECON_INPUTS_FILE, expected_recon_inputs, recon_complete

    recon = tmp_path / "sub-04"
    recon.mkdir()
    _staged_complete_recon(recon)
    if _RECORDS[record] is not None:
        (recon / RECON_INPUTS_FILE).write_text(_RECORDS[record] + "t1w=/x\njob=1\n")
    cfg = {
        "paths": {"derivatives_dir": "/gpfs/projects/p/derivatives"},
        "freesurfer": {"version": "8.2.0", **_ASKS[ask]},
    }
    want = expected_recon_inputs(cfg)
    script = _recon_script(seg_prior=want["seg_prior"], t1w_dir=want["t1w_dir"])
    func = re.search(r"^recon_ok\(\) \{.*?^\}", script, re.S | re.M).group(0)
    job = subprocess.run(
        ["bash", "-c", f'{func}\nrecon_ok "$1"', "-", str(recon)],
        env={"PATH": "/usr/bin:/bin"},
    )
    assert (job.returncode == 0) == recon_complete(cfg, recon)
    # And the grid is not vacuous: matching pairs pass.
    if record == ask or (record == "none" and ask == "default"):
        assert job.returncode == 0


def test_recon_synthseg_route_is_one_call_and_writes_its_record():
    script = _recon_script()
    assert "        -all \\\n" in script
    assert "-autorecon1" not in script and "run_fastsurfer.sh" not in script
    assert "echo seg_prior=synthseg" in script
    assert "echo t1w_dir=" in script


def _fastsurfer_script(**extra):
    return _recon_script(
        seg_prior="fastsurfer",
        t1w_dir="/projects/study/derivatives/yado",
        fastsurfer_container="/projects/c/fastsurfer-cpu-v2.6.0.sif",
        fastsurfer_version="2.6.0",
        **extra,
    )


def test_recon_fastsurfer_route_splits_around_the_swap():
    script = _fastsurfer_script(t2w_file="/p/c_T2w.nii.gz")
    a1, swap, a23 = (
        script.index("-autorecon1"),
        script.index('cp "$NEW" "$STAGED/mri/aseg.auto_noCCseg.mgz"'),
        script.index("-autorecon2 -autorecon3"),
    )
    assert a1 < swap < a23
    # The link is removed first: a cp through it would leave the symlink.
    assert script.index('rm -f "$STAGED/mri/aseg.auto_noCCseg.mgz"') < swap
    # The T2 pial step waits for surfaces: off in autorecon1, on after.
    assert "-T2 /p/c_T2w.nii.gz -noT2pial" in script
    assert script.index("-T2pial \\") > a23
    assert "        -all \\\n" not in script
    assert "--seg_only" in script and "--device cpu" in script
    assert "echo seg_prior=fastsurfer" in script
    assert "echo t1w_dir=/projects/study/derivatives/yado" in script


# A recon-all that does what FS8 v8 does to the files this route touches, and
# an apptainer that stands in for FastSurfer. LABEL_LINE makes the resumed
# call log a labeller; GRID_EXIT makes the grid check fail.
_STUB_RECON_ALL = r"""#!/bin/bash
while [ $# -gt 0 ]; do
    case "$1" in -s) S=$2; shift 2;; -sd) SD=$2; shift 2;;
    -autorecon1) A1=1; shift;; -autorecon2) A2=1; shift;; *) shift;; esac
done
D="$SD/$S"
if [ -n "$A1" ]; then
    mkdir -p "$D/mri" "$D/scripts"
    echo orig > "$D/mri/orig.mgz"
    echo synthseg > "$D/mri/synthseg.rca.mgz"
    ln -s synthseg.rca.mgz "$D/mri/aseg.auto_noCCseg.mgz"
    echo "#@# autorecon1" >> "$D/scripts/recon-all.log"
    exit 0
fi
if [ -n "$A2" ]; then
    echo "${LABEL_LINE:-#@# autorecon2}" >> "$D/scripts/recon-all.log"
    mkdir -p "$D/surf"
    for f in lh.white rh.white lh.pial rh.pial; do echo x > "$D/surf/$f"; done
    echo x > "$D/mri/aparc+aseg.mgz"
    echo "END_TIME now" > "$D/scripts/recon-all.done"
    echo "freesurfer-linux-x86_64-8.2.0" > "$D/scripts/build-stamp.txt"
    exit 0
fi
exit 2
"""
_STUB_APPTAINER = r"""#!/bin/bash
for a in "$@"; do case "$a" in */run_fastsurfer.sh) FS=1;; python3) PY=1;; esac; done
if [ -n "$FS" ]; then
    while [ $# -gt 0 ]; do
        case "$1" in --sd) SDIR=$2; shift 2;; --sid) SID=$2; shift 2;; *) shift;; esac
    done
    mkdir -p "$SDIR/$SID/mri"
    echo fastsurfer-seg > "$SDIR/$SID/mri/aseg.auto_noCCseg.mgz"
    exit 0
fi
[ -n "$PY" ] && exit "${GRID_EXIT:-0}"
exit 3
"""


def _run_fastsurfer_route(tmp_path, **env):
    import stat

    bins = tmp_path / "bin"
    bins.mkdir()
    for name, text in (("recon-all", _STUB_RECON_ALL), ("apptainer", _STUB_APPTAINER)):
        (bins / name).write_text(text)
        (bins / name).chmod((bins / name).stat().st_mode | stat.S_IEXEC)
    staging, import_dir = tmp_path / "staging", tmp_path / "import"
    script = tmp_path / "recon.sbatch"
    script.write_text(
        _fastsurfer_script(
            subjects_dir=str(staging), import_dir=str(import_dir), fs_bin_dir=str(bins)
        )
    )
    done = subprocess.run(
        ["bash", str(script)],
        capture_output=True,
        text=True,
        timeout=60,
        env={"PATH": f"{bins}:/usr/bin:/bin", **env},
    )
    return done, import_dir / "sub-04"


def test_recon_fastsurfer_route_runs_and_imports_fastsurfers_segmentation(tmp_path):
    from duckbrain.core.freesurfer import RECON_INPUTS_FILE

    done, final = _run_fastsurfer_route(tmp_path)
    assert done.returncode == 0, done.stdout + done.stderr
    aseg = final / "mri" / "aseg.auto_noCCseg.mgz"
    assert not aseg.is_symlink()
    assert aseg.read_text() == "fastsurfer-seg\n"
    assert (final / "mri" / "synthseg.rca.mgz").read_text() == "synthseg\n"  # not written through
    record = (final / RECON_INPUTS_FILE).read_text().splitlines()
    assert "seg_prior=fastsurfer" in record
    assert "t1w_dir=/projects/study/derivatives/yado" in record
    assert "fastsurfer_version=2.6.0" in record
    assert any(line.startswith("fastsurfer_aseg_md5=") and len(line) > 30 for line in record)


@pytest.mark.parametrize(
    "env, says",
    [
        (dict(LABEL_LINE=" mri_ca_label -relabel_unlikely x"), "did not survive"),
        (dict(GRID_EXIT="1"), "not on orig.mgz's grid"),
    ],
)
def test_recon_fastsurfer_route_never_imports_a_failed_swap(tmp_path, env, says):
    done, final = _run_fastsurfer_route(tmp_path, **env)
    assert done.returncode != 0
    assert says in done.stdout
    assert not final.exists()
