"""Steps a project adds to the pipeline itself: its own script, run like any other.

A lab's pipeline is rarely only fMRIPrep and MRIQC. There is a denoiser before the
surfaces, or a GLM after everything, and it used to run from a terminal, where no
page showed it, no hold reached it and no log said what ran. A project states such a
step in ``code/duckbrain.toml``::

    [steps.denoise]
    label   = "Denoise T1w"
    about   = "Denoises each T1w before surfaces are built"
    script  = "code/our-repo/denoise.sbatch"
    unit    = "subject"
    before  = "freesurfer"
    inputs  = "sub-{subject}/**/anat/*_T1w.nii.gz"
    outputs = "denoised/sub-{subject}/**/anat/*_desc-denoised_T1w.nii.gz"

    [steps.denoise.uses]
    model = { path = "/shared/model.pth", sha256 = "...", doi = "10.5281/zenodo.0" }

``docs/project-steps.md`` is the reference for the keys.

**What ran has to be findable later.** The script, and the ``helpers`` it reads,
must be committed to git with no edits since. Everything from outside that is named
under ``uses`` carries an exact version: a commit, a checksum with where the file
came from, or a module's version. Where there is none to give, ``unversioned`` says
why, and the reason goes into the record. All of it is checked at the launch and
again when the job starts, since a shared checkout can move while a job waits.

**duckbrain ships a step built the same way**, YADO (``core/yado.py``). It is in the
lists here when the project turns it on, and carries its own ``recipe``.

**A mistake in the section blocks every launch**, as in ``core/holds.py``: a step
that could not be read is one that nothing would wait for.
"""

from __future__ import annotations

import hashlib
import json
import re
import shlex
from collections.abc import Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .surveyor import Status, _covers, _found_keys
from .toolbox import _git, _normalize_remote, describe

if TYPE_CHECKING:
    from ..config import Config

#: What a step may wait for, and what may wait for it.
AFTER = ("converted", "nordic", "gnc", "freesurfer", "fmriprep", "mriqc", "qsiprep")
BEFORE = ("nordic", "gnc", "freesurfer", "fmriprep", "mriqc", "qsiprep")

#: Names that already mean something: stages, their folders and places on the map.
_TAKEN = frozenset(
    {*AFTER, "ingested", "ingest", "dcm2bids", "bids", "t1w", "review", "shared", "decisions"}
    | {"yado"}
)
_NAME = re.compile(r"[a-z][a-z0-9]{1,19}")
_KEYS = {
    "label", "about", "script", "helpers", "unit", "after", "before", "inputs", "outputs",
    "args", "env", "slurm", "uses", "methods", "unversioned",
}  # fmt: skip
_USE_KEYS = {"path", "repo", "commit", "sha256", "doi", "url", "module", "unversioned"}
_PLACEHOLDER = re.compile(r"\{(\w*)\}")
_HEX = re.compile(r"[0-9a-f]+")


class StepError(ValueError):
    """The project's ``[steps]`` section cannot be read as written."""


@dataclass(frozen=True)
class Use:
    """One thing from outside the project that a step runs or reads."""

    name: str
    path: str = ""
    repo: str = ""
    commit: str = ""
    sha256: str = ""
    doi: str = ""
    url: str = ""
    module: str = ""
    unversioned: str = ""

    @property
    def version(self) -> str:
        """The one value that changes when it does."""
        return self.commit or self.sha256 or self.module or f"unversioned: {self.unversioned}"

    def summary(self) -> str:
        source = self.repo or (f"https://doi.org/{self.doi}" if self.doi else self.url)
        exact = self.commit or (f"sha256 {self.sha256[:12]}…" if self.sha256 else self.module)
        if self.unversioned:
            exact = f"no version: {self.unversioned}"
        return " · ".join(filter(None, [source, exact]))


@dataclass(frozen=True)
class ProjectStep:
    name: str
    script: str
    outputs: tuple[str, ...]
    label: str
    about: str = ""
    helpers: tuple[str, ...] = ()
    unit: str = "session"
    after: tuple[str, ...] = ("converted",)
    before: tuple[str, ...] = ()
    inputs: tuple[str, ...] = ()
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    slurm: Mapping[str, str] = field(default_factory=dict)
    uses: tuple[Use, ...] = ()
    methods: str = ""
    #: Why the script itself is not in git.
    unversioned: str = ""
    #: Only on a step duckbrain ships: what its folder's results are compared on, in
    #: place of its files, which change with duckbrain and mostly not in what they do.
    recipe: Mapping[str, str] = field(default_factory=dict)

    @property
    def folder(self) -> str:
        """Its results folder under ``derivatives``."""
        return Path(self.outputs[0]).parts[0]


# ---- reading the section -------------------------------------------------


def _texts(value: Any, what: str) -> tuple[str, ...]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list) or not all(isinstance(i, str) and i.strip() for i in items):
        raise StepError(f"{what} must be text, or a list of texts.")
    return tuple(i.strip() for i in items)


def _table(value: Any, what: str) -> dict[str, str]:
    if not isinstance(value, dict) or any(isinstance(v, (dict, list)) for v in value.values()):
        raise StepError(f"{what} must be a table of name = value lines.")
    return {str(k): str(v) for k, v in value.items()}


def _parse_use(at: str, name: str, value: Any) -> Use:
    at = f"{at} uses.{name}"
    if not isinstance(value, dict):
        raise StepError(f"{at} must be a table, such as {{ path = ..., sha256 = ... }}.")
    if wrong := sorted(set(value) - _USE_KEYS):
        raise StepError(f"{at} sets {', '.join(wrong)}; it may set {', '.join(sorted(_USE_KEYS))}.")
    use = Use(name, **{k: v.strip() for k, v in _table(value, at).items()})
    given = [k for k in ("commit", "sha256", "module", "unversioned") if getattr(use, k)]
    if len(given) != 1:
        raise StepError(
            f"{at} needs one exact version: commit (a git checkout), sha256 (a file) or module "
            "(name/version). If there is none to give, unversioned = the reason."
        )
    if use.commit and not (_HEX.fullmatch(use.commit) and 7 <= len(use.commit) <= 40):
        raise StepError(f"{at} commit must be a commit hash; a branch or a tag can move.")
    if use.commit and not (use.path and use.repo):
        raise StepError(f"{at} needs repo (where it can be cloned from) and path (the checkout).")
    if use.sha256 and not (_HEX.fullmatch(use.sha256) and len(use.sha256) == 64):
        raise StepError(f"{at} sha256 must be the 64 characters that sha256sum prints.")
    if use.sha256 and not (use.path and (use.doi or use.url)):
        raise StepError(f"{at} needs path, and doi or url for where the file came from.")
    if use.path and not Path(use.path).is_absolute():
        raise StepError(f"{at} path must be a full path: people launch from different folders.")
    if use.module and not all(use.module.partition("/")):
        raise StepError(f"{at} module must name a version, as in fsl/6.0.7.9.")
    return use


def _parse_step(name: str, value: Any) -> ProjectStep:
    at = f"[steps.{name}]"
    if not _NAME.fullmatch(name):
        raise StepError(f"{at}: a step's name is 2 to 20 lowercase letters and digits.")
    if name in _TAKEN:
        raise StepError(f"{at}: {name} is already the name of something in duckbrain.")
    if not isinstance(value, dict):
        raise StepError(f"{at} must be a section.")
    if wrong := sorted(set(value) - _KEYS):
        raise StepError(f"{at} sets {', '.join(wrong)}; it may set {', '.join(sorted(_KEYS))}.")
    if missing := [k for k in ("script", "outputs") if not value.get(k)]:
        raise StepError(f"{at} needs {' and '.join(missing)}.")
    text: dict[str, Any] = {
        k: _texts(value[k], f"{at} {k}")[0]
        for k in ("script", "label", "about", "methods", "unversioned", "unit")
        if value.get(k)
    }
    many: dict[str, Any] = {
        k: _texts(value[k], f"{at} {k}")
        for k in ("outputs", "inputs", "helpers", "args", "after", "before")
        if value.get(k)
    }
    uses = value.get("uses", {})
    if not isinstance(uses, dict):
        raise StepError(f"{at} uses must be a table of tables.")
    step = ProjectStep(
        name=name,
        **{"label": name, **text},
        **many,
        env=_table(value.get("env", {}), f"{at} env"),
        slurm=_table(value.get("slurm", {}), f"{at} slurm"),
        uses=tuple(_parse_use(at, k, v) for k, v in uses.items()),
    )
    if step.unit not in ("subject", "session"):
        raise StepError(f'{at} unit must be "subject" or "session".')
    allowed = {"subject"} if step.unit == "subject" else {"subject", "session"}
    for pattern in (*step.inputs, *step.outputs):
        if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            raise StepError(f"{at}: {pattern!r} must be a path inside the project.")
    for text_ in (*step.inputs, *step.outputs, *step.args, *step.env.values()):
        if wrong := sorted(set(_PLACEHOLDER.findall(text_)) - allowed):
            raise StepError(
                f"{at}: {text_!r} uses {{{'}, {'.join(wrong)}}}; a step run once per {step.unit} "
                f"knows only {{{'} and {'.join(sorted(allowed))}}}."
            )
    for pattern in step.outputs:
        if "{subject}" not in pattern:
            raise StepError(f"{at}: outputs {pattern!r} must contain {{subject}}.")
        first = Path(pattern).parts[0]
        if first != step.folder or re.search(r"[{*?\[]", first) or len(Path(pattern).parts) < 2:
            raise StepError(
                f"{at}: outputs must all start with the name of one folder in derivatives, "
                "such as my-step/sub-{subject}/..."
            )
    if step.folder in _TAKEN:
        raise StepError(f"{at}: {step.folder}/ is another step's results folder. Use its own.")
    if bad := [k for k in step.env if not re.fullmatch(r"[A-Za-z_]\w*", k)]:
        raise StepError(f"{at} env: {', '.join(bad)} cannot name an environment variable.")
    if any("\n" in v for v in step.slurm.values()):
        raise StepError(f"{at} slurm: a value must be on one line.")
    if bad := [k for k in step.slurm if not re.fullmatch(r"[a-z][a-z-]*", k)]:
        raise StepError(f"{at} slurm: {', '.join(bad)}: use sbatch's long option names.")
    return step


def parse_steps(config: Config) -> list[ProjectStep]:
    """The project's steps, after YADO if it is on. Raises :class:`StepError` on
    anything unreadable."""
    from . import yado

    section = config.get("steps", {})
    if not isinstance(section, dict):
        raise StepError("[steps] must hold one section per step, such as [steps.denoise].")
    steps = [_parse_step(str(name), value) for name, value in section.items()]
    if yado.use_yado(config):
        if problem := yado.clash(config):
            raise StepError(problem)
        steps.insert(0, yado.step(config))
    names = [s.name for s in steps]
    for step in steps:
        for key, known in (("after", AFTER), ("before", BEFORE)):
            others = [n for n in names if n != step.name]
            if wrong := [d for d in getattr(step, key) if d not in (*known, *others)]:
                raise StepError(
                    f"[steps.{step.name}] {key} names {', '.join(wrong)}; it may name "
                    f"{', '.join((*known, *others))}."
                )
    folders = [s.folder for s in steps]
    if shared := sorted({f for f in folders if folders.count(f) > 1}):
        raise StepError(f"[steps]: {shared[0]}/ is the results folder of more than one step.")
    return steps


def project_steps(config: Config) -> dict[str, ProjectStep]:
    """``{name: step}``, empty when the section cannot be read.

    For drawing and grading. A launch asks :func:`parse_steps` and is refused.
    """
    try:
        return {s.name: s for s in parse_steps(config)}
    except StepError:
        return {}


# ---- how far along -------------------------------------------------------


def fill(text: str, subject: str, session: str) -> str:
    """*text* with the unit in it. Without sessions, ``ses-{session}`` goes entirely."""
    if not session:
        text = re.sub(r"(^|[/_])ses-\{session\}(?=$|[/_])", "", text)
        text = text.replace("{session}", "")
    return text.replace("{subject}", subject).replace("{session}", session)


def coverage(
    config: Config, step: ProjectStep, subject: str, session: str
) -> tuple[int, int, bool]:
    """``(done, owed, whether there is any output)`` for one unit.

    With ``inputs``, one is owed per input scan, matched on what identifies the scan
    (subject, session, task, run, …) and not on a count, which a leftover file would
    satisfy. An output that names less covers every scan it could stand for: one map
    per session covers that session's runs. Without ``inputs``, one file is owed per
    ``outputs`` pattern.
    """
    if step.unit == "subject":
        session = ""
    root = Path(str(config["paths"]["derivatives_dir"]))
    found = [_found_keys(root, fill(p, subject, session)) for p in step.outputs]
    any_output = any(found)
    if not step.inputs:
        return sum(map(bool, found)), len(found), any_output
    bids = Path(str(config["paths"]["bids_dir"]))
    owed = set().union(*(_found_keys(bids, fill(p, subject, session)) for p in step.inputs))
    done = [k for k in owed if all(any(_covers(f, k) for f in keys) for keys in found)]
    return len(done), len(owed), any_output


def step_status(config: Config, subject: str, session: str, *, step: ProjectStep) -> Status:
    done, owed, any_output = coverage(config, step, subject, session)
    if not owed:
        return Status.NA  # no scan of the kind it works on
    if done == owed:
        return Status.COMPLETE
    return Status.PARTIAL if any_output else Status.MISSING


# ---- what runs, exactly --------------------------------------------------


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def script_path(config: Config, step: ProjectStep) -> Path:
    return _in_project(config, step.script)


def _in_project(config: Config, path: str) -> Path:
    return Path(str(config["paths"]["bids_dir"])) / Path(path).expanduser()


def _remote(repo: Path) -> str:
    """Where the checkout came from, without any login in the address."""
    url = _git(repo, "config", "--get", "remote.origin.url")
    return re.sub(r"(?<=://)[^/@]+@", "", url)


def _code_record(path: Path, given: str) -> dict[str, Any]:
    """Which committed version of *path* is on disk. Raises :class:`StepError` if none is."""
    if not path.is_file():
        raise StepError(f"{path} does not exist.")
    top = _git(path.parent, "rev-parse", "--show-toplevel")
    commit = _git(path.parent, "rev-parse", "HEAD") if top else ""
    if not commit:
        raise StepError(
            f"{path} is not in a git repository, so there would be no telling later what ran. "
            "Commit it to one, or set unversioned to the reason it cannot be."
        )
    name = path.resolve().relative_to(Path(top).resolve()).as_posix()
    in_git = _git(path.parent, "rev-parse", f"HEAD:{name}")
    if not in_git:
        raise StepError(f"{path} was never committed to its repository. Commit it first.")
    if in_git != _git(path.parent, "hash-object", str(path.resolve())):
        raise StepError(f"{path} has edits that are not committed. Commit them, or undo them.")
    return {
        "path": given,
        "file": name,
        "repository": _remote(path.parent),
        "commit": commit,
        "pushed": bool(_git(path.parent, "branch", "-r", "--contains", commit)),
        "sha256": _sha256(path),
    }


def code_records(config: Config, step: ProjectStep) -> list[dict[str, Any]]:
    """The script, then its helpers. Raises :class:`StepError`."""
    out = []
    for given in (step.script, *step.helpers):
        path = _in_project(config, given)
        if step.unversioned:
            if not path.is_file():
                raise StepError(f"{path} does not exist.")
            out.append({"path": given, "unversioned": step.unversioned, "sha256": _sha256(path)})
        else:
            out.append(_code_record(path, given))
    return out


def use_problem(use: Use) -> str:
    """Why *use* is not what the project says, or ``""``.

    A file's checksum is left to the job: an image takes a while to read, and this
    is asked once per subject.
    """
    if not use.path:
        return ""
    path = Path(use.path)
    if not path.exists():
        return f"{use.name}: {path} does not exist."
    if not use.commit:
        return ""
    has = _git(path, "rev-parse", "HEAD")
    if not has:
        return f"{use.name}: {path} is not a git checkout."
    if not has.startswith(use.commit):
        return f"{use.name} is at commit {has[:12]}, and the project states {use.commit[:12]}."
    if describe(path).endswith("-dirty"):
        return f"{use.name}: {path} has edits that are not committed."
    origin = _normalize_remote(_remote(path))
    if origin and origin.lower() != _normalize_remote(use.repo).lower():
        return f"{use.name} was cloned from {origin}, and the project states {use.repo}."
    return ""


def problems(config: Config, step: ProjectStep) -> list[str]:
    """What would stop the step for every subject, in plain words."""
    if step.recipe:
        from .yado import unready

        if problem := unready(config):
            return [problem]
    out = []
    try:
        code_records(config, step)
        slurm_options(config, step)
    except (StepError, OSError, UnicodeDecodeError) as exc:
        out.append(str(exc))
    return out + [p for use in step.uses if (p := use_problem(use))]


def recipe(config: Config, step: ProjectStep) -> dict[str, str]:
    """Everything that changes what the step writes: ``core.recipe`` compares it."""
    if step.recipe:
        return dict(step.recipe)
    out = {}
    for given in (step.script, *step.helpers):
        path = _in_project(config, given)
        name = "script" if given == step.script else Path(given).name
        out[name] = _sha256(path)[:12] if path.is_file() else "missing"
    out |= {use.name: use.version for use in step.uses}
    # Stated when empty too, or taking the last one away would go unnoticed.
    out["arguments"] = shlex.join(step.args)
    out["environment"] = " ".join(f"{k}={v}" for k, v in sorted(step.env.items()))
    return out


# ---- the job -------------------------------------------------------------

_SHORT = {
    "A": "account", "a": "array", "c": "cpus-per-task", "C": "constraint", "D": "chdir",
    "d": "dependency", "e": "error", "G": "gpus", "J": "job-name", "L": "licenses",
    "N": "nodes", "n": "ntasks", "o": "output", "p": "partition", "q": "qos", "t": "time",
    "w": "nodelist", "x": "exclude",
}  # fmt: skip
#: What duckbrain sets itself: how it finds a job again, and whose it is.
_OURS = {"job-name", "output", "error", "comment", "account", "mail-user", "mail-type", "chdir"}


def _header(text: str) -> Iterator[tuple[str, str]]:
    """A script's own ``#SBATCH`` options, long names, as sbatch would read them."""
    for line in text.splitlines()[1:]:
        if line.strip() and not line.startswith("#"):
            return  # sbatch stops at the first command
        if not line.startswith("#SBATCH"):
            continue
        tokens = shlex.split(line.removeprefix("#SBATCH"), comments=True)
        while tokens:
            token = tokens.pop(0)
            if token.startswith("--"):
                name, sep, value = token[2:].partition("=")
            else:
                name, value = _SHORT.get(token[1:2], token[1:2]), token[2:]
                sep = value
            if not sep and tokens and not tokens[0].startswith("-"):
                value = tokens.pop(0)
            yield name, value


def slurm_options(config: Config, step: ProjectStep) -> dict[str, str]:
    """The job's sbatch options: the script's own, under the step's ``slurm`` table.

    What neither states comes from the project's defaults.
    """
    from ..config import get_slurm_resources

    text = script_path(config, step).read_text(encoding="utf-8")
    options = {k: v for k, v in _header(text) if k not in _OURS}
    options |= {k: v for k, v in step.slurm.items() if k not in _OURS}
    if "array" in options:
        raise StepError(
            f"{step.script} is an array job. duckbrain starts one job per {step.unit}: take "
            "--array out, and do that one's work in one job."
        )
    default = get_slurm_resources(config, step.name)
    options.setdefault("partition", str(default["partition"]))
    options.setdefault("time", str(default["time"]))
    if not {"cpus-per-task", "cpus-per-gpu"} & set(options):
        options["cpus-per-task"] = str(default["cpus"])
    if not {"mem", "mem-per-cpu", "mem-per-gpu"} & set(options):
        options["mem"] = str(default["memory"])
    return options


def job_context(config: Config, step: ProjectStep, subject: str, session: str) -> dict[str, Any]:
    """What the job template needs, checked. Raises :class:`StepError`.

    ``record`` is what the job leaves beside the results once it has worked, with
    ``@JOB@`` and ``@FINISHED@`` for the job itself to fill in.
    """
    from .bids_metadata import duckbrain_version

    if step.recipe:
        from .yado import unready

        if problem := unready(config, subject):
            raise StepError(problem)
    code = code_records(config, step)
    if found := next(filter(None, map(use_problem, step.uses)), ""):
        raise StepError(found)
    options = slurm_options(config, step)
    script = script_path(config, step)
    first = script.read_text(encoding="utf-8").partition("\n")[0]
    in_bash = bool(re.match(r"#!.*\b(ba)?sh\b", first))
    if not in_bash and not (first.startswith("#!") and script.stat().st_mode & 0o111):
        raise StepError(
            f"{script} must be a bash script, or start with #! and be executable (chmod +x)."
        )
    env = {k: fill(v, subject, session) for k, v in step.env.items()}
    if step.recipe:
        env["DUCKBRAIN_VERSION"] = duckbrain_version()
    args = [fill(a, subject, session) for a in step.args]
    folder = Path(str(config["paths"]["derivatives_dir"])) / step.folder
    record = {
        "about": "How duckbrain made this subject's or session's results in this folder.",
        "step": step.name,
        "label": step.label,
        "description": step.about,
        "methods": step.methods,
        "subject": subject,
        "session": session,
        "job": "@JOB@",
        "finished": "@FINISHED@",
        "duckbrain": duckbrain_version(),
        "code": code,
        "uses": {
            u.name: {k: v for k, v in vars(u).items() if v and k != "name"} for u in step.uses
        },
        "arguments": args,
        "environment": env,
        "slurm": options,
    }
    unit = f"sub-{subject}" + (f"_ses-{session}" if session else "")
    return {
        "step_name": step.name,
        "step_label": " ".join(step.label.split()),
        "options": options,
        "script_path": str(script),
        "in_bash": in_bash,
        "step_args": args,
        "step_env": env,
        "code_files": [(str(_in_project(config, c["path"])), c["sha256"]) for c in code],
        "checkouts": [(u.name, u.path, u.commit) for u in step.uses if u.commit],
        "files": [(u.name, u.path, u.sha256) for u in step.uses if u.sha256],
        "record": json.dumps(record, indent=2),
        "record_file": str(folder / "provenance" / unit),
        "output_dir": str(folder),
    }
