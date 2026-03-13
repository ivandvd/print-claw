"""Pydantic models for API requests and responses."""

from datetime import datetime
from enum import Enum
from typing import Optional

from pydantic import BaseModel, Field


# ========================================
# Job Models
# ========================================

class JobStatus(str, Enum):
    """Status of a slicing job."""
    PENDING = "pending"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class SlicingJobInfo(BaseModel):
    """Information about a slicing job."""
    job_id: str = Field(..., description="Unique job identifier")
    status: JobStatus = Field(..., description="Current job status")
    created_at: str = Field(..., description="ISO 8601 timestamp when job was created")
    completed_at: Optional[str] = Field(None, description="ISO 8601 timestamp when job completed")
    progress: Optional[int] = Field(None, description="Progress percentage (0-100), if available")
    error_message: Optional[str] = Field(None, description="Error message if job failed")
    result_filename: Optional[str] = Field(None, description="Filename of the resulting gcode file")
    # Print estimates (available when job is COMPLETED)
    estimated_time_seconds: Optional[int] = Field(None, description="Estimated print time in seconds")
    estimated_time_formatted: Optional[str] = Field(None, description="Estimated print time formatted (e.g., '2h 30m')")
    estimated_filament_meters: Optional[float] = Field(None, description="Estimated filament usage in meters")
    estimated_filament_grams: Optional[float] = Field(None, description="Estimated filament weight in grams (assumes PLA 1.24g/cm³)")
    layer_count: Optional[int] = Field(None, description="Total number of layers")


# ========================================
# Profile Models
# ========================================

class ProfileMetadata(BaseModel):
    """Metadata for a printer profile."""
    id: str = Field(..., description="Unique profile identifier")
    name: str = Field(..., description="Human-readable profile name")
    description: Optional[str] = Field(None, description="Profile description")
    created_at: str = Field(..., description="ISO 8601 timestamp")
    machine_name: Optional[str] = Field(None, description="Machine name from definition")
    nozzle_size: Optional[float] = Field(None, description="Nozzle diameter in mm")
    build_width: Optional[float] = Field(None, description="Build volume width (X) in mm")
    build_depth: Optional[float] = Field(None, description="Build volume depth (Y) in mm")
    build_height: Optional[float] = Field(None, description="Build volume height (Z) in mm")


class ProfileListResponse(BaseModel):
    """Response containing list of profiles."""
    profiles: list[ProfileMetadata]


# ========================================
# Constants
# ========================================

DEFAULT_MAX_FACES = 500000  # Default maximum face count for mesh decimation
PYMESHFIX_MIN_RETENTION = 0.95  # Revert PyMeshFix if it keeps less than this fraction of faces

# Settings that must be applied to extruder (not global)
EXTRUDER_ONLY_SETTINGS: set[str] = {
    "adhesion_type",
    "brim_width",
    "brim_outside_only",
    "cool_fan_enabled",
    "cool_fan_speed_0",
    "cool_fan_speed_min",
    "cool_fan_speed_max",
    "cool_min_layer_time",
    "cool_min_speed",
    "cool_min_temperature",
    "layer_height",
    "layer_height_0",
    "line_width",
    "material_bed_temperature",
    "material_bed_temperature_layer_0",
    "material_diameter",
    "material_flow",
    "material_flow_layer_0",
    "material_print_temperature",
    "material_print_temperature_layer_0",
    "retraction_amount",
    "retraction_enable",
    "retraction_hop_enabled",
    "retraction_speed",
    "speed_infill",
    "speed_print",
    "speed_print_layer_0",
    "speed_support_infill",
    "speed_topbottom",
    "speed_wall_0",
    "speed_wall_x",
    "skin_line_width",
    "wall_line_count",
    "wall_line_width_0",
    "wall_line_width_x",
    # Strength-related parameters
    "infill_pattern",
    "infill_sparse_density",
    "infill_line_distance",
    "top_layers",
    "bottom_layers",
}

# Infill pattern multipliers for line distance calculation
INFILL_PATTERN_MULTIPLIERS: dict[str, float] = {
    'grid': 2,
    'triangles': 3,
    'trihexagon': 3,
    'cubic': 3,
    'cubicsubdiv': 3,
    'tetrahedral': 2,
    'quarter_cubic': 2,
    'cross': 1,
    'cross_3d': 1,
    'lightning': 1.6,
    'lines': 1,
    'zigzag': 1,
    'concentric': 1,
    'gyroid': 1,
}

