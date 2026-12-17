"""In-process resampling of BOLD series (ported from fMRIPrep)."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor

import nibabel as nb
import nitransforms as nt
import numpy as np
from scipy import ndimage as ndi

TYPE_CHECKING = False
if TYPE_CHECKING:
    from typing import Literal

    from nibabel.spatialimages import SpatialImage

    InterpolationOrder = Literal[0, 1, 2, 3, 4, 5]
    FieldmapSpace = Literal['target', 'source']
    InterpolationMode = Literal[
        'reflect',
        'grid-mirror',
        'constant',
        'grid-constant',
        'nearest',
        'mirror',
        'wrap',
        'grid-wrap',
    ]


def resample_vol(
    data: np.ndarray,
    coordinates: np.ndarray,
    pe_info: tuple[int, float],
    fieldmap_gradient: np.ndarray | Literal['estimate'] | None,
    hmc_xfm: np.ndarray | None,
    fmap_hz: np.ndarray,
    output: np.dtype | np.ndarray | None = None,
    order: InterpolationOrder = 3,
    mode: InterpolationMode = 'grid-constant',
    cval: float = 0.0,
    prefilter: bool = True,
    *,
    fmap_space: FieldmapSpace = 'target',
    gnc: tuple[np.ndarray, np.ndarray] | None = None,
) -> np.ndarray:
    """Resample a volume at specified coordinates

    This function implements simultaneous head-motion correction and
    susceptibility-distortion correction. It accepts coordinates in
    the source voxel space. It is the responsibility of the caller to
    transform coordinates from any other target space.

    Parameters
    ----------
    data
        The data array to resample
    coordinates
        The first-approximation voxel coordinates to sample from ``data``
        The first dimension should have length ``data.ndim``. The further
        dimensions have the shape of the target array.
    pe_info
        The readout vector in the form of (axis, signed-readout-time)
        ``(1, -0.04)`` becomes ``[0, -0.04, 0]``, which indicates that a
        +1 Hz deflection in the field shifts 0.04 voxels toward the start
        of the data array in the second dimension.
    fieldmap_gradient
        Used to calculate the Jacobian determinant of the susceptibility distortion
        in the given volume. For ``fmap_space='target'``, the gradient of the fieldmap
        with respect to the source voxel index, in Hz per voxel, sampled at
        ``coordinates``, with shape ``(*fmap_hz.shape, 3)``. For
        ``fmap_space='source'``, ``'estimate'``: the derivative of ``fmap_hz`` along
        the phase-encoding axis, by central differences, in Hz per voxel.
        If ``None``, Jacobian modulation is not applied.
    hmc_xfm
        Affine transformation accounting for head motion from the individual
        volume into the BOLD reference space. This affine must be in VOX2VOX
        form.
    fmap_hz
        The fieldmap, in Hz, in the space given by ``fmap_space``.
    output
        The dtype or a pre-allocated array for sampling into the target space.
        If pre-allocated, ``output.shape == coordinates.shape[1:]``.
    order
        Order of interpolation (default: 3 = cubic)
    mode
        How ``data`` is extended beyond its boundaries. See
        :func:`scipy.ndimage.map_coordinates` for more details.
    cval
        Value to fill past edges of ``data`` if ``mode`` is ``'constant'``.
    prefilter
        Determines if ``data`` is pre-filtered before interpolation.
    fmap_space
        Space of ``fmap_hz`` and ``fieldmap_gradient``: ``'target'``, sampled at
        ``coordinates``, or ``'source'``, on the voxel grid of ``data``, in the
        undistorted space of this volume before head-motion correction. A ``'source'``
        field and its gradient are sampled after head motion, with linear interpolation.

    Returns
    -------
    resampled_array
        The resampled array, with shape ``coordinates.shape[1:]``.
    """
    if hmc_xfm is not None:
        # Move image with the head
        coords_shape = coordinates.shape
        coordinates = nb.affines.apply_affine(
            hmc_xfm, coordinates.reshape(coords_shape[0], -1).T
        ).T.reshape(coords_shape)
    else:
        # Copy coordinates to avoid interfering with other calls
        coordinates = coordinates.copy()

    axis, trt = pe_info
    if fmap_space == 'source':
        # The field of this volume, where the head is in this volume
        vsm = ndi.map_coordinates(fmap_hz, coordinates, order=1, mode='nearest') * trt
    else:
        vsm = fmap_hz * trt
    coordinates[axis, ...] += vsm

    sample = coordinates
    if gnc is not None:
        # coordinates are now voxels of the gradient-unwarped volume, which shares the grid of
        # data. The displacement takes each to the voxel of data it was imaged at.
        shift, gnc_jac = gnc
        sample = coordinates + np.stack(
            [ndi.map_coordinates(s, coordinates, order=1, mode='nearest') for s in shift]
        )

    result = ndi.map_coordinates(
        data,
        sample,
        output=output,
        order=order,
        mode=mode,
        cval=cval,
        prefilter=prefilter,
    )

    if fieldmap_gradient is not None and fmap_space == 'source':
        # The field is in the pose of this volume: J = 1 + trt * dF/d(axis),
        # sampled where the field was sampled
        coordinates[axis, ...] -= vsm
        gradient = ndi.map_coordinates(
            np.gradient(fmap_hz, axis=axis), coordinates, order=1, mode='nearest'
        )
        jac = 1 + trt * gradient
        result *= np.clip(jac, 0, None)
    elif isinstance(fieldmap_gradient, np.ndarray):
        # Pull the PE step back into the reference pose: J = 1 + trt * g . inv(H)[:, axis]
        step = np.eye(3)[axis] if hmc_xfm is None else np.linalg.inv(hmc_xfm[:3, :3])[:, axis]
        jac = 1 + trt * (fieldmap_gradient @ step.astype('f4'))
        result *= np.clip(jac, 0, None)

    if gnc is not None:
        if fieldmap_gradient is not None and fmap_space == 'source':
            raise NotImplementedError('gnc with a source-space fieldmap gradient')
        result *= ndi.map_coordinates(gnc_jac, coordinates, order=1, mode='nearest')

    return result


def resample_series(
    data: np.ndarray,
    coordinates: np.ndarray,
    pe_info: list[tuple[int, float]],
    fieldmap_gradient: np.ndarray | Literal['estimate'] | None,
    hmc_xfms: list[np.ndarray] | None,
    fmap_hz: np.ndarray,
    output_dtype: np.dtype | str | None = None,
    order: InterpolationOrder = 3,
    mode: InterpolationMode = 'grid-constant',
    cval: float = 0.0,
    prefilter: bool = True,
    nthreads: int = 1,
    *,
    fmap_space: FieldmapSpace = 'target',
    gnc: tuple[np.ndarray, np.ndarray] | None = None,
) -> np.ndarray:
    """Resample a 4D time series at specified coordinates

    This function implements simultaneous head-motion correction and
    susceptibility-distortion correction. It accepts coordinates in
    the source voxel space. It is the responsibility of the caller to
    transform coordinates from any other target space.

    Parameters
    ----------
    data
        The data array to resample
    coordinates
        The first-approximation voxel coordinates to sample from ``data``.
        The first dimension should have length 3.
        The further dimensions determine the shape of the target array.
    pe_info
        A list of readout vectors in the form of (axis, signed-readout-time)
        ``(1, -0.04)`` becomes ``[0, -0.04, 0]``, which indicates that a
        +1 Hz deflection in the field shifts 0.04 voxels toward the start
        of the data array in the second dimension.
        One per volume of ``data``.
    fieldmap_gradient
        For ``fmap_space='target'``, the gradient of the fieldmap with respect to the
        source voxel index, in Hz per voxel, with shape ``(*fmap_hz.shape, 3)``. For
        ``fmap_space='source'``, ``'estimate'``, to estimate the gradient of each
        volume's field. If given, each volume is multiplied by its own Jacobian; see
        :func:`resample_vol`.
    hmc_xfm
        A sequence of affine transformations accounting for head motion from
        the individual volume into the BOLD reference space.
        These affines must be in VOX2VOX form.
    fmap_hz
        The fieldmap, in Hz. For ``fmap_space='target'``, one field sampled at
        ``coordinates``, applied to every volume. For ``fmap_space='source'``, one field
        per volume of ``data``, on the voxel grid of ``data``, with the volumes along the
        last axis; see :func:`resample_vol`.
    output_dtype
        The dtype of the output array (default: the dtype of ``data``).
    order
        Order of interpolation (default: 3 = cubic)
    mode
        How ``data`` is extended beyond its boundaries. See
        :func:`scipy.ndimage.map_coordinates` for more details.
    cval
        Value to fill past edges of ``data`` if ``mode`` is ``'constant'``.
    prefilter
        Determines if ``data`` is pre-filtered before interpolation.
    nthreads
        Number of threads to use for parallel resampling
    fmap_space
        Space of ``fmap_hz`` and ``fieldmap_gradient``, ``'target'`` or ``'source'``;
        see :func:`resample_vol`.

    Returns
    -------
    resampled_array
        The resampled array, with shape ``coordinates.shape[1:] + (N,)``,
        where N is the number of volumes in ``data``.
    """
    output = np.dtype(output_dtype) if output_dtype is not None else data.dtype
    n_volumes = data.shape[-1] if data.ndim == 4 else 1

    if fmap_space not in ('target', 'source'):
        raise ValueError(f"Unknown fieldmap space {fmap_space!r}; expected 'target' or 'source'.")
    msg = f'Expected {n_volumes} {{}}, one per volume; got {{}}.'
    if len(pe_info) != n_volumes:
        raise ValueError(msg.format('pe_info entries', len(pe_info)))
    if hmc_xfms and len(hmc_xfms) != n_volumes:
        raise ValueError(msg.format('head-motion transforms', len(hmc_xfms)))
    if not np.isfinite(fmap_hz).all():
        raise ValueError('The fieldmap must be finite.')

    estimate = isinstance(fieldmap_gradient, str)
    if estimate and fieldmap_gradient != 'estimate':
        raise ValueError(f"Unknown fieldmap_gradient {fieldmap_gradient!r}; expected 'estimate'.")
    if fmap_space == 'source':
        if fmap_hz.shape != (*data.shape[:3], n_volumes):
            raise ValueError(
                f'A source-space fieldmap must have shape {(*data.shape[:3], n_volumes)}: '
                f'the grid of the data, with one volume per data volume; got {fmap_hz.shape}.'
            )
        if fieldmap_gradient is not None and not estimate:
            raise ValueError("A source-space fieldmap takes fieldmap_gradient='estimate' or None.")
        fmap_vols = list(np.rollaxis(fmap_hz, -1, 0))
    else:
        if estimate:
            raise ValueError(
                "fieldmap_gradient='estimate' requires a source-space fieldmap; for a "
                'target-space fieldmap, use reconstruct_gradient.'
            )
        fmap_vols = [fmap_hz] * n_volumes

    if data.ndim == 3:
        return resample_vol(
            data,
            coordinates,
            pe_info[0],
            fieldmap_gradient,
            hmc_xfms[0] if hmc_xfms else None,
            fmap_vols[0],
            output,
            order,
            mode,
            cval,
            prefilter,
            fmap_space=fmap_space,
            gnc=gnc,
        )

    # Order F ensures individual volumes are contiguous in memory
    # Also matches NIfTI, making final save more efficient
    out_array = np.zeros(coordinates.shape[1:] + data.shape[-1:], dtype=output, order='F')

    with ThreadPoolExecutor(max_workers=nthreads) as executor:
        jobs = [
            executor.submit(
                resample_vol,
                data=volume,
                coordinates=coordinates,
                pe_info=pe_info[volid],
                fieldmap_gradient=fieldmap_gradient,
                hmc_xfm=hmc_xfms[volid] if hmc_xfms else None,
                fmap_hz=fmap_vols[volid],
                output=out_array[..., volid],
                order=order,
                mode=mode,
                cval=cval,
                prefilter=prefilter,
                fmap_space=fmap_space,
                gnc=gnc,
            )
            for volid, volume in enumerate(np.rollaxis(data, -1, 0))
        ]
    for job in jobs:
        job.result()  # Re-raise any exception from the workers

    return out_array


def resample_image[T: SpatialImage](
    source: SpatialImage,
    target: T,
    transforms: nt.TransformChain,
    *,
    fieldmap: SpatialImage | None,
    pe_info: list[tuple[int, float]] | None,
    fieldmap_gradient: SpatialImage | Literal['estimate'] | None = None,
    fieldmap_space: FieldmapSpace = 'target',
    nthreads: int = 1,
    output_dtype: np.dtype | str | None = 'f4',
    order: InterpolationOrder = 3,
    mode: InterpolationMode = 'grid-constant',
    cval: float = 0.0,
    prefilter: bool = True,
    gnc_warp: SpatialImage | None = None,
    gnc_jacobian: SpatialImage | None = None,
) -> T:
    r"""Resample a 3- or 4D image into a target space, applying head-motion
    and susceptibility-distortion correction simultaneously.

    Parameters
    ----------
    source
        The 3D bold image or 4D bold series to resample.
    target
        An image sampled in the target space.
    transforms
        A nitransforms TransformChain that maps images from the individual
        BOLD volume space into the target space.
    fieldmap
        The fieldmap, in Hz, in the space given by ``fieldmap_space``.
    pe_info
        A list of readout vectors in the form of (axis, signed-readout-time)
        ``(1, -0.04)`` becomes ``[0, -0.04, 0]``, which indicates that a
        +1 Hz deflection in the field shifts 0.04 voxels toward the start
        of the data array in the second dimension.
        One per volume of ``source``; required with ``fieldmap``.
    fieldmap_gradient
        The gradient of the fieldmap, for Jacobian modulation, depending on
        ``fieldmap_space``:

        ``'target'``
            The gradient along the ``source`` world axes, in Hz/mm, sampled in the
            target space, with shape ``(*target.shape[:3], 1, 3)``, from
            :func:`~nipost.fieldmap.reconstruct_gradient`, whose ``fmap2epi`` maps
            ``source`` world points to fieldmap points. Each volume is multiplied by
            :math:`J_t = 1 + \tau_t\,\mathbf g\cdot(\tilde H_t^{-1})_{[:,p_t]}`,
            where :math:`\mathbf g` is the gradient with respect to the source voxel
            index and :math:`\tilde H_t` the volume's head motion in voxel coordinates.
        ``'source'``
            ``'estimate'``: the derivative of each volume's field along its
            phase-encoding axis :math:`p_t` is estimated by central differences, in Hz
            per voxel. Each volume is multiplied by
            :math:`J_t = 1 + \tau_t\,\partial_{p_t} F_t`, sampled with the field.

        :math:`(p_t, \tau_t)` is the volume's ``pe_info``, and the Jacobian is clipped
        at 0. If ``None``, no modulation is applied. Requires ``fieldmap``.
    fieldmap_space
        Space of ``fieldmap``:

        ``'target'``
            One field, on the voxel grid of ``target``, applied to every volume of
            ``source``.
        ``'source'``
            One field per volume of ``source``, on the voxel grid of ``source``, each in
            the undistorted space of that volume before head-motion correction, as from
            a dynamic fieldmap estimation. Each volume's field is sampled after head
            motion. ``fieldmap`` may be stored in any orientation; it is reoriented to
            match ``source``.

            The field, and its gradient with ``fieldmap_gradient='estimate'``, are
            sampled with linear interpolation, extending the nearest value past the edge
            of the grid, whatever ``order``, ``mode``, ``cval`` and ``prefilter``.
    nthreads
        Number of threads to use for parallel resampling
    output_dtype
        The dtype of the output array; ``None`` gives float32.
    order
        Order of interpolation of ``source`` (default: 3 = cubic). Does not apply to a
        source-space ``fieldmap``; see ``fieldmap_space``.
    mode
        How ``source`` is extended beyond its boundaries. See
        :func:`scipy.ndimage.map_coordinates` for more details.
    cval
        Value to fill past edges of ``source`` if ``mode`` is ``'constant'``.
    prefilter
        Determines if ``source`` is pre-filtered before interpolation.

    Returns
    -------
    resampled_bold
        The BOLD series resampled into the target space
    """
    if fieldmap_gradient is not None and fieldmap is None:
        raise ValueError('fieldmap_gradient requires fieldmap')
    if fieldmap is not None and pe_info is None:
        raise ValueError('fieldmap requires pe_info')
    if fieldmap_space == 'source':
        if fieldmap is None:
            raise ValueError("fieldmap_space='source' requires fieldmap")
        # Match the axes of source; pe_info refers to source as given
        fieldmap = fieldmap.as_reoriented(
            nb.orientations.ornt_transform(
                nb.io_orientation(fieldmap.affine), nb.io_orientation(source.affine)
            )
        )
        # Shapes are checked by resample_series
        if not np.allclose(fieldmap.affine, source.affine, atol=1e-4):
            raise ValueError(
                "A fieldmap with fieldmap_space='source' must be on the voxel grid of "
                "source, but its affine does not match source's."
            )
    elif fieldmap is not None:
        # A target-space field is reconstructed on the target grid; any other grid is a mixup
        for name, image, shape in (
            ('fieldmap', fieldmap, target.shape[:3]),
            ('fieldmap_gradient', fieldmap_gradient, (*target.shape[:3], 1, 3)),
        ):
            if image is None or isinstance(image, str):
                continue
            if image.shape != shape or not np.allclose(image.affine, target.affine, atol=1e-4):
                raise ValueError(
                    f'A target-space {name} must be on the voxel grid of target, with shape '
                    f'{shape} and the affine of target; got shape {image.shape}.'
                )

    if not isinstance(transforms, nt.TransformChain):
        transforms = nt.TransformChain([transforms])
    if isinstance(transforms[-1], nt.linear.LinearTransformsMapping):
        transform_list, hmc = transforms[:-1], transforms[-1]
    else:
        if any(isinstance(xfm, nt.linear.LinearTransformsMapping) for xfm in transforms):
            classes = [xfm.__class__.__name__ for xfm in transforms]
            raise ValueError(f'HMC transforms must come last. Found sequence: {classes}')
        transform_list: list = transforms.transforms  # type: ignore[no-redef]
        hmc = []

    # Retrieve the RAS coordinates of the target space
    coordinates = nt.base.SpatialReference.factory(target).ndcoords.astype('f4')

    # We will operate in voxel space, so get the source affine
    vox2ras = source.affine
    ras2vox = np.linalg.inv(vox2ras)
    # Transform RAS2RAS head motion transforms to VOX2VOX
    hmc_xfms = [ras2vox @ xfm.matrix @ vox2ras for xfm in hmc]

    # After removing the head-motion transforms, add a mapping from boldref
    # world space to voxels. This new transform maps from world coordinates
    # in the target space to voxel coordinates in the source space.
    ref2vox = nt.TransformChain(transform_list + [nt.Affine(ras2vox)])
    mapped_coordinates = ref2vox.map(coordinates)

    # Some identities to reduce special casing downstream
    if fieldmap is None:
        fieldmap = nb.Nifti1Image(np.zeros(target.shape[:3], dtype='f4'), target.affine)
    if pe_info is None:
        pe_info = [(0, 0)] * (source.shape[3] if source.ndim == 4 else 1)
    gradient: np.ndarray | Literal['estimate'] | None
    if fieldmap_gradient is None or isinstance(fieldmap_gradient, str):
        gradient = fieldmap_gradient
    else:
        # Hz/mm along the source world axes -> Hz per source voxel
        g_mm = fieldmap_gradient.get_fdata(dtype='f4')[..., 0, :]
        gradient = g_mm @ vox2ras[:3, :3].astype('f4')

    gnc = None
    if (gnc_warp is None) != (gnc_jacobian is None):
        raise ValueError('gnc_warp and gnc_jacobian must be given together')
    if gnc_warp is not None:
        for name, image, shape in (
            ('gnc_warp', gnc_warp, (*source.shape[:3], 3)),
            ('gnc_jacobian', gnc_jacobian, source.shape[:3]),
        ):
            if image.shape != shape or not np.allclose(image.affine, source.affine, atol=1e-3):
                raise ValueError(f'{name} must be on the voxel grid of source, with shape {shape}')
        gnc = (
            np.moveaxis(gnc_warp.get_fdata(dtype='f4'), -1, 0),
            gnc_jacobian.get_fdata(dtype='f4'),
        )

    resampled_data = resample_series(
        data=source.get_fdata(dtype='f4'),
        coordinates=mapped_coordinates.T.reshape((3, *target.shape[:3])),
        pe_info=pe_info,
        fieldmap_gradient=gradient,
        hmc_xfms=hmc_xfms,
        fmap_hz=fieldmap.get_fdata(dtype='f4'),
        output_dtype=output_dtype,
        nthreads=nthreads,
        order=order,
        mode=mode,
        cval=cval,
        prefilter=prefilter,
        fmap_space=fieldmap_space,
        gnc=gnc,
    )
    # Geometry from target and timing from source; the rest of either header (a mask's
    # intent and calibration, say) does not describe the output
    resampled_img = target.__class__(resampled_data, target.affine)
    resampled_img.set_data_dtype(resampled_data.dtype)
    resampled_img.header.set_zooms(target.header.get_zooms()[:3] + source.header.get_zooms()[3:])
    target_hdr, source_hdr = target.header, source.header
    if isinstance(resampled_img, nb.Nifti1Image) and isinstance(target_hdr, nb.Nifti1Header):
        resampled_img.set_sform(*target_hdr.get_sform(coded=True))
        resampled_img.set_qform(*target_hdr.get_qform(coded=True))
        time_units = (
            source_hdr.get_xyzt_units()[1]
            if isinstance(source_hdr, nb.Nifti1Header)
            else 'unknown'
        )
        resampled_img.header.set_xyzt_units(target_hdr.get_xyzt_units()[0], time_units)

    return resampled_img
