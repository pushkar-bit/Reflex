# Project Reflex — Demo Script

Safe dry-run/fixture demonstration covering all core capabilities:

1. **Speed & Continuous Observation (`make observe`):** Show 30 FPS capture into a single latest-frame slot (`slot_dropped_frames` bounded, 0 idle model calls).
2. **Mid-sentence Correction:** Trigger typed/voice instruction `"Open YouTube"` then interrupt with `"Actually open Spotify"` — show immediate local pause (<100 ms), token cancellation, and purged obsolete proposal (`test_mid_sentence_correction_invalidates_obsolete_action_below_100ms`).
3. **Ghost Cursor Overlay (`build/ghost_cursor_helper`):** Pipe `{"command":"update","x":420,"y":280,"width":140,"height":48,"label":"Open backend folder","state":"proposed"}` into `build/ghost_cursor_helper` to display the translucent click-through overlay excluded from capture.
4. **Point-and-Speak:** Record pointer over `backend` folder, move pointer away, resolve `"open this folder"` against utterance-time state; demonstrate ambiguous overlapping items triggering clarification instead of guessing.
5. **Manual Takeover & Task Resumption:** Complete 3 of 5 file renames, simulate manual mouse click, verify immediate yield + approval invalidation, restart SQLite DB, re-observe, and finish files 4–5 without repeating steps 1–3.
6. **Recipe Reuse:** Approve the saved `rename_batch` recipe and execute locally with `0` model calls; demonstrate permission expansion and precondition mismatch pausing safely.
7. **Sequential vs. Concurrent Benchmark (`make benchmark`):** Open `docs/BENCHMARK_REPORT.md` to compare first-action latency, stale actions executed (`0`), idle calls (`0`), and recipe calls (`0`).
8. **Live Dashboard (`make dev`):** Open the printed tokenized loopback URL (`http://127.0.0.1:8765/?token=...`) and inspect Live Session, Tasks, Performance, Timeline, Recipes, and Opt-in Replay Recording.
