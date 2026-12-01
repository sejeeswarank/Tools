# Architecture

## Directory Structure
```
Tools/
├── Compress/
│   ├── batch.py             # NVIDIA NVENC batch processor
│   ├── compress_video.py    # Multi-mode single file compressor with live progress
│   └── Notes.txt            # Quick instruction notes
├── Merge/
│   ├── merger.py            # Stream multiplexer (video copy + AAC audio)
│   └── Notes.txt            # Quick instruction notes
├── app.py                   # GUI application (customtkinter) wrapping Compress & Merge tools
├── Media Tools.bat          # Launcher batch file for the GUI
├── README.md                # Project documentation & usage instructions
└── docs/                    # Persistent documentation
```

## Subsystem Architecture
- **FFmpeg Detection**: Scripts employ `shutil.which("ffmpeg")` to inspect system PATH, falling back dynamically to `imageio_ffmpeg.get_ffmpeg_exe()`.
- **Progress Reporting**: `compress_video.py` streams `-progress pipe:1` from FFmpeg stdout to calculate microsecond completion, rendering dynamic ASCII progress bars and ETA estimates.
- **Batch Resiliency**: `batch.py` writes output to a staging `.part.mp4` file and atomically renames it upon successful encoding, writing failures to `failed.txt`.
- **GUI Subsystem** (`app.py`):
  - Built with `customtkinter` for a modern dark-mode Windows interface.
  - **Compress Video tab**: Browse input/output files, 3 compression modes (Reduce by %, Target size GB, CRF), preset selector, real-time progress bar with ETA, cancel button.
  - **Merge Audio+Video tab**: Browse video/audio/output files, shortest-stream checkbox, bitrate selector.
  - **Join Clips tab**: Concatenate 2+ video clips into a single file via FFmpeg concat demuxer.
    - Scrollable file list with click-to-select, Add/Remove/Move Up/Move Down/Clear All controls.
    - Parallel clip duration probing via `ThreadPoolExecutor` (up to 8 workers) and auto-output preserving the first clip's extension (`_joined<ext>`).
    - **Stream copy mode** (default): Pure lossless `-c copy` without `-movflags +faststart` (avoids slow second-pass multi-GB rewrites); uses `-map 0:v:0 -map 0:a? -sn -dn` for `.mp4` outputs (cleanly handling `.mkv` inputs with subtitles/attachments) and `-map 0 -c copy` for `.mkv` and other containers.
    - **Force re-encode** checkbox for mixed codecs/resolutions: prefers GPU NVENC (`h264_nvenc` / `hevc_nvenc`) with fast CPU fallback (`libx264 -preset veryfast`).
    - Progress bar and cancel support; follows the same `TaskContext` / threaded worker / `_ui()` pattern.
  - **MP4 to MP3 tab**: Extract audio from video files as MP3 via FFmpeg (`libmp3lame`).
    - **Single File** mode: browse input video with auto-filled `<stem>.mp3` output path (`_mp3_single_worker`).
    - **Batch Folder** mode: converts all video files matching `VIDEO_EXTS` into an `mp3/` subfolder, skipping existing `.mp3` files and staging `.part.mp3` atomically (`_mp3_batch_worker`).
    - Quality selector: `128k`, `192k` (default), `256k`, `320k`, or `VBR Best (~245k)` (`-q:a 0`).
    - Progress bar and cancel support; uses `TaskContext`, `_ui()`, and shared `_run_ffmpeg`.
  - **Task Queue tab**: Enqueue multiple compress or merge jobs and process them sequentially.
    - "+ Add Compress Job" / "+ Add Merge Job" buttons open configuration dialogs.
    - Scrollable job list showing status badges (Pending/Running/Done/Failed/Cancelled), type badges (COMPRESS/MERGE), and description.
    - Pending jobs can be removed with an ✕ button.
    - "▶ Start Queue" processes all pending jobs one at a time; "Cancel" stops the current job and marks remaining as Cancelled; "Clear Done" removes completed/failed/cancelled entries.
    - Own progress bar and status label, independent from the Compress and Merge tabs.
    - Jobs reuse the same FFmpeg logic and `_run_ffmpeg` method as the direct tabs.
    - `QueueJob` dataclass tracks each job's state: id, type, status, description, params, result.
  - Shared scrollable log area for real-time FFmpeg output.
  - FFmpeg execution runs on a background thread (`threading.Thread`) to keep the UI responsive; a cancel button terminates the subprocess.
  - Uses `subprocess.CREATE_NO_WINDOW` flag to suppress console pop-ups on Windows.
  - Auto-fills output filename when selecting an input file.
