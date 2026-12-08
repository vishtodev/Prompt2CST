from __future__ import annotations

from .common import format_number


def compile_mesh(mesh) -> str:
    """Compile global hexahedral mesh density as a CST ``MeshSettings`` block.

    The ``With MeshSettings / .SetMeshType / .Set "<key>", "<value>"`` pattern
    is documented in the CST 2026 help.  Whether CST applied the values is
    checked after each solve from the mesh-cell count in the project's
    ``Result/Model.log`` (see ``cst_bridge.read_cst_solver_log``).
    """
    if mesh.local_refinements:
        raise ValueError("Unsupported compiler capability: mesh.local_refinement")
    lines = [
        "With MeshSettings",
        '    .SetMeshType "Hex"',
        f'    .Set "StepsPerWaveNear", "{format_number(mesh.lines_per_wavelength)}"',
        f'    .Set "StepsPerWaveFar", "{format_number(mesh.lines_per_wavelength)}"',
    ]
    if mesh.cells_per_max_box_edge is not None:
        lines.append(f'    .Set "StepsPerBoxNear", "{format_number(mesh.cells_per_max_box_edge)}"')
    lines.append("End With")
    return "\n".join(lines)
