#!/usr/bin/env node
// claw3d interactive setup — runs inside the Docker container.
// Uses @clack/prompts (bundled with OpenClaw) for the same TUI style.
//
// Outputs JSON to a file (path from argv[2]) with the user's choices.
// The calling bash script reads the JSON and applies configuration.

const p = require('@clack/prompts');
const { writeFileSync } = require('fs');

const outputPath = process.argv[2];
if (!outputPath) {
  console.error('Usage: setup-claw3d.js <output-json-path>');
  process.exit(1);
}

function bail(msg) {
  p.cancel(msg || 'Setup cancelled.');
  process.exit(0);
}

async function main() {
  // ── Intro ──────────────────────────────────────────────────────
  p.intro('🖨️  claw3d — 3D printing capabilities');

  // ── Capabilities ───────────────────────────────────────────────
  const capChoice = await p.select({
    message: 'Which capabilities do you want?',
    options: [
      { value: 'all',        label: 'All — Full workflow',  hint: 'AI, search, slice, print' },
      { value: 'ai-forger',  label: 'AI model creation',    hint: 'Convert images/text to 3D (FAL)' },
      { value: 'printing',   label: 'Slice & print',        hint: 'Slice models, control printers (Moonraker)' },
      { value: 'directory',  label: 'Model search',         hint: 'Search Thingiverse for 3D models' },
    ],
  });
  if (p.isCancel(capChoice)) bail();

  const capabilities = capChoice === 'all'
    ? ['ai-forger', 'directory', 'printing']
    : [capChoice];

  const wantAi        = capabilities.includes('ai-forger');
  const wantDirectory = capabilities.includes('directory');
  const wantPrinting  = capabilities.includes('printing');

  p.log.success(`Selected: ${capabilities.join(', ')}`);

  // ── AI Provider ──────────────────────────────────────────────
  let aiProvider = 'fal';
  if (wantAi) {
    aiProvider = await p.select({
      message: 'AI provider for model creation (image/text → 3D)',
      options: [
        { value: 'fal',       label: 'FAL.ai',     hint: 'recommended — requires API key from fal.ai/dashboard' },
        { value: 'replicate', label: 'Replicate',   hint: 'coming soon' },
        { value: 'local',     label: 'Local',       hint: 'coming soon' },
      ],
    });
    if (p.isCancel(aiProvider)) bail();
    if (aiProvider === 'local' || aiProvider === 'replicate') {
      p.log.warn(`${aiProvider} is coming soon — using FAL for now.`);
      aiProvider = 'fal';
    }
  }

  // ── Slicer ───────────────────────────────────────────────────
  let slicerMode = 'local';
  if (wantPrinting) {
    slicerMode = await p.select({
      message: 'How do you want to slice 3D models?',
      options: [
        { value: 'local', label: 'Local slicer (in container)', hint: 'CuraEngine — recommended' },
        { value: 'cloud', label: 'Cloud slicer',                hint: 'coming soon' },
      ],
    });
    if (p.isCancel(slicerMode)) bail();
    if (slicerMode === 'cloud') {
      p.log.warn('Cloud slicer coming soon — using local for now.');
      slicerMode = 'local';
    }
  }

  // ── Printer backend ──────────────────────────────────────────
  let printerBackend = 'moonraker';
  if (wantPrinting) {
    printerBackend = await p.select({
      message: 'Printer control protocol',
      options: [
        { value: 'moonraker', label: 'Moonraker', hint: 'Klipper / Fluidd / Mainsail' },
        { value: 'prusalink', label: 'PrusaLink', hint: 'coming soon' },
      ],
    });
    if (p.isCancel(printerBackend)) bail();
    if (printerBackend === 'prusalink') {
      p.log.warn('PrusaLink coming soon — using Moonraker for now.');
      printerBackend = 'moonraker';
    }
  }

  // ── Directory provider ───────────────────────────────────────
  let directoryProvider = 'thingiverse';
  if (wantDirectory) {
    directoryProvider = await p.select({
      message: '3D model search provider',
      options: [
        { value: 'thingiverse', label: 'Thingiverse', hint: 'free App Token — thingiverse.com/apps/create' },
        { value: 'printables',  label: 'Printables, Sketchfab', hint: 'coming soon' },
      ],
    });
    if (p.isCancel(directoryProvider)) bail();
    if (directoryProvider === 'printables') {
      p.log.warn('More libraries coming soon — using Thingiverse for now.');
      directoryProvider = 'thingiverse';
    }
  }

  // ── Agent model ──────────────────────────────────────────────
  p.note(
    'claw3d uses a multimodal AI agent for intent analysis,\n' +
    'image understanding, and video processing.\n\n' +
    'Gemini 2.5 Flash — free tier at aistudio.google.com/apikey',
    'AI Agent (multimodal brain)',
  );

  // ── API Keys ─────────────────────────────────────────────────
  p.note(
    'Enter API keys below, or press Enter to skip and add them to .env later.',
    'API keys for selected providers',
  );

  const googleKey = await p.text({
    message: 'Google API Key (powers the agent brain + image/video analysis)',
    placeholder: 'AIza... (or Enter to skip)',
    defaultValue: '',
  });
  if (p.isCancel(googleKey)) bail();

  let falKey = '';
  if (wantAi && aiProvider === 'fal') {
    falKey = await p.text({
      message: 'FAL API Key (fal.ai/dashboard/keys)',
      placeholder: 'Enter key or Enter to skip',
      defaultValue: '',
    });
    if (p.isCancel(falKey)) bail();
  }

  let replicateToken = '';
  if (wantAi && aiProvider === 'replicate') {
    replicateToken = await p.text({
      message: 'Replicate API Token',
      placeholder: 'Enter token or Enter to skip',
      defaultValue: '',
    });
    if (p.isCancel(replicateToken)) bail();
  }

  let thingiverseToken = '';
  if (wantDirectory && directoryProvider === 'thingiverse') {
    thingiverseToken = await p.text({
      message: 'Thingiverse App Token (thingiverse.com/apps/create)',
      placeholder: 'Enter token or Enter to skip',
      defaultValue: '',
    });
    if (p.isCancel(thingiverseToken)) bail();
  }

  // ── Network access ──────────────────────────────────────────
  const networkAccess = await p.select({
    message: 'Who should be able to open the Control UI (web dashboard)?',
    options: [
      { value: 'localhost', label: 'This computer only (localhost)', hint: 'recommended, most secure' },
      { value: 'lan',       label: 'Any device on my local network (LAN)', hint: 'e.g. phone, other PC' },
    ],
  });
  if (p.isCancel(networkAccess)) bail();

  if (networkAccess === 'lan') {
    p.log.warn('Make sure your router\'s firewall blocks port 18789 from the internet.');
  }

  // ── Start now? ─────────────────────────────────────────────
  const startNow = await p.confirm({
    message: 'Start Print-Claw now?',
    initialValue: true,
  });
  if (p.isCancel(startNow)) bail();

  // ── Summary ──────────────────────────────────────────────────
  const summary = [];
  if (wantAi)        summary.push(`AI=${aiProvider}`);
  if (wantPrinting)  summary.push(`Slicer=${slicerMode}`, `Printer=${printerBackend}`);
  if (wantDirectory) summary.push(`Directory=${directoryProvider}`);

  const keys = [];
  if (googleKey)         keys.push('GOOGLE_API_KEY');
  if (falKey)            keys.push('FAL_API_KEY');
  if (replicateToken)    keys.push('REPLICATE_API_TOKEN');
  if (thingiverseToken)  keys.push('THINGIVERSE_ACCESS_TOKEN');

  p.note(
    `${summary.join(' | ')}\n` +
    `Network: ${networkAccess === 'lan' ? 'LAN (all interfaces)' : 'localhost only'}\n` +
    `Keys configured: ${keys.length ? keys.join(', ') : 'none (add to .env later)'}`,
    'Configuration summary',
  );

  // ── Write output ─────────────────────────────────────────────
  const output = {
    capabilities,
    aiProvider,
    slicerMode,
    printerBackend,
    directoryProvider,
    networkAccess,
    startNow,
    keys: {
      GOOGLE_API_KEY: (googleKey || '').trim(),
      FAL_API_KEY: (falKey || '').trim(),
      REPLICATE_API_TOKEN: (replicateToken || '').trim(),
      THINGIVERSE_ACCESS_TOKEN: (thingiverseToken || '').trim(),
    },
  };

  writeFileSync(outputPath, JSON.stringify(output, null, 2));
  p.outro('claw3d configuration saved.');
}

main().catch(err => {
  console.error(err);
  process.exit(1);
});
