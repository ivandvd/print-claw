"""Health and version endpoints."""

import subprocess

from fastapi import APIRouter, HTTPException
from fastapi.responses import JSONResponse, PlainTextResponse

router = APIRouter()


@router.get("/health")
def health() -> JSONResponse:
    """Health check endpoint."""
    return JSONResponse({"status": "ok"})


@router.get("/version")
def version() -> PlainTextResponse:
    """Get CuraEngine version."""
    try:
        result = subprocess.run(["CuraEngine", "help"], capture_output=True, text=True, check=True)
    except Exception as exc:
        raise HTTPException(status_code=500, detail=f"Failed to get CuraEngine version: {exc}")

    output = (result.stdout or result.stderr or "").strip()
    if not output:
        return PlainTextResponse("unknown")

    for line in output.splitlines():
        if "version" in line.lower():
            return PlainTextResponse(line.strip())

    return PlainTextResponse(output)

