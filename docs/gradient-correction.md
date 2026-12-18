# Gradient-nonlinearity correction

What the `gnc` stage and the fMRIPrep patch do, which established tools they call
with which inputs, where they follow the HCP pipelines and where they do not, and
why. The code is the record of *how*; this page is the record of *what and why*.
Keep the two in step.

## When it applies

MRI gradients are not perfectly linear away from isocentre, so an image the scanner
saves without its own correction is geometrically warped by a fixed, scanner-specific
field. Siemens marks this in the DICOM header, and dcm2niix writes it as
`NonlinearGradientCorrection` in each sidecar. Typical Siemens protocols correct
anatomical images on the scanner (`true`) but leave EPI uncorrected (`false`), so
BOLD, SBRef, fieldmap EPI and diffusion carry the warp and the anatomy does not.

fMRIPrep has no step for this. `[gnc] use_gnc = true` adds one. The stage refuses
any image whose sidecar does not say `false`, so nothing is corrected twice.

## Precedent

The **HCP pipelines** (Glasser et al. 2013, NeuroImage 80:105–124;
`Washington-University/HCPpipelines`) are the model for every step:

- `global/scripts/GradientDistortionUnwarp.sh` computes the warp with gradunwarp
  and applies it with FSL;
- `fMRIVolume/GenericfMRIVolumeProcessingPipeline.sh` estimates motion and
  registration on the gradient-corrected images, then resamples the *original*
  series once with the gradient warp folded in (`OneStepResampling.sh --gdfield`).

The **NSD** (Allen et al. 2022, Nat Neurosci 25:116–126, Supplementary Note 4)
also uses gradunwarp with the vendor coefficients for its anatomy, and one cubic
interpolation for motion, distortion, gradient nonlinearity and session
registration in its fMRI. It differs from HCP in order: it computes the gradient
correction on a session's mean EPI after distortion correction. duckbrain follows
HCP's order, so the fieldmap EPIs, and everything fMRIPrep estimates, are in
corrected geometry.

## Inputs

| Input | What it is | Where it is set |
|---|---|---|
| Coefficient file | The scanner vendor's gradient coefficients (Siemens `.grad`). Proprietary: read from its configured path, never copied; records hold its SHA-256 only | `[gnc] coefficients` |
| gradunwarp | `gradient_unwarp.py` from HCP's gradunwarp, **master branch**. PyPI 1.2.3 predates commit 89bf8e8 (off-by-one in the field grid) and master still reports 1.2.3, so the script tests the installed code for that fix and refuses without it | `[gnc] gradunwarp` |
| FSL | `fslroi`, `convertwarp`, `fslmaths`, `applywarp`, as in HCP | module on the compute node |
| Images | Every BOLD, SBRef and fieldmap EPI of a session, after NORDIC if the project denoises and before any other processing | the BIDS tree, or the NORDIC tree |
| fMRIPrep | 26.0.0 only; the patch refuses other versions and an image whose files differ from the ones it was made from (`patches/fmriprep/26.0.0/SHA256SUMS`) | `[fmriprep]` image |

## Steps

### 1. Unwarp each image: `scripts/gnc/unwarp_series.sh`

HCP's `GradientDistortionUnwarp.sh`, command for command:

```
fslroi <in> vol1 0 1
gradient_unwarp.py vol1.nii.gz linear.nii.gz siemens -g <coefficients> -n
convertwarp --abs --ref=linear.nii.gz --warp1=fullWarp_abs.nii.gz --relout --out=warp --jacobian=jac8
fslmaths jac8 -Tmean jacobian
applywarp --rel --interp=spline --datatype=float -i <in> -r vol1 -w warp -o unwarped
fslmaths unwarped -mul jacobian unwarped -odt float
```

- gradunwarp runs with its **default** evaluation grid (60 points over ±300 mm) and
  `-n`, as HCP calls it. The field is fixed to the scanner and the image's position
  in it comes from the NIfTI header, so one warp, computed from the first volume,
  serves the whole series.
- `-n` turns off gradunwarp's own Jacobian. As in HCP, the Jacobian comes from
  `convertwarp` instead. (gradunwarp's own Jacobian also has an open bug on master:
  its x and y derivatives are swapped, upstream issue #28.)

**Differences from HCP, and why:**

1. **`--datatype=float`.** Without it `applywarp` rounds to the input's integer type.
2. **The gradient Jacobian is always applied.** HCP multiplies by a Jacobian only
   when `UseJacobian` is on. One switch covers the gradient and fieldmap Jacobians
   together. It defaults to on for spin-echo (TOPUP) distortion correction and off
   for every other method, including none. HCP's stated reason: "the measured
   fieldmap can cause the warpfield to fold over".

   Here the gradient Jacobian is applied always, and fMRIPrep handles its own
   fieldmap Jacobian. The gradient warp comes from the coefficients, so it is
   smooth and does not fold; HCP's reason does not apply to it. The `gnc` stage
   accepts EPI fieldmaps only, so the cases are:
   - **runs with an EPI (PEPOLAR) fieldmap:** matches HCP's default;
   - **runs with no fieldmap:** HCP's default (method `NONE`) would leave the
     gradient Jacobian out. duckbrain keeps it, so every run of a subject gets the
     same intensity treatment whether or not its session had a fieldmap.

**Known edge behaviour, shared with HCP:** `applywarp` sets points that map even
slightly outside the imaged slab to zero, so the outermost slices of the *unwarped*
images lose part of their signal. These images are only what fMRIPrep fits on.
The output series is resampled from the original data (step 3), which keeps those
slices.

### 2. Convert the warp: `core/gnc_job.py`

For each BOLD run, gradunwarp's absolute warp (FSL mm convention) becomes a
displacement in array voxels on the run's own grid, from an unwarped voxel to the
voxel it was imaged at. The Jacobian from step 1 is kept beside it. FSL's mm flip
the first axis when the affine is neurological; `voxel_displacement` undoes that
(`tests/test_gnc.py::test_displacement_in_array_voxels` covers both conventions).
Both images must be on the grid of the source series, or the job stops.

This step is ours. It exists only because the patch reads voxel displacements,
not an FSL warp. It adds no transform: it re-expresses step 1's.

### 3. fMRIPrep fits on unwarped images and resamples the original once: `patches/fmriprep/`

fMRIPrep reads the staged tree of unwarped BOLD, SBRef and fieldmaps, and estimates
head motion, the fieldmap, and BOLD-to-anatomy alignment on them. This is stock
code. When it resamples a BOLD series, the patch:

- reads the series from *before* unwarping (the map's `source`);
- adds the gradient displacement to the sampling coordinates, after fMRIPrep's
  own motion, alignment and fieldmap shift;
- multiplies by the gradient Jacobian.

So one interpolation applies motion, fieldmap correction, alignment and gradient
correction: HCP's `OneStepResampling`. The composition order is HCP's: target →
motion and alignment → fieldmap shift (estimated in corrected geometry) → gradient
warp → original data. Slice timing runs on the original series, as in stock
fMRIPrep.

This step is ours: about 85 lines across five fMRIPrep and nipost files. It exists
because fMRIPrep takes no gradient warp. `patches/fmriprep/README.md` describes
the change and how to port or retire it. What it guarantees:

- without `FMRIPREP_GNC_MAP` the patched files are stock fMRIPrep (`gnc.diff` is the
  whole change);
- with it, a run missing from the map, a missing file, multi-echo data or a dynamic
  fieldmap is an error, never a silent fallback.

## What duckbrain itself adds

Beyond the tool calls above, duckbrain's own code is limited to:

- the warp conversion (step 2) and the resampling patch (step 3), each needed
  because fMRIPrep has no gradient-correction input;
- the gradunwarp grid-fix guard, which is a check, not a step;
- orchestration in `core/gnc.py`: staging the unwarped tree, the run-to-warp map,
  one record per image (source size and time, coefficient hash, gradunwarp commit),
  and refusals. Read it for the full list. None of it touches image data.

## Checks that guard it

- `tests/test_gnc.py`: the warp conversion, refusals, staging, the shipped patch's
  consistency, and that an unpatched fMRIPrep launch carries no patch.
- Before trusting a new fMRIPrep version or container, rerun the "off equals stock"
  comparison: with the patch mounted but no map, every output must be byte-identical
  to stock fMRIPrep, with one thread per task (fMRIPrep is not bit-repeatable across
  thread counts).
- To check that a coefficient file matches what a scanner applies, compare an
  uncorrected (`ND`) anatomical image with the scanner-corrected version of the
  same acquisition, where the protocol saves both. mmmdata's `scripts/gnc/` holds
  tooling for that.

## Retire it

When fMRIPrep takes a gradient warp itself, drop the patch and pass the warp
through fMRIPrep's own input. Steps 1 and 2 may then reduce to whatever that input
expects.
