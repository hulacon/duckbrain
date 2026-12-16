"""The gradient-correction array task: ``python -m duckbrain.core.gnc_job PLAN TASK``.

Runs on a compute node with FSL loaded. ``scripts/gnc/unwarp_series.sh`` does the
image work; this decides what still needs doing, converts the warp to the form
fMRIPrep's patch takes, puts the results in place and writes each image's record.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import TYPE_CHECKING, Any

from .bids_metadata import duckbrain_version
from .gnc import (
    CURRENT,
    GncImage,
    file_sha256,
    gradunwarp_version,
    image_state,
    source_stamp,
    warp_files,
    write_text_atomic,
)
from .nordic import _TMP_PREFIX

if TYPE_CHECKING:
    import numpy as np


def voxel_displacement(warp_abs_mm: np.ndarray, affine: np.ndarray, zooms: Any) -> np.ndarray:
    """An FSL absolute-mm warp as a displacement in array voxels.

    FSL's mm are voxels times zooms, with the first axis flipped when the affine
    is neurological.
    """
    import numpy as np

    vox = warp_abs_mm / np.asarray(zooms, dtype="f4")
    if np.linalg.det(affine[:3, :3]) > 0:
        vox[..., 0] = vox.shape[0] - 1 - vox[..., 0]
    grid = np.stack(np.meshgrid(*map(np.arange, vox.shape[:3]), indexing="ij"), -1)
    displacement: np.ndarray = (vox - grid).astype("f4")
    return displacement


def convert_warp(work: Path, source: Path, warp_out: Path, jacobian_out: Path) -> None:
    """Write the run's warp and Jacobian on the voxel grid of *source*."""
    import nibabel as nb
    import numpy as np

    img: Any = nb.load(source)
    warp: Any = nb.load(work / "fullWarp_abs.nii.gz")
    jac: Any = nb.load(work / "jacobian.nii.gz")
    for name, im in (("warp", warp), ("jacobian", jac)):
        if im.shape[:3] != img.shape[:3] or not np.allclose(im.affine, img.affine, atol=1e-3):
            raise RuntimeError(f"{name} is not on the grid of {source}")
    disp = voxel_displacement(warp.get_fdata(dtype="f4"), img.affine, img.header.get_zooms()[:3])
    for data, out in ((disp, warp_out), (jac.get_fdata(dtype="f4"), jacobian_out)):
        out.parent.mkdir(parents=True, exist_ok=True)
        tmp = out.with_name(_TMP_PREFIX + out.name)
        nb.save(nb.Nifti1Image(data, img.affine), tmp)  # type: ignore[no-untyped-call]
        os.replace(tmp, out)


def correct_image(img: GncImage, plan: dict[str, Any], work_root: Path) -> None:
    """Unwarp one image and record it. Leaves an already current one alone."""
    coefficients, gradunwarp = plan["coefficients"], plan["gradunwarp"]
    sha = file_sha256(coefficients)
    if image_state(img, sha) == CURRENT:
        print(f"current, skipping: {img.key}")
        return
    # The old record goes first and the new one comes last, so an interrupted
    # task leaves the image ungraded rather than described by the wrong record.
    # The source is stamped before it is read: one replaced meanwhile reads stale.
    Path(img.record).unlink(missing_ok=True)
    stamp = source_stamp(img.source)
    work = work_root / Path(img.key).name.split(".")[0]
    shutil.rmtree(work, ignore_errors=True)
    unwarped = Path(img.unwarped)
    unwarped.parent.mkdir(parents=True, exist_ok=True)
    tmp = unwarped.with_name(_TMP_PREFIX + unwarped.name)
    tmp.unlink(missing_ok=True)
    try:
        subprocess.run(
            ["bash", plan["unwarp_script"], "--in", img.source, "--grad", coefficients]
            + ["--out", str(tmp), "--workdir", str(work), "--keep-work"],
            check=True,
            env={**os.environ, "GRADUNWARP": gradunwarp},
        )
        if img.warp_prefix:
            convert_warp(work, Path(img.source), *warp_files(img))
        os.replace(tmp, unwarped)
    finally:
        tmp.unlink(missing_ok=True)
        shutil.rmtree(work, ignore_errors=True)
    record = {
        **stamp,
        "CoefficientsSHA256": sha,
        "UnwarpedSize": unwarped.stat().st_size,
        "JacobianApplied": True,
        "Gradunwarp": gradunwarp_version(gradunwarp),
        "DuckbrainVersion": duckbrain_version(),
    }
    write_text_atomic(img.record, json.dumps(record, indent=2))
    print(f"corrected: {img.key}")


def main(plan_file: str, task: str, work_dir: str) -> None:
    """Correct every image of one array task (*task* counts from 1)."""
    plan = json.loads(Path(plan_file).read_text())
    index = int(task) - 1
    if not 0 <= index < len(plan["tasks"]):
        raise SystemExit(f"ERROR: task {task} is outside 1-{len(plan['tasks'])} of {plan_file}")
    for entry in plan["tasks"][index]:
        correct_image(GncImage(**entry), plan, Path(work_dir))


if __name__ == "__main__":
    if len(sys.argv) != 4:
        raise SystemExit("usage: python -m duckbrain.core.gnc_job PLAN TASK WORK_DIR")
    main(*sys.argv[1:])
