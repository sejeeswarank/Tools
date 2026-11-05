# Technical Notes

## NVENC vs Software Encoding
- `Compress/batch.py` leverages `hevc_nvenc` for high-throughput encoding on systems with compatible NVIDIA GPUs.
- `Compress/compress_video.py` detects available encoders at runtime via `ffmpeg -hide_banner -encoders`. If `libx265` is present, it adds `-tag:v hvc1` for Apple/QuickTime compatibility; otherwise, it falls back to `libx264`.

## Progress Tracking
- FFmpeg's `-progress pipe:1` outputs key-value pairs per frame/interval. Reading `out_time_us` or `out_time_ms` allows accurate percentage calculation against total video duration probed from container metadata.

## GUI Threading Model
- `app.py` runs FFmpeg as a `subprocess.Popen` on a dedicated `threading.Thread` to prevent the UI from freezing during encoding.
- Progress updates are read from the FFmpeg subprocess stdout on the worker thread and forwarded to the customtkinter widgets via thread-safe mechanisms.
- The cancel button stores a reference to the running `Popen` object and calls `terminate()` / `kill()` to abort the operation.

## Task Queue Threading Model
- The Task Queue tab runs independently from the Compress and Merge tabs — users can enqueue jobs while a direct compress or merge operation is in progress.
- Queue processing is sequential: jobs are executed one at a time on a dedicated background thread with its own `TaskContext`, separate from the per-tab task contexts.
- Each queued job invokes the same `_run_ffmpeg` method used by the direct tabs, ensuring identical FFmpeg command construction and progress parsing.
- The `QueueJob` dataclass holds per-job state (id, type, status, description, params, result), enabling the UI to reflect real-time status transitions (Pending → Running → Done/Failed/Cancelled).
- Cancelling the queue terminates the currently running FFmpeg subprocess and marks all remaining pending jobs as Cancelled.

## CREATE_NO_WINDOW Flag
- On Windows, `subprocess.CREATE_NO_WINDOW` (value `0x08000000`) is passed as a `creationflags` argument to `Popen`. This prevents FFmpeg from spawning a visible console window alongside the GUI, keeping the user experience clean.

## customtkinter Choice
- `customtkinter` was chosen over Tkinter's default widgets for its modern flat/dark-mode styling out of the box, eliminating the need for custom theming or third-party theme packs.
- It is a pure-Python package (`pip install customtkinter`) with no compiled extensions, making installation trivial on Windows.
