"""API route modules."""

from fastapi import FastAPI

from . import convert, health, profiles, slicing


def register_routes(app: FastAPI) -> None:
    """Register all route modules with the FastAPI app."""
    app.include_router(health.router, tags=["Health"])
    app.include_router(profiles.router, prefix="/profiles", tags=["Profiles"])
    app.include_router(slicing.router, tags=["Slicing"])
    app.include_router(convert.router, prefix="/convert", tags=["Conversion"])
