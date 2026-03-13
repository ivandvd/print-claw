"""Format conversion endpoints - GLB to STL/USDZ, USDZ to STL."""

import asyncio
import logging
import math
import re
import shutil
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Optional

import numpy as np
import trimesh
from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from starlette.background import BackgroundTask

from ..models import DEFAULT_MAX_FACES
from ..services import mesh as mesh_service
from ..services.mesh import CleaningOptions

logger = logging.getLogger(__name__)
router = APIRouter()

# Concurrency control: limit simultaneous mesh processing to prevent OOM
# Adjust based on your server's memory (3GB RAM → max 2 concurrent heavy operations)
MAX_CONCURRENT_CONVERSIONS = 2
_conversion_semaphore = asyncio.Semaphore(MAX_CONCURRENT_CONVERSIONS)

# Track active conversions for monitoring
_active_conversions = 0


def _parse_float(value: str, default: float = 0.0) -> float:
    """Parse float with default value."""
    if not value or not value.strip():
        return default
    try:
        return float(value.strip())
    except ValueError:
        return default


def _parse_bool(value: str, default: bool = True) -> bool:
    """Parse boolean string."""
    if not value or not value.strip():
        return default
    return value.strip().lower() not in ("false", "0", "no")


def _parse_int(value: str, default: int) -> int:
    """Parse int with default value."""
    if not value or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _get_capacity_headers() -> dict[str, str]:
    """Get headers with current server capacity info."""
    available = MAX_CONCURRENT_CONVERSIONS - _active_conversions
    return {
        "X-Server-Active-Conversions": str(_active_conversions),
        "X-Server-Max-Concurrent": str(MAX_CONCURRENT_CONVERSIONS),
        "X-Server-Available-Slots": str(available),
        "X-Server-Accepting-Requests": "true" if available > 0 else "false",
    }


@router.get("/status")
async def get_conversion_status():
    """
    Get current server capacity status.
    
    Useful for client-side queuing - check this before submitting a conversion request.
    
    Response includes both JSON body and X-Server-* headers with capacity info.
    """
    available_slots = MAX_CONCURRENT_CONVERSIONS - _active_conversions
    return {
        "active_conversions": _active_conversions,
        "max_concurrent": MAX_CONCURRENT_CONVERSIONS,
        "available_slots": available_slots,
        "accepting_requests": available_slots > 0,
    }


@router.post("/glb-to-stl")
async def convert_glb_to_stl(
    model: UploadFile = File(..., description="GLB 3D model file (.glb)"),
    max_dimension_mm: str = Form(default="", description="Scale mesh to this size (mm)"),
    rotation_x: str = Form(default="", description="Rotation around X axis (degrees)"),
    rotation_y: str = Form(default="", description="Rotation around Y axis (degrees)"),
    rotation_z: str = Form(default="", description="Rotation around Z axis (degrees)"),
    clean_mesh: str = Form(default="true", description="Enable mesh cleaning"),
    smart_decimate: str = Form(default="true", description="Reduce mesh to max_faces if needed"),
    max_faces: str = Form(default="150000", description="Maximum face count"),
    merge_vertices: str = Form(default="true", description="Merge close vertices"),
    remove_degenerate: str = Form(default="true", description="Remove degenerate faces"),
    remove_spaghetti: str = Form(default="true", description="Remove spaghetti faces"),
    repair_mesh: str = Form(default="true", description="Run PyMeshFix repair"),
) -> FileResponse:
    """Convert GLB to STL format for 3D printing."""
    global _active_conversions
    
    # Check if server is at capacity
    if _conversion_semaphore.locked() and _active_conversions >= MAX_CONCURRENT_CONVERSIONS:
        logger.warning(f"Server at capacity ({_active_conversions} active conversions)")
        raise HTTPException(
            status_code=503,
            detail=f"Server busy. {_active_conversions} conversions in progress. Please retry in a few seconds.",
            headers={"Retry-After": "10", **_get_capacity_headers()}
        )
    
    async with _conversion_semaphore:
        _active_conversions += 1
        logger.info(f"Starting GLB-to-STL conversion ({_active_conversions}/{MAX_CONCURRENT_CONVERSIONS} slots used)")
        
        try:
            return await _convert_glb_to_stl_impl(
                model, max_dimension_mm, rotation_x, rotation_y, rotation_z,
                clean_mesh, smart_decimate, max_faces, merge_vertices,
                remove_degenerate, remove_spaghetti, repair_mesh
            )
        finally:
            _active_conversions -= 1
            logger.info(f"Completed GLB-to-STL conversion ({_active_conversions}/{MAX_CONCURRENT_CONVERSIONS} slots used)")


async def _convert_glb_to_stl_impl(
    model: UploadFile,
    max_dimension_mm: str,
    rotation_x: str,
    rotation_y: str,
    rotation_z: str,
    clean_mesh: str,
    smart_decimate: str,
    max_faces: str,
    merge_vertices: str,
    remove_degenerate: str,
    remove_spaghetti: str,
    repair_mesh: str,
) -> FileResponse:
    """Internal implementation of GLB to STL conversion."""
    original_name = model.filename or f"model-{uuid.uuid4()}"
    extension = Path(original_name).suffix.lower()
    if extension != ".glb":
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {extension}")
    
    # Parse parameters
    max_dimension_parsed = _parse_float(max_dimension_mm) if max_dimension_mm and max_dimension_mm.strip() else None
    rotation_x_parsed = _parse_float(rotation_x)
    rotation_y_parsed = _parse_float(rotation_y)
    rotation_z_parsed = _parse_float(rotation_z)
    clean_mesh_enabled = _parse_bool(clean_mesh)
    smart_decimate_enabled = _parse_bool(smart_decimate)
    max_faces_parsed = max(_parse_int(max_faces, DEFAULT_MAX_FACES), 1000)
    
    cleaning_options = CleaningOptions(
        merge_vertices=_parse_bool(merge_vertices),
        remove_degenerate=_parse_bool(remove_degenerate),
        remove_spaghetti=_parse_bool(remove_spaghetti),
        repair_mesh=_parse_bool(repair_mesh),
        smart_decimate=smart_decimate_enabled,
        max_faces=max_faces_parsed,
    )
    
    temp_dir = Path(tempfile.mkdtemp(prefix="glb2stl_"))
    will_stream_file = False
    
    try:
        input_path = temp_dir / "input.glb"
        output_path = temp_dir / "output.stl"
        
        with input_path.open("wb") as f:
            shutil.copyfileobj(model.file, f)
        
        # Load GLB
        try:
            loaded = trimesh.load(input_path, force="scene")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to load GLB: {exc}")
        
        # Handle scene vs single mesh
        if isinstance(loaded, trimesh.Scene):
            if not loaded.geometry:
                raise HTTPException(status_code=400, detail="GLB scene contains no mesh geometry")
            try:
                mesh = loaded.dump(concatenate=True)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Failed to bake scene geometry: {exc}")
            if not isinstance(mesh, trimesh.Trimesh):
                raise HTTPException(status_code=400, detail="GLB scene could not be converted into a mesh")
        elif isinstance(loaded, trimesh.Trimesh):
            mesh = loaded
        else:
            raise HTTPException(status_code=400, detail="Unsupported GLB payload; no mesh geometry found")
        
        mesh = mesh.copy()
        
        if getattr(mesh, "is_empty", False):
            raise HTTPException(status_code=400, detail="GLB mesh contains no geometry")
        
        # Log initial mesh stats
        logger.info(f"GLB-to-STL: loaded mesh with {len(mesh.faces)} faces, {len(mesh.vertices)} vertices")
        
        # Clean mesh
        if clean_mesh_enabled:
            try:
                mesh = mesh_service.clean_mesh(mesh, cleaning_options)
            except Exception as exc:
                logger.warning(f"Mesh cleaning failed, continuing with original: {exc}")
        else:
            try:
                mesh.remove_infinite_values()
                mesh.remove_unreferenced_vertices()
            except Exception:
                pass
        
        # Validate mesh
        if len(mesh.faces) == 0:
            raise HTTPException(status_code=400, detail="GLB mesh contains no faces")
        if not np.isfinite(mesh.vertices).all():
            raise HTTPException(status_code=400, detail="GLB mesh contains non-finite vertex coordinates")
        
        # Apply transformations
        mesh = mesh_service.apply_rotation(mesh, rotation_x_parsed, rotation_y_parsed, rotation_z_parsed)
        
        try:
            mesh = mesh_service.apply_scaling(mesh, max_dimension_parsed)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        
        mesh = mesh_service.lift_to_build_plate(mesh)
        
        # Export
        try:
            mesh.export(output_path, file_type="stl")
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to export STL: {exc}")
        
        if not output_path.exists() or output_path.stat().st_size == 0:
            raise HTTPException(status_code=500, detail="Conversion produced empty STL output")
        
        download_name = f"{Path(original_name).stem}.stl"
        will_stream_file = True
        
        return FileResponse(
            path=str(output_path),
            filename=download_name,
            media_type="model/stl",
            headers=_get_capacity_headers(),
            background=BackgroundTask(shutil.rmtree, str(temp_dir), True),
        )
    finally:
        try:
            model.file.close()
        except Exception:
            pass
        if not will_stream_file:
            shutil.rmtree(temp_dir, ignore_errors=True)


@router.post("/glb-to-usdz")
async def convert_glb_to_usdz(
    model: UploadFile = File(..., description="GLB 3D model file (.glb)"),
    max_dimension_mm: str = Form(default="", description="Scale mesh to this size (mm)"),
    rotation_x: str = Form(default="", description="Rotation around X axis (degrees)"),
    rotation_y: str = Form(default="", description="Rotation around Y axis (degrees)"),
    rotation_z: str = Form(default="", description="Rotation around Z axis (degrees)"),
    clean_mesh: str = Form(default="true", description="Enable mesh cleaning"),
    smart_decimate: str = Form(default="true", description="Reduce mesh to max_faces if needed"),
    max_faces: str = Form(default="150000", description="Maximum face count"),
    merge_vertices: str = Form(default="true", description="Merge close vertices"),
    remove_degenerate: str = Form(default="true", description="Remove degenerate faces"),
    remove_spaghetti: str = Form(default="true", description="Remove spaghetti faces"),
    repair_mesh: str = Form(default="true", description="Run PyMeshFix repair"),
) -> FileResponse:
    """Convert GLB to USDZ format (Apple AR format)."""
    global _active_conversions
    
    # Check if server is at capacity
    if _conversion_semaphore.locked() and _active_conversions >= MAX_CONCURRENT_CONVERSIONS:
        logger.warning(f"Server at capacity ({_active_conversions} active conversions)")
        raise HTTPException(
            status_code=503,
            detail=f"Server busy. {_active_conversions} conversions in progress. Please retry in a few seconds.",
            headers={"Retry-After": "10", **_get_capacity_headers()}
        )
    
    async with _conversion_semaphore:
        _active_conversions += 1
        logger.info(f"Starting GLB-to-USDZ conversion ({_active_conversions}/{MAX_CONCURRENT_CONVERSIONS} slots used)")
        
        try:
            return await _convert_glb_to_usdz_impl(
                model, max_dimension_mm, rotation_x, rotation_y, rotation_z,
                clean_mesh, smart_decimate, max_faces, merge_vertices,
                remove_degenerate, remove_spaghetti, repair_mesh
            )
        finally:
            _active_conversions -= 1
            logger.info(f"Completed GLB-to-USDZ conversion ({_active_conversions}/{MAX_CONCURRENT_CONVERSIONS} slots used)")


async def _convert_glb_to_usdz_impl(
    model: UploadFile,
    max_dimension_mm: str,
    rotation_x: str,
    rotation_y: str,
    rotation_z: str,
    clean_mesh: str,
    smart_decimate: str,
    max_faces: str,
    merge_vertices: str,
    remove_degenerate: str,
    remove_spaghetti: str,
    repair_mesh: str,
) -> FileResponse:
    """Internal implementation of GLB to USDZ conversion."""
    original_name = model.filename or f"model-{uuid.uuid4()}"
    extension = Path(original_name).suffix.lower()
    if extension != ".glb":
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {extension}")
    
    # Parse parameters
    max_dimension_parsed = _parse_float(max_dimension_mm) if max_dimension_mm and max_dimension_mm.strip() else None
    rotation_x_parsed = _parse_float(rotation_x)
    rotation_y_parsed = _parse_float(rotation_y)
    rotation_z_parsed = _parse_float(rotation_z)
    clean_mesh_enabled = _parse_bool(clean_mesh)
    smart_decimate_enabled = _parse_bool(smart_decimate)
    max_faces_parsed = max(_parse_int(max_faces, DEFAULT_MAX_FACES), 1000)
    
    cleaning_options = CleaningOptions(
        merge_vertices=_parse_bool(merge_vertices),
        remove_degenerate=_parse_bool(remove_degenerate),
        remove_spaghetti=_parse_bool(remove_spaghetti),
        repair_mesh=_parse_bool(repair_mesh),
        smart_decimate=smart_decimate_enabled,
        max_faces=max_faces_parsed,
    )
    
    temp_dir = Path(tempfile.mkdtemp(prefix="glb2usdz_"))
    will_stream_file = False
    
    try:
        input_path = temp_dir / "input.glb"
        usda_path = temp_dir / "model.usda"
        output_path = temp_dir / "output.usdz"
        
        with input_path.open("wb") as f:
            shutil.copyfileobj(model.file, f)
        
        # Load GLB
        try:
            loaded = trimesh.load(input_path, force="scene")
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to load GLB: {exc}")
        
        if isinstance(loaded, trimesh.Scene):
            if not loaded.geometry:
                raise HTTPException(status_code=400, detail="GLB scene contains no mesh geometry")
            try:
                mesh = loaded.dump(concatenate=True)
            except Exception as exc:
                raise HTTPException(status_code=400, detail=f"Failed to bake scene geometry: {exc}")
            if not isinstance(mesh, trimesh.Trimesh):
                raise HTTPException(status_code=400, detail="GLB scene could not be converted into a mesh")
        elif isinstance(loaded, trimesh.Trimesh):
            mesh = loaded
        else:
            raise HTTPException(status_code=400, detail="Unsupported GLB payload; no mesh geometry found")
        
        mesh = mesh.copy()
        
        # Log initial mesh stats
        logger.info(f"GLB-to-USDZ: loaded mesh with {len(mesh.faces)} faces, {len(mesh.vertices)} vertices")
        
        # Clean mesh
        if clean_mesh_enabled:
            try:
                mesh = mesh_service.clean_mesh(mesh, cleaning_options)
            except Exception as exc:
                logger.warning(f"Mesh cleaning failed, continuing with original: {exc}")
        
        # Apply transformations
        mesh = mesh_service.apply_rotation(mesh, rotation_x_parsed, rotation_y_parsed, rotation_z_parsed)
        
        try:
            mesh = mesh_service.apply_scaling(mesh, max_dimension_parsed)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        
        # Create USDA file - STREAM to file to avoid memory explosion
        try:
            vertices = mesh.vertices
            faces = mesh.faces
            bounds_min = mesh.bounds[0]
            bounds_max = mesh.bounds[1]
            
            logger.info(f"Writing USDA: {len(faces)} faces, {len(vertices)} vertices")
            
            # Stream USDA content directly to file to avoid massive string allocations
            with open(usda_path, 'w', encoding='utf-8', buffering=8192) as f:
                # Write header
                f.write('#usda 1.0\n')
                f.write('(\n')
                f.write('    defaultPrim = "Mesh"\n')
                f.write('    metersPerUnit = 0.001\n')
                f.write('    upAxis = "Y"\n')
                f.write(')\n\n')
                f.write('def Mesh "Mesh"\n')
                f.write('{\n')
                
                # Write extent
                f.write(f'    float3[] extent = [({bounds_min[0]:.6f},{bounds_min[1]:.6f},{bounds_min[2]:.6f}),({bounds_max[0]:.6f},{bounds_max[1]:.6f},{bounds_max[2]:.6f})]\n')
                
                # Write face vertex counts (all triangles = 3)
                f.write('    int[] faceVertexCounts = [')
                chunk_size = 10000
                num_faces = len(faces)
                for i in range(0, num_faces, chunk_size):
                    end = min(i + chunk_size, num_faces)
                    chunk = ','.join(['3'] * (end - i))
                    if i > 0:
                        f.write(',')
                    f.write(chunk)
                f.write(']\n')
                
                # Write face vertex indices in chunks
                f.write('    int[] faceVertexIndices = [')
                first_idx = True
                for i in range(0, num_faces, chunk_size):
                    end = min(i + chunk_size, num_faces)
                    chunk_faces = faces[i:end]
                    indices = [str(idx) for face in chunk_faces for idx in face]
                    if not first_idx:
                        f.write(',')
                    f.write(','.join(indices))
                    first_idx = False
                f.write(']\n')
                
                # Write points in chunks
                f.write('    point3f[] points = [')
                num_verts = len(vertices)
                first_vert = True
                for i in range(0, num_verts, chunk_size):
                    end = min(i + chunk_size, num_verts)
                    chunk_verts = vertices[i:end]
                    points_chunk = ','.join([f'({v[0]:.6f},{v[1]:.6f},{v[2]:.6f})' for v in chunk_verts])
                    if not first_vert:
                        f.write(',')
                    f.write(points_chunk)
                    first_vert = False
                f.write(']\n')
                
                f.write('}\n')
                
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to create USDA file: {exc}")
        
        # Create USDZ
        try:
            with zipfile.ZipFile(output_path, 'w', zipfile.ZIP_STORED) as zipf:
                zipf.write(usda_path, arcname="model.usda")
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to create USDZ archive: {exc}")
        
        if not output_path.exists() or output_path.stat().st_size == 0:
            raise HTTPException(status_code=500, detail="Conversion produced empty USDZ output")
        
        download_name = f"{Path(original_name).stem}.usdz"
        will_stream_file = True
        
        return FileResponse(
            path=str(output_path),
            filename=download_name,
            media_type="model/vnd.usdz+zip",
            headers=_get_capacity_headers(),
            background=BackgroundTask(shutil.rmtree, str(temp_dir), True),
        )
    finally:
        try:
            model.file.close()
        except Exception:
            pass
        if not will_stream_file:
            shutil.rmtree(temp_dir, ignore_errors=True)


@router.post("/usdz-to-stl")
async def convert_usdz_to_stl(
    model: UploadFile = File(..., description="USDZ file (.usdz)"),
    max_dimension_mm: str = Form(default="", description="Scale mesh to this size (mm)"),
    rotation_x: str = Form(default="", description="Rotation around X axis (degrees)"),
    rotation_y: str = Form(default="", description="Rotation around Y axis (degrees)"),
    rotation_z: str = Form(default="", description="Rotation around Z axis (degrees)"),
) -> FileResponse:
    """Convert USDZ to STL format."""
    global _active_conversions
    
    # Check if server is at capacity
    if _conversion_semaphore.locked() and _active_conversions >= MAX_CONCURRENT_CONVERSIONS:
        logger.warning(f"Server at capacity ({_active_conversions} active conversions)")
        raise HTTPException(
            status_code=503,
            detail=f"Server busy. {_active_conversions} conversions in progress. Please retry in a few seconds.",
            headers={"Retry-After": "10", **_get_capacity_headers()}
        )
    
    async with _conversion_semaphore:
        _active_conversions += 1
        logger.info(f"Starting USDZ-to-STL conversion ({_active_conversions}/{MAX_CONCURRENT_CONVERSIONS} slots used)")
        
        try:
            return await _convert_usdz_to_stl_impl(
                model, max_dimension_mm, rotation_x, rotation_y, rotation_z
            )
        finally:
            _active_conversions -= 1
            logger.info(f"Completed USDZ-to-STL conversion ({_active_conversions}/{MAX_CONCURRENT_CONVERSIONS} slots used)")


async def _convert_usdz_to_stl_impl(
    model: UploadFile,
    max_dimension_mm: str,
    rotation_x: str,
    rotation_y: str,
    rotation_z: str,
) -> FileResponse:
    """Internal implementation of USDZ to STL conversion."""
    original_name = model.filename or f"model-{uuid.uuid4()}"
    extension = Path(original_name).suffix.lower()
    if extension != ".usdz":
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {extension}")
    
    # Parse parameters
    max_dimension_parsed = _parse_float(max_dimension_mm) if max_dimension_mm and max_dimension_mm.strip() else None
    rotation_x_parsed = _parse_float(rotation_x)
    rotation_y_parsed = _parse_float(rotation_y)
    rotation_z_parsed = _parse_float(rotation_z)
    
    temp_dir = Path(tempfile.mkdtemp(prefix="usdz2stl_"))
    will_stream_file = False
    
    try:
        input_path = temp_dir / "input.usdz"
        extract_dir = temp_dir / "extracted"
        output_path = temp_dir / "output.stl"
        
        with input_path.open("wb") as f:
            shutil.copyfileobj(model.file, f)
        
        # Extract USDZ
        try:
            extract_dir.mkdir(exist_ok=True)
            with zipfile.ZipFile(input_path, 'r') as zipf:
                zipf.extractall(extract_dir)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to extract USDZ: {exc}")
        
        # Find USDA file
        usda_files = list(extract_dir.glob("*.usda")) + list(extract_dir.glob("**/*.usda"))
        if not usda_files:
            usdc_files = list(extract_dir.glob("*.usdc")) + list(extract_dir.glob("**/*.usdc"))
            if usdc_files:
                raise HTTPException(
                    status_code=400,
                    detail="USDZ contains binary USD format (.usdc). Only ASCII USD (.usda) is supported."
                )
            raise HTTPException(status_code=400, detail="No USD file found in USDZ archive")
        
        usda_path = usda_files[0]
        
        # Parse USDA
        try:
            with open(usda_path, 'r', encoding='utf-8') as f:
                usda_content = f.read()
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to read USDA file: {exc}")
        
        # Extract vertices
        points_match = re.search(r'point3f\[\]\s+points\s*=\s*\[(.*?)\]', usda_content, re.DOTALL)
        if not points_match:
            raise HTTPException(status_code=400, detail="No vertex data found in USD file")
        
        points_str = points_match.group(1)
        vertex_pattern = r'\(([^)]+)\)'
        vertex_matches = re.findall(vertex_pattern, points_str)
        
        vertices = []
        for vertex_str in vertex_matches:
            coords = [float(x.strip()) for x in vertex_str.split(',')]
            if len(coords) == 3:
                vertices.append(coords)
        
        if not vertices:
            raise HTTPException(status_code=400, detail="No valid vertices found in USD file")
        
        vertices = np.array(vertices)
        
        # Extract face indices
        indices_match = re.search(r'int\[\]\s+faceVertexIndices\s*=\s*\[(.*?)\]', usda_content, re.DOTALL)
        if not indices_match:
            raise HTTPException(status_code=400, detail="No face indices found in USD file")
        
        indices_str = indices_match.group(1)
        indices = [int(x.strip()) for x in indices_str.split(',') if x.strip()]
        
        # Extract face vertex counts
        counts_match = re.search(r'int\[\]\s+faceVertexCounts\s*=\s*\[(.*?)\]', usda_content, re.DOTALL)
        if not counts_match:
            raise HTTPException(status_code=400, detail="No face vertex counts found in USD file")
        
        counts_str = counts_match.group(1)
        face_counts = [int(x.strip()) for x in counts_str.split(',') if x.strip()]
        
        # Build faces array (triangulate n-gons)
        faces = []
        idx_offset = 0
        for count in face_counts:
            if count == 3:
                faces.append(indices[idx_offset:idx_offset + 3])
            elif count == 4:
                quad = indices[idx_offset:idx_offset + 4]
                faces.append([quad[0], quad[1], quad[2]])
                faces.append([quad[0], quad[2], quad[3]])
            elif count > 4:
                polygon = indices[idx_offset:idx_offset + count]
                for i in range(1, count - 1):
                    faces.append([polygon[0], polygon[i], polygon[i + 1]])
            idx_offset += count
        
        if not faces:
            raise HTTPException(status_code=400, detail="No valid faces found in USD file")
        
        faces = np.array(faces)
        
        # Create mesh
        try:
            mesh = trimesh.Trimesh(vertices=vertices, faces=faces)
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"Failed to create mesh from USD data: {exc}")
        
        mesh = mesh.copy()
        
        if getattr(mesh, "is_empty", False):
            raise HTTPException(status_code=400, detail="USD mesh contains no geometry")
        
        # Basic cleanup
        try:
            mesh.remove_infinite_values()
            mesh.remove_unreferenced_vertices()
        except Exception:
            pass
        
        if not np.isfinite(mesh.vertices).all():
            raise HTTPException(status_code=400, detail="USD mesh contains non-finite vertex coordinates")
        
        # Apply transformations
        mesh = mesh_service.apply_rotation(mesh, rotation_x_parsed, rotation_y_parsed, rotation_z_parsed)
        
        try:
            mesh = mesh_service.apply_scaling(mesh, max_dimension_parsed)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        
        mesh = mesh_service.lift_to_build_plate(mesh)
        
        # Export
        try:
            mesh.export(output_path, file_type="stl")
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"Failed to export STL: {exc}")
        
        if not output_path.exists() or output_path.stat().st_size == 0:
            raise HTTPException(status_code=500, detail="Conversion produced empty STL output")
        
        download_name = f"{Path(original_name).stem}.stl"
        will_stream_file = True
        
        return FileResponse(
            path=str(output_path),
            filename=download_name,
            media_type="model/stl",
            headers=_get_capacity_headers(),
            background=BackgroundTask(shutil.rmtree, str(temp_dir), True),
        )
    finally:
        try:
            model.file.close()
        except Exception:
            pass
        if not will_stream_file:
            shutil.rmtree(temp_dir, ignore_errors=True)
