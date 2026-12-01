# Current State

## Verified State
- **Repository Setup**: Initialized and connected to remote `https://github.com/sejeeswarank/Tools.git` on branch `main`.
- **Core Modules**:
  1. `Compress/compress_video.py`: Functional CLI supporting 3 compression modes (percentage reduction, two-pass target size, CRF constant quality).
  2. `Compress/batch.py`: Hardware-accelerated batch video processing with resume capability and error logging.
  3. `Merge/merger.py`: Functional audio/video merger copying video streams losslessly and encoding audio to AAC with optional `--shortest` flag.
  4. `README.md`: Comprehensive documentation incorporating instructions from `Notes.txt`.
  5. `app.py` (~1815 lines): GUI application (customtkinter) with five tabs — **Compress Video** (single + batch), **Merge Audio+Video**, **Join Clips**, **MP4 to MP3** (single + batch), and **Task Queue** — featuring real-time progress, independent per-tab cancel support, concurrent task execution, dark mode, and threaded FFmpeg execution. The Task Queue tab lets users enqueue multiple compress/merge jobs and process them sequentially. The **Join Clips** tab concatenates 2+ video clips into a single file using FFmpeg's concat demuxer, with a scrollable file list (click-to-select), Add/Remove/Move Up/Down/Clear All controls, parallel clip duration probing (`ThreadPoolExecutor`, up to 8 workers), first-clip extension preservation (`_joined<ext>`), instant lossless stream copy by default (container-aware mapping without `-movflags +faststart`), optional **Force re-encode** (GPU NVENC `h264_nvenc`/`hevc_nvenc` preferred, `libx264 -preset veryfast` CPU fallback) for mixed codecs/resolutions, progress bar, and cancel support. The **MP4 to MP3** tab extracts audio from video files as MP3 via `libmp3lame` in Single File mode (auto-filled `<stem>.mp3` output) or Batch Folder mode (converts all `VIDEO_EXTS` files into an `mp3/` subfolder, skipping existing files and writing `.part.mp3` atomically), with quality options (`128k`, `192k` default, `256k`, `320k`, `VBR Best (~245k)`), progress bar, and cancel support.
  6. `Media Tools.bat`: Launcher batch file for the GUI application.
  7. `dist/Media Tools.exe`: Standalone 13.8 MB executable bundled with PyInstaller, embedded with the blue application logo icon (`app_icon.ico`).
