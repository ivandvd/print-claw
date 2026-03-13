"""Mesh processing services - cleaning, decimation, and transformations."""

import logging
import math
from dataclasses import dataclass
from typing import Optional

import numpy as np
import trimesh
from scipy.spatial.transform import Rotation

from ..models import DEFAULT_MAX_FACES, PYMESHFIX_MIN_RETENTION

logger = logging.getLogger(__name__)


@dataclass
class CleaningOptions:
    """Options for mesh cleaning pipeline."""
    merge_vertices: bool = True
    remove_degenerate: bool = True
    remove_spaghetti: bool = True
    repair_mesh: bool = True
    smart_decimate: bool = False
    max_faces: int = DEFAULT_MAX_FACES
    min_component_ratio: float = 0.01


def decimate_to_max_faces(mesh: trimesh.Trimesh, max_faces: int = 100000) -> trimesh.Trimesh:
    """
    Decimate mesh to max_faces using quadric decimation.
    
    For multi-component meshes (common in AI-generated models):
    1. First attempts to unify/repair the mesh into a solid manifold
    2. Then decimates the unified mesh
    
    This prevents the "knife cut" effect where decimation breaks across components.
    
    Only runs if mesh has more faces than the limit.
    """
    if len(mesh.faces) == 0:
        return mesh
    
    current_faces = len(mesh.faces)
    
    if current_faces <= max_faces:
        logger.info(f"Decimation: skipped (already at {current_faces} faces, max is {max_faces})")
        return mesh
    
    # Check if mesh has multiple components
    try:
        components = mesh.split(only_watertight=False)
        num_components = len(components)
    except Exception:
        num_components = 1
    
    if num_components <= 1:
        # Single component - decimate directly
        logger.info(f"Decimation: single component mesh, decimating directly")
        return _decimate_single_mesh(mesh, max_faces, current_faces)
    
    logger.info(f"Decimation: found {num_components} components, attempting to unify first")
    
    # Step 1: Try to unify the mesh into a manifold before decimating
    unified_mesh = _unify_mesh_for_decimation(mesh)
    
    if unified_mesh is not None:
        # Check if unification produced a simpler mesh
        try:
            unified_components = unified_mesh.split(only_watertight=False)
            num_unified = len(unified_components)
        except Exception:
            num_unified = 1
        
        if num_unified < num_components:
            logger.info(f"Decimation: unified {num_components} -> {num_unified} components")
            return _decimate_single_mesh(unified_mesh, max_faces, len(unified_mesh.faces))
        else:
            logger.info(f"Decimation: unification didn't reduce components, decimating unified mesh")
            return _decimate_single_mesh(unified_mesh, max_faces, len(unified_mesh.faces))
    
    # Fallback: unification failed, decimate original
    logger.warning(f"Decimation: unification failed, decimating original mesh")
    return _decimate_single_mesh(mesh, max_faces, current_faces)


def _unify_mesh_for_decimation(mesh: trimesh.Trimesh) -> Optional[trimesh.Trimesh]:
    """
    Attempt to unify a multi-component mesh into a solid manifold.
    
    This prepares AI-generated meshes for decimation by:
    1. Merging close vertices to connect nearby components
    2. Filling small holes
    3. Using PyMeshFix to create a watertight mesh
    
    Returns the unified mesh, or None if unification fails.
    """
    try:
        # Work on a copy
        work_mesh = mesh.copy()
        original_faces = len(work_mesh.faces)
        
        # Step 1: Aggressive vertex merging to connect components
        # Use a larger tolerance to merge vertices that are close but not identical
        try:
            work_mesh.merge_vertices(merge_tex=True, merge_norm=True)
        except Exception:
            pass
        
        # Step 2: Remove degenerate faces that might prevent proper repair
        try:
            work_mesh.remove_degenerate_faces()
            work_mesh.remove_duplicate_faces()
            work_mesh.remove_unreferenced_vertices()
        except Exception:
            pass
        
        # Step 3: Try PyMeshFix to create a watertight mesh
        try:
            import pymeshfix
            
            meshfix = pymeshfix.MeshFix(work_mesh.vertices, work_mesh.faces)
            meshfix.repair(verbose=False)
            
            repaired_vertices = meshfix.mesh.points
            repaired_faces = meshfix.mesh.faces.reshape(-1, 4)[:, 1:4]
            
            repaired_mesh = trimesh.Trimesh(
                vertices=repaired_vertices, 
                faces=repaired_faces, 
                process=False
            )
            
            repaired_face_count = len(repaired_mesh.faces)
            
            # Accept repair if we kept at least 70% of faces
            # (more lenient than normal cleaning since we're preparing for decimation anyway)
            retention = repaired_face_count / original_faces if original_faces > 0 else 0
            
            if retention >= 0.70 and repaired_face_count > 0:
                logger.info(f"Decimation: PyMeshFix unified mesh ({retention:.1%} retention)")
                return repaired_mesh
            else:
                logger.info(f"Decimation: PyMeshFix too aggressive ({retention:.1%} retention), using original")
                
        except ImportError:
            logger.warning("Decimation: PyMeshFix not available for unification")
        except Exception as e:
            logger.warning(f"Decimation: PyMeshFix unification failed - {e}")
        
        # Step 4: If PyMeshFix failed, try filling holes
        try:
            if hasattr(work_mesh, 'fill_holes'):
                work_mesh.fill_holes()
                logger.info("Decimation: filled holes in mesh")
                return work_mesh
        except Exception:
            pass
        
        # Return the work mesh even without full repair - it still has merged vertices
        return work_mesh
        
    except Exception as e:
        logger.warning(f"Decimation: mesh unification failed - {e}")
        return None


def _decimate_single_mesh(
    mesh: trimesh.Trimesh, 
    max_faces: int, 
    current_faces: int,
    log_prefix: str = "Decimation"
) -> trimesh.Trimesh:
    """
    Decimate a single mesh using quadric decimation.
    
    The fast_simplification library's API takes a ratio of faces to REMOVE (0.0-1.0),
    not the ratio to keep.
    """
    if current_faces <= max_faces:
        return mesh
    
    target_ratio = max_faces / current_faces  # Fraction to keep (e.g., 0.2 = keep 20%)
    reduction_ratio = 1.0 - target_ratio       # Fraction to remove (e.g., 0.8 = remove 80%)
    reduction_ratio = max(0.01, min(0.99, reduction_ratio))
    
    try:
        decimated = mesh.simplify_quadric_decimation(reduction_ratio)
        if decimated is not None and len(decimated.faces) > 0:
            logger.info(f"{log_prefix}: {current_faces} -> {len(decimated.faces)} faces (target {max_faces})")
            return decimated
    except ImportError:
        logger.warning(f"{log_prefix}: fast_simplification not available")
    except Exception as e:
        logger.warning(f"{log_prefix}: decimation failed - {e}")
    
    logger.warning(f"{log_prefix}: failed, keeping original {current_faces} faces")
    return mesh


def remove_spaghetti_faces(mesh: trimesh.Trimesh, max_edge_fraction: float = 0.3) -> trimesh.Trimesh:
    """
    Remove "spaghetti" faces that span across the model.
    
    These are faces where an edge is abnormally long compared to the model's
    overall bounding box diagonal.
    """
    if len(mesh.faces) == 0:
        return mesh
    
    bounds = mesh.bounds
    if bounds is None:
        return mesh
    
    bbox_diagonal = np.linalg.norm(bounds[1] - bounds[0])
    if bbox_diagonal < 1e-10:
        return mesh
    
    max_edge_length = bbox_diagonal * max_edge_fraction
    
    vertices = mesh.vertices
    faces = mesh.faces
    
    v0 = vertices[faces[:, 0]]
    v1 = vertices[faces[:, 1]]
    v2 = vertices[faces[:, 2]]
    
    edge1_lengths = np.linalg.norm(v1 - v0, axis=1)
    edge2_lengths = np.linalg.norm(v2 - v1, axis=1)
    edge3_lengths = np.linalg.norm(v0 - v2, axis=1)
    
    max_edges = np.maximum(np.maximum(edge1_lengths, edge2_lengths), edge3_lengths)
    keep_mask = max_edges <= max_edge_length
    
    removed_count = np.sum(~keep_mask)
    
    if removed_count > 0:
        new_faces = faces[keep_mask]
        mesh = trimesh.Trimesh(vertices=vertices, faces=new_faces, process=False)
        mesh.remove_unreferenced_vertices()
        logger.info(f"Mesh cleaning: removed {removed_count} spaghetti faces")
    
    return mesh


def clean_mesh(mesh: trimesh.Trimesh, options: Optional[CleaningOptions] = None) -> trimesh.Trimesh:
    """
    Clean a mesh by removing floating particles, degenerate faces, and filling holes.
    
    This is particularly useful for AI-generated 3D models which often have artifacts.
    """
    if options is None:
        options = CleaningOptions()
    
    original_faces = len(mesh.faces)
    original_vertices = len(mesh.vertices)
    
    logger.info(f"=== MESH CLEANING START === Input: {original_faces} faces, {original_vertices} vertices")

    # Step 0: Pre-decimation — reduce oversized meshes before expensive cleaning steps.
    # PyMeshFix (step 7) and smart decimation (step 10) both OOM on very large meshes.
    PRE_DECIMATE_THRESHOLD = 800_000
    if original_faces > PRE_DECIMATE_THRESHOLD:
        target = min(options.max_faces, PRE_DECIMATE_THRESHOLD) if options.smart_decimate else PRE_DECIMATE_THRESHOLD
        logger.info(f"Step 0 (pre-decimation): {original_faces} faces exceeds {PRE_DECIMATE_THRESHOLD}, reducing to ~{target}")
        mesh = _decimate_single_mesh(mesh, target, original_faces, log_prefix="Pre-decimation")

    # Step 1: Merge vertices
    if options.merge_vertices:
        try:
            verts_before = len(mesh.vertices)
            mesh.merge_vertices()
            verts_after = len(mesh.vertices)
            if verts_after != verts_before:
                logger.info(f"Step 1 (merge vertices): {verts_before} -> {verts_after}")
        except Exception as e:
            logger.warning(f"Step 1 (merge vertices): failed - {e}")
    
    # Steps 2-5: Basic cleanup
    if options.remove_degenerate:
        try:
            mesh.remove_degenerate_faces()
        except Exception:
            pass
        try:
            mesh.remove_duplicate_faces()
        except Exception:
            pass
        try:
            mesh.remove_infinite_values()
        except Exception:
            pass
        try:
            mesh.remove_unreferenced_vertices()
        except Exception:
            pass
    
    # Step 6: Remove spaghetti faces
    if options.remove_spaghetti:
        try:
            faces_before = len(mesh.faces)
            mesh = remove_spaghetti_faces(mesh, max_edge_fraction=0.3)
            faces_after = len(mesh.faces)
            if faces_after != faces_before:
                logger.info(f"Step 6 (spaghetti faces): {faces_before} -> {faces_after}")
        except Exception as e:
            logger.warning(f"Step 6 (spaghetti faces): failed - {e}")
    
    # Step 7: PyMeshFix repair
    if options.repair_mesh:
        mesh = _pymeshfix_repair(mesh, options.min_component_ratio)
    
    # Step 8: Fix normals
    if options.merge_vertices or options.remove_degenerate or options.remove_spaghetti or options.repair_mesh:
        try:
            if hasattr(mesh, 'fix_normals'):
                mesh.fix_normals()
        except Exception:
            pass
    
    # Step 9: Final cleanup
    try:
        mesh.remove_unreferenced_vertices()
    except Exception:
        pass
    
    # Step 10: Smart decimation
    if options.smart_decimate and len(mesh.faces) > options.max_faces:
        logger.info(f"Step 10 (smart decimation): {len(mesh.faces)} faces exceeds max {options.max_faces}")
        mesh = decimate_to_max_faces(mesh, max_faces=options.max_faces)
    
    cleaned_faces = len(mesh.faces)
    faces_change = original_faces - cleaned_faces
    faces_pct = (faces_change / original_faces * 100) if original_faces > 0 else 0
    
    logger.info(
        f"=== MESH CLEANING COMPLETE === "
        f"Faces: {original_faces} -> {cleaned_faces} ({faces_change:+d}, {faces_pct:+.1f}%)"
    )
    
    return mesh


def _pymeshfix_repair(mesh: trimesh.Trimesh, min_component_ratio: float = 0.01) -> trimesh.Trimesh:
    """Run PyMeshFix repair with component grouping."""
    try:
        import pymeshfix
    except ImportError:
        logger.warning("Step 7 (PyMeshFix): not installed, skipping")
        return mesh
    
    faces_before = len(mesh.faces)
    
    try:
        components = mesh.split(only_watertight=False)
    except Exception:
        components = [mesh]
    
    if len(components) == 1:
        logger.info(f"Step 7 (PyMeshFix): single component with {faces_before} faces")
        significant_groups = components
    else:
        logger.info(f"Step 7 (PyMeshFix): found {len(components)} components, grouping by proximity...")
        
        # Calculate bounding box for each component
        component_data = []
        for idx, comp in enumerate(components):
            try:
                if comp.bounds is not None and len(comp.faces) > 0:
                    bounds = comp.bounds
                    bbox_volume = np.prod(bounds[1] - bounds[0])
                    bbox_diagonal = np.linalg.norm(bounds[1] - bounds[0])
                else:
                    bounds = None
                    bbox_volume = 0
                    bbox_diagonal = 0
            except Exception:
                bounds = None
                bbox_volume = 0
                bbox_diagonal = 0
            component_data.append({
                'idx': idx,
                'comp': comp,
                'bounds': bounds,
                'volume': bbox_volume,
                'diagonal': bbox_diagonal,
                'faces': len(comp.faces),
                'group': idx
            })
        
        max_diagonal = max(cd['diagonal'] for cd in component_data) if component_data else 0
        proximity_threshold = max_diagonal * 0.01
        
        def bbox_distance(bounds1, bounds2):
            if bounds1 is None or bounds2 is None:
                return float('inf')
            gaps = []
            for axis in range(3):
                gap = max(0, bounds1[0][axis] - bounds2[1][axis])
                gap = max(gap, bounds2[0][axis] - bounds1[1][axis])
                gaps.append(gap)
            return np.linalg.norm(gaps)
        
        # Group components by proximity
        for i in range(len(component_data)):
            for j in range(i + 1, len(component_data)):
                if component_data[i]['group'] != component_data[j]['group']:
                    dist = bbox_distance(component_data[i]['bounds'], component_data[j]['bounds'])
                    if dist < proximity_threshold:
                        old_group = component_data[j]['group']
                        new_group = component_data[i]['group']
                        for cd in component_data:
                            if cd['group'] == old_group:
                                cd['group'] = new_group
        
        # Calculate total volume for each group
        groups = {}
        for cd in component_data:
            g = cd['group']
            if g not in groups:
                groups[g] = {'components': [], 'total_volume': 0, 'total_faces': 0}
            groups[g]['components'].append(cd['comp'])
            groups[g]['total_volume'] += cd['volume']
            groups[g]['total_faces'] += cd['faces']
        
        largest_group_volume = max(g['total_volume'] for g in groups.values()) if groups else 0
        
        # Keep groups >= 10% of largest
        min_ratio = 0.10
        significant_groups = []
        debris_groups = 0
        debris_faces = 0
        
        for group_id, group_data in groups.items():
            if largest_group_volume > 0 and group_data['total_volume'] >= largest_group_volume * min_ratio:
                if len(group_data['components']) == 1:
                    merged_group = group_data['components'][0]
                else:
                    merged_group = trimesh.util.concatenate(group_data['components'])
                significant_groups.append(merged_group)
            else:
                debris_groups += 1
                debris_faces += group_data['total_faces']
        
        kept_groups = len(groups) - debris_groups
        logger.info(f"Step 7 (PyMeshFix): {len(groups)} groups, keeping {kept_groups} (>= 10% of main)")
        if debris_groups > 0:
            logger.info(f"Step 7 (PyMeshFix): removing {debris_groups} debris groups ({debris_faces} faces)")
    
    # Run PyMeshFix on each group
    repaired_groups = []
    
    for i, group_mesh in enumerate(significant_groups):
        group_faces_before = len(group_mesh.faces)
        
        try:
            meshfix = pymeshfix.MeshFix(group_mesh.vertices, group_mesh.faces)
            meshfix.repair(verbose=False)
            
            repaired_vertices, repaired_faces = meshfix.mesh.points, meshfix.mesh.faces.reshape(-1, 4)[:, 1:4]
            repaired_group = trimesh.Trimesh(vertices=repaired_vertices, faces=repaired_faces, process=False)
            
            group_faces_after = len(repaired_group.faces)
            face_retention = group_faces_after / group_faces_before if group_faces_before > 0 else 0
            
            if face_retention < PYMESHFIX_MIN_RETENTION:
                repaired_groups.append(group_mesh)
                logger.info(f"  Group {i+1}: kept original (PyMeshFix too aggressive)")
            else:
                repaired_groups.append(repaired_group)
        except Exception as e:
            repaired_groups.append(group_mesh)
            logger.warning(f"  Group {i+1}: kept original (error: {e})")
    
    # Merge all repaired groups
    if len(repaired_groups) == 0:
        logger.warning("Step 7 (PyMeshFix): no groups left after repair!")
        return mesh
    elif len(repaired_groups) == 1:
        return repaired_groups[0]
    else:
        return trimesh.util.concatenate(repaired_groups)


def apply_rotation(mesh: trimesh.Trimesh, rotation_x: float, rotation_y: float, rotation_z: float) -> trimesh.Trimesh:
    """Apply Euler rotation (in degrees) to mesh."""
    if rotation_x == 0.0 and rotation_y == 0.0 and rotation_z == 0.0:
        return mesh
    
    r = Rotation.from_euler('xyz', [rotation_x, rotation_y, rotation_z], degrees=True)
    rotation_matrix = np.eye(4)
    rotation_matrix[:3, :3] = r.as_matrix()
    mesh.apply_transform(rotation_matrix)
    return mesh


def apply_scaling(mesh: trimesh.Trimesh, max_dimension_mm: Optional[float]) -> trimesh.Trimesh:
    """Scale mesh so its largest dimension equals max_dimension_mm."""
    if max_dimension_mm is None:
        return mesh
    
    if not math.isfinite(max_dimension_mm) or max_dimension_mm <= 0:
        raise ValueError("max_dimension_mm must be a positive finite value")
    
    bounds = mesh.bounds
    if bounds is None or bounds.shape != (2, 3):
        raise ValueError("Unable to determine mesh bounds")
    
    span = bounds[1] - bounds[0]
    max_span = float(np.max(span))
    
    if not math.isfinite(max_span) or max_span <= 0:
        raise ValueError("Unable to determine mesh extent for scaling")
    
    scale_factor = max_dimension_mm / max_span
    mesh.apply_scale(scale_factor)
    return mesh


def lift_to_build_plate(mesh: trimesh.Trimesh) -> trimesh.Trimesh:
    """Lift mesh so its base touches the build plate (Z=0)."""
    bounds = mesh.bounds
    if bounds is None or bounds.shape != (2, 3):
        return mesh
    
    min_z = float(bounds[0][2])
    if math.isfinite(min_z) and not math.isclose(min_z, 0.0, abs_tol=1e-6):
        mesh.apply_translation([0.0, 0.0, -min_z])
    
    # Clamp tiny negative z from numeric precision
    bounds = mesh.bounds
    if bounds[0][2] < 0 and abs(bounds[0][2]) <= 1e-6:
        mesh.apply_translation([0.0, 0.0, -float(bounds[0][2])])
    
    return mesh

