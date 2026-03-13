"""Centralized configuration - all environment variables in one place."""

import os
import tempfile
from pathlib import Path
from functools import lru_cache


class Settings:
    """Application settings loaded from environment variables."""
    
    def __init__(self):
        # Security
        self.api_key: str = os.environ.get("API_KEY", "").strip()
        self.allowed_ips: str = os.environ.get("ALLOWED_IPS", "")
        
        # CORS
        self.cors_allow_origins: str = os.environ.get("CORS_ALLOW_ORIGINS", "*")
        
        # Storage paths
        self.profiles_dir: Path = Path(os.environ.get("PROFILES_DIR", "/opt/claw3d/profiles"))
        self.jobs_dir: Path = Path(os.environ.get("JOBS_DIR", tempfile.gettempdir())) / "slice_jobs"
        
        # CuraEngine
        self.cura_threads: int = self._parse_int(os.environ.get("CURA_THREADS", "1"), default=1)
        self.cura_quality_profile: Path = Path(os.environ.get(
            "CURA_QUALITY_PROFILE",
            "/opt/claw3d/resources/quality/claw3d/safe_normal.inst.cfg"
        ))
        
        # Ensure directories exist
        self.jobs_dir.mkdir(parents=True, exist_ok=True)
    
    def _parse_int(self, value: str, default: int) -> int:
        try:
            return int(value.strip() or str(default))
        except ValueError:
            return default
    
    @property
    def profiles_registry_path(self) -> Path:
        return self.profiles_dir / "profiles.json"
    
    @property
    def allowed_ips_list(self) -> list[str]:
        if not self.allowed_ips:
            return []
        return [ip.strip() for ip in self.allowed_ips.split(",") if ip.strip()]
    
    @property
    def cors_origins_list(self) -> list[str]:
        if not self.cors_allow_origins:
            return ["*"]
        parsed = [origin.strip() for origin in self.cors_allow_origins.split(",") if origin.strip()]
        return parsed if parsed else ["*"]


@lru_cache
def get_settings() -> Settings:
    """Get cached settings instance."""
    return Settings()

