# Project Reflex — macOS Setup, Permissions & Troubleshooting Guide

## 1. Prerequisites
- macOS (Apple Silicon `arm64` verified on macOS 27.2.1; Python `3.9.6+`)
- Node.js `v20+` and `npm` (for `dashboard/`)
- Xcode Command Line Tools (`swiftc` for compiling the native ghost cursor overlay)

## 2. Install Dependencies
Core runtime, contracts, state machine, SQLite checkpoints, recipes, replay, loopback WebSocket server, and benchmarks run with **zero required third-party Python packages**.

Optional real-hardware / API extras:
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -e ".[config,perception,voice,inference,execution,dev]"
```

Dashboard frontend:
```bash
cd dashboard && npm install && npm run build
```

Native macOS ghost cursor overlay:
```bash
make build-overlay   # Outputs build/ghost_cursor_helper
```

## 3. Environment Variables & API Keys
```bash
cp .env.example .env
# Edit .env locally (never commit it) and set:
# GEMINI_API_KEY=your-key-here
# REFLEX_MODEL_PROVIDER=gemini
# REFLEX_MODEL_ID=gemini-2.5-flash
#
# Optional: Anthropic is also supported as an alternative provider:
# REFLEX_MODEL_PROVIDER=anthropic
# ANTHROPIC_API_KEY=your-key-here
```

## 4. Local Speech Model Setup (Vosk)
1. Download a small English Vosk model (e.g., `vosk-model-small-en-us-0.15`) from the official Vosk models page.
2. Extract it under `models/` (already ignored by `.gitignore`).
3. Set `REFLEX_STT_PROVIDER=vosk` and `REFLEX_VOSK_MODEL_PATH=models/vosk-model-small-en-us-0.15`.

## 5. Required macOS Permissions (For Real Desktop Mode Only)
Enable in **System Settings → Privacy & Security**:
1. **Screen Recording** — required for `MSSScreenSource` live capture (`--backend mss`).
2. **Microphone** — required for `SoundDeviceChunkReader` live voice capture.
3. **Accessibility** — required for `PyAutoGUIBackend(allow_live=True)` desktop input and Accessibility UI element inspection.

> **Safe Default:** Automated tests and `make dev` always start in `dry_run` / `observe_only` mode. Real desktop input requires explicit `allow_live=True` and `dry_run: false`.

## 6. Launch & Verification Commands
```bash
make test         # Run full automated test suite (72 tests)
make observe      # Run concurrent 30 FPS observation-only runtime
make benchmark    # Generate sequential vs concurrent CSV/JSON/Markdown report
make dev          # Build dashboard & start secured loopback server (127.0.0.1:8765)
```

## 7. Troubleshooting
- **`401 Unauthorized` on dashboard:** Open the exact URL printed by `make dev` including `?token=...`.
- **`403 Forbidden` on WebSocket:** Verify you're connecting from `http://127.0.0.1:8765`, `http://localhost:8765`, or `http://localhost:5173`.
- **Capture permission denied:** Grant Screen Recording permission to your terminal/IDE and restart it.
- **No microphone devices listed:** Install optional `sounddevice` (`pip install -e .[voice]`) and check Microphone permission.
- **Corrupt SQLite file:** `ReflexDatabase` automatically backs up corrupt files to `*.corrupt.<timestamp>` and re-initializes cleanly.
