"""
CuraEngine Slicing API - Application entry point.

This module creates and configures the FastAPI application.
"""

import logging

from fastapi import FastAPI

from .middleware import configure_middleware
from .routes import register_routes

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format='%(levelname)s:     %(message)s',
    handlers=[logging.StreamHandler()]
)


def create_app() -> FastAPI:
    """Create and configure the FastAPI application."""
    app = FastAPI(
        title="CuraEngine Slicing API",
        version="1.0.0",
        description="Containerized FastAPI service that runs CuraEngine to slice 3D models and returns G-code.",
    )
    
    # Configure middleware (CORS, auth, etc.)
    configure_middleware(app)
    
    # Register routes
    register_routes(app)
    
    return app


# Create the app instance
app = create_app()

