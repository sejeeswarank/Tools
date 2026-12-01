# FEAT-003: Join Clips Tab

- **Feature ID**: FEAT-003
- **Date**: 2026-11-30
- **Git Commit**: `a23662f` (initial), `fa4aa5c` (speed & stream-copy optimization)
- **Status**: IMPLEMENTED

## Purpose

Allow users to concatenate two or more video clips into a single output file directly from the GUI, complementing the existing Compress and Merge tabs.

## Implementation Details

### Core Mechanism
- Uses FFmpeg **concat demuxer**: `ffmpeg -f concat -safe 0 -i list.txt ...`
- A temporary file list is generated at runtime and passed to FFmpeg.
- **Parallel duration probing**: `_concat_worker` probes input clip durations concurrently via `ThreadPoolExecutor` (up to 8 workers) to compute total duration for progress tracking.
- **Extension preservation**: `_concat_auto_output()` preserves the first clip's extension (`_joined<ext>`) instead of forcing `.mp4`.

### UI Components
- **Scrollable file list** with click-to-select highlight for intuitive clip ordering.
- **Add**: Opens file dialog (defaults to "All files" first) to add clips.
- **Remove**: Removes selected clip from list.
- **Move Up / Move Down**: Reorder selected clip.
- **Clear All**: Removes all clips from the list.
- **Force re-encode checkbox**: Labeled `"Force re-encode  (only if clips have different codecs/resolutions)"` alongside `"Default: Instant lossless copy (original quality)"`.
- **Progress bar**: Real-time progress tracking.
- **Cancel button**: Terminates the FFmpeg subprocess.

### Processing Modes
1. **Stream copy** (default): Pure lossless `-c copy` without `-movflags +faststart` (eliminates the slow second-pass multi-GB file rewrite).
   - **`.mp4` output**: Uses `-map 0:v:0 -map 0:a? -sn -dn` so `.mkv` inputs with subtitles or attachments stream-copy cleanly without failing.
   - **`.mkv` and other containers**: Uses `-map 0 -c copy`.
2. **Force re-encode**: For mixed codecs/resolutions. Prefers GPU NVENC (`h264_nvenc` / `hevc_nvenc`) with a fast CPU fallback (`libx264 -preset veryfast`) instead of slow `libx265 -preset medium`.

### Architecture Patterns
- Follows existing `TaskContext` pattern for cancellation support.
- Threaded FFmpeg worker (`_concat_worker`) keeps the UI responsive.
- Uses `_ui()` helper for thread-safe GUI updates.
- File dialogs configured with "All files" as the first filter option.

## Files Changed
- `app.py` — added Join Clips tab (`a23662f`) and optimized stream-copy/re-encode pipeline (`fa4aa5c`)
- `dist/Media Tools.exe` — rebuilt standalone executable and pushed `fa4aa5c` to `origin/main`

## Dependencies
- FFmpeg (existing requirement)
- customtkinter (existing requirement)

## Known Limitations
- Stream copy mode requires all input clips to have matching codecs and container formats for a correct join.
- Re-encode mode re-encodes the entire output, which is slower but handles heterogeneous inputs.

## Related Records
- Parent feature: [FEAT-002 — GUI Application](file:///p:/Tools/docs/implemented/2026-11-05-gui-app.md)
