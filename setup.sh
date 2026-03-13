#!/usr/bin/env bash
# Clarvis AI — One-command setup for the open-source 3D printing assistant.
#
# Thin orchestrator that:
#   1. Builds Docker images
#   2. Runs OpenClaw's onboarding (gateway, channels, auth — their stuff)
#   3. Runs claw3d's onboarding (capabilities, providers, API keys — our stuff)
#   4. Starts all services
#
# Usage:
#   git clone --recursive https://github.com/makermate/clarvis-ai.git
#   cd clarvis-ai
#   ./setup.sh
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR"

# ── UI helpers ──────────────────────────────────────────────────────
section() { echo ""; echo "▸ $1"; echo ""; }
step()    { echo "  $1"; }
dim()     { echo "  $1"; }
is_interactive() { [[ -t 0 ]]; }

upsert_env() {
  local key="$1" val="$2"
  [[ -z "$key" ]] && return
  [[ ! -f "$ENV_FILE" ]] && touch "$ENV_FILE"
  if grep -q "^${key}=" "$ENV_FILE" 2>/dev/null; then
    grep -v "^${key}=" "$ENV_FILE" > "${ENV_FILE}.tmp" || true
    mv "${ENV_FILE}.tmp" "$ENV_FILE"
  fi
  printf '%s=%s\n' "$key" "$val" >> "$ENV_FILE"
}

ENV_FILE="$SCRIPT_DIR/.env"
CONFIG_DIR="${OPENCLAW_CONFIG_DIR:-$HOME/.clarvis}"

# ── Pre-flight checks ──────────────────────────────────────────────
if ! command -v docker >/dev/null 2>&1; then
  echo "Error: Docker is required. Install it from https://docs.docker.com/get-docker/" >&2
  exit 1
fi

if ! docker compose version >/dev/null 2>&1; then
  echo "Error: Docker Compose V2 is required. Update Docker Desktop or install the compose plugin." >&2
  exit 1
fi

for sub in claw3d claw3d-skill curaengine-slicer-api; do
  if [[ ! -d "$SCRIPT_DIR/$sub" ]] || [[ -z "$(ls -A "$SCRIPT_DIR/$sub" 2>/dev/null)" ]]; then
    echo "Submodule '$sub' is missing or empty." >&2
    echo "Run: git submodule update --init --recursive" >&2
    exit 1
  fi
done

echo ""
echo "╭──────────────────────────────────────────────────────────╮"
echo "│  Clarvis AI — Open-source 3D printing assistant setup    │"
echo "╰──────────────────────────────────────────────────────────╯"

# ── 1. Build Docker images ────────────────────────────────────────
section "Building Docker images"

step "Building clarvis:latest (OpenClaw + claw3d CLI)..."
docker build --progress=plain -t clarvis:latest "$SCRIPT_DIR"

step "Building clarvis:slicer (CuraEngine API)..."
step "(This may take a while on first run — CuraEngine builds under emulation)"
docker build --progress=plain --platform linux/amd64 \
  -f "$SCRIPT_DIR/curaengine-slicer-api/Dockerfile" \
  -t clarvis:slicer \
  "$SCRIPT_DIR/curaengine-slicer-api"

# ── 2. OpenClaw onboarding (gateway, channels, auth) ─────────────
section "OpenClaw Setup"

echo "Running OpenClaw's setup wizard inside the container."
echo "This configures your gateway, messaging channels"
echo "(Telegram, Discord, etc.), and authentication."
echo ""
echo "┌─────────────────────────────────────────────────────────┐"
echo "│  Recommended settings:                                  │"
echo "│                                                         │"
echo "│  • DM policy → select \"open\"                           │"
echo "│    (allows your bot to respond to messages directly)    │"
echo "│                                                         │"
echo "│  • Group policy → select \"open\"                        │"
echo "│    (allows your bot to respond in group chats)          │"
echo "│                                                         │"
echo "│  If unsure about other options, keep the defaults.      │"
echo "│  Clarvis will adjust remaining settings automatically.  │"
echo "└─────────────────────────────────────────────────────────┘"
echo ""

if is_interactive; then
  docker compose run --rm -it \
    gateway \
    node dist/index.js config
else
  echo "  Non-interactive mode — skipping OpenClaw wizard."
  echo "  Run later: docker compose run --rm -it gateway node dist/index.js config"
fi

# ── 3. claw3d onboarding (capabilities, providers, API keys) ─────
# Runs the interactive Node.js setup inside the Docker container,
# using @clack/prompts for the same UI style as the OpenClaw wizard.
# Outputs JSON to a temp file, which we read below.

CLAW3D_JSON="/tmp/claw3d-setup-$$.json"
trap 'rm -f "$CLAW3D_JSON"' EXIT

if is_interactive; then
  docker compose run --rm -it \
    -v "$SCRIPT_DIR/scripts/setup-claw3d.cjs:/app/setup-claw3d.cjs:ro" \
    -v "$(dirname "$CLAW3D_JSON"):$(dirname "$CLAW3D_JSON")" \
    gateway \
    node /app/setup-claw3d.cjs "$CLAW3D_JSON"
else
  echo "  Non-interactive mode — skipping claw3d wizard."
  echo "  Run later: docker compose run --rm -it gateway node /tmp/setup-claw3d.cjs /tmp/out.json"
  # Write defaults
  cat > "$CLAW3D_JSON" <<'DEFAULTS'
{
  "capabilities": ["ai-forger", "directory", "printing"],
  "aiProvider": "fal",
  "slicerMode": "local",
  "printerBackend": "moonraker",
  "directoryProvider": "thingiverse",
  "networkAccess": "localhost",
  "startNow": true,
  "keys": {}
}
DEFAULTS
fi

# ── Apply claw3d configuration from JSON ──────────────────────────
echo ""

# Read JSON values using Python (available on macOS + most Linux)
read_json() {
  python3 -c "import json,sys; d=json.load(open('$CLAW3D_JSON')); print(d$1)" 2>/dev/null || echo ""
}
read_json_key() {
  python3 -c "import json,sys; d=json.load(open('$CLAW3D_JSON')); print(d.get('keys',{}).get('$1',''))" 2>/dev/null || echo ""
}

AI_PROVIDER=$(read_json "['aiProvider']")
DIRECTORY_PROVIDER=$(read_json "['directoryProvider']")
NETWORK_ACCESS=$(read_json "['networkAccess']")
START_NOW=$(read_json "['startNow']")
CLAW3D_MODULES=$(python3 -c "
import json
d=json.load(open('$CLAW3D_JSON'))
caps=d.get('capabilities',[])
mods=[]
if 'ai-forger' in caps: mods.append('ai-forger')
if 'directory' in caps: mods.append('directory')
if 'printing' in caps: mods.extend(['slicing','printing'])
print(','.join(mods))
" 2>/dev/null || echo "ai-forger,directory,slicing,printing")

GOOGLE_API_KEY=$(read_json_key "GOOGLE_API_KEY")
FAL_API_KEY=$(read_json_key "FAL_API_KEY")
REPLICATE_API_TOKEN=$(read_json_key "REPLICATE_API_TOKEN")
THINGIVERSE_ACCESS_TOKEN=$(read_json_key "THINGIVERSE_ACCESS_TOKEN")

# Write .env
upsert_env "OPENCLAW_IMAGE" "clarvis:latest"
upsert_env "OPENCLAW_GATEWAY_BIND" "lan"
upsert_env "CLAW3D_PROVIDER" "$AI_PROVIDER"
upsert_env "CLAW3D_DIRECTORY_PROVIDERS" "$DIRECTORY_PROVIDER"
[[ -n "$GOOGLE_API_KEY" ]]           && upsert_env "GOOGLE_API_KEY" "$GOOGLE_API_KEY"
[[ -n "$FAL_API_KEY" ]]              && upsert_env "FAL_API_KEY" "$FAL_API_KEY"
[[ -n "$REPLICATE_API_TOKEN" ]]      && upsert_env "REPLICATE_API_TOKEN" "$REPLICATE_API_TOKEN"
[[ -n "$THINGIVERSE_ACCESS_TOKEN" ]] && upsert_env "THINGIVERSE_ACCESS_TOKEN" "$THINGIVERSE_ACCESS_TOKEN"

# Network access
if [[ "$NETWORK_ACCESS" == "lan" ]]; then
  upsert_env "OPENCLAW_GATEWAY_PORT" "18789"
else
  upsert_env "OPENCLAW_GATEWAY_PORT" "127.0.0.1:18789"
fi

echo "  Applying configuration... done"

# ── Build skill ──────────────────────────────────────────────────
mkdir -p "$CONFIG_DIR/workspace/skills"

CLAW3D_SKILL_DIR="$SCRIPT_DIR/claw3d-skill"
if [[ -f "$CLAW3D_SKILL_DIR/scripts/build-skill.sh" ]]; then
  export CLAW3D_MODULES
  (cd "$CLAW3D_SKILL_DIR" && ./scripts/build-skill.sh) > /dev/null 2>&1
fi

rm -rf "$CONFIG_DIR/workspace/skills/claw3d"
cp -r "$CLAW3D_SKILL_DIR" "$CONFIG_DIR/workspace/skills/claw3d"
echo "  Building skill... done (modules: $CLAW3D_MODULES)"

# ── Configure openclaw.json ──────────────────────────────────────
source "$SCRIPT_DIR/claw3d/scripts/setup-clarvis-config.sh" > /dev/null 2>&1
echo "  Configuring agent model... done"

# ── Start services ────────────────────────────────────────────
if [[ "$START_NOW" == "True" || "$START_NOW" == "true" ]]; then
  echo "  Starting services..."
  docker compose up -d

  # Read gateway token from config for the Control UI URL
  GW_TOKEN=""
  if command -v python3 >/dev/null 2>&1 && [[ -f "$CONFIG_DIR/openclaw.json" ]]; then
    GW_TOKEN=$(python3 -c "
import json, sys
try:
    with open('$CONFIG_DIR/openclaw.json') as f:
        print(json.load(f).get('gateway',{}).get('auth',{}).get('token',''))
except: pass
" 2>/dev/null)
  fi

  echo ""
  echo "╭──────────────────────────────────────────────────────────╮"
  echo "│  Clarvis AI is running!                                  │"
  echo "│                                                          │"
  if [[ -n "$GW_TOKEN" ]]; then
  echo "│  Control UI:                                             │"
  echo "│  http://127.0.0.1:18789/?token=$GW_TOKEN"
  else
  echo "│  Control UI:  http://127.0.0.1:18789                     │"
  fi
  echo "│                                                          │"
  echo "│  Logs:        docker compose logs -f gateway             │"
  echo "│  Stop:        docker compose down                        │"
  echo "╰──────────────────────────────────────────────────────────╯"
else
  echo ""
  echo "  To start later: docker compose up -d"
fi
echo ""
