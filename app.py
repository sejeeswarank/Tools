"""
Media Tools — Windows GUI Application

A modern GUI wrapper around the compress, batch, and merge CLI tools,
built with customtkinter for a native dark-mode Windows look.

Launch:
    python app.py
    pythonw app.py          (no console window)
"""

import ctypes
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

# ─── Constants ────────────────────────────────────────────────────────────────
AUDIO_KBPS = 128
PRESETS = ["ultrafast", "veryfast", "faster", "fast", "medium", "slow", "slower"]
CRF_RANGE = (18, 35)
APP_TITLE = "Media Tools"
APP_SIZE = "820x680"
VIDEO_EXTS = ("*.mp4", "*.mkv", "*.avi", "*.mov", "*.webm", "*.ts", "*.flv")

# ─── FFmpeg helpers (shared with CLI scripts) ─────────────────────────────────

# Cache encoder list so we only spawn FFmpeg once per session
_ffmpeg_cache: dict = {}


def get_ffmpeg() -> str:
    if "exe" in _ffmpeg_cache:
        return _ffmpeg_cache["exe"]
    exe = shutil.which("ffmpeg")
    if not exe:
        try:
            import imageio_ffmpeg
            exe = imageio_ffmpeg.get_ffmpeg_exe()
        except ImportError:
            exe = ""
    _ffmpeg_cache["exe"] = exe
    return exe


def _get_encoder_list(ffmpeg: str) -> str:
    """Fetch and cache the full encoder list from FFmpeg (one-time cost)."""
    if "encoders" not in _ffmpeg_cache:
        r = subprocess.run(
            [ffmpeg, "-hide_banner", "-encoders"],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
            creationflags=subprocess.CREATE_NO_WINDOW,
        )
        _ffmpeg_cache["encoders"] = r.stdout or ""
    return _ffmpeg_cache["encoders"]


def has_encoder(ffmpeg: str, name: str) -> bool:
    return name in _get_encoder_list(ffmpeg)


def probe_duration(ffmpeg: str, path: str) -> float:
    r = subprocess.run(
        [ffmpeg, "-i", path],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    m = re.search(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr or "")
    if not m:
        return 0.0
    h, mi, s = m.groups()
    return int(h) * 3600 + int(mi) * 60 + float(s)


def fmt_time(seconds: float) -> str:
    seconds = int(max(seconds, 0))
    h, rem = divmod(seconds, 3600)
    m, s = divmod(rem, 60)
    return f"{h:d}:{m:02d}:{s:02d}"


def file_size_str(path: str) -> str:
    size = os.path.getsize(path)
    if size >= 1e9:
        return f"{size / 1e9:.2f} GB"
    return f"{size / 1e6:.1f} MB"


# ─── Theme / styling ─────────────────────────────────────────────────────────
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


# ─── Per-task cancel context ──────────────────────────────────────────────────
class TaskContext:
    """Independent cancel/process state for one running task."""
    def __init__(self):
        self.cancel_event = threading.Event()
        self.proc: subprocess.Popen | None = None

    def cancel(self):
        self.cancel_event.set()
        if self.proc:
            self.proc.kill()

    @property
    def cancelled(self):
        return self.cancel_event.is_set()


# ─── Queue Job model ─────────────────────────────────────────────────────────
@dataclass
class QueueJob:
    """Represents one queued compress or merge job."""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    job_type: str = ""          # "compress" | "merge"
    status: str = "Pending"     # Pending | Running | Done | Failed | Cancelled
    description: str = ""       # Short summary shown in list
    params: dict = field(default_factory=dict)   # all params the worker needs
    result: str = ""            # final status message


# ─── App Window ───────────────────────────────────────────────────────────────
class App(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title(APP_TITLE)
        self.geometry(APP_SIZE)
        self.minsize(750, 600)
        self._set_icon()

        # Per-tab busy flags (independent — allows concurrent tasks)
        self._comp_busy = False
        self._merge_busy = False
        self._queue_busy = False
        self._queue_jobs: list[QueueJob] = []

        # ── Tab view ──────────────────────────────────────────────────────
        self.tabs = ctk.CTkTabview(self, anchor="nw")
        self.tabs.pack(fill="both", expand=True, padx=12, pady=(8, 0))

        self._build_compress_tab()
        self._build_merge_tab()
        self._build_queue_tab()

        # ── Shared log area ───────────────────────────────────────────────
        self.log = ctk.CTkTextbox(self, height=140, font=ctk.CTkFont(family="Consolas", size=12))
        self.log.pack(fill="x", padx=12, pady=(4, 10))
        self.log.configure(state="disabled")

        self._log("Ready.  FFmpeg: " + (get_ffmpeg() or "NOT FOUND"))

    # ── Icon helper ───────────────────────────────────────────────────────
    def _set_icon(self):
        """Set taskbar/title icon on Windows."""
        try:
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MediaTools")
        except Exception:
            pass
        try:
            base_path = getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))
            icon_path = os.path.join(base_path, "app_icon.ico")
            if os.path.exists(icon_path):
                self.iconbitmap(icon_path)
        except Exception:
            pass

    # ── Logging ───────────────────────────────────────────────────────────
    def _log(self, msg: str) -> None:
        self.log.configure(state="normal")
        self.log.insert("end", msg + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def _log_clear(self) -> None:
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    # ══════════════════════════════════════════════════════════════════════
    #  COMPRESS TAB
    # ══════════════════════════════════════════════════════════════════════
    def _build_compress_tab(self):
        tab = self.tabs.add("  Compress Video  ")

        # ── Single / Batch toggle ─────────────────────────────────────────
        toggle_row = ctk.CTkFrame(tab, fg_color="transparent")
        toggle_row.pack(fill="x", pady=(6, 4))
        self.comp_type = ctk.StringVar(value="single")
        ctk.CTkRadioButton(toggle_row, text="Single File", variable=self.comp_type,
                           value="single", command=self._comp_type_changed).pack(side="left", padx=(0, 16))
        ctk.CTkRadioButton(toggle_row, text="Batch Folder (compress all videos)",
                           variable=self.comp_type, value="batch",
                           command=self._comp_type_changed).pack(side="left")

        # ── Single-file frame ─────────────────────────────────────────────
        self.comp_single_frame = ctk.CTkFrame(tab, fg_color="transparent")
        self.comp_single_frame.pack(fill="x")

        row = ctk.CTkFrame(self.comp_single_frame, fg_color="transparent")
        row.pack(fill="x", pady=(4, 4))
        ctk.CTkLabel(row, text="Input Video:", width=100, anchor="w").pack(side="left")
        self.comp_input = ctk.CTkEntry(row, placeholder_text="Select video file…")
        self.comp_input.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_comp_input).pack(side="right")

        row = ctk.CTkFrame(self.comp_single_frame, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text="Output File:", width=100, anchor="w").pack(side="left")
        self.comp_output = ctk.CTkEntry(row, placeholder_text="Save as…")
        self.comp_output.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_comp_output).pack(side="right")

        # ── Batch-folder frame ────────────────────────────────────────────
        self.comp_batch_frame = ctk.CTkFrame(tab, fg_color="transparent")
        # (not packed yet — hidden by default)

        row = ctk.CTkFrame(self.comp_batch_frame, fg_color="transparent")
        row.pack(fill="x", pady=(4, 4))
        ctk.CTkLabel(row, text="Folder:", width=100, anchor="w").pack(side="left")
        self.comp_folder = ctk.CTkEntry(row, placeholder_text="Select folder with videos…")
        self.comp_folder.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_comp_folder).pack(side="right")

        batch_info = ctk.CTkLabel(self.comp_batch_frame,
                                  text="Compresses all .mp4 files → subfolder 'out/'.  "
                                       "Uses NVENC GPU if available, skips already-done files.",
                                  text_color="gray", wraplength=650, justify="left")
        batch_info.pack(anchor="w", pady=(2, 4))

        # ── Mode selection (single-file only) ─────────────────────────────
        self.comp_mode_frame = ctk.CTkFrame(tab)
        self.comp_mode_frame.pack(fill="x", pady=(8, 4), padx=0)
        ctk.CTkLabel(self.comp_mode_frame, text="Compression Mode",
                     font=ctk.CTkFont(size=13, weight="bold")
                     ).pack(anchor="w", padx=10, pady=(8, 4))

        self.comp_mode = ctk.StringVar(value="reduce")

        modes_row = ctk.CTkFrame(self.comp_mode_frame, fg_color="transparent")
        modes_row.pack(fill="x", padx=10, pady=(0, 8))

        # Percentage
        pct_col = ctk.CTkFrame(modes_row, fg_color="transparent")
        pct_col.pack(side="left", expand=True, fill="x")
        ctk.CTkRadioButton(pct_col, text="Reduce by %", variable=self.comp_mode,
                           value="reduce", command=self._mode_changed).pack(anchor="w")
        self.comp_reduce = ctk.CTkSlider(pct_col, from_=10, to=95, number_of_steps=85)
        self.comp_reduce.set(85)
        self.comp_reduce.pack(fill="x", padx=(24, 8), pady=4)
        self.comp_reduce_label = ctk.CTkLabel(pct_col, text="85 %")
        self.comp_reduce_label.pack(anchor="w", padx=24)
        self.comp_reduce.configure(command=self._update_reduce_label)

        # Target size
        size_col = ctk.CTkFrame(modes_row, fg_color="transparent")
        size_col.pack(side="left", expand=True, fill="x")
        ctk.CTkRadioButton(size_col, text="Target Size (GB)", variable=self.comp_mode,
                           value="target", command=self._mode_changed).pack(anchor="w")
        self.comp_target = ctk.CTkEntry(size_col, placeholder_text="e.g. 2.0", width=100)
        self.comp_target.pack(anchor="w", padx=24, pady=4)

        # CRF
        crf_col = ctk.CTkFrame(modes_row, fg_color="transparent")
        crf_col.pack(side="left", expand=True, fill="x")
        ctk.CTkRadioButton(crf_col, text="CRF (Constant Quality)", variable=self.comp_mode,
                           value="crf", command=self._mode_changed).pack(anchor="w")
        self.comp_crf = ctk.CTkSlider(crf_col, from_=CRF_RANGE[0], to=CRF_RANGE[1],
                                      number_of_steps=CRF_RANGE[1] - CRF_RANGE[0])
        self.comp_crf.set(26)
        self.comp_crf.pack(fill="x", padx=(24, 8), pady=4)
        self.comp_crf_label = ctk.CTkLabel(crf_col, text="CRF 26")
        self.comp_crf_label.pack(anchor="w", padx=24)
        self.comp_crf.configure(command=self._update_crf_label)

        # ── Preset ────────────────────────────────────────────────────────
        preset_row = ctk.CTkFrame(tab, fg_color="transparent")
        preset_row.pack(fill="x", pady=4)
        ctk.CTkLabel(preset_row, text="Preset:", width=100, anchor="w").pack(side="left")
        self.comp_preset = ctk.CTkComboBox(preset_row, values=PRESETS, width=140, state="readonly")
        self.comp_preset.set("medium")
        self.comp_preset.pack(side="left", padx=4)
        ctk.CTkLabel(preset_row, text="(slower → better quality per byte)",
                     text_color="gray").pack(side="left", padx=8)

        # ── Progress bar ──────────────────────────────────────────────────
        self.comp_progress = ctk.CTkProgressBar(tab)
        self.comp_progress.pack(fill="x", pady=(6, 2))
        self.comp_progress.set(0)
        self.comp_status = ctk.CTkLabel(tab, text="", text_color="gray")
        self.comp_status.pack(anchor="w")

        # ── Buttons ───────────────────────────────────────────────────────
        btn_row = ctk.CTkFrame(tab, fg_color="transparent")
        btn_row.pack(fill="x", pady=(4, 6))
        self.comp_run_btn = ctk.CTkButton(btn_row, text="▶  Compress", width=160,
                                          height=38, font=ctk.CTkFont(size=14, weight="bold"),
                                          command=self._run_compress)
        self.comp_run_btn.pack(side="left")
        self.comp_cancel_btn = ctk.CTkButton(btn_row, text="Cancel", width=100, height=38,
                                             fg_color="#c0392b", hover_color="#e74c3c",
                                             command=self._cancel_compress, state="disabled")
        self.comp_cancel_btn.pack(side="left", padx=8)

        self._mode_changed()  # set initial widget state
        self._comp_type_changed()  # show/hide single vs batch

    # ── Compress tab helpers ──────────────────────────────────────────────
    def _comp_type_changed(self):
        is_batch = self.comp_type.get() == "batch"
        if is_batch:
            self.comp_single_frame.pack_forget()
            self.comp_batch_frame.pack(fill="x", after=self.comp_single_frame.master.winfo_children()[0])
            self.comp_mode_frame.pack_forget()
        else:
            self.comp_batch_frame.pack_forget()
            # Re-pack single frame and mode frame in order
            self.comp_single_frame.pack(fill="x", after=self.comp_single_frame.master.winfo_children()[0])
            self.comp_mode_frame.pack(fill="x", pady=(8, 4), padx=0,
                                      after=self.comp_single_frame)

    def _update_reduce_label(self, val):
        self.comp_reduce_label.configure(text=f"{int(val)} %")

    def _update_crf_label(self, val):
        self.comp_crf_label.configure(text=f"CRF {int(val)}")

    def _mode_changed(self):
        mode = self.comp_mode.get()
        self.comp_reduce.configure(state="normal" if mode == "reduce" else "disabled")
        self.comp_target.configure(state="normal" if mode == "target" else "disabled")
        self.comp_crf.configure(state="normal" if mode == "crf" else "disabled")

    def _browse_comp_input(self):
        path = filedialog.askopenfilename(
            title="Select Video",
            filetypes=[("All files", "*.*"), ("Video files", " ".join(VIDEO_EXTS))]
        )
        if path:
            self.comp_input.delete(0, "end")
            self.comp_input.insert(0, path)
            p = Path(path)
            out = p.with_stem(p.stem + "_compressed.mp4")
            self.comp_output.delete(0, "end")
            self.comp_output.insert(0, str(out))

    def _browse_comp_output(self):
        path = filedialog.asksaveasfilename(
            title="Save Compressed Video",
            defaultextension=".mp4",
            filetypes=[("All files", "*.*"), ("MP4", "*.mp4"), ("MKV", "*.mkv")]
        )
        if path:
            self.comp_output.delete(0, "end")
            self.comp_output.insert(0, path)

    def _browse_comp_folder(self):
        path = filedialog.askdirectory(title="Select Folder with Videos")
        if path:
            self.comp_folder.delete(0, "end")
            self.comp_folder.insert(0, path)

    def _set_comp_busy(self, busy: bool):
        self._comp_busy = busy
        state = "disabled" if busy else "normal"
        cancel_state = "normal" if busy else "disabled"
        self.comp_run_btn.configure(state=state)
        self.comp_cancel_btn.configure(state=cancel_state)

    def _cancel_compress(self):
        if hasattr(self, "_comp_ctx"):
            self._comp_ctx.cancel()("All files", "*.*")

    def _run_compress(self):
        if self._comp_busy:
            return

        ffmpeg = get_ffmpeg()
        if not ffmpeg:
            messagebox.showerror("Error", "FFmpeg not found.\nInstall it or run: pip install imageio-ffmpeg")
            return

        if self.comp_type.get() == "batch":
            self._run_batch_compress(ffmpeg)
        else:
            self._run_single_compress(ffmpeg)

    # ── Single-file compress ──────────────────────────────────────────────
    def _run_single_compress(self, ffmpeg):
        src = self.comp_input.get().strip()
        dst = self.comp_output.get().strip()
        if not src or not os.path.isfile(src):
            messagebox.showerror("Error", "Please select a valid input video file.")
            return
        if not dst:
            messagebox.showerror("Error", "Please specify an output file path.")
            return
        if os.path.abspath(src) == os.path.abspath(dst):
            messagebox.showerror("Error", "Output must be a different file from the input.")
            return

        mode = self.comp_mode.get()
        preset = self.comp_preset.get()
        reduce_pct = None
        target_gb = None
        crf = None

        if mode == "reduce":
            reduce_pct = int(self.comp_reduce.get())
        elif mode == "target":
            try:
                target_gb = float(self.comp_target.get())
                if target_gb <= 0:
                    raise ValueError
            except (ValueError, TypeError):
                messagebox.showerror("Error", "Enter a valid target size in GB (e.g. 2.0).")
                return
        else:
            crf = int(self.comp_crf.get())

        self._comp_ctx = TaskContext()
        self._set_comp_busy(True)
        self._log_clear()
        self._log(f"Compressing: {src}")
        self.comp_progress.set(0)
        self.comp_status.configure(text="Starting…")

        threading.Thread(
            target=self._single_compress_worker,
            args=(ffmpeg, src, dst, crf, target_gb, reduce_pct, preset),
            daemon=True
        ).start()

    def _single_compress_worker(self, ffmpeg, src, dst, crf, target_gb, reduce_pct, preset):
        ctx = self._comp_ctx
        try:
            src_path, dst_path = Path(src).resolve(), Path(dst).resolve()
            duration = probe_duration(ffmpeg, str(src_path))
            in_gb = src_path.stat().st_size / 1e9

            if has_encoder(ffmpeg, "libx265"):
                codec, extra = "libx265", ["-tag:v", "hvc1"]
                self._ui(lambda: self._log("Encoder: H.265 (libx265)"))
            else:
                codec, extra = "libx264", []
                self._ui(lambda: self._log("Encoder: H.264 (libx264) — libx265 not available"))

            self._ui(lambda: self._log(f"Input: {in_gb:.2f} GB, duration {fmt_time(duration)}"))

            common_out = [
                "-map", "0:v:0", "-map", "0:a?",
                "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k",
                "-movflags", "+faststart",
            ]

            if reduce_pct is not None:
                target_gb = in_gb * (1 - reduce_pct / 100)
                self._ui(lambda: self._log(f"Reducing by {reduce_pct}% → aiming for ~{target_gb:.2f} GB"))

            if target_gb:
                if not duration:
                    self._ui(lambda: self._log("ERROR: Could not read duration; target-size mode needs it."))
                    return
                total_kbps = target_gb * 1e9 * 8 / duration / 1000
                video_kbps = int((total_kbps - AUDIO_KBPS) * 0.96)
                if video_kbps < 300:
                    self._ui(lambda: self._log(f"ERROR: Target too small ({video_kbps} kbps). Pick a larger size."))
                    return
                self._ui(lambda: self._log(f"Target {target_gb:.2f} GB → video bitrate ~{video_kbps} kbps"))

                with tempfile.TemporaryDirectory() as tmp:
                    if codec == "libx265":
                        p1 = ["-x265-params", "pass=1:stats=pass.log"]
                        p2 = ["-x265-params", "pass=2:stats=pass.log"]
                    else:
                        p1 = ["-pass", "1", "-passlogfile", "pass"]
                        p2 = ["-pass", "2", "-passlogfile", "pass"]
                    base = ["-i", str(src_path), "-c:v", codec, "-b:v", f"{video_kbps}k", "-preset", preset]
                    self._ui(lambda: self._log("Pass 1/2 …"))
                    if not self._run_ffmpeg(ctx, ffmpeg, base + p1 + ["-an", "-f", "null", os.devnull],
                                            duration, "Pass 1/2", cwd=tmp,
                                            progress_bar=self.comp_progress,
                                            status_label=self.comp_status):
                        return
                    self._ui(lambda: self._log("Pass 2/2 …"))
                    if not self._run_ffmpeg(ctx, ffmpeg, base + p2 + extra + common_out + [str(dst_path)],
                                            duration, "Pass 2/2", cwd=tmp,
                                            progress_bar=self.comp_progress,
                                            status_label=self.comp_status):
                        return
            else:
                args = ["-i", str(src_path), "-c:v", codec, "-crf", str(crf),
                        "-preset", preset] + extra + common_out + [str(dst_path)]
                self._ui(lambda: self._log("Encoding…"))
                if not self._run_ffmpeg(ctx, ffmpeg, args, duration, "Encoding",
                                        progress_bar=self.comp_progress,
                                        status_label=self.comp_status):
                    return

            if ctx.cancelled:
                return

            out_gb = dst_path.stat().st_size / 1e9
            pct_smaller = (1 - out_gb / in_gb) * 100 if in_gb > 0 else 0
            self._ui(lambda: (
                self._log(f"\n✓ Done: {dst_path}"),
                self._log(f"  {in_gb:.2f} GB → {out_gb:.2f} GB ({pct_smaller:.0f}% smaller)"),
                self.comp_status.configure(text=f"Complete — {pct_smaller:.0f}% smaller"),
                self.comp_progress.set(1.0),
            ))
        except Exception as e:
            self._ui(lambda: self._log(f"ERROR: {e}"))
        finally:
            self._ui(lambda: self._set_comp_busy(False))

    # ── Batch compress (wraps batch.py logic) ─────────────────────────────
    def _run_batch_compress(self, ffmpeg):
        folder = self.comp_folder.get().strip()
        if not folder or not os.path.isdir(folder):
            messagebox.showerror("Error", "Please select a valid folder.")
            return

        src_dir = Path(folder)
        files = sorted(src_dir.glob("*.mp4"))
        if not files:
            messagebox.showerror("Error", "No .mp4 files found in that folder.")
            return

        self._comp_ctx = TaskContext()
        self._set_comp_busy(True)
        self._log_clear()
        self._log(f"Batch compress: {folder}  ({len(files)} files)")
        self.comp_progress.set(0)
        self.comp_status.configure(text="Starting batch…")

        threading.Thread(
            target=self._batch_compress_worker,
            args=(ffmpeg, src_dir, files),
            daemon=True
        ).start()

    def _batch_compress_worker(self, ffmpeg, src_dir, files):
        """Replicates batch.py: hevc_nvenc CQ 30, output to out/ subfolder,
        skip existing, atomic rename, log failures."""
        ctx = self._comp_ctx
        dst_dir = src_dir / "out"
        dst_dir.mkdir(exist_ok=True)

        # Pick encoder: prefer NVENC GPU, fall back to libx265/libx264
        if has_encoder(ffmpeg, "hevc_nvenc"):
            enc_args = ["-c:v", "hevc_nvenc", "-cq", "30", "-preset", "p6", "-tune", "hq"]
            self._ui(lambda: self._log("Encoder: NVENC GPU (hevc_nvenc)"))
        elif has_encoder(ffmpeg, "libx265"):
            enc_args = ["-c:v", "libx265", "-crf", "26", "-preset", "medium", "-tag:v", "hvc1"]
            self._ui(lambda: self._log("Encoder: H.265 CPU (libx265) — NVENC not available"))
        else:
            enc_args = ["-c:v", "libx264", "-crf", "23", "-preset", "medium"]
            self._ui(lambda: self._log("Encoder: H.264 CPU (libx264) — NVENC and libx265 not available"))

        total = len(files)
        done_count = 0
        failed = []

        for i, f in enumerate(files, 1):
            if ctx.cancelled:
                self._ui(lambda: self._log("Batch cancelled."))
                break

            out = dst_dir / f.name
            if out.exists():
                done_count += 1
                self._ui(lambda name=f.name: self._log(f"  Skipping (exists): {name}"))
                self._ui(lambda dc=done_count: (
                    self.comp_progress.set(dc / total),
                    self.comp_status.configure(text=f"Batch: {dc}/{total} complete"),
                ))
                continue

            tmp = dst_dir / (f.stem + ".part.mp4")
            dur = probe_duration(ffmpeg, str(f))
            in_gb = f.stat().st_size / 1e9
            self._ui(lambda name=f.name, ig=in_gb, idx=i: self._log(
                f"\n[{idx}/{total}] {name}  ({ig:.2f} GB)"
            ))

            args = ["-i", str(f)] + enc_args + [
                "-c:a", "aac", "-b:a", "128k",
                "-movflags", "+faststart", str(tmp)
            ]

            success = self._run_ffmpeg(ctx, ffmpeg, args, dur,
                                       f"[{i}/{total}]",
                                       progress_bar=self.comp_progress,
                                       status_label=self.comp_status)
            if ctx.cancelled:
                tmp.unlink(missing_ok=True)
                break

            if success:
                try:
                    tmp.replace(out)
                    done_count += 1
                    out_gb = out.stat().st_size / 1e9
                    self._ui(lambda name=f.name, ig=in_gb, og=out_gb: self._log(
                        f"  ✓ {name}: {ig:.2f} GB → {og:.2f} GB"
                    ))
                except Exception as e:
                    failed.append(f.name)
                    self._ui(lambda name=f.name, err=e: self._log(f"  ✗ Rename failed: {name} — {err}"))
            else:
                failed.append(f.name)
                tmp.unlink(missing_ok=True)
                self._ui(lambda name=f.name: self._log(f"  ✗ Failed: {name}"))

            self._ui(lambda dc=done_count: (
                self.comp_progress.set(dc / total),
                self.comp_status.configure(text=f"Batch: {dc}/{total} complete, {len(failed)} failed"),
            ))

        # Write failed.txt if there were failures (same as batch.py)
        if failed:
            failed_path = dst_dir / "failed.txt"
            with open(failed_path, "a") as log:
                for name in failed:
                    log.write(name + "\n")
            self._ui(lambda: self._log(f"\n{len(failed)} failures logged to {failed_path}"))

        if not ctx.cancelled:
            self._ui(lambda: (
                self._log(f"\n═══ Batch complete: {done_count}/{total} succeeded, {len(failed)} failed ═══"),
                self.comp_progress.set(1.0),
                self.comp_status.configure(text=f"Batch done — {done_count}/{total} complete"),
            ))

        self._ui(lambda: self._set_comp_busy(False))

    # ══════════════════════════════════════════════════════════════════════
    #  MERGE TAB
    # ══════════════════════════════════════════════════════════════════════
    def _build_merge_tab(self):
        tab = self.tabs.add("  Merge Audio + Video  ")

        # ── Video input ───────────────────────────────────────────────────
        row = ctk.CTkFrame(tab, fg_color="transparent")
        row.pack(fill="x", pady=(14, 4))
        ctk.CTkLabel(row, text="Video File:", width=100, anchor="w").pack(side="left")
        self.merge_video = ctk.CTkEntry(row, placeholder_text="Select video file…")
        self.merge_video.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_merge_video).pack(side="right")

        # ── Audio input ───────────────────────────────────────────────────
        row = ctk.CTkFrame(tab, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text="Audio File:", width=100, anchor="w").pack(side="left")
        self.merge_audio = ctk.CTkEntry(row, placeholder_text="Select audio file…")
        self.merge_audio.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_merge_audio).pack(side="right")

        # ── Output file ───────────────────────────────────────────────────
        row = ctk.CTkFrame(tab, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text="Output File:", width=100, anchor="w").pack(side="left")
        self.merge_output = ctk.CTkEntry(row, placeholder_text="Save merged file as…")
        self.merge_output.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_merge_output).pack(side="right")

        # ── Options ───────────────────────────────────────────────────────
        opts = ctk.CTkFrame(tab)
        opts.pack(fill="x", pady=(14, 4))
        ctk.CTkLabel(opts, text="Options", font=ctk.CTkFont(size=13, weight="bold")
                     ).pack(anchor="w", padx=10, pady=(8, 4))

        opts_inner = ctk.CTkFrame(opts, fg_color="transparent")
        opts_inner.pack(fill="x", padx=10, pady=(0, 10))

        self.merge_shortest = ctk.CTkCheckBox(opts_inner, text="Cut to shortest stream (--shortest)")
        self.merge_shortest.pack(side="left")

        ctk.CTkLabel(opts_inner, text="Audio bitrate:", anchor="w").pack(side="left", padx=(30, 4))
        self.merge_bitrate = ctk.CTkComboBox(opts_inner, values=["128k", "192k", "256k", "320k"],
                                             width=90, state="readonly")
        self.merge_bitrate.set("192k")
        self.merge_bitrate.pack(side="left")

        # ── Progress ──────────────────────────────────────────────────────
        self.merge_progress = ctk.CTkProgressBar(tab)
        self.merge_progress.pack(fill="x", pady=(12, 2))
        self.merge_progress.set(0)
        self.merge_status = ctk.CTkLabel(tab, text="", text_color="gray")
        self.merge_status.pack(anchor="w")

        # ── Buttons ───────────────────────────────────────────────────────
        btn_row = ctk.CTkFrame(tab, fg_color="transparent")
        btn_row.pack(fill="x", pady=(8, 8))
        self.merge_run_btn = ctk.CTkButton(btn_row, text="▶  Merge", width=160,
                                           height=38, font=ctk.CTkFont(size=14, weight="bold"),
                                           command=self._run_merge)
        self.merge_run_btn.pack(side="left")
        self.merge_cancel_btn = ctk.CTkButton(btn_row, text="Cancel", width=100, height=38,
                                              fg_color="#c0392b", hover_color="#e74c3c",
                                              command=self._cancel_merge, state="disabled")
        self.merge_cancel_btn.pack(side="left", padx=8)

    # ── Merge tab helpers ─────────────────────────────────────────────────
    def _set_merge_busy(self, busy: bool):
        self._merge_busy = busy
        state = "disabled" if busy else "normal"
        cancel_state = "normal" if busy else "disabled"
        self.merge_run_btn.configure(state=state)
        self.merge_cancel_btn.configure(state=cancel_state)

    def _cancel_merge(self):
        if hasattr(self, "_merge_ctx"):
            self._merge_ctx.cancel()

    def _browse_merge_video(self):
        path = filedialog.askopenfilename(
            title="Select Video",
            filetypes=[ ("All files", "*.*"), ("Video files", " ".join(VIDEO_EXTS))]
        )
        if path:
            self.merge_video.delete(0, "end")
            self.merge_video.insert(0, path)
            self._auto_fill_merge_output()

    def _browse_merge_audio(self):
        path = filedialog.askopenfilename(
            title="Select Audio",
            filetypes=[("All files", "*.*"), ("Audio files", "*.mp3 *.aac *.wav *.flac *.ogg *.m4a *.wma")]
        )
        if path:
            self.merge_audio.delete(0, "end")
            self.merge_audio.insert(0, path)
            self._auto_fill_merge_output()

    def _browse_merge_output(self):
        path = filedialog.asksaveasfilename(
            title="Save Merged File",
            defaultextension=".mp4",
            filetypes=[("All files", "*.*"), ("MP4", "*.mp4"), ("MKV", "*.mkv")]
        )
        if path:
            self.merge_output.delete(0, "end")
            self.merge_output.insert(0, path)

    def _auto_fill_merge_output(self):
        video = self.merge_video.get().strip()
        if video and os.path.isfile(video):
            p = Path(video)
            out = p.with_stem(p.stem + "_merged.mp4")
            self.merge_output.delete(0, "end")
            self.merge_output.insert(0, str(out))

    def _run_merge(self):
        if self._merge_busy:
            return
        video = self.merge_video.get().strip()
        audio = self.merge_audio.get().strip()
        output = self.merge_output.get().strip()

        if not video or not os.path.isfile(video):
            messagebox.showerror("Error", "Please select a valid video file.")
            return
        if not audio or not os.path.isfile(audio):
            messagebox.showerror("Error", "Please select a valid audio file.")
            return
        if not output:
            messagebox.showerror("Error", "Please specify an output file path.")
            return

        ffmpeg = get_ffmpeg()
        if not ffmpeg:
            messagebox.showerror("Error", "FFmpeg not found.\nInstall it or run: pip install imageio-ffmpeg")
            return

        shortest = bool(self.merge_shortest.get())
        bitrate = self.merge_bitrate.get()

        self._merge_ctx = TaskContext()
        self._set_merge_busy(True)
        self._log_clear()
        self._log(f"Merging: {video} + {audio}")
        self.merge_progress.set(0)
        self.merge_status.configure(text="Starting…")

        threading.Thread(
            target=self._merge_worker,
            args=(ffmpeg, video, audio, output, shortest, bitrate),
            daemon=True
        ).start()

    def _merge_worker(self, ffmpeg, video, audio, output, shortest, bitrate):
        ctx = self._merge_ctx
        try:
            duration = probe_duration(ffmpeg, video)
            self._ui(lambda: self._log(f"Duration: {fmt_time(duration)}"))

            args = [
                "-i", video,
                "-i", audio,
                "-map", "0:v:0",
                "-map", "1:a:0",
                "-c:v", "copy",
                "-c:a", "aac",
                "-b:a", bitrate,
            ]
            if shortest:
                args.append("-shortest")
            args.append(output)

            self._ui(lambda: self._log("Merging…"))
            if not self._run_ffmpeg(ctx, ffmpeg, args, duration, "Merging",
                                    progress_bar=self.merge_progress,
                                    status_label=self.merge_status):
                return

            if ctx.cancelled:
                return

            out_size = file_size_str(output)
            self._ui(lambda: (
                self._log(f"\n✓ Done: {output}  ({out_size})"),
                self.merge_status.configure(text=f"Complete — {out_size}"),
                self.merge_progress.set(1.0),
            ))
        except Exception as e:
            self._ui(lambda: self._log(f"ERROR: {e}"))
        finally:
            self._ui(lambda: self._set_merge_busy(False))

    # ══════════════════════════════════════════════════════════════════════
    #  TASK QUEUE TAB
    # ══════════════════════════════════════════════════════════════════════
    def _build_queue_tab(self):
        tab = self.tabs.add("  Task Queue  ")

        # ── Add-job buttons ───────────────────────────────────────────────
        add_row = ctk.CTkFrame(tab, fg_color="transparent")
        add_row.pack(fill="x", pady=(8, 4))
        ctk.CTkButton(add_row, text="+ Add Compress Job", width=180,
                      command=self._queue_add_compress).pack(side="left", padx=(0, 8))
        ctk.CTkButton(add_row, text="+ Add Merge Job", width=180,
                      command=self._queue_add_merge).pack(side="left", padx=(0, 8))
        ctk.CTkButton(add_row, text="Clear Done", width=110,
                      fg_color="#555555", hover_color="#666666",
                      command=self._queue_clear_done).pack(side="right")

        # ── Job list (scrollable) ─────────────────────────────────────────
        self.queue_list_frame = ctk.CTkScrollableFrame(tab, height=240)
        self.queue_list_frame.pack(fill="both", expand=True, pady=4)
        self._queue_widgets: dict[str, dict] = {}

        # ── Progress bar ──────────────────────────────────────────────────
        self.queue_progress = ctk.CTkProgressBar(tab)
        self.queue_progress.pack(fill="x", pady=(6, 2))
        self.queue_progress.set(0)
        self.queue_status = ctk.CTkLabel(tab, text="", text_color="gray")
        self.queue_status.pack(anchor="w")

        # ── Control buttons ───────────────────────────────────────────────
        ctrl_row = ctk.CTkFrame(tab, fg_color="transparent")
        ctrl_row.pack(fill="x", pady=(4, 6))
        self.queue_run_btn = ctk.CTkButton(ctrl_row, text="▶  Start Queue", width=160,
                                            height=38, font=ctk.CTkFont(size=14, weight="bold"),
                                            command=self._queue_start)
        self.queue_run_btn.pack(side="left")
        self.queue_cancel_btn = ctk.CTkButton(ctrl_row, text="Cancel", width=100, height=38,
                                               fg_color="#c0392b", hover_color="#e74c3c",
                                               command=self._queue_cancel, state="disabled")
        self.queue_cancel_btn.pack(side="left", padx=8)

        # Show empty-state text
        self._queue_empty_label = ctk.CTkLabel(
            self.queue_list_frame,
            text="No jobs queued.\nClick '+ Add Compress Job' or '+ Add Merge Job' to get started.",
            text_color="gray", font=ctk.CTkFont(size=13), justify="center"
        )
        self._queue_empty_label.pack(pady=40)

    # ── Queue: add compress job dialog ────────────────────────────────────
    def _queue_add_compress(self):
        dlg = ctk.CTkToplevel(self)
        dlg.title("Add Compress Job")
        dlg.geometry("620x380")
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(False, False)

        # Input file
        row = ctk.CTkFrame(dlg, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(16, 4))
        ctk.CTkLabel(row, text="Input Video:", width=100, anchor="w").pack(side="left")
        inp = ctk.CTkEntry(row, placeholder_text="Select video file…")
        inp.pack(side="left", fill="x", expand=True, padx=(4, 4))

        def _browse_comp_inp():
            path = filedialog.askopenfilename(
                title="Select Video",
                filetypes=[("All files", "*.*"), ("Video files", " ".join(VIDEO_EXTS))]
            )
            if path:
                inp.delete(0, "end")
                inp.insert(0, path)
                # Auto-fill output if it's empty
                if not out.get().strip():
                    p = Path(path)
                    out.delete(0, "end")
                    out.insert(0, str(p.with_name(p.stem + "_compressed.mp4")))

        ctk.CTkButton(row, text="Browse", width=70, command=_browse_comp_inp).pack(side="right")

        # Output file
        row = ctk.CTkFrame(dlg, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(row, text="Output File:", width=100, anchor="w").pack(side="left")
        out = ctk.CTkEntry(row, placeholder_text="Auto-filled from input (or Browse)…")
        out.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=70, command=lambda: self._dlg_browse_save(
            out, "Save As", ".mp4", [("All files", "*.*"), ("MP4", "*.mp4"), ("MKV", "*.mkv")]
        )).pack(side="right")

        # Mode
        mode_frame = ctk.CTkFrame(dlg)
        mode_frame.pack(fill="x", padx=16, pady=(10, 4))
        ctk.CTkLabel(mode_frame, text="Mode",
                     font=ctk.CTkFont(size=13, weight="bold")).pack(anchor="w", padx=10, pady=(8, 4))
        mode_inner = ctk.CTkFrame(mode_frame, fg_color="transparent")
        mode_inner.pack(fill="x", padx=10, pady=(0, 8))

        mode_var = ctk.StringVar(value="crf")
        ctk.CTkRadioButton(mode_inner, text="CRF", variable=mode_var, value="crf").pack(side="left", padx=(0, 12))
        ctk.CTkRadioButton(mode_inner, text="Reduce %", variable=mode_var, value="reduce").pack(side="left", padx=(0, 12))
        ctk.CTkRadioButton(mode_inner, text="Target GB", variable=mode_var, value="target").pack(side="left")

        val_row = ctk.CTkFrame(mode_frame, fg_color="transparent")
        val_row.pack(fill="x", padx=10, pady=(0, 8))
        ctk.CTkLabel(val_row, text="Value:", width=60, anchor="w").pack(side="left")
        val_entry = ctk.CTkEntry(val_row, placeholder_text="CRF 26 / 85% / 2.0 GB", width=180)
        val_entry.insert(0, "26")
        val_entry.pack(side="left", padx=4)

        # Preset
        ctk.CTkLabel(val_row, text="Preset:", anchor="w").pack(side="left", padx=(16, 4))
        preset_cb = ctk.CTkComboBox(val_row, values=PRESETS, width=120, state="readonly")
        preset_cb.set("medium")
        preset_cb.pack(side="left")

        def _add():
            src = inp.get().strip()
            dst = out.get().strip()
            if not src or not os.path.isfile(src):
                messagebox.showerror("Error", "Select a valid input video.", parent=dlg)
                return
            if not dst:
                messagebox.showerror("Error", "Specify an output path.", parent=dlg)
                return
            mode = mode_var.get()
            raw = val_entry.get().strip()
            try:
                v = float(raw)
            except ValueError:
                messagebox.showerror("Error", "Enter a valid number for the mode value.", parent=dlg)
                return

            params = {"src": src, "dst": dst, "mode": mode, "preset": preset_cb.get()}
            if mode == "crf":
                params["crf"] = int(v)
                desc = f"Compress CRF {int(v)}: {Path(src).name}"
            elif mode == "reduce":
                params["reduce_pct"] = int(v)
                desc = f"Compress -{int(v)}%: {Path(src).name}"
            else:
                params["target_gb"] = v
                desc = f"Compress → {v:.1f} GB: {Path(src).name}"

            job = QueueJob(job_type="compress", description=desc, params=params)
            self._queue_jobs.append(job)
            self._queue_refresh_list()
            dlg.destroy()

        ctk.CTkButton(dlg, text="Add to Queue", width=160, height=36,
                      font=ctk.CTkFont(size=13, weight="bold"), command=_add
                      ).pack(pady=(12, 12))

    # ── Queue: add merge job dialog ───────────────────────────────────────
    def _queue_add_merge(self):
        dlg = ctk.CTkToplevel(self)
        dlg.title("Add Merge Job")
        dlg.geometry("620x300")
        dlg.transient(self)
        dlg.grab_set()
        dlg.resizable(False, False)

        # Video
        row = ctk.CTkFrame(dlg, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(16, 4))
        ctk.CTkLabel(row, text="Video File:", width=100, anchor="w").pack(side="left")
        vid = ctk.CTkEntry(row, placeholder_text="Select video…")
        vid.pack(side="left", fill="x", expand=True, padx=(4, 4))

        def _browse_merge_vid():
            path = filedialog.askopenfilename(
                title="Select Video",
                filetypes=[("All files", "*.*"), ("Video files", " ".join(VIDEO_EXTS))]
            )
            if path:
                vid.delete(0, "end")
                vid.insert(0, path)
                # Auto-fill output if it's empty
                if not out.get().strip():
                    p = Path(path)
                    out.delete(0, "end")
                    out.insert(0, str(p.with_name(p.stem + "_merged.mp4")))

        ctk.CTkButton(row, text="Browse", width=70, command=_browse_merge_vid).pack(side="right")

        # Audio
        row = ctk.CTkFrame(dlg, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(row, text="Audio File:", width=100, anchor="w").pack(side="left")
        aud = ctk.CTkEntry(row, placeholder_text="Select audio…")
        aud.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=70, command=lambda: self._dlg_browse_file(
            aud, "Select Audio", [("All files", "*.*"), ("Audio", "*.mp3 *.aac *.wav *.flac *.ogg *.m4a")]
        )).pack(side="right")

        # Output
        row = ctk.CTkFrame(dlg, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=4)
        ctk.CTkLabel(row, text="Output File:", width=100, anchor="w").pack(side="left")
        out = ctk.CTkEntry(row, placeholder_text="Auto-filled from video (or Browse)…")
        out.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=70, command=lambda: self._dlg_browse_save(
            out, "Save As", ".mp4", [("All files", "*.*"), ("MP4", "*.mp4"), ("MKV", "*.mkv")]
        )).pack(side="right")

        # Options
        opts_row = ctk.CTkFrame(dlg, fg_color="transparent")
        opts_row.pack(fill="x", padx=16, pady=(10, 4))
        shortest_cb = ctk.CTkCheckBox(opts_row, text="Cut to shortest (--shortest)")
        shortest_cb.pack(side="left")
        ctk.CTkLabel(opts_row, text="Bitrate:").pack(side="left", padx=(20, 4))
        br_cb = ctk.CTkComboBox(opts_row, values=["128k", "192k", "256k", "320k"], width=90, state="readonly")
        br_cb.set("192k")
        br_cb.pack(side="left")

        def _add():
            v = vid.get().strip()
            a = aud.get().strip()
            o = out.get().strip()
            if not v or not os.path.isfile(v):
                messagebox.showerror("Error", "Select a valid video file.", parent=dlg)
                return
            if not a or not os.path.isfile(a):
                messagebox.showerror("Error", "Select a valid audio file.", parent=dlg)
                return
            if not o:
                messagebox.showerror("Error", "Specify an output path.", parent=dlg)
                return
            params = {
                "video": v, "audio": a, "output": o,
                "shortest": bool(shortest_cb.get()),
                "bitrate": br_cb.get(),
            }
            desc = f"Merge: {Path(v).name} + {Path(a).name}"
            job = QueueJob(job_type="merge", description=desc, params=params)
            self._queue_jobs.append(job)
            self._queue_refresh_list()
            dlg.destroy()

        ctk.CTkButton(dlg, text="Add to Queue", width=160, height=36,
                      font=ctk.CTkFont(size=13, weight="bold"), command=_add
                      ).pack(pady=(12, 12))

    # ── Queue: dialog helpers ─────────────────────────────────────────────
    def _dlg_browse_file(self, entry, title, filetypes):
        path = filedialog.askopenfilename(title=title, filetypes=filetypes)
        if path:
            entry.delete(0, "end")
            entry.insert(0, path)

    def _dlg_browse_save(self, entry, title, ext, filetypes):
        path = filedialog.asksaveasfilename(title=title, defaultextension=ext, filetypes=filetypes)
        if path:
            entry.delete(0, "end")
            entry.insert(0, path)

    # ── Queue: refresh the visual list ────────────────────────────────────
    def _queue_refresh_list(self):
        for w in self.queue_list_frame.winfo_children():
            w.destroy()
        self._queue_widgets.clear()

        if not self._queue_jobs:
            self._queue_empty_label = ctk.CTkLabel(
                self.queue_list_frame,
                text="No jobs queued.\nClick '+ Add Compress Job' or '+ Add Merge Job' to get started.",
                text_color="gray", font=ctk.CTkFont(size=13), justify="center"
            )
            self._queue_empty_label.pack(pady=40)
            return

        status_colors = {
            "Pending": "gray",
            "Running": "#3498db",
            "Done": "#27ae60",
            "Failed": "#e74c3c",
            "Cancelled": "#f39c12",
        }

        for i, job in enumerate(self._queue_jobs):
            row = ctk.CTkFrame(self.queue_list_frame)
            row.pack(fill="x", pady=2)

            ctk.CTkLabel(row, text=f"#{i+1}", width=35,
                         font=ctk.CTkFont(size=12, weight="bold")).pack(side="left", padx=(8, 4))

            ctk.CTkLabel(row, text=job.job_type.upper(), width=80,
                         font=ctk.CTkFont(size=11),
                         fg_color="#2980b9" if job.job_type == "compress" else "#8e44ad",
                         corner_radius=4, text_color="white").pack(side="left", padx=4)

            ctk.CTkLabel(row, text=job.description, anchor="w",
                         font=ctk.CTkFont(size=12)).pack(side="left", fill="x", expand=True, padx=8)

            status_label = ctk.CTkLabel(row, text=job.status, width=80,
                                         text_color=status_colors.get(job.status, "gray"),
                                         font=ctk.CTkFont(size=12, weight="bold"))
            status_label.pack(side="right", padx=(4, 8))

            if job.status == "Pending":
                job_id = job.id
                ctk.CTkButton(row, text="✕", width=30, height=26,
                              fg_color="#555555", hover_color="#c0392b",
                              command=lambda jid=job_id: self._queue_remove_job(jid)
                              ).pack(side="right", padx=4)

            self._queue_widgets[job.id] = {"row": row, "status": status_label}

    def _queue_remove_job(self, job_id):
        self._queue_jobs = [j for j in self._queue_jobs if j.id != job_id]
        self._queue_refresh_list()

    def _queue_clear_done(self):
        self._queue_jobs = [j for j in self._queue_jobs if j.status in ("Pending", "Running")]
        self._queue_refresh_list()

    def _set_queue_busy(self, busy):
        self._queue_busy = busy
        self.queue_run_btn.configure(state="disabled" if busy else "normal")
        self.queue_cancel_btn.configure(state="normal" if busy else "disabled")

    def _queue_cancel(self):
        if hasattr(self, "_queue_ctx"):
            self._queue_ctx.cancel()

    # ── Queue: start processing ───────────────────────────────────────────
    def _queue_start(self):
        if self._queue_busy:
            return
        pending = [j for j in self._queue_jobs if j.status == "Pending"]
        if not pending:
            messagebox.showinfo("Queue", "No pending jobs to process.")
            return
        ffmpeg = get_ffmpeg()
        if not ffmpeg:
            messagebox.showerror("Error", "FFmpeg not found.")
            return
        self._queue_ctx = TaskContext()
        self._set_queue_busy(True)
        self._log_clear()
        self._log(f"Starting queue: {len(pending)} job(s)")
        self.queue_progress.set(0)
        self.queue_status.configure(text="Starting queue…")
        threading.Thread(target=self._queue_worker, args=(ffmpeg,), daemon=True).start()

    def _queue_worker(self, ffmpeg):
        ctx = self._queue_ctx
        pending = [j for j in self._queue_jobs if j.status == "Pending"]
        total = len(pending)

        for i, job in enumerate(pending, 1):
            if ctx.cancelled:
                job.status = "Cancelled"
                for rj in pending[i:]:
                    rj.status = "Cancelled"
                self._ui(lambda: (
                    self._log("\nQueue cancelled."),
                    self._queue_refresh_list(),
                ))
                break

            job.status = "Running"
            self._ui(lambda j=job, idx=i: (
                self._log(f"\n──── [{idx}/{total}] {j.description} ────"),
                self._queue_refresh_list(),
                self.queue_status.configure(text=f"Job {idx}/{total}: {j.description}"),
            ))

            try:
                if job.job_type == "compress":
                    success = self._queue_run_compress(ctx, ffmpeg, job)
                elif job.job_type == "merge":
                    success = self._queue_run_merge(ctx, ffmpeg, job)
                else:
                    success = False

                if ctx.cancelled:
                    job.status = "Cancelled"
                elif success:
                    job.status = "Done"
                    job.result = "Success"
                else:
                    job.status = "Failed"
                    job.result = "FFmpeg error"
            except Exception as e:
                job.status = "Failed"
                job.result = str(e)
                self._ui(lambda err=e: self._log(f"ERROR: {err}"))

            self._ui(lambda j=job, idx=i: (
                self._log(f"  → {j.status}" + (f" ({j.result})" if j.result else "")),
                self._queue_refresh_list(),
                self.queue_progress.set(idx / total),
            ))

        if not ctx.cancelled:
            done_count = sum(1 for j in pending if j.status == "Done")
            fail_count = sum(1 for j in pending if j.status == "Failed")
            self._ui(lambda: (
                self._log(f"\n═══ Queue complete: {done_count}/{total} succeeded, {fail_count} failed ═══"),
                self.queue_progress.set(1.0),
                self.queue_status.configure(text=f"Queue done — {done_count}/{total} succeeded"),
                self._queue_refresh_list(),
            ))

        self._ui(lambda: self._set_queue_busy(False))

    # ── Queue: compress job runner ────────────────────────────────────────
    def _queue_run_compress(self, ctx, ffmpeg, job):
        p = job.params
        src, dst = p["src"], p["dst"]
        mode, preset = p["mode"], p.get("preset", "medium")
        src_path, dst_path = Path(src).resolve(), Path(dst).resolve()
        duration = probe_duration(ffmpeg, str(src_path))
        in_gb = src_path.stat().st_size / 1e9

        if has_encoder(ffmpeg, "libx265"):
            codec, extra = "libx265", ["-tag:v", "hvc1"]
        else:
            codec, extra = "libx264", []

        self._ui(lambda: self._log(f"  Input: {in_gb:.2f} GB, {fmt_time(duration)}"))

        common_out = [
            "-map", "0:v:0", "-map", "0:a?",
            "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k",
            "-movflags", "+faststart",
        ]

        crf = p.get("crf")
        reduce_pct = p.get("reduce_pct")
        target_gb = p.get("target_gb")

        if reduce_pct is not None:
            target_gb = in_gb * (1 - reduce_pct / 100)

        if target_gb:
            if not duration:
                self._ui(lambda: self._log("  ERROR: Could not read duration for target-size mode."))
                return False
            total_kbps = target_gb * 1e9 * 8 / duration / 1000
            video_kbps = int((total_kbps - AUDIO_KBPS) * 0.96)
            if video_kbps < 300:
                self._ui(lambda: self._log(f"  ERROR: Target too small ({video_kbps} kbps)."))
                return False
            with tempfile.TemporaryDirectory() as tmp:
                if codec == "libx265":
                    p1 = ["-x265-params", "pass=1:stats=pass.log"]
                    p2 = ["-x265-params", "pass=2:stats=pass.log"]
                else:
                    p1 = ["-pass", "1", "-passlogfile", "pass"]
                    p2 = ["-pass", "2", "-passlogfile", "pass"]
                base = ["-i", str(src_path), "-c:v", codec, "-b:v", f"{video_kbps}k", "-preset", preset]
                if not self._run_ffmpeg(ctx, ffmpeg, base + p1 + ["-an", "-f", "null", os.devnull],
                                        duration, "Pass 1/2", cwd=tmp,
                                        progress_bar=self.queue_progress,
                                        status_label=self.queue_status):
                    return False
                if not self._run_ffmpeg(ctx, ffmpeg, base + p2 + extra + common_out + [str(dst_path)],
                                        duration, "Pass 2/2", cwd=tmp,
                                        progress_bar=self.queue_progress,
                                        status_label=self.queue_status):
                    return False
        else:
            args = ["-i", str(src_path), "-c:v", codec, "-crf", str(crf),
                    "-preset", preset] + extra + common_out + [str(dst_path)]
            if not self._run_ffmpeg(ctx, ffmpeg, args, duration, "Encoding",
                                    progress_bar=self.queue_progress,
                                    status_label=self.queue_status):
                return False

        if ctx.cancelled:
            return False
        out_gb = dst_path.stat().st_size / 1e9
        pct_smaller = (1 - out_gb / in_gb) * 100 if in_gb > 0 else 0
        self._ui(lambda: self._log(f"  ✓ {in_gb:.2f} GB → {out_gb:.2f} GB ({pct_smaller:.0f}% smaller)"))
        return True

    # ── Queue: merge job runner ───────────────────────────────────────────
    def _queue_run_merge(self, ctx, ffmpeg, job):
        p = job.params
        video, audio, output = p["video"], p["audio"], p["output"]
        shortest, bitrate = p["shortest"], p["bitrate"]
        duration = probe_duration(ffmpeg, video)

        args = [
            "-i", video, "-i", audio,
            "-map", "0:v:0", "-map", "1:a:0",
            "-c:v", "copy", "-c:a", "aac", "-b:a", bitrate,
        ]
        if shortest:
            args.append("-shortest")
        args.append(output)

        if not self._run_ffmpeg(ctx, ffmpeg, args, duration, "Merging",
                                progress_bar=self.queue_progress,
                                status_label=self.queue_status):
            return False
        if ctx.cancelled:
            return False
        out_size = file_size_str(output)
        self._ui(lambda: self._log(f"  ✓ Merged → {out_size}"))
        return True

    # ══════════════════════════════════════════════════════════════════════
    #  SHARED FFmpeg runner
    # ══════════════════════════════════════════════════════════════════════
    def _run_ffmpeg(self, ctx: TaskContext, ffmpeg, args, duration, label,
                    cwd=None, progress_bar=None, status_label=None) -> bool:
        """Run a single ffmpeg command with progress tracking. Returns True on success."""
        cmd = [ffmpeg, "-y"] + args
        # Insert progress flags before the last arg (output)
        cmd = cmd[:-1] + ["-progress", "pipe:1", "-nostats", cmd[-1]]
        started = time.time()
        last_ui_update = 0.0  # throttle UI redraws to max ~4/sec

        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=err,
                cwd=cwd, creationflags=subprocess.CREATE_NO_WINDOW,
            )
            ctx.proc = proc
            # Read raw bytes with small buffer to avoid back-pressuring FFmpeg
            buf = b""
            while True:
                chunk = proc.stdout.read(512)
                if not chunk:
                    break
                if ctx.cancelled:
                    proc.kill()
                    self._ui(lambda: self._log("Cancelled."))
                    return False
                buf += chunk
                # Process complete lines
                while b"\n" in buf:
                    raw_line, buf = buf.split(b"\n", 1)
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    key, _, val = line.partition("=")
                    if key in ("out_time_us", "out_time_ms"):
                        try:
                            done_sec = int(val) / 1_000_000
                        except ValueError:
                            continue
                        if duration > 0:
                            now = time.time()
                            if now - last_ui_update < 0.25:
                                continue  # skip — too soon since last redraw
                            last_ui_update = now
                            pct = min(done_sec / duration, 1.0)
                            elapsed = now - started
                            eta = (elapsed / pct - elapsed) if pct > 0.01 else 0
                            if progress_bar and status_label:
                                self._ui(lambda p=pct, d=done_sec, e=eta, pb=progress_bar, sl=status_label: (
                                    pb.set(p),
                                    sl.configure(
                                        text=f"{label}  {p*100:5.1f}%  "
                                             f"{fmt_time(d)}/{fmt_time(duration)}  ETA {fmt_time(e)}"
                                    ),
                                ))
            proc.wait()
            ctx.proc = None
            if proc.returncode != 0:
                err.seek(0)
                errtxt = err.read().decode("utf-8", errors="replace")[-1500:]
                self._ui(lambda: self._log(f"FFmpeg error:\n{errtxt}"))
                return False
        return True

    # ── UI helper ─────────────────────────────────────────────────────────
    def _ui(self, fn):
        """Schedule a function on the main thread."""
        self.after(0, fn)


if __name__ == "__main__":
    App().mainloop()
