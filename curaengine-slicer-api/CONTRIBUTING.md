# Contributing to CuraEngine Slicer API

Thanks for your interest in contributing! This repo wraps CuraEngine 5.6.0 in a FastAPI service for slicing 3D models into G-code.

## Getting started

```bash
# Build the Docker image (runs under linux/amd64 emulation on Apple Silicon)
docker build --platform linux/amd64 -t clarvis:slicer .

# Run locally
docker run --rm -p 8000:8000 --platform linux/amd64 clarvis:slicer

# API docs at http://localhost:8000/docs
```

## Where does what live

| Area | Path |
|------|------|
| API routes | `src/curaengine_api/routes/` |
| Mesh processing (cleaning, decimation) | `src/curaengine_api/services/mesh.py` |
| CuraEngine integration | `src/curaengine_api/services/cura.py` |
| Profile management | `src/curaengine_api/services/profiles.py` |
| Job management | `src/curaengine_api/services/jobs.py` |
| Data models | `src/curaengine_api/models.py` |

## How to contribute

1. Fork the repo and create a branch from `main`
2. Make your changes — one topic per PR
3. Test with the Docker build (the API needs CuraEngine binaries from the image)
4. Open a pull request with a clear description

## Guidelines

- The API runs in a memory-constrained Docker container (4GB default). Be mindful of memory usage in mesh processing.
- Mesh cleaning steps run sequentially — if adding a new step, consider where it fits in the pipeline order
- Follow existing FastAPI patterns for new endpoints
- Keep the API surface minimal — this is an internal service, not a public API

## Testing

```bash
# Build and run
docker build --platform linux/amd64 -t clarvis:slicer .
docker run --rm -p 8000:8000 --platform linux/amd64 clarvis:slicer

# Health check
curl http://localhost:8000/health

# Test slicing (needs a profile created first)
curl -X POST http://localhost:8000/profiles/from-3mf -F "file=@settings.3mf" -F "name=test"
curl -X POST http://localhost:8000/slice/start -F "model=@model.stl" -F "profile_id=<id>"
```

## Reporting issues

Open an issue here, or on [clarvis-ai](https://github.com/makermate/clarvis-ai/issues) if you're not sure which component is involved.
