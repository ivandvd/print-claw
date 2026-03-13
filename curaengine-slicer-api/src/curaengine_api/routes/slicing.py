"""Slicing endpoints - both synchronous and asynchronous."""

import json
import shutil
import subprocess
import tempfile
import uuid
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask

from ..config import get_settings
from ..models import JobStatus, SlicingJobInfo
from ..services import cura
from ..services.jobs import JobRunner, get_job_manager
from ..services.profiles import get_profile_manager

router = APIRouter()


def _parse_float(value: str) -> Optional[float]:
    """Parse float or return None for empty/invalid strings."""
    if not value or not value.strip():
        return None
    try:
        return float(value.strip())
    except ValueError:
        return None


def _parse_int(value: str) -> Optional[int]:
    """Parse int or return None for empty/invalid strings."""
    if not value or not value.strip():
        return None
    try:
        return int(value.strip())
    except ValueError:
        return None


# ========================================
# Async Slicing Endpoints
# ========================================

@router.post("/slice/start", response_model=SlicingJobInfo, status_code=202)
async def start_slicing_job(
    model: UploadFile = File(..., description="3D model file (.stl, .3mf, .obj)"),
    profile_id: str = Form(default="", description="Profile ID to use for slicing"),
    layer_height: str = Form(default="", description="Layer height in mm"),
    infill_sparse_density: str = Form(default="", description="Infill density percentage (0-100)"),
    infill_pattern: str = Form(default="", description="Infill pattern (e.g., 'grid', 'lines', 'cubic', 'gyroid')"),
    line_width: str = Form(default="", description="Line width in mm"),
    wall_line_count: str = Form(default="", description="Number of wall lines (perimeters)"),
    top_layers: str = Form(default="", description="Number of top solid layers"),
    bottom_layers: str = Form(default="", description="Number of bottom solid layers"),
    gzip_output: str = Form(default="false", description="Compress output with gzip"),
    run_bed_autocalibration: str = Form(
        default="false",
        description="Run bed auto-calibration before print. Default false.",
    ),
) -> SlicingJobInfo:
    """Start a new slicing job asynchronously."""
    job_manager = get_job_manager()
    profile_manager = get_profile_manager()
    
    # Clean up old jobs periodically
    job_manager.cleanup_old_jobs()
    
    allowed_extensions = {".stl", ".obj", ".3mf"}
    original_name = model.filename or f"model-{uuid.uuid4()}"
    extension = Path(original_name).suffix.lower()
    if extension not in allowed_extensions:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {extension}")
    
    # Parse parameters
    profile_id_parsed = profile_id.strip() if profile_id and profile_id.strip() else None
    layer_height_parsed = _parse_float(layer_height)
    infill_sparse_density_parsed = _parse_float(infill_sparse_density)
    line_width_parsed = _parse_float(line_width)
    wall_line_count_parsed = _parse_int(wall_line_count)
    top_layers_parsed = _parse_int(top_layers)
    bottom_layers_parsed = _parse_int(bottom_layers)
    infill_pattern_parsed = infill_pattern.strip() if infill_pattern and infill_pattern.strip() else None
    gzip_output_enabled = gzip_output.strip().lower() in ("true", "1", "yes")
    run_bed_calibration = run_bed_autocalibration.strip().lower() in ("true", "1", "yes")
    
    # Validate profile exists
    if not profile_id_parsed:
        raise HTTPException(
            status_code=400,
            detail="profile_id is required. Please create a profile first using POST /profiles/from-3mf or POST /profiles"
        )
    
    try:
        profile_manager.validate_profile_id(profile_id_parsed)
        if not profile_manager.exists(profile_id_parsed):
            raise HTTPException(status_code=404, detail=f"Profile '{profile_id_parsed}' not found")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    
    # Create job
    job_info = job_manager.create()
    job_dir = job_manager._get_job_dir(job_info.job_id)
    
    try:
        # Save uploaded model
        input_path = job_dir / f"input{extension}"
        with input_path.open("wb") as f:
            shutil.copyfileobj(model.file, f)
        
        # Start slicing in background
        runner = JobRunner(job_manager)
        runner.start_async(
            job_id=job_info.job_id,
            input_path=input_path,
            profile_id=profile_id_parsed,
            original_name=original_name,
            layer_height=layer_height_parsed,
            infill_sparse_density=infill_sparse_density_parsed,
            infill_pattern=infill_pattern_parsed,
            line_width=line_width_parsed,
            wall_line_count=wall_line_count_parsed,
            top_layers=top_layers_parsed,
            bottom_layers=bottom_layers_parsed,
            gzip_output=gzip_output_enabled,
            run_bed_autocalibration=run_bed_calibration,
        )
        
        return job_info
        
    except Exception as e:
        job_manager.update(job_info.job_id, status=JobStatus.FAILED, error_message=str(e))
        raise HTTPException(status_code=500, detail=f"Failed to start slicing job: {e}")
    finally:
        try:
            model.file.close()
        except Exception:
            pass


@router.get("/slice/status/{job_id}", response_model=SlicingJobInfo)
async def get_slicing_job_status(job_id: str) -> SlicingJobInfo:
    """Check the status of a slicing job."""
    job_manager = get_job_manager()
    job_info = job_manager.get(job_id)
    if not job_info:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    return job_info


@router.get("/slice/result/{job_id}")
async def get_slicing_job_result(job_id: str) -> FileResponse:
    """Retrieve the resulting gcode file from a completed slicing job."""
    job_manager = get_job_manager()
    job_info = job_manager.get(job_id)
    
    if not job_info:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    
    if job_info.status != JobStatus.COMPLETED:
        raise HTTPException(
            status_code=400,
            detail=f"Job is not completed yet. Current status: {job_info.status}"
        )
    
    result_path = job_manager.get_result_path(job_id)
    if not result_path:
        raise HTTPException(status_code=500, detail="Result file not found")
    
    media_type = "application/gzip" if result_path.suffix == ".gz" else "text/plain"
    
    return FileResponse(
        path=str(result_path),
        filename=job_info.result_filename or result_path.name,
        media_type=media_type,
    )


@router.delete("/slice/job/{job_id}")
async def delete_slicing_job(job_id: str) -> JSONResponse:
    """Delete a slicing job and clean up its files."""
    job_manager = get_job_manager()
    job_info = job_manager.get(job_id)
    
    if not job_info:
        raise HTTPException(status_code=404, detail=f"Job '{job_id}' not found")
    
    job_manager.delete(job_id)
    return JSONResponse({"message": f"Job '{job_id}' deleted successfully"})


# ========================================
# Synchronous Slicing Endpoint
# ========================================

@router.post("/slice")
async def slice_model(
    model: UploadFile = File(..., description="3D model file (.stl, .3mf, .obj)"),
    profile_id: str = Form(default="", description="Profile ID to use for slicing"),
    layer_height: str = Form(default="", description="Layer height in mm"),
    infill_sparse_density: str = Form(default="", description="Infill density percentage (0-100)"),
    infill_pattern: str = Form(default="", description="Infill pattern"),
    line_width: str = Form(default="", description="Line width in mm"),
    wall_line_count: str = Form(default="", description="Number of wall lines"),
    top_layers: str = Form(default="", description="Number of top solid layers"),
    bottom_layers: str = Form(default="", description="Number of bottom solid layers"),
    run_bed_autocalibration: str = Form(
        default="false",
        description="Run bed auto-calibration (BED_MESH_CALIBRATE/G29) before print. Default false.",
    ),
) -> FileResponse:
    """Synchronous slicing - returns G-code directly. Use /slice/start for large models."""
    import logging
    logger = logging.getLogger(__name__)
    
    settings = get_settings()
    profile_manager = get_profile_manager()
    
    allowed_extensions = {".stl", ".obj", ".3mf"}
    original_name = model.filename or f"model-{uuid.uuid4()}"
    extension = Path(original_name).suffix.lower()
    if extension not in allowed_extensions:
        raise HTTPException(status_code=400, detail=f"Unsupported file type: {extension}")
    
    # Parse parameters
    profile_id_parsed = profile_id.strip() if profile_id and profile_id.strip() else None
    layer_height_parsed = _parse_float(layer_height)
    infill_sparse_density_parsed = _parse_float(infill_sparse_density)
    line_width_parsed = _parse_float(line_width)
    wall_line_count_parsed = _parse_int(wall_line_count)
    top_layers_parsed = _parse_int(top_layers)
    bottom_layers_parsed = _parse_int(bottom_layers)
    infill_pattern_parsed = infill_pattern.strip() if infill_pattern and infill_pattern.strip() else None
    run_bed_calibration = run_bed_autocalibration.strip().lower() in ("true", "1", "yes")
    
    if not profile_id_parsed:
        raise HTTPException(
            status_code=400,
            detail="profile_id is required. Please create a profile first using POST /profiles/from-3mf or POST /profiles"
        )
    
    try:
        profile_manager.validate_profile_id(profile_id_parsed)
        if not profile_manager.exists(profile_id_parsed):
            raise HTTPException(status_code=404, detail=f"Profile '{profile_id_parsed}' not found")
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    
    temp_dir = Path(tempfile.mkdtemp(prefix="curaengine_"))
    will_stream_file = False
    
    try:
        input_path = temp_dir / f"input{extension}"
        output_path = temp_dir / "output.gcode"
        
        with input_path.open("wb") as f:
            shutil.copyfileobj(model.file, f)
        
        # Load and modify profile definitions
        machine_def_data, extruder_def_data = profile_manager.load_definitions(profile_id_parsed)
        
        logger.info(f"Using saved profile '{profile_id_parsed}' for slicing")
        
        # Calculate infill_line_distance from density
        infill_line_distance_parsed: Optional[float] = None
        if infill_sparse_density_parsed is not None and infill_sparse_density_parsed > 0:
            infill_line_distance_parsed = cura.calculate_infill_line_distance(
                infill_sparse_density_parsed, infill_pattern_parsed, line_width_parsed
            )
            logger.info(f"Calculated infill_line_distance={infill_line_distance_parsed:.3f}")
        
        # Inject user overrides
        user_overrides = {
            "layer_height": layer_height_parsed,
            "infill_sparse_density": infill_sparse_density_parsed,
            "infill_line_distance": infill_line_distance_parsed,
            "infill_pattern": infill_pattern_parsed,
            "line_width": line_width_parsed,
            "wall_line_count": wall_line_count_parsed,
            "top_layers": top_layers_parsed,
            "bottom_layers": bottom_layers_parsed,
        }
        
        for setting_name, setting_value in user_overrides.items():
            if setting_value is not None:
                if not cura.inject_setting_override(machine_def_data, setting_name, setting_value):
                    cura.inject_setting_override(extruder_def_data, setting_name, setting_value)
        
        # Save modified definitions
        custom_machine_path = temp_dir / "profile_machine.def.json"
        custom_extruder_path = temp_dir / "profile_extruder.def.json"
        
        with open(custom_machine_path, 'w', encoding='utf-8') as f:
            json.dump(machine_def_data, f, indent=2, ensure_ascii=False)
        with open(custom_extruder_path, 'w', encoding='utf-8') as f:
            json.dump(extruder_def_data, f, indent=2, ensure_ascii=False)
        
        # Load quality profile settings
        effective_settings = {}
        if settings.cura_quality_profile.exists():
            try:
                effective_settings = cura.load_quality_profile(settings.cura_quality_profile)
            except Exception:
                pass
        
        for key, value in user_overrides.items():
            if value is not None:
                effective_settings[key] = value
                logger.info(f"Applying override: {key}={value}")
        
        # Optional mesh repair
        repaired_input_path = input_path
        if extension == ".stl":
            candidate_repaired = temp_dir / "input_repaired.stl"
            try:
                subprocess.run(
                    ["admesh", "--repair", str(input_path), "-o", str(candidate_repaired)],
                    check=True, capture_output=True, text=True, timeout=120,
                )
                if candidate_repaired.exists() and candidate_repaired.stat().st_size > 0:
                    repaired_input_path = candidate_repaired
            except Exception:
                repaired_input_path = input_path
        
        # Build and run CuraEngine
        definition_paths = [custom_machine_path, custom_extruder_path]
        
        command = cura.build_curaengine_command(
            input_model_path=repaired_input_path,
            output_gcode_path=output_path,
            settings=effective_settings,
            definition_paths=definition_paths,
            thread_count=settings.cura_threads,
        )
        
        logger.info(f"CuraEngine command: {' '.join(command)}")
        
        # Log key settings from definitions for diagnostics
        cura.log_definition_diagnostics(machine_def_data, extruder_def_data)
        
        ok, stdout, stderr = cura.run_curaengine(command)
        
        if not ok:
            # Retry with safe settings
            logger.warning("Initial slice failed, retrying with safe settings")
            safe_settings = cura.load_quality_profile(settings.cura_quality_profile) if settings.cura_quality_profile.exists() else {}
            
            command = cura.build_curaengine_command(
                input_model_path=repaired_input_path,
                output_gcode_path=output_path,
                settings=safe_settings,
                definition_paths=definition_paths,
                thread_count=settings.cura_threads,
            )
            
            ok2, stdout2, stderr2 = cura.run_curaengine(command)
            if not ok2:
                raise HTTPException(
                    status_code=500,
                    detail=f"CuraEngine failed. stdout: {stdout2} stderr: {stderr2}"
                )
        
        if not output_path.exists():
            raise HTTPException(status_code=500, detail="Slicing completed but output file not found")
        
        # Post-process G-code
        target_temp = None
        try:
            target_temp = float(
                effective_settings.get("material_print_temperature")
                or effective_settings.get("material_print_temperature_layer_0")
            )
        except (TypeError, ValueError):
            pass
        
        cura.substitute_gcode_placeholders(output_path, machine_def_data, extruder_def_data)
        cura.apply_bed_autocalibration_override(output_path, run_bed_calibration)
        cura.clamp_gcode_temperatures(output_path, target_temp)
        
        download_name = f"{Path(original_name).stem}.gcode"
        will_stream_file = True
        
        return FileResponse(
            path=str(output_path),
            filename=download_name,
            media_type="text/plain",
            background=BackgroundTask(shutil.rmtree, str(temp_dir), True),
        )
    finally:
        try:
            model.file.close()
        except Exception:
            pass
        if not will_stream_file:
            try:
                shutil.rmtree(temp_dir, ignore_errors=True)
            except Exception:
                pass

