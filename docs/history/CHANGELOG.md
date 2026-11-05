# Changelog

All notable changes to this project will be documented in this file.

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
