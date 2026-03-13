"""Profile management endpoints."""

import json
import os
import shutil
import tempfile
import zipfile
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from starlette.background import BackgroundTask

from ..models import ProfileListResponse, ProfileMetadata
from ..services.profiles import get_profile_manager
from ..services import cura

router = APIRouter()


@router.get("", response_model=ProfileListResponse)
def list_profiles() -> ProfileListResponse:
    """List all available printer profiles."""
    manager = get_profile_manager()
    profiles = manager.list_all()
    return ProfileListResponse(profiles=profiles)


@router.get("/{profile_id}", response_model=ProfileMetadata)
def get_profile(profile_id: str) -> ProfileMetadata:
    """Get metadata for a specific profile."""
    manager = get_profile_manager()
    try:
        manager.validate_profile_id(profile_id)
        return manager.get_metadata(profile_id)
    except ValueError as e:
        raise HTTPException(status_code=404, detail=str(e))


@router.delete("/{profile_id}")
def delete_profile(profile_id: str) -> JSONResponse:
    """Delete a profile."""
    manager = get_profile_manager()
    try:
        manager.validate_profile_id(profile_id)
        if not manager.exists(profile_id):
            raise HTTPException(status_code=404, detail=f"Profile '{profile_id}' not found")
        manager.delete(profile_id)
        return JSONResponse({"message": f"Profile '{profile_id}' deleted successfully"})
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))


@router.get("/{profile_id}/download")
async def download_profile(profile_id: str) -> FileResponse:
    """Download profile definition files as a zip archive."""
    manager = get_profile_manager()
    
    try:
        manager.validate_profile_id(profile_id)
        if not manager.exists(profile_id):
            raise HTTPException(status_code=404, detail=f"Profile '{profile_id}' not found")
        
        machine_file, extruder_file = manager.get_definition_paths(profile_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    
    # Create a temporary zip file
    temp_dir = Path(tempfile.mkdtemp(prefix="profile_download_"))
    zip_path = temp_dir / f"{profile_id}.zip"
    
    try:
        with zipfile.ZipFile(zip_path, 'w', zipfile.ZIP_DEFLATED) as zipf:
            zipf.write(machine_file, arcname="machine.def.json")
            zipf.write(extruder_file, arcname="extruder.def.json")
        
        return FileResponse(
            path=str(zip_path),
            filename=f"{profile_id}.zip",
            media_type="application/zip",
            background=BackgroundTask(shutil.rmtree, str(temp_dir), True),
        )
    except Exception as e:
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)
        raise HTTPException(status_code=500, detail=f"Failed to create zip file: {e}")


@router.post("", response_model=ProfileMetadata, status_code=201)
async def create_profile_from_definitions(
    machine_definition: UploadFile = File(..., description="Machine definition JSON file"),
    extruder_definition: UploadFile = File(..., description="Extruder definition JSON file"),
    name: str = Form(..., description="Profile name"),
    profile_id: str = Form(default="", description="Custom profile ID (auto-generated if not provided)"),
    description: str = Form(default="", description="Optional profile description"),
) -> ProfileMetadata:
    """Create a new profile from uploaded machine and extruder definition files."""
    manager = get_profile_manager()
    
    # Parse optional parameters
    profile_id_parsed = profile_id.strip() if profile_id and profile_id.strip() else None
    description_parsed = description.strip() if description and description.strip() else None
    
    # Generate profile ID if not provided
    if not profile_id_parsed:
        profile_id_parsed = manager.generate_profile_id(name)
    else:
        try:
            profile_id_parsed = manager.validate_profile_id(profile_id_parsed)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    
    if manager.exists(profile_id_parsed):
        raise HTTPException(status_code=409, detail=f"Profile '{profile_id_parsed}' already exists")
    
    # Read and validate the uploaded definitions
    try:
        machine_content = await machine_definition.read()
        machine_data = json.loads(machine_content.decode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid machine definition: {e}")
    
    try:
        extruder_content = await extruder_definition.read()
        extruder_data = json.loads(extruder_content.decode("utf-8"))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Invalid extruder definition: {e}")
    
    # Apply necessary transformations
    cura.populate_missing_defaults(machine_data)
    cura.populate_missing_defaults(extruder_data)
    cura.ensure_command_line_settings_block(machine_data)
    cura.ensure_command_line_settings_block(extruder_data)
    
    # Extract nozzle size
    nozzle_size = None
    try:
        settings = machine_data.get("settings", {})
        machine_settings = settings.get("machine_settings", {})
        children = machine_settings.get("children", {})
        nozzle_info = children.get("machine_nozzle_size", {})
        nozzle_size = float(nozzle_info.get("default_value", 0.4))
    except Exception:
        pass
    
    try:
        return manager.create(
            profile_id=profile_id_parsed,
            name=name,
            machine_def=machine_data,
            extruder_def=extruder_data,
            description=description_parsed,
            nozzle_size=nozzle_size,
        )
    except Exception as e:
        raise HTTPException(status_code=500, detail=str(e))


@router.post("/from-3mf", response_model=ProfileMetadata, status_code=201)
async def create_profile_from_3mf(
    file_3mf: UploadFile = File(..., description="Cura 3MF project file"),
    name: str = Form(..., description="Profile name"),
    nozzle_size: str = Form(default="0.4", description="Nozzle diameter in mm"),
    profile_id: str = Form(default="", description="Custom profile ID (auto-generated if not provided)"),
    description: str = Form(default="", description="Optional profile description"),
) -> ProfileMetadata:
    """Create a profile by extracting and processing definitions from a Cura 3MF project file."""
    manager = get_profile_manager()
    
    # Validate 3MF file
    if not file_3mf.filename or not file_3mf.filename.lower().endswith('.3mf'):
        raise HTTPException(status_code=400, detail="File must be a .3mf file")
    
    # Parse parameters
    profile_id_parsed = profile_id.strip() if profile_id and profile_id.strip() else None
    description_parsed = description.strip() if description and description.strip() else None
    
    nozzle_size_parsed = 0.4
    if nozzle_size and nozzle_size.strip():
        try:
            nozzle_size_parsed = float(nozzle_size.strip())
        except ValueError:
            raise HTTPException(status_code=400, detail=f"Invalid nozzle_size: {nozzle_size}")
    
    if not profile_id_parsed:
        profile_id_parsed = manager.generate_profile_id(name)
    else:
        try:
            profile_id_parsed = manager.validate_profile_id(profile_id_parsed)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
    
    if manager.exists(profile_id_parsed):
        raise HTTPException(status_code=409, detail=f"Profile '{profile_id_parsed}' already exists")
    
    temp_dir = Path(tempfile.mkdtemp(prefix="3mf_profile_"))
    
    try:
        # Save uploaded 3MF file
        three_mf_path = temp_dir / "input.3mf"
        with open(three_mf_path, "wb") as f:
            shutil.copyfileobj(file_3mf.file, f)
        
        # Extract 3MF
        extract_dir = temp_dir / "extracted"
        extract_dir.mkdir(exist_ok=True)
        
        try:
            with zipfile.ZipFile(three_mf_path, 'r') as zip_ref:
                zip_ref.extractall(extract_dir)
        except Exception as e:
            raise HTTPException(status_code=400, detail=f"Failed to extract 3MF file: {e}")
        
        # Find Cura folder
        cura_folder = None
        for root, dirs, files in os.walk(extract_dir):
            if 'Cura' in dirs:
                cura_folder = Path(root) / 'Cura'
                break
        
        if not cura_folder or not cura_folder.exists():
            raise HTTPException(
                status_code=400,
                detail="Could not find Cura folder in 3MF file. Ensure the file was exported from Cura."
            )
        
        # Detect and process files
        try:
            cura_files = cura.detect_cura_files_in_3mf(cura_folder)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        
        additional_values = {"machine_nozzle_size": str(nozzle_size_parsed)}
        
        machine_def, extruder_def = cura.process_3mf_to_definitions(
            machine_json_path=cura_files["machine_json"],
            extruder_json_path=cura_files["extruder_json"],
            machine_cfg_path=cura_files.get("machine_cfg"),
            extruder_cfg_path=cura_files.get("extruder_cfg"),
            additional_values=additional_values,
            machine_settings_cfg_path=cura_files.get("machine_settings_cfg"),
            extruder_settings_cfg_path=cura_files.get("extruder_settings_cfg"),
            global_cfg_path=cura_files.get("global_cfg"),
        )
        
        return manager.create(
            profile_id=profile_id_parsed,
            name=name,
            machine_def=machine_def,
            extruder_def=extruder_def,
            description=description_parsed,
            nozzle_size=nozzle_size_parsed,
        )
        
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Failed to process 3MF file: {e}")
    finally:
        try:
            file_3mf.file.close()
        except Exception:
            pass
        if temp_dir.exists():
            shutil.rmtree(temp_dir, ignore_errors=True)

