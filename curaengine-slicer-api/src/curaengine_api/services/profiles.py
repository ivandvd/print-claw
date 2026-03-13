"""Profile management service - CRUD operations for printer profiles."""

import json
import logging
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

from ..config import get_settings
from ..models import ProfileMetadata

logger = logging.getLogger(__name__)


def _find_setting_default(data: dict, setting_name: str) -> Optional[float]:
    """Find a setting's default_value in a definition dict, returned as float."""
    if isinstance(data, dict):
        for key, value in data.items():
            if key == setting_name and isinstance(value, dict) and "default_value" in value:
                try:
                    return float(value["default_value"])
                except (TypeError, ValueError):
                    return None
            if isinstance(value, (dict, list)):
                result = _find_setting_default(value, setting_name)
                if result is not None:
                    return result
    elif isinstance(data, list):
        for item in data:
            result = _find_setting_default(item, setting_name)
            if result is not None:
                return result
    return None


class ProfileManager:
    """Manages printer profile storage and retrieval."""
    
    def __init__(self):
        self.settings = get_settings()
        self._ensure_profiles_dir()
    
    def _ensure_profiles_dir(self) -> None:
        """Ensure profiles directory exists."""
        self.settings.profiles_dir.mkdir(parents=True, exist_ok=True)
    
    def _load_registry(self) -> dict:
        """Load the profile registry from disk."""
        registry_path = self.settings.profiles_registry_path
        if not registry_path.exists():
            return {"profiles": {}}
        try:
            with open(registry_path, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception as e:
            logger.error(f"Failed to load profile registry: {e}")
            return {"profiles": {}}
    
    def _save_registry(self, registry: dict) -> None:
        """Save the profile registry to disk."""
        self._ensure_profiles_dir()
        try:
            with open(self.settings.profiles_registry_path, "w", encoding="utf-8") as f:
                json.dump(registry, f, indent=2, ensure_ascii=False)
        except Exception as e:
            logger.error(f"Failed to save profile registry: {e}")
            raise RuntimeError(f"Failed to save profile registry: {e}")
    
    def _get_profile_path(self, profile_id: str) -> Path:
        """Get the directory path for a profile."""
        return self.settings.profiles_dir / profile_id
    
    @staticmethod
    def validate_profile_id(profile_id: str) -> str:
        """Validate and sanitize profile ID."""
        sanitized = re.sub(r'[^a-zA-Z0-9_\-]', '_', profile_id)
        if not sanitized or sanitized != profile_id:
            raise ValueError("Profile ID must contain only letters, numbers, dashes, and underscores")
        return sanitized
    
    @staticmethod
    def generate_profile_id(name: str) -> str:
        """Generate a profile ID from a name."""
        base_id = re.sub(r'[^a-zA-Z0-9_\-]', '_', name.lower())
        return f"{base_id}_{uuid.uuid4().hex[:8]}"
    
    def exists(self, profile_id: str) -> bool:
        """Check if a profile exists."""
        registry = self._load_registry()
        return profile_id in registry.get("profiles", {})
    
    def list_all(self) -> list[ProfileMetadata]:
        """List all profiles."""
        registry = self._load_registry()
        return [ProfileMetadata(**meta) for meta in registry.get("profiles", {}).values()]
    
    def get_metadata(self, profile_id: str) -> ProfileMetadata:
        """Get metadata for a specific profile."""
        registry = self._load_registry()
        if profile_id not in registry.get("profiles", {}):
            raise ValueError(f"Profile '{profile_id}' not found")
        return ProfileMetadata(**registry["profiles"][profile_id])
    
    def get_definition_paths(self, profile_id: str) -> tuple[Path, Path]:
        """Get paths to machine and extruder definition files."""
        profile_path = self._get_profile_path(profile_id)
        machine_file = profile_path / "machine.def.json"
        extruder_file = profile_path / "extruder.def.json"
        
        if not machine_file.exists() or not extruder_file.exists():
            raise ValueError(f"Profile '{profile_id}' is corrupted (missing definition files)")
        
        return machine_file, extruder_file
    
    def create(
        self,
        profile_id: str,
        name: str,
        machine_def: dict,
        extruder_def: dict,
        description: Optional[str] = None,
        nozzle_size: Optional[float] = None,
    ) -> ProfileMetadata:
        """Create a new profile."""
        profile_id = self.validate_profile_id(profile_id)
        
        if self.exists(profile_id):
            raise ValueError(f"Profile '{profile_id}' already exists")
        
        # Extract machine name and build dimensions
        machine_name = machine_def.get("name", "Unknown")
        build_width = _find_setting_default(machine_def, "machine_width")
        build_depth = _find_setting_default(machine_def, "machine_depth")
        build_height = _find_setting_default(machine_def, "machine_height")
        
        # Create profile directory
        profile_path = self._get_profile_path(profile_id)
        profile_path.mkdir(parents=True, exist_ok=True)
        
        try:
            # Save definition files
            machine_file = profile_path / "machine.def.json"
            extruder_file = profile_path / "extruder.def.json"
            
            with open(machine_file, "w", encoding="utf-8") as f:
                json.dump(machine_def, f, indent=2, ensure_ascii=False)
            with open(extruder_file, "w", encoding="utf-8") as f:
                json.dump(extruder_def, f, indent=2, ensure_ascii=False)
            
            # Create metadata
            metadata = {
                "id": profile_id,
                "name": name,
                "description": description,
                "created_at": datetime.utcnow().isoformat() + "Z",
                "machine_name": machine_name,
                "nozzle_size": nozzle_size,
                "build_width": build_width,
                "build_depth": build_depth,
                "build_height": build_height,
            }
            
            # Update registry
            registry = self._load_registry()
            registry["profiles"][profile_id] = metadata
            self._save_registry(registry)
            
            logger.info(f"Created profile '{profile_id}' successfully")
            return ProfileMetadata(**metadata)
            
        except Exception as e:
            # Cleanup on failure
            if profile_path.exists():
                shutil.rmtree(profile_path, ignore_errors=True)
            raise RuntimeError(f"Failed to create profile: {e}")
    
    def delete(self, profile_id: str) -> None:
        """Delete a profile from registry and disk."""
        registry = self._load_registry()
        if profile_id in registry.get("profiles", {}):
            del registry["profiles"][profile_id]
            self._save_registry(registry)
        
        profile_path = self._get_profile_path(profile_id)
        if profile_path.exists():
            shutil.rmtree(profile_path, ignore_errors=True)
        
        logger.info(f"Deleted profile '{profile_id}'")
    
    def load_definitions(self, profile_id: str) -> tuple[dict, dict]:
        """Load machine and extruder definitions for a profile."""
        machine_file, extruder_file = self.get_definition_paths(profile_id)
        
        with open(machine_file, 'r', encoding='utf-8') as f:
            machine_def = json.load(f)
        with open(extruder_file, 'r', encoding='utf-8') as f:
            extruder_def = json.load(f)
        
        return machine_def, extruder_def


# Singleton instance for convenience
_profile_manager: Optional[ProfileManager] = None


def get_profile_manager() -> ProfileManager:
    """Get or create the singleton ProfileManager instance."""
    global _profile_manager
    if _profile_manager is None:
        _profile_manager = ProfileManager()
    return _profile_manager

