"""Slicing job management service."""

import gzip as gzip_module
import json
import logging
import shutil
import subprocess
import threading
import uuid
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from ..config import get_settings
from ..models import JobStatus, SlicingJobInfo
from . import cura
from .profiles import get_profile_manager

logger = logging.getLogger(__name__)


class JobManager:
    """Manages slicing jobs - creation, status updates, and cleanup."""
    
    def __init__(self):
        self.settings = get_settings()
        self._jobs: dict[str, SlicingJobInfo] = {}
        self._lock = threading.Lock()
    
    def _get_job_dir(self, job_id: str) -> Path:
        """Get the directory path for a job."""
        return self.settings.jobs_dir / job_id
    
    def create(self) -> SlicingJobInfo:
        """Create a new slicing job."""
        job_id = str(uuid.uuid4())
        job_info = SlicingJobInfo(
            job_id=job_id,
            status=JobStatus.PENDING,
            created_at=datetime.utcnow().isoformat() + "Z",
        )
        
        with self._lock:
            self._jobs[job_id] = job_info
        
        # Create job directory
        job_dir = self._get_job_dir(job_id)
        job_dir.mkdir(parents=True, exist_ok=True)
        
        return job_info
    
    def get(self, job_id: str) -> Optional[SlicingJobInfo]:
        """Get job information."""
        with self._lock:
            return self._jobs.get(job_id)
    
    def update(self, job_id: str, **updates) -> None:
        """Update job information."""
        with self._lock:
            if job_id in self._jobs:
                job = self._jobs[job_id]
                for key, value in updates.items():
                    setattr(job, key, value)
    
    def delete(self, job_id: str) -> None:
        """Delete a job and its files."""
        with self._lock:
            if job_id in self._jobs:
                del self._jobs[job_id]
        
        job_dir = self._get_job_dir(job_id)
        if job_dir.exists():
            shutil.rmtree(job_dir, ignore_errors=True)
    
    def cleanup_old_jobs(self, max_age_seconds: int = 3600) -> int:
        """Clean up jobs older than max_age_seconds. Returns count of deleted jobs."""
        import time
        cutoff_time = time.time() - max_age_seconds
        
        with self._lock:
            jobs_to_delete = []
            for job_id, job_info in self._jobs.items():
                try:
                    created_timestamp = datetime.fromisoformat(job_info.created_at.rstrip('Z')).timestamp()
                    if created_timestamp < cutoff_time:
                        jobs_to_delete.append(job_id)
                except Exception:
                    pass
            
            for job_id in jobs_to_delete:
                del self._jobs[job_id]
                job_dir = self._get_job_dir(job_id)
                if job_dir.exists():
                    shutil.rmtree(job_dir, ignore_errors=True)
        
        if jobs_to_delete:
            logger.info(f"Cleaned up {len(jobs_to_delete)} old jobs")
        
        return len(jobs_to_delete)
    
    def get_result_path(self, job_id: str) -> Optional[Path]:
        """Get the path to the result file (gcode or gcode.gz)."""
        job_dir = self._get_job_dir(job_id)
        
        gzipped_path = job_dir / "output.gcode.gz"
        if gzipped_path.exists():
            return gzipped_path
        
        output_path = job_dir / "output.gcode"
        if output_path.exists():
            return output_path
        
        return None


class JobRunner:
    """Runs slicing jobs in background threads."""
    
    def __init__(self, job_manager: JobManager):
        self.job_manager = job_manager
        self.settings = get_settings()
        self.profile_manager = get_profile_manager()
    
    def start_async(
        self,
        job_id: str,
        input_path: Path,
        profile_id: str,
        original_name: str,
        layer_height: Optional[float] = None,
        infill_sparse_density: Optional[float] = None,
        infill_pattern: Optional[str] = None,
        line_width: Optional[float] = None,
        wall_line_count: Optional[int] = None,
        top_layers: Optional[int] = None,
        bottom_layers: Optional[int] = None,
        gzip_output: bool = False,
        run_bed_autocalibration: bool = False,
    ) -> None:
        """Start a slicing job in a background thread."""
        thread = threading.Thread(
            target=self._run_job,
            args=(
                job_id, input_path, profile_id, original_name,
                layer_height, infill_sparse_density, infill_pattern,
                line_width, wall_line_count, top_layers, bottom_layers,
                gzip_output, run_bed_autocalibration,
            ),
            daemon=True,
        )
        thread.start()
    
    def _run_job(
        self,
        job_id: str,
        input_model_path: Path,
        profile_id: str,
        original_name: str,
        layer_height: Optional[float],
        infill_sparse_density: Optional[float],
        infill_pattern: Optional[str],
        line_width: Optional[float],
        wall_line_count: Optional[int],
        top_layers: Optional[int],
        bottom_layers: Optional[int],
        gzip_output: bool,
        run_bed_autocalibration: bool,
    ) -> None:
        """Run the slicing operation."""
        job_dir = self.job_manager._get_job_dir(job_id)
        
        try:
            self.job_manager.update(job_id, status=JobStatus.PROCESSING)
            logger.info(f"Starting slicing job {job_id}")
            
            output_path = job_dir / "output.gcode"
            
            # Validate profile
            if not profile_id:
                raise ValueError("profile_id is required")
            
            self.profile_manager.validate_profile_id(profile_id)
            if not self.profile_manager.exists(profile_id):
                raise ValueError(f"Profile '{profile_id}' not found")
            
            # Load and modify profile definitions
            machine_def_data, extruder_def_data = self.profile_manager.load_definitions(profile_id)
            
            logger.info(f"Using saved profile '{profile_id}' for slicing")
            
            # Calculate infill_line_distance from density if provided
            infill_line_distance: Optional[float] = None
            if infill_sparse_density is not None and infill_sparse_density > 0:
                infill_line_distance = cura.calculate_infill_line_distance(
                    infill_sparse_density, infill_pattern, line_width
                )
            
            # Inject user overrides into definitions
            user_overrides: dict[str, Any] = {
                "layer_height": layer_height,
                "infill_sparse_density": infill_sparse_density,
                "infill_line_distance": infill_line_distance,
                "infill_pattern": infill_pattern,
                "line_width": line_width,
                "wall_line_count": wall_line_count,
                "top_layers": top_layers,
                "bottom_layers": bottom_layers,
            }
            
            for setting_name, setting_value in user_overrides.items():
                if setting_value is not None:
                    if not cura.inject_setting_override(machine_def_data, setting_name, setting_value):
                        cura.inject_setting_override(extruder_def_data, setting_name, setting_value)
            
            # Save modified definitions to job directory
            custom_machine_path = job_dir / "profile_machine.def.json"
            custom_extruder_path = job_dir / "profile_extruder.def.json"
            
            with open(custom_machine_path, 'w', encoding='utf-8') as f:
                json.dump(machine_def_data, f, indent=2, ensure_ascii=False)
            with open(custom_extruder_path, 'w', encoding='utf-8') as f:
                json.dump(extruder_def_data, f, indent=2, ensure_ascii=False)
            
            # Load quality profile settings
            profile_settings: dict[str, Any] = {}
            if self.settings.cura_quality_profile.exists():
                try:
                    profile_settings = cura.load_quality_profile(self.settings.cura_quality_profile)
                except Exception:
                    profile_settings = {}
            
            # Build settings
            settings: dict[str, Any] = {}
            if profile_settings:
                settings.update(profile_settings)
            
            for key, value in user_overrides.items():
                if value is not None:
                    settings[key] = value
            
            # Optional mesh repair for STL files
            repaired_input_path = input_model_path
            extension = input_model_path.suffix.lower()
            if extension == ".stl":
                candidate_repaired = job_dir / "input_repaired.stl"
                try:
                    subprocess.run(
                        ["admesh", "--repair", str(input_model_path), "-o", str(candidate_repaired)],
                        check=True, capture_output=True, text=True, timeout=120,
                    )
                    if candidate_repaired.exists() and candidate_repaired.stat().st_size > 0:
                        repaired_input_path = candidate_repaired
                except Exception:
                    repaired_input_path = input_model_path
            
            # Build CuraEngine command
            definition_paths = [custom_machine_path, custom_extruder_path]
            
            command = cura.build_curaengine_command(
                input_model_path=repaired_input_path,
                output_gcode_path=output_path,
                settings=settings,
                definition_paths=definition_paths,
                thread_count=self.settings.cura_threads,
            )
            
            logger.info(f"CuraEngine command: {' '.join(command)}")
            
            # Log key settings from definitions for diagnostics
            cura.log_definition_diagnostics(machine_def_data, extruder_def_data)
            
            # Run CuraEngine
            ok, stdout, stderr = cura.run_curaengine(command, timeout=600)
            
            if not ok:
                raise ValueError(f"CuraEngine failed: {stderr}")
            
            if not output_path.exists():
                raise ValueError("Slicing completed but output file not found")
            
            # Post-process G-code
            target_temp = None
            try:
                target_temp = float(
                    settings.get("material_print_temperature")
                    or settings.get("material_print_temperature_layer_0")
                )
            except (TypeError, ValueError):
                target_temp = None
            
            cura.substitute_gcode_placeholders(output_path, machine_def_data, extruder_def_data)
            cura.apply_bed_autocalibration_override(output_path, run_bed_autocalibration)
            cura.clamp_gcode_temperatures(output_path, target_temp)
            estimates = cura.add_claw3d_header(output_path)
            
            # Gzip compression if requested
            download_name = f"{Path(original_name).stem}.gcode"
            if gzip_output:
                gzipped_path = job_dir / "output.gcode.gz"
                original_size = output_path.stat().st_size
                
                try:
                    with open(output_path, 'rb') as f_in:
                        with gzip_module.open(gzipped_path, 'wb', compresslevel=6) as f_out:
                            shutil.copyfileobj(f_in, f_out)
                    
                    compressed_size = gzipped_path.stat().st_size
                    reduction = (1 - compressed_size / original_size) * 100 if original_size > 0 else 0
                    logger.info(f"Gzip: {original_size / 1024 / 1024:.1f}MB -> {compressed_size / 1024 / 1024:.1f}MB ({reduction:.0f}% reduction)")
                    
                    output_path.unlink()
                    download_name = f"{Path(original_name).stem}.gcode.gz"
                except Exception as e:
                    logger.warning(f"Gzip compression failed: {e}")
                    if gzipped_path.exists():
                        gzipped_path.unlink()
            
            # Update job status with estimates
            self.job_manager.update(
                job_id,
                status=JobStatus.COMPLETED,
                completed_at=datetime.utcnow().isoformat() + "Z",
                result_filename=download_name,
                progress=100,
                estimated_time_seconds=estimates.get("time_seconds"),
                estimated_time_formatted=estimates.get("time_formatted"),
                estimated_filament_meters=estimates.get("filament_meters"),
                estimated_filament_grams=estimates.get("filament_grams"),
                layer_count=estimates.get("layer_count"),
            )
            logger.info(f"Slicing job {job_id} completed successfully")
            
        except Exception as e:
            error_msg = str(e)
            logger.error(f"Job {job_id} failed: {error_msg}")
            self.job_manager.update(
                job_id,
                status=JobStatus.FAILED,
                completed_at=datetime.utcnow().isoformat() + "Z",
                error_message=error_msg,
            )


# Singleton instances
_job_manager: Optional[JobManager] = None


def get_job_manager() -> JobManager:
    """Get or create the singleton JobManager instance."""
    global _job_manager
    if _job_manager is None:
        _job_manager = JobManager()
    return _job_manager

