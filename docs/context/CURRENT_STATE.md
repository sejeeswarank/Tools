# Current State

## Verified State
- **Repository Setup**: Initialized and connected to remote `https://github.com/sejeeswarank/Tools.git` on branch `main`.
- **Core Modules**:
  1. `Compress/compress_video.py`: Functional CLI supporting 3 compression modes (percentage reduction, two-pass target size, CRF constant quality).
  2. `Compress/batch.py`: Hardware-accelerated batch video processing with resume capability and error logging.
  3. `Merge/merger.py`: Functional audio/video merger copying video streams losslessly and encoding audio to AAC with optional `--shortest` flag.
  4. `README.md`: Comprehensive documentation incorporating instructions from `Notes.txt`.
  5. `app.py` (~1398 lines): GUI application (customtkinter) with three tabs — **Compress Video** (single + batch), **Merge Audio+Video**, and **Task Queue** — featuring real-time progress, independent per-tab cancel support, concurrent task execution, dark mode, and threaded FFmpeg execution. The Task Queue tab lets users enqueue multiple compress/merge jobs and process them sequentially.
  6. `Media Tools.bat`: Launcher batch file for the GUI application.
  7. `dist/Media Tools.exe`: Standalone 13.8 MB executable bundled with PyInstaller, embedded with the blue application logo icon (`app_icon.ico`).
