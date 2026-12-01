# Changelog

All notable changes to this project will be documented in this file.

## [Unreleased] - 2026-11-30
### Changed
- Optimized **Join Clips tab** in `app.py` (commit `fa4aa5c`):
  - Default mode now uses pure lossless stream copy (`-c copy`) without `-movflags +faststart`, eliminating the slow second-pass multi-GB file rewrite.
  - Container-aware stream mapping: `.mp4` outputs use `-map 0:v:0 -map 0:a? -sn -dn` so `.mkv` inputs with subtitles/attachments stream-copy cleanly; `.mkv` and other containers use `-map 0 -c copy`.
  - `_concat_auto_output()` now preserves the first clip's file extension (`_joined<ext>`) instead of forcing `.mp4`.
  - Parallelized clip duration probing via `ThreadPoolExecutor` (up to 8 workers).
  - Updated checkbox label to `"Force re-encode  (only if clips have different codecs/resolutions)"` with `"Default: Instant lossless copy (original quality)"`.
  - When **Force re-encode** is checked, prefers GPU NVENC (`h264_nvenc` / `hevc_nvenc`) with fast CPU fallback (`libx264 -preset veryfast`) instead of `libx265 -preset medium`.
  - Rebuilt `dist/Media Tools.exe` and pushed to `origin/main`.

### Added
- Added **MP4 to MP3 tab** to `app.py`: extract audio from video files as MP3 using FFmpeg (`ffmpeg -y -threads 0 -i <input> -vn -c:a libmp3lame <quality_args> <output>`).
  - **Single File** mode: browse input video with auto-filled `<stem>.mp3` output path.
  - **Batch Folder** mode: converts all video files matching `VIDEO_EXTS` into an `mp3/` subfolder, skipping already-converted files and writing `.part.mp3` atomically before renaming.
  - Audio quality selector: `128k`, `192k` (default), `256k`, `320k`, or `VBR Best (~245k)` (`-q:a 0`).
  - All file dialogs default to `("All files", "*.*")` as the first option.
  - Follows existing patterns: `TaskContext`, threaded workers (`_mp3_single_worker`, `_mp3_batch_worker`), `_ui()` for thread-safe updates, and shared `_run_ffmpeg` with progress bar and cancel support.
  - Rebuilt `dist/Media Tools.exe` via `pyinstaller --noconfirm "Media Tools.spec"`.
  - Git commit: `04a37be`.
- Added **Join Clips tab** to `app.py`: concatenate 2+ video clips into a single file using FFmpeg's concat demuxer (`ffmpeg -f concat -safe 0 -i list.txt -c copy output.mp4`).
  - Scrollable file list with click-to-select highlight.
  - Add / Remove / Move Up / Move Down / Clear All buttons for clip ordering.
  - **Stream copy** mode (default) for fast lossless joining of same-format clips.
  - **Re-encode** checkbox for mixed codecs/resolutions — uses libx265 CRF 23 (libx264 fallback).
  - Real-time progress bar and cancel support.
  - Follows existing patterns: `TaskContext`, threaded worker, `_ui()` for thread-safe updates.
  - All file dialogs default to "All files" as the first option.
  - Git commit: `a23662f`.

## [Unreleased] - 2026-11-05
### Added
- Added **Task Queue tab** to `app.py`: enqueue multiple compress/merge jobs and process them sequentially with per-job status tracking (`QueueJob` dataclass), dedicated progress bar, start/cancel/clear controls, and independent threading from the direct tabs.
- Added `app.py`: GUI application (customtkinter) with Compress Video, Merge Audio+Video, and Task Queue tabs.
- Compress Video tab supports 3 modes (Reduce by %, Target size GB, CRF), preset selection, real-time progress bar with ETA, and cancel button.
- Compress Video tab: Added **Batch Folder** mode — select a folder to auto-compress all `.mp4` files into `out/` subfolder, using NVENC GPU when available, with per-file progress, skip-existing, and `failed.txt` logging (wraps `batch.py` logic).
- Merge Audio+Video tab supports file browsing, shortest-stream checkbox, and bitrate selector.
- **Concurrent tasks**: Compress and Merge can now run simultaneously with independent cancel buttons (per-tab `TaskContext` instead of global busy lock).
- Shared scrollable log area, dark mode theme, threaded FFmpeg execution, and `subprocess.CREATE_NO_WINDOW` for clean Windows UX.
- Auto-fills output filename when selecting input file.
- Added `Media Tools.bat` launcher for double-click startup.
- Added standalone executable build (`dist/Media Tools.exe`) with embedded CustomTkinter blue logo (`app_icon.ico`).
- Added `Media Tools.spec` with optimized exclusion list and icon embedding.
- New dependency: `customtkinter`.

## [Unreleased] - 2026-10-27
### Added
- Added comprehensive root `README.md` documenting `Compress/` and `Merge/` utilities.
- Synthesized instructions from `Notes.txt` files into root documentation.
- Connected repository to GitHub remote `https://github.com/sejeeswarank/Tools.git`.
- Established persistent project documentation architecture.
