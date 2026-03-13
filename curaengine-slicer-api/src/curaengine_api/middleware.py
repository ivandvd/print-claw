"""Custom middleware for authentication and security."""

import logging

from fastapi import FastAPI
from fastapi.responses import JSONResponse
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request

from .config import get_settings

logger = logging.getLogger(__name__)


class APIKeyMiddleware(BaseHTTPMiddleware):
    """Middleware for API key authentication."""
    
    def __init__(self, app, api_key: str):
        super().__init__(app)
        self.api_key = api_key
    
    async def dispatch(self, request: Request, call_next):
        # Allow health checks
        if request.url.path == "/health":
            return await call_next(request)
        
        # Check for API key in header
        provided_key = request.headers.get("X-API-Key", "")
        
        if provided_key != self.api_key:
            logger.warning(
                f"Blocked request from {request.client.host if request.client else 'unknown'} "
                f"to {request.url.path} - invalid API key"
            )
            return JSONResponse(
                status_code=401,
                content={"detail": "Unauthorized: Invalid or missing API key"}
            )
        
        return await call_next(request)


class IPWhitelistMiddleware(BaseHTTPMiddleware):
    """Middleware for IP whitelist authentication (legacy, prefer API keys)."""
    
    def __init__(self, app, allowed_ips: list[str]):
        super().__init__(app)
        self.allowed_ips = allowed_ips
    
    async def dispatch(self, request: Request, call_next):
        # Get client IP (Railway forwards the real IP in X-Forwarded-For)
        client_ip = request.headers.get("X-Forwarded-For", "").split(",")[0].strip()
        if not client_ip:
            client_ip = request.client.host if request.client else ""
        
        # Allow health checks
        if request.url.path == "/health":
            return await call_next(request)
        
        # Check if IP is allowed
        if self.allowed_ips and client_ip not in self.allowed_ips:
            logger.warning(f"Blocked request from unauthorized IP: {client_ip}")
            return JSONResponse(
                status_code=403,
                content={"detail": "Access forbidden: IP not whitelisted"}
            )
        
        return await call_next(request)


def configure_middleware(app: FastAPI) -> None:
    """Configure all middleware for the application."""
    from fastapi.middleware.cors import CORSMiddleware
    
    settings = get_settings()
    
    # API Key Authentication
    if settings.api_key:
        app.add_middleware(APIKeyMiddleware, api_key=settings.api_key)
        logger.info(f"API key authentication enabled (key length: {len(settings.api_key)})")
    
    # IP Whitelist (legacy)
    if settings.allowed_ips_list:
        app.add_middleware(IPWhitelistMiddleware, allowed_ips=settings.allowed_ips_list)
        logger.info(f"IP whitelist enabled: {settings.allowed_ips_list}")
    
    # CORS
    cors_origins = settings.cors_origins_list
    if "*" in cors_origins:
        allow_credentials = False
    else:
        allow_credentials = True
    
    app.add_middleware(
        CORSMiddleware,
        allow_origins=cors_origins,
        allow_methods=["*"],
        allow_headers=["*"],
        allow_credentials=allow_credentials,
    )

