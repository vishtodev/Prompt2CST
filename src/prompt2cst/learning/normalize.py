"""Reversible physics-normalized coordinates for the probe-fed rectangular patch.

The reference design is the repository's own closed-form patch,
``prompt2cst.design.calculate_rectangular_patch`` (Hammerstad
transmission-line model with fringing extension), evaluated at the
specification's f0 and substrate.  Only its resonant length and width are
used as anchors; its inset-feed, feed-line and ground outputs belong to the
inset-fed design and are ignored.

Feed convention (from ``probe_fed_patch``): ``feed_offset_mm`` is the probe's
distance from the x = -L/2 radiating edge, so the probe sits at
x = -L/2 + offset.  The normalized ``feed_inset_ratio`` is offset / (L/2):
0 at the radiating edge, 1 at the patch centre.
"""

from __future__ import annotations

from ..design import PatchInputs, calculate_rectangular_patch
from .schema import PatchGeometryMM, PatchNormalized, ReferenceDesign, Substrate

REFERENCE_METHOD = "hammerstad_transmission_line_v1"
REFERENCE_FUNCTION = "prompt2cst.design.calculate_rectangular_patch"
REFERENCE_ASSUMPTIONS = (
    "Closed-form transmission-line model (Hammerstad effective permittivity and fringing extension).",
    "Evaluated at the specification f0 and substrate (relative permittivity, height, loss tangent).",
    "Infinite ground plane and zero metal thickness are implicit in the formulas.",
    "Only the resonant length and the width are used as anchors; the inset-feed outputs are ignored.",
)


def reference_patch(f0_ghz: float, substrate: Substrate) -> ReferenceDesign:
    """Closed-form anchor design for one specification."""
    design = calculate_rectangular_patch(PatchInputs(
        frequency_ghz=f0_ghz,
        relative_permittivity=substrate.relative_permittivity,
        substrate_height_mm=substrate.height_mm,
        loss_tangent=substrate.loss_tangent,
    ))
    return ReferenceDesign(
        method=REFERENCE_METHOD,
        function=REFERENCE_FUNCTION,
        inputs={
            "f0_ghz": f0_ghz,
            "relative_permittivity": substrate.relative_permittivity,
            "substrate_height_mm": substrate.height_mm,
            "loss_tangent": substrate.loss_tangent,
        },
        length_mm=design.patch_length_mm,
        width_mm=design.patch_width_mm,
        effective_permittivity=design.effective_permittivity,
        fringing_extension_mm=design.fringing_extension_mm,
        assumptions=REFERENCE_ASSUMPTIONS,
    )


def validate_patch_geometry(geometry: PatchGeometryMM) -> None:
    """Physical consistency checks shared by normalization and de-normalization."""
    if not geometry.feed_offset_from_radiating_edge_mm < geometry.patch_length_mm / 2:
        raise ValueError("feed must lie between the radiating edge and the patch centre")
    if geometry.ground_length_mm < geometry.patch_length_mm or geometry.ground_width_mm < geometry.patch_width_mm:
        raise ValueError("ground plane must be at least as large as the patch")
    if geometry.metal_thickness_mm >= geometry.substrate_height_mm:
        raise ValueError("metal must be thinner than the substrate")


def normalize_patch(geometry: PatchGeometryMM, reference: ReferenceDesign) -> PatchNormalized:
    validate_patch_geometry(geometry)
    h = geometry.substrate_height_mm
    if abs(h - reference.inputs["substrate_height_mm"]) > 1e-9:
        raise ValueError("geometry substrate height differs from the reference design's")
    return PatchNormalized(
        length_ratio=geometry.patch_length_mm / reference.length_mm,
        width_ratio=geometry.patch_width_mm / reference.width_mm,
        feed_inset_ratio=geometry.feed_offset_from_radiating_edge_mm / (geometry.patch_length_mm / 2),
        ground_margin_x_h=(geometry.ground_length_mm - geometry.patch_length_mm) / (2 * h),
        ground_margin_y_h=(geometry.ground_width_mm - geometry.patch_width_mm) / (2 * h),
        metal_thickness_h=geometry.metal_thickness_mm / h,
    )


def denormalize_patch(normalized: PatchNormalized, reference: ReferenceDesign) -> PatchGeometryMM:
    """Exact inverse of ``normalize_patch`` for the same reference design."""
    h = reference.inputs["substrate_height_mm"]
    length = normalized.length_ratio * reference.length_mm
    width = normalized.width_ratio * reference.width_mm
    geometry = PatchGeometryMM(
        patch_length_mm=length,
        patch_width_mm=width,
        feed_offset_from_radiating_edge_mm=normalized.feed_inset_ratio * length / 2,
        ground_length_mm=length + 2 * h * normalized.ground_margin_x_h,
        ground_width_mm=width + 2 * h * normalized.ground_margin_y_h,
        substrate_height_mm=h,
        metal_thickness_mm=normalized.metal_thickness_h * h,
    )
    validate_patch_geometry(geometry)
    return geometry
