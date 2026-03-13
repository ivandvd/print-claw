# Print-Claw

Self-hosted 3D printing assistant. Talk to it over Telegram, Discord, or the web UI — it generates 3D models from text/images, searches Thingiverse, slices with CuraEngine, and sends G-code to your printer.

Runs on [OpenClaw](https://github.com/openclaw/openclaw) as the agent platform.

## What it does

- **Text/image to 3D** — Describe what you want or send a sketch, get a printable model back (via FAL.ai)
- **Model search** — Search Thingiverse from chat, download STLs directly
- **Slicing** — CuraEngine 5.6 running as a local API, handles STL/GLB/USDZ
- **Printer control** — Send jobs to Moonraker (Klipper) printers, monitor status
- **Modular** — Enable only the parts you need

## Requirements

- Docker + Docker Compose V2
- A Google API key (free tier works) — powers the agent brain (Gemini 2.5 Flash)
- Optional: FAL.ai key for AI model generation, Thingiverse token for search

## Setup

```bash
git clone <your-repo-url>
cd print-claw
./setup.sh
```

The setup script builds the Docker images, walks you through provider selection and API keys, then starts everything.

After setup, open the Control UI at `http://localhost:18789` or connect a Telegram/Discord bot.

## Project structure

```
print-claw/
├── claw3d/                    # Python CLI — AI generation, slicing, printer control
│   ├── src/claw3d/
│   │   ├── commands/          # CLI commands (slice, print, search, preview, etc.)
│   │   ├── ai_providers/      # FAL.ai, Replicate (pluggable)
│   │   ├── backends/          # Moonraker, PrusaLink (pluggable)
│   │   └── directory/         # Thingiverse (pluggable)
│   └── scripts/
├── claw3d-skill/              # AI agent instructions
│   └── src/                   # Markdown modules (intent routing, workflows)
├── curaengine-slicer-api/     # FastAPI service wrapping CuraEngine
│   └── src/curaengine_api/
├── docker-compose.yml
├── Dockerfile
├── setup.sh
└── env.example
```

## Configuration

Copy `env.example` to `.env` and fill in your keys. The setup script does this for you, but you can also edit it manually.

Key variables:

| Variable | Required | Description |
|---|---|---|
| `GOOGLE_API_KEY` | Yes | Gemini 2.5 Flash — agent reasoning + image analysis |
| `FAL_API_KEY` | For AI generation | Text/image to 3D model |
| `THINGIVERSE_ACCESS_TOKEN` | For search | Search existing 3D models |
| `CLAW3D_PRINTER` | For printing | Printer address, e.g. `192.168.1.100:7125` |

## Demos

### Sketch to 3D model
Send a photo of a hand-drawn sketch, get a printable 3D model back.

![Sketch to 3D](assets/demos/sketch_to_3d.gif)

### Modify a 3D model
Edit an existing model — resize, reshape, adjust for your use case.

![Modify 3D](assets/demos/modify_3d.gif)

### Multiply, slice, and print
Scale a model, duplicate it across the buildplate, slice, and send to your printer in one go.

![Multiply slice print](assets/demos/multiply_slice_print.gif)

### Create a printer profile
Set up a new printer directly from chat.

![Create printer profile](assets/demos/create_printer_profile.gif)

## Usage

Send a photo of a sketch and ask it to turn it into a 3D model. Send an STL and tell it to scale to 60mm, multiply 3x on the buildplate, slice, and print. Ask it to find something on Thingiverse and print it directly. It figures out the steps on its own — generation, slicing, printer control — you just tell it what you want in plain language.

## Adding a printer

From chat or CLI:

```
claw3d printer add --backend moonraker --host 192.168.1.100:7125
```

## License

MIT — see [LICENSE](LICENSE) for details.
