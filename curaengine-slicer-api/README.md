## CuraEngine Slicing API

Containerized FastAPI service that runs CuraEngine 5.6.0 to slice uploaded 3D models and returns G-code. The Docker image extracts the official UltiMaker Cura 5.6.0 AppImage to obtain the CuraEngine binary, bundled libraries, and matching resources.

---

### Prerequisites

- Docker (or Docker Desktop) with BuildKit enabled
- Internet access to download the UltiMaker Cura 5.6.0 AppImage from GitHub releases
- Optional: GitHub personal access token (PAT) with `read:packages` or basic public repo access permissions if you need authenticated downloads (see below)

### Build

If you hit GitHub's anonymous download rate limits or run this build in CI, export a token before building:

```bash
export GH_TOKEN=ghp_XXXXXXXXXXXXXXXXXXXXXXXXXXXX
```

Then build with Docker:

```bash
docker build -t curaengine-api .
```

or using compose:

```bash
docker compose build
```

`docker compose build` automatically forwards the exported `GH_TOKEN` because `docker-compose.yml` defines `build.args.GH_TOKEN`.

> **Why the token?**
>
> The Dockerfile downloads the official UltiMaker AppImage directly from GitHub. Anonymous requests are limited to ~60/hour per IP. Providing `GH_TOKEN` (via `--build-arg GH_TOKEN=...` or an exported environment variable) allows authenticated requests and prevents rate-limit failures when multiple builds run close together.

### Run

```bash
docker run --rm -p 8000:8000 curaengine-api
```

or using compose:

```bash
docker compose up
```

Service will be available at `http://localhost:8000`.

### Endpoints

- `GET /health` – health check
- `GET /version` – returns the version string reported by `CuraEngine help`
- `POST /convert/glb-to-stl` – converts an uploaded GLB model into STL
- `POST /convert/glb-to-usdz` – converts an uploaded GLB model into USDZ (Apple AR format)
- `POST /convert/usdz-to-stl` – converts an uploaded USDZ model into STL
- `GET /convert/status` – conversion server capacity (active slots, accepting requests)
- `GET /profiles` – list all saved printer profiles
- `GET /profiles/{profile_id}` – get metadata for a specific profile
- `GET /profiles/{profile_id}/download` – download profile definition files as a zip
- `POST /profiles` – create a profile from uploaded machine/extruder definitions
- `POST /profiles/from-3mf` – create a profile by extracting definitions from a Cura 3MF file
- `DELETE /profiles/{profile_id}` – delete a profile
- `POST /slice` – multipart form upload; returns sliced G-code as a file (**requires profile_id**, synchronous, may timeout on large models)

**Async Slicing Endpoints (recommended for production):**
- `POST /slice/start` – start a slicing job asynchronously; returns immediately with a job ID
- `GET /slice/status/{job_id}` – check the status of a slicing job
- `GET /slice/result/{job_id}` – download the resulting gcode file from a completed job
- `DELETE /slice/job/{job_id}` – delete a slicing job and clean up its files

#### Async Slicing Workflow (Recommended)

For long-running slicing operations, use the async endpoints to avoid timeouts:

1. **Start a slicing job:**
   ```bash
   curl -X POST http://localhost:8000/slice/start \
     -F "model=@model.stl" \
     -F "profile_id=neptune4_pla" \
     -F "layer_height=0.2" \
     -F "infill_sparse_density=20"
   ```
   
   Response:
   ```json
   {
     "job_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
     "status": "pending",
     "created_at": "2024-01-01T12:00:00Z",
     "completed_at": null,
     "progress": null,
     "error_message": null,
     "result_filename": null
   }
   ```

2. **Check job status:**
   ```bash
   curl http://localhost:8000/slice/status/a1b2c3d4-e5f6-7890-abcd-ef1234567890
   ```
   
   Response when processing:
   ```json
   {
     "job_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
     "status": "processing",
     "created_at": "2024-01-01T12:00:00Z",
     "completed_at": null,
     "progress": null,
     "error_message": null,
     "result_filename": null
   }
   ```
   
   Response when completed:
   ```json
   {
     "job_id": "a1b2c3d4-e5f6-7890-abcd-ef1234567890",
     "status": "completed",
     "created_at": "2024-01-01T12:00:00Z",
     "completed_at": "2024-01-01T12:05:30Z",
     "progress": 100,
     "error_message": null,
     "result_filename": "model.gcode",
     "estimated_time_seconds": 3240,
     "estimated_time_formatted": "54m",
     "estimated_filament_meters": 12.5,
     "estimated_filament_grams": 15.5,
     "layer_count": 250
   }
   ```
   *(When `gzip_output=true`, `result_filename` may be `model.gcode.gz`.)*

3. **Download the result:**
   ```bash
   curl http://localhost:8000/slice/result/a1b2c3d4-e5f6-7890-abcd-ef1234567890 \
     --output model.gcode
   ```

4. **Optional - Clean up the job:**
   ```bash
   curl -X DELETE http://localhost:8000/slice/job/a1b2c3d4-e5f6-7890-abcd-ef1234567890
   ```

**From Python:**
```python
import requests
import time

# Start the job
files = {"model": ("model.stl", open("model.stl", "rb"), "application/sla")}
data = {
    "profile_id": "neptune4_pla",
    "layer_height": "0.2",
    "infill_sparse_density": "20",
}

resp = requests.post("https://<host>/slice/start", files=files, data=data)
resp.raise_for_status()
job = resp.json()
job_id = job["job_id"]

# Poll for completion
while True:
    resp = requests.get(f"https://<host>/slice/status/{job_id}")
    resp.raise_for_status()
    status = resp.json()
    
    if status["status"] == "completed":
        break
    elif status["status"] == "failed":
        raise Exception(f"Job failed: {status['error_message']}")
    
    time.sleep(2)  # Wait 2 seconds before checking again

# Download the result
resp = requests.get(f"https://<host>/slice/result/{job_id}")
resp.raise_for_status()
with open("model.gcode", "wb") as f:
    f.write(resp.content)

# Optional: Clean up
requests.delete(f"https://<host>/slice/job/{job_id}")
```

**From JavaScript:**
```javascript
async function sliceModelAsync(file, profileId, settings = {}) {
  // Start the job
  const form = new FormData();
  form.append("model", file, file.name);
  form.append("profile_id", profileId);
  
  for (const [key, value] of Object.entries(settings)) {
    form.append(key, value);
  }
  
  const startResp = await fetch("https://<host>/slice/start", {
    method: "POST",
    body: form,
  });
  
  if (!startResp.ok) throw new Error(`Failed to start job: ${startResp.status}`);
  
  const job = await startResp.json();
  const jobId = job.job_id;
  
  // Poll for completion
  while (true) {
    const statusResp = await fetch(`https://<host>/slice/status/${jobId}`);
    if (!statusResp.ok) throw new Error(`Failed to get status: ${statusResp.status}`);
    
    const status = await statusResp.json();
    
    if (status.status === "completed") {
      break;
    } else if (status.status === "failed") {
      throw new Error(`Job failed: ${status.error_message}`);
    }
    
    await new Promise(resolve => setTimeout(resolve, 2000)); // Wait 2 seconds
  }
  
  // Download the result
  const resultResp = await fetch(`https://<host>/slice/result/${jobId}`);
  if (!resultResp.ok) throw new Error(`Failed to get result: ${resultResp.status}`);
  
  const blob = await resultResp.blob();
  
  // Optional: Clean up
  fetch(`https://<host>/slice/job/${jobId}`, { method: "DELETE" });
  
  return blob;
}
```

**Job Status Values:**
- `pending` – Job has been created but not started yet
- `processing` – Job is currently being processed
- `completed` – Job completed successfully, result is ready to download
- `failed` – Job failed, check `error_message` for details

**Notes:**
- Jobs are automatically cleaned up after 1 hour
- Results remain available until the job is deleted or automatically cleaned up
- Use the async endpoints for production to avoid HTTP timeouts on large models
- The synchronous `/slice` endpoint is still available for simple use cases

#### Profile Management Workflow

The API now supports reusable printer profiles. Instead of uploading definitions every time, you can:

1. **Create a profile from a Cura 3MF file:**
   ```bash
   curl -X POST http://localhost:8000/profiles/from-3mf \
     -F "file_3mf=@my_cura_project.3mf" \
     -F "name=Neptune 4 Max PLA" \
     -F "profile_id=neptune4_pla" \
     -F "description=Optimized for PLA" \
     -F "nozzle_size=0.4"
   ```

2. **List all profiles:**
   ```bash
   curl http://localhost:8000/profiles
   ```

3. **Slice using a saved profile:**
   ```bash
   curl -X POST http://localhost:8000/slice \
     -F "model=@model.stl" \
     -F "profile_id=neptune4_pla" \
     --output model.gcode
   ```

4. **Get profile metadata** (includes `build_width`, `build_depth`, `build_height` when available):
   ```bash
   curl http://localhost:8000/profiles/neptune4_pla
   ```

5. **Download a profile's definition files:**
   ```bash
   curl http://localhost:8000/profiles/neptune4_pla/download \
     --output neptune4_pla.zip
   ```
   The zip contains `machine.def.json` and `extruder.def.json`

The 3MF profile extraction automatically:
- Detects machine and extruder definitions by inspecting JSON `metadata.type` fields
- Identifies the correct quality settings files by checking CFG `[metadata]` sections
- Uses the 3MF's machine definition as the base (preserving all machine-specific settings like `support_interface_skip_height`)
- Applies user customizations from the quality CFG files on top
- Flattens and resolves all Cura expressions
- Ensures compatibility with standalone CuraEngine

#### /slice parameters

Form fields:

- `model` (file, **required**): .stl, .obj, or .3mf
- `profile_id` (string, **required**): ID of a saved profile to use for slicing

**Strength-related overrides** (all optional, applied on top of the profile):
- `layer_height` (float): Layer height in mm
- `infill_sparse_density` (float): Infill density percentage (0-100). The API automatically calculates `infill_line_distance` from this value using the correct pattern multiplier, as CuraEngine internally uses line distance as the primary infill control.
- `infill_pattern` (string): Infill pattern (e.g., 'grid', 'lines', 'cubic', 'gyroid', 'lightning')
- `line_width` (float): Line width in mm
- `wall_line_count` (int): Number of wall lines (perimeters)
- `top_layers` (int): Number of top solid layers
- `bottom_layers` (int): Number of bottom solid layers
- `run_bed_autocalibration` (bool, default: `false`): Run bed auto-calibration (e.g., `BED_MESH_CALIBRATE`, `G29`) before each print. When `false`, calibration commands from the profile's start G-code are commented out regardless of what the user's 3MF contained.

**Async-only** (`POST /slice/start`):
- `gzip_output` (bool, default: `false`): Compress the output G-code with gzip (returns `model.gcode.gz`).

**Note:** 
- A profile must be created before slicing. There are no default/fallback definitions.
- The strength parameters above can be dynamically adjusted per-slice to control print durability without needing separate profiles.
- All optional parameters can be omitted entirely, or sent as empty values (e.g., `-F 'layer_height='` in curl). Empty values are treated as "not provided" and won't override the profile's defaults.
- The API logs which overrides are actually applied, making it easy to verify your custom settings are being used.
- User overrides are injected directly into the profile definition files before slicing, ensuring they take precedence.

If a slice fails, the API retries once with an internal "safe" profile that prioritizes stability over custom overrides.

#### /convert/glb-to-stl

Form fields:

- `model` (file): .glb (required)
- `max_dimension_mm` (float, optional): uniformly scales the mesh so the longest axis equals this size (millimetres)
- `rotation_x`, `rotation_y`, `rotation_z` (float, optional): Euler rotation angles in degrees
- `clean_mesh` (bool, default: `true`): Clean mesh by removing floating particles, degenerate faces, and filling holes
- `smart_decimate` (bool, default: `true`): Reduce mesh to max_faces if above limit
- `max_faces` (int, default: `150000`): Maximum face count before decimation triggers

Upload a `.glb` file and the endpoint streams back an `.stl` version generated with `trimesh`. The mesh is automatically lifted so its base touches the build plate (minimum Z = 0). Use `max_dimension_mm` when you need the converted model to fit within a specific bounding-box size before slicing.

**Advanced mesh options** (when `clean_mesh=true`): `merge_vertices`, `remove_degenerate`, `remove_spaghetti`, `repair_mesh` (all default `true`). These control vertex merging, degenerate face removal, spaghetti detection, and PyMeshFix repair.

**Mesh Cleaning**: When `clean_mesh=true` (default), the endpoint automatically:
- Removes floating particles and debris (common in AI-generated models)
- Removes spaghetti faces that span across the model
- Removes degenerate (zero-area) and duplicate faces
- Fills holes using PyMeshFix
- Removes disconnected components smaller than 1% of the main model

**Smart Decimation**: When `smart_decimate=true` (default), a two-step process runs:

1. **Coplanar Merge** (always runs): Finds flat areas made of many tiny triangles and merges them. Coplanar faces are adjacent triangles on the same plane (normal vectors point same direction). AI models often have 500+ triangles for a flat surface that should be 2.

2. **Decimate to max_faces** (only if needed): After coplanar merge, if face count still exceeds `max_faces`, applies quadric decimation to reduce further while preserving curved detail.

Set `clean_mesh=false` to disable cleaning, or `smart_decimate=false` to skip decimation. Conversion endpoints may return `503 Service Unavailable` when at capacity (max 2 concurrent conversions); retry with `Retry-After` header or poll `GET /convert/status` first.

#### /convert/glb-to-usdz

Form fields:

- `model` (file): .glb (required)
- `max_dimension_mm` (float, optional): uniformly scales the mesh so the longest axis equals this size (millimetres)
- `rotation_x`, `rotation_y`, `rotation_z` (float, optional): Euler rotation angles in degrees
- `clean_mesh` (bool, default: `true`): Clean mesh by removing floating particles, degenerate faces, and filling holes
- `smart_decimate` (bool, default: `true`): Reduce mesh to max_faces if above limit
- `max_faces` (int, default: `150000`): Maximum face count before decimation triggers

Upload a `.glb` file and the endpoint streams back a `.usdz` version (Apple's Universal Scene Description format for AR). The conversion creates a proper USDA (ASCII USD) file with the mesh geometry and packages it as USDZ. USDZ files can be used directly in AR Quick Look on iOS devices and imported into Blender with the USD plugin. Use this format when you need iOS/AR compatibility.

**Mesh Cleaning & Decimation**: Same as GLB-to-STL - automatically cleans AI-generated model artifacts (`clean_mesh=true`) and applies two-step decimation: first merging coplanar faces, then reducing to max_faces if needed (`smart_decimate=true`).

**Note**: The USDZ contains mesh geometry only (no materials or textures). For more advanced features, you may need specialized USD authoring tools.

#### /convert/usdz-to-stl

Form fields:

- `model` (file): .usdz (required)
- `max_dimension_mm` (float, optional): uniformly scales the mesh so the longest axis equals this size (millimetres)

Upload a `.usdz` file and the endpoint streams back an `.stl` version. The conversion extracts the USD data from the USDZ archive, parses the mesh geometry (vertices and faces), and converts it to STL format. Supports triangles, quads, and n-gons (automatically triangulated). The mesh is automatically lifted so its base touches the build plate (minimum Z = 0).

**Note**: Only ASCII USD format (.usda) is supported. Binary USD (.usdc) files are not currently supported.

### Example

**Quick synchronous slice (for small models):**
```bash
curl -X POST \
  -F "model=@/path/to/model.stl" \
  -F "profile_id=neptune4_pla" \
  -F "layer_height=0.2" \
  -F "infill_sparse_density=20" \
  -F "wall_line_count=3" \
  http://localhost:8000/slice --output model.gcode
```

**Production-ready async slice (recommended):**
See the async slicing workflow section below for complete examples.

### Environment Variables

The API supports several environment variables for configuration:

#### Performance
- **`CURA_THREADS`** (default: `1`) - Number of threads CuraEngine uses for slicing
  - **Recommended**: `4` for production (significantly faster slicing)
  - Maximum: `9` (clamped internally; more threads = faster slicing, but less stable)
  - Set to `1` if you experience crashes with complex models

#### Security
- **`API_KEY`** (default: empty, allows all) - Secret API key for authentication
  - **Recommended for production**: Generate a secure random key
  - Example: `API_KEY=sk_live_abc123xyz789secretkey`
  - When set, all requests (except `/health`) must include header: `X-API-Key: your-secret-key`
  - **Use this for Supabase/cloud services** instead of IP whitelisting
  - Generate with: `openssl rand -hex 32` or `python -c "import secrets; print(secrets.token_urlsafe(32))"`
  
- **`ALLOWED_IPS`** (default: empty, allows all) - Comma-separated list of allowed IP addresses
  - Example: `ALLOWED_IPS=123.45.67.89,98.76.54.32`
  - When set, only requests from these IPs will be accepted (except `/health` endpoint)
  - Leave empty to allow all IPs (default behavior)
  - **Note**: Don't use with cloud services (Supabase, Vercel, etc.) - use `API_KEY` instead
  - Works with Railway's `X-Forwarded-For` header to get real client IP

#### CuraEngine
- **`CURA_QUALITY_PROFILE`** (default: `/opt/claw3d/resources/quality/claw3d/safe_normal.inst.cfg`) - Path to the quality profile for baseline and safe-retry settings (e.g. performance guards like `support_interface_enable=false`).

#### Storage
- **`PROFILES_DIR`** (default: `/opt/claw3d/profiles`) - Directory for storing printer profiles
- **`JOBS_DIR`** (default: system temp) - Directory for storing slicing job files

#### CORS
- **`CORS_ALLOW_ORIGINS`** (default: `*`) - Comma-separated list of allowed CORS origins
  - Example: `CORS_ALLOW_ORIGINS=https://myapp.com,https://app.example.com`
  - Set to `*` to allow all origins (default)

**Example Railway deployment with optimal settings:**
```
CURA_THREADS=4
API_KEY=sk_live_your_secret_key_here_use_openssl_rand_hex_32
CORS_ALLOW_ORIGINS=https://myapp.com
```

**For Supabase Edge Functions, add the API key to your requests:**
```typescript
const response = await fetch('https://your-api.railway.app/slice/start', {
  method: 'POST',
  headers: {
    'X-API-Key': 'sk_live_your_secret_key_here'
  },
  body: formData
});
```

### Notes

- CuraEngine, its shared libraries, and the standard resources are extracted from the UltiMaker Cura 5.6.0 AppImage.
- **Profile Storage**: Saved profiles are stored in `/opt/claw3d/profiles` by default (configurable via `PROFILES_DIR` environment variable). Each profile contains `machine.def.json` and `extruder.def.json` files plus metadata in `profiles.json`.
- **Job Storage**: Slicing jobs are stored in temporary directories (configurable via `JOBS_DIR` environment variable, defaults to system temp directory). Jobs are automatically cleaned up after 1 hour.
- **Profiles are required**: The API no longer uses fallback definitions. You must create a profile before slicing.
- **Async vs Sync**: Use the async endpoints (`/slice/start`, `/slice/status`, `/slice/result`) for production to avoid HTTP timeouts. The synchronous `/slice` endpoint is kept for backward compatibility and simple use cases.
- The API loads safety defaults from `resources/quality/claw3d/safe_normal.inst.cfg` which provides baseline settings for all slicing operations. On failure CuraEngine is invoked a second time with these safe settings.
- **3MF Profile Creation**: When creating profiles from 3MF files, the API automatically detects the correct files by inspecting JSON `metadata.type` fields and CFG `[metadata]` sections, rather than relying on filenames.
- **Profile Downloads**: You can download a profile's definition files as a zip using `GET /profiles/{profile_id}/download`.
- Slicing timeout is 10 minutes for both sync and async jobs.
- STL models are auto-repaired with `admesh` before slicing to improve robustness.
- G-code placeholders (e.g. `{material_print_temperature_layer_0}`) in start/end G-code are substituted with values from the profile definitions, since CuraEngine standalone does not perform this substitution.
- The container disables glibc tcache (`GLIBC_TUNABLES=glibc.malloc.tcache_count=0:glibc.malloc.tcache_max=0`) to mitigate allocator crashes observed in older CuraEngine builds.

### Deploying on Railway

Railway can build the service directly from the included Dockerfile.

1. Push this repository to GitHub (or connect it directly in Railway).
2. Create a new Railway project → "New Service" → "Deploy from GitHub repo" → select this repo.
3. Railway detects the Dockerfile automatically—no extra buildpacks are needed.
4. Allocate at least 2 vCPU / 2 GB memory (matches the local Docker Compose settings) for stable slicing.
5. No additional environment variables are required, but you can override any of the Cura settings (`CURA_*`) if you need different profiles.
6. Set `CORS_ALLOW_ORIGINS` if you want to restrict which front-ends can call the API (comma-separated list of origins; defaults to `*`).
7. Railway sets the runtime port via the `PORT` environment variable; the Dockerfile now starts Uvicorn on `${PORT:-8000}` automatically, so no further changes are needed.

Once the deployment finishes, Railway exposes the service at `https://<project-subdomain>.up.railway.app`.

### Calling the API from another service

The API follows standard multipart/form-data uploads. Three typical flows:

1. **Convert GLB to STL or USDZ (optional):**

   ```bash
   # Convert to STL (for 3D printing)
   curl -X POST \
     -F "model=@/path/model.glb" \
     -F "max_dimension_mm=70" \
     https://<host>/convert/glb-to-stl --output model.stl
   
   # Convert to USDZ (for iOS AR)
   curl -X POST \
     -F "model=@/path/model.glb" \
     -F "max_dimension_mm=70" \
     https://<host>/convert/glb-to-usdz --output model.usdz
   ```

2. **Slice to G-code (async, recommended):**

   ```bash
   # Start the job
   JOB_ID=$(curl -X POST \
     -F "model=@/path/model.stl" \
     -F "profile_id=neptune4_pla" \
     -F "layer_height=0.2" \
     https://<host>/slice/start | jq -r '.job_id')
   
   # Poll for completion
   while true; do
     STATUS=$(curl -s "https://<host>/slice/status/$JOB_ID" | jq -r '.status')
     if [ "$STATUS" = "completed" ]; then
       break
     elif [ "$STATUS" = "failed" ]; then
       echo "Job failed"
       exit 1
     fi
     sleep 2
   done
   
   # Download result
   curl "https://<host>/slice/result/$JOB_ID" --output model.gcode
   ```

3. **Slice to G-code (synchronous, for small models):**

   ```bash
   curl -X POST \
     -F "model=@/path/model.stl" \
     -F "profile_id=neptune4_pla" \
     https://<host>/slice --output model.gcode
   ```

From another backend (e.g. Python/requests), **use the async pattern for production**:

```python
import requests
import time

# Start the job
files = {"model": ("model.stl", open("model.stl", "rb"), "application/sla")}
data = {
    "profile_id": "neptune4_pla",
    "layer_height": "0.2",
    "infill_sparse_density": "20",
}

resp = requests.post("https://<host>/slice/start", files=files, data=data)
resp.raise_for_status()
job_id = resp.json()["job_id"]

# Poll for completion
while True:
    resp = requests.get(f"https://<host>/slice/status/{job_id}")
    resp.raise_for_status()
    status = resp.json()
    
    if status["status"] == "completed":
        break
    elif status["status"] == "failed":
        raise Exception(f"Job failed: {status['error_message']}")
    
    time.sleep(2)

# Download the result
resp = requests.get(f"https://<host>/slice/result/{job_id}")
resp.raise_for_status()

with open("model.gcode", "wb") as fh:
    fh.write(resp.content)
```

The async pattern prevents HTTP timeouts on large models and allows you to implement progress reporting.

From a browser-based app, use the async pattern (ensure `CORS_ALLOW_ORIGINS` includes the site's origin):

```javascript
async function sliceModelAsync(file, profileId, settings = {}) {
  const form = new FormData();
  form.append("model", file, file.name);
  form.append("profile_id", profileId);
  
  for (const [key, value] of Object.entries(settings)) {
    form.append(key, value);
  }
  
  // Start the job
  const startResp = await fetch("https://<host>/slice/start", {
    method: "POST",
    body: form,
  });
  
  if (!startResp.ok) throw new Error(`Failed to start job: ${startResp.status}`);
  
  const job = await startResp.json();
  const jobId = job.job_id;
  
  // Poll for completion
  while (true) {
    const statusResp = await fetch(`https://<host>/slice/status/${jobId}`);
    if (!statusResp.ok) throw new Error(`Failed to get status: ${statusResp.status}`);
    
    const status = await statusResp.json();
    
    if (status.status === "completed") {
      break;
    } else if (status.status === "failed") {
      throw new Error(`Job failed: ${status.error_message}`);
    }
    
    // You can emit progress events here for UI updates
    if (status.progress) {
      console.log(`Progress: ${status.progress}%`);
    }
    
    await new Promise(resolve => setTimeout(resolve, 2000));
  }
  
  // Download the result
  const resultResp = await fetch(`https://<host>/slice/result/${jobId}`);
  if (!resultResp.ok) throw new Error(`Failed to get result: ${resultResp.status}`);
  
  return await resultResp.blob();
}
```

#### Stability note

- CuraEngine 5.6.0 is significantly more robust with complex meshes than the 4.13.x Ubuntu package, but we still default to a single slicing thread (`CURA_THREADS=1`) for predictability.
- The safe retry path may ignore user-supplied overrides to guarantee valid geometry and temperature inputs for CuraEngine.

## License & Acknowledgements

MIT

This project uses the following open-source software:

- **[CuraEngine](https://github.com/Ultimaker/CuraEngine)** by UltiMaker — Licensed under [AGPL-3.0](https://github.com/Ultimaker/CuraEngine/blob/main/LICENSE). CuraEngine is extracted from the official UltiMaker Cura 5.6.0 AppImage at build time.
- **[Cura Resources](https://github.com/Ultimaker/Cura)** (printer definitions, quality profiles) by UltiMaker — Licensed under [LGPL-3.0](https://github.com/Ultimaker/Cura/blob/main/LICENSE).

## Related projects

| Repo | Description |
|------|-------------|
| [clarvis-ai](https://github.com/makermate/clarvis-ai) | One-command distro — bundles everything into a single Docker Compose stack |
| [claw3d](https://github.com/makermate/claw3d) | Python CLI — AI generation, slicing commands, printer control |
| [claw3d-skill](https://github.com/makermate/claw3d-skill) | AI agent instructions for the OpenClaw 3D printing workflow |

---

<p align="center">
  <a href="https://clarv.is">
    <img src="assets/clarvis_logo.png" alt="Clarvis" width="140">
  </a>
</p>

<p align="center">
  For a ready-to-use, anything-to-3D-print experience, check out <a href="https://clarv.is">clarv.is</a>
</p>
