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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path
from tkinter import filedialog, messagebox

import customtkinter as ctk

# ─── Constants ────────────────────────────────────────────────────────────────
AUDIO_KBPS = 128
PRESETS = ["ultrafast", "veryfast", "faster", "fast", "medium", "slow", "slower"]
CRF_RANGE = (18, 35)
APP_TITLE = "Media Tools"
APP_SIZE = "880x760"
VIDEO_EXTS = ("*.mp4", "*.mkv", "*.avi", "*.mov", "*.webm", "*.ts", "*.flv")

# FFmpeg process creation flags — hide window + high priority
_FF_FLAGS = subprocess.CREATE_NO_WINDOW | subprocess.HIGH_PRIORITY_CLASS

# ─── FFmpeg helpers ───────────────────────────────────────────────────────────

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


# ─── Windows process suspend / resume ─────────────────────────────────────────

def _suspend_process(pid: int):
    """Suspend all threads in a process (Windows NtSuspendProcess)."""
    try:
        handle = ctypes.windll.kernel32.OpenProcess(0x0800, False, pid)
        if handle:
            ctypes.windll.ntdll.NtSuspendProcess(handle)
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass


def _resume_process(pid: int):
    """Resume a suspended process (Windows NtResumeProcess)."""
    try:
        handle = ctypes.windll.kernel32.OpenProcess(0x0800, False, pid)
        if handle:
            ctypes.windll.ntdll.NtResumeProcess(handle)
            ctypes.windll.kernel32.CloseHandle(handle)
    except Exception:
        pass


# ─── Theme ────────────────────────────────────────────────────────────────────
ctk.set_appearance_mode("dark")
ctk.set_default_color_theme("blue")


# ─── Per-task context (cancel + pause) ────────────────────────────────────────
class TaskContext:
    """Independent cancel/pause/process state for one running task."""
    def __init__(self):
        self.cancel_event = threading.Event()
        self.pause_event = threading.Event()
        self.proc: subprocess.Popen | None = None
        self._pause_start: float = 0.0
        self.pause_total: float = 0.0  # cumulative seconds spent paused

    def cancel(self):
        self.cancel_event.set()
        # resume first if paused, then kill
        if self.pause_event.is_set() and self.proc:
            _resume_process(self.proc.pid)
            self.pause_event.clear()
        if self.proc:
            self.proc.kill()

    def pause(self):
        if not self.pause_event.is_set() and self.proc:
            self.pause_event.set()
            self._pause_start = time.time()
            _suspend_process(self.proc.pid)

    def resume(self):
        if self.pause_event.is_set() and self.proc:
            self.pause_total += time.time() - self._pause_start
            self._pause_start = 0.0
            self.pause_event.clear()
            _resume_process(self.proc.pid)

    @property
    def cancelled(self):
        return self.cancel_event.is_set()

    @property
    def paused(self):
        return self.pause_event.is_set()


# ─── Compress queue job model ─────────────────────────────────────────────────
@dataclass
class QueueJob:
    """One queued compress job."""
    id: str = field(default_factory=lambda: uuid.uuid4().hex[:8])
    status: str = "Pending"       # Pending | Running | Done | Failed | Cancelled
    description: str = ""
    params: dict = field(default_factory=dict)
    result: str = ""


# ─── App Window ───────────────────────────────────────────────────────────────
class App(ctk.CTk):
    def __init__(self):
        super().__init__()

        self.title(APP_TITLE)
        self.geometry(APP_SIZE)
        self.minsize(800, 650)
        self._set_icon()
        self._boost_priority()

        # Compress state
        self._comp_busy = False
        self._comp_queue_jobs: list[QueueJob] = []

        # Merge state — list of active/finished task dicts
        self._merge_tasks: list[dict] = []

        # Concat state
        self._concat_files: list[str] = []
        self._concat_busy = False

        # MP4 to MP3 state
        self._mp3_busy = False

        # ── Tab view ──────────────────────────────────────────────────────
        self.tabs = ctk.CTkTabview(self, anchor="nw")
        self.tabs.pack(fill="both", expand=True, padx=12, pady=(8, 0))

        self._build_compress_tab()
        self._build_merge_tab()
        self._build_concat_tab()
        self._build_mp3_tab()

        # ── Shared log area ───────────────────────────────────────────────
        self.log = ctk.CTkTextbox(self, height=100, font=ctk.CTkFont(family="Consolas", size=12))
        self.log.pack(fill="x", padx=12, pady=(4, 10))
        self.log.configure(state="disabled")
        self._log("Ready.  FFmpeg: " + (get_ffmpeg() or "NOT FOUND"))

    # ── Priority boost ────────────────────────────────────────────────────
    def _boost_priority(self):
        """Set app process to Above Normal priority for better throughput."""
        try:
            ABOVE_NORMAL = 0x00008000
            ctypes.windll.kernel32.SetPriorityClass(
                ctypes.windll.kernel32.GetCurrentProcess(), ABOVE_NORMAL
            )
        except Exception:
            pass

    # ── Icon helper ───────────────────────────────────────────────────────
    def _set_icon(self):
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
    #  COMPRESS TAB  (single / batch + inline queue)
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
        self.comp_output = ctk.CTkEntry(row, placeholder_text="Auto-filled from input (or Browse)…")
        self.comp_output.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_comp_output).pack(side="right")

        # ── Batch-folder frame (hidden by default) ────────────────────────
        self.comp_batch_frame = ctk.CTkFrame(tab, fg_color="transparent")

        row = ctk.CTkFrame(self.comp_batch_frame, fg_color="transparent")
        row.pack(fill="x", pady=(4, 4))
        ctk.CTkLabel(row, text="Folder:", width=100, anchor="w").pack(side="left")
        self.comp_folder = ctk.CTkEntry(row, placeholder_text="Select folder with videos…")
        self.comp_folder.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_comp_folder).pack(side="right")

        ctk.CTkLabel(self.comp_batch_frame,
                     text="Compresses all .mp4 files → subfolder 'out/'.  "
                          "Uses NVENC GPU if available, skips already-done files.",
                     text_color="gray", wraplength=650, justify="left"
                     ).pack(anchor="w", pady=(2, 4))

        # ── Mode selection (single-file only) ─────────────────────────────
        self.comp_mode_frame = ctk.CTkFrame(tab)
        self.comp_mode_frame.pack(fill="x", pady=(8, 4), padx=0)
        ctk.CTkLabel(self.comp_mode_frame, text="Compression Mode",
                     font=ctk.CTkFont(size=13, weight="bold")
                     ).pack(anchor="w", padx=10, pady=(8, 4))

        self.comp_mode = ctk.StringVar(value="reduce")

        modes_row = ctk.CTkFrame(self.comp_mode_frame, fg_color="transparent")
        modes_row.pack(fill="x", padx=10, pady=(0, 8))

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

        size_col = ctk.CTkFrame(modes_row, fg_color="transparent")
        size_col.pack(side="left", expand=True, fill="x")
        ctk.CTkRadioButton(size_col, text="Target Size (GB)", variable=self.comp_mode,
                           value="target", command=self._mode_changed).pack(anchor="w")
        self.comp_target = ctk.CTkEntry(size_col, placeholder_text="e.g. 2.0", width=100)
        self.comp_target.pack(anchor="w", padx=24, pady=4)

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

        # ── Progress bar (shared by immediate + queue) ────────────────────
        self.comp_progress = ctk.CTkProgressBar(tab)
        self.comp_progress.pack(fill="x", pady=(6, 2))
        self.comp_progress.set(0)
        self.comp_status = ctk.CTkLabel(tab, text="", text_color="gray")
        self.comp_status.pack(anchor="w")

        # ── Button row ────────────────────────────────────────────────────
        btn_row = ctk.CTkFrame(tab, fg_color="transparent")
        btn_row.pack(fill="x", pady=(4, 4))
        self.comp_run_btn = ctk.CTkButton(btn_row, text="▶  Compress", width=160,
                                          height=38, font=ctk.CTkFont(size=14, weight="bold"),
                                          command=self._run_compress)
        self.comp_run_btn.pack(side="left")
        self.comp_add_btn = ctk.CTkButton(btn_row, text="+ Queue", width=100,
                                          height=38, fg_color="#555555", hover_color="#666666",
                                          command=self._comp_add_to_queue)
        self.comp_add_btn.pack(side="left", padx=8)
        self.comp_cancel_btn = ctk.CTkButton(btn_row, text="Cancel", width=100, height=38,
                                             fg_color="#c0392b", hover_color="#e74c3c",
                                             command=self._cancel_compress, state="disabled")
        self.comp_cancel_btn.pack(side="left")

        # ── Queue section (single-file mode only) ─────────────────────────
        self.comp_queue_section = ctk.CTkFrame(tab, fg_color="transparent")
        self.comp_queue_section.pack(fill="both", expand=True, pady=(4, 0))

        q_header = ctk.CTkFrame(self.comp_queue_section, fg_color="transparent")
        q_header.pack(fill="x")
        ctk.CTkLabel(q_header, text="Queue",
                     font=ctk.CTkFont(size=13, weight="bold")).pack(side="left")
        self.comp_q_start_btn = ctk.CTkButton(
            q_header, text="▶ Start", width=80, height=28,
            font=ctk.CTkFont(size=12), command=self._comp_queue_start)
        self.comp_q_start_btn.pack(side="left", padx=8)
        ctk.CTkButton(q_header, text="Clear Done", width=90, height=28,
                      fg_color="#555555", hover_color="#666666",
                      font=ctk.CTkFont(size=12),
                      command=self._comp_queue_clear_done).pack(side="right")

        self.comp_queue_frame = ctk.CTkScrollableFrame(self.comp_queue_section, height=100)
        self.comp_queue_frame.pack(fill="both", expand=True, pady=(4, 0))
        self._comp_queue_empty_lbl = ctk.CTkLabel(
            self.comp_queue_frame, text="No queued jobs. Use '+ Queue' to add compress jobs.",
            text_color="gray", justify="center")
        self._comp_queue_empty_lbl.pack(pady=20)

        self._mode_changed()
        self._comp_type_changed()

    # ── Compress form helpers ─────────────────────────────────────────────
    def _comp_type_changed(self):
        is_batch = self.comp_type.get() == "batch"
        if is_batch:
            self.comp_single_frame.pack_forget()
            self.comp_batch_frame.pack(fill="x", after=self.comp_single_frame.master.winfo_children()[0])
            self.comp_mode_frame.pack_forget()
            self.comp_add_btn.configure(state="disabled")
            self.comp_queue_section.pack_forget()
        else:
            self.comp_batch_frame.pack_forget()
            self.comp_single_frame.pack(fill="x", after=self.comp_single_frame.master.winfo_children()[0])
            self.comp_mode_frame.pack(fill="x", pady=(8, 4), padx=0,
                                      after=self.comp_single_frame)
            self.comp_add_btn.configure(state="normal")
            self.comp_queue_section.pack(fill="both", expand=True, pady=(4, 0))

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
            if not self.comp_output.get().strip():
                p = Path(path)
                self.comp_output.delete(0, "end")
                self.comp_output.insert(0, str(p.with_name(p.stem + "_compressed.mp4")))

    def _browse_comp_output(self):
        path = filedialog.asksaveasfilename(
            title="Save Compressed Video", defaultextension=".mp4",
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
        self.comp_run_btn.configure(state="disabled" if busy else "normal")
        self.comp_cancel_btn.configure(state="normal" if busy else "disabled")
        self.comp_q_start_btn.configure(state="disabled" if busy else "normal")

    def _cancel_compress(self):
        if hasattr(self, "_comp_ctx"):
            self._comp_ctx.cancel()

    # ── Read compress form into params ────────────────────────────────────
    def _read_comp_form(self):
        """Validate and return (params_dict, description) or (None, error_msg)."""
        src = self.comp_input.get().strip()
        dst = self.comp_output.get().strip()
        if not src or not os.path.isfile(src):
            return None, "Please select a valid input video file."
        if not dst:
            return None, "Please specify an output file path."
        if os.path.abspath(src) == os.path.abspath(dst):
            return None, "Output must be a different file from the input."

        mode = self.comp_mode.get()
        preset = self.comp_preset.get()
        params = {"src": src, "dst": dst, "mode": mode, "preset": preset}

        if mode == "reduce":
            v = int(self.comp_reduce.get())
            params["reduce_pct"] = v
            desc = f"Compress -{v}%: {Path(src).name}"
        elif mode == "target":
            try:
                v = float(self.comp_target.get())
                if v <= 0:
                    raise ValueError
            except (ValueError, TypeError):
                return None, "Enter a valid target size in GB (e.g. 2.0)."
            params["target_gb"] = v
            desc = f"Compress → {v:.1f} GB: {Path(src).name}"
        else:
            v = int(self.comp_crf.get())
            params["crf"] = v
            desc = f"Compress CRF {v}: {Path(src).name}"

        return params, desc

    # ── Run compress (immediate — adds to queue + auto-starts) ────────────
    def _run_compress(self):
        if self._comp_busy and self.comp_type.get() == "single":
            # Already running — just add to queue instead
            self._comp_add_to_queue()
            return

        ffmpeg = get_ffmpeg()
        if not ffmpeg:
            messagebox.showerror("Error", "FFmpeg not found.\nInstall it or run: pip install imageio-ffmpeg")
            return

        if self.comp_type.get() == "batch":
            self._run_batch_compress(ffmpeg)
        else:
            # Add to queue and start
            params, desc = self._read_comp_form()
            if params is None:
                messagebox.showerror("Error", desc)
                return
            job = QueueJob(description=desc, params=params)
            self._comp_queue_jobs.append(job)
            self._comp_queue_refresh()
            # Auto-clear output so next add gets a fresh name
            self.comp_output.delete(0, "end")
            self._comp_queue_start()

    # ── Add to queue (without starting) ───────────────────────────────────
    def _comp_add_to_queue(self):
        if self.comp_type.get() == "batch":
            return
        params, desc = self._read_comp_form()
        if params is None:
            messagebox.showerror("Error", desc)
            return
        job = QueueJob(description=desc, params=params)
        self._comp_queue_jobs.append(job)
        self._comp_queue_refresh()
        self._log(f"Queued: {desc}")
        # Clear output for next job
        self.comp_output.delete(0, "end")

    # ── Queue: start processing ───────────────────────────────────────────
    def _comp_queue_start(self):
        if self._comp_busy:
            return
        pending = [j for j in self._comp_queue_jobs if j.status == "Pending"]
        if not pending:
            messagebox.showinfo("Queue", "No pending jobs to process.")
            return
        ffmpeg = get_ffmpeg()
        if not ffmpeg:
            messagebox.showerror("Error", "FFmpeg not found.")
            return
        self._comp_ctx = TaskContext()
        self._set_comp_busy(True)
        self._log_clear()
        self._log(f"Starting compress queue: {len(pending)} job(s)")
        self.comp_progress.set(0)
        self.comp_status.configure(text="Starting queue…")
        threading.Thread(target=self._comp_queue_worker, args=(ffmpeg,), daemon=True).start()

    def _comp_queue_worker(self, ffmpeg):
        ctx = self._comp_ctx
        pending = [j for j in self._comp_queue_jobs if j.status == "Pending"]
        total = len(pending)

        for i, job in enumerate(pending, 1):
            if ctx.cancelled:
                job.status = "Cancelled"
                self._ui(lambda: (self._log("Queue cancelled."), self._comp_queue_refresh()))
                break

            job.status = "Running"
            self._ui(lambda j=job, idx=i: (
                self._log(f"\n──── [{idx}/{total}] {j.description} ────"),
                self._comp_queue_refresh(),
                self.comp_status.configure(text=f"Job {idx}/{total}: {j.description}"),
            ))

            try:
                success = self._comp_queue_run_job(ctx, ffmpeg, job)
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
                self._comp_queue_refresh(),
                self.comp_progress.set(idx / total),
            ))

        if not ctx.cancelled:
            done_n = sum(1 for j in pending if j.status == "Done")
            fail_n = sum(1 for j in pending if j.status == "Failed")
            self._ui(lambda: (
                self._log(f"\n═══ Queue done: {done_n}/{total} succeeded, {fail_n} failed ═══"),
                self.comp_progress.set(1.0),
                self.comp_status.configure(text=f"Queue done — {done_n}/{total} succeeded"),
                self._comp_queue_refresh(),
            ))
        self._ui(lambda: self._set_comp_busy(False))

    def _comp_queue_run_job(self, ctx, ffmpeg, job):
        """Run a single compress queue job. Returns True on success."""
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

        common_out = ["-map", "0:v:0", "-map", "0:a?",
                      "-c:a", "aac", "-b:a", f"{AUDIO_KBPS}k", "-movflags", "+faststart"]

        crf = p.get("crf")
        reduce_pct = p.get("reduce_pct")
        target_gb = p.get("target_gb")

        if reduce_pct is not None:
            target_gb = in_gb * (1 - reduce_pct / 100)

        if target_gb:
            if not duration:
                self._ui(lambda: self._log("  ERROR: Could not read duration."))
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
                                        progress_bar=self.comp_progress,
                                        status_label=self.comp_status):
                    return False
                if not self._run_ffmpeg(ctx, ffmpeg, base + p2 + extra + common_out + [str(dst_path)],
                                        duration, "Pass 2/2", cwd=tmp,
                                        progress_bar=self.comp_progress,
                                        status_label=self.comp_status):
                    return False
        else:
            args = ["-i", str(src_path), "-c:v", codec, "-crf", str(crf),
                    "-preset", preset] + extra + common_out + [str(dst_path)]
            if not self._run_ffmpeg(ctx, ffmpeg, args, duration, "Encoding",
                                    progress_bar=self.comp_progress,
                                    status_label=self.comp_status):
                return False

        if ctx.cancelled:
            return False
        out_gb = dst_path.stat().st_size / 1e9
        pct_smaller = (1 - out_gb / in_gb) * 100 if in_gb > 0 else 0
        self._ui(lambda: self._log(f"  ✓ {in_gb:.2f} GB → {out_gb:.2f} GB ({pct_smaller:.0f}% smaller)"))
        return True

    # ── Queue: UI refresh ─────────────────────────────────────────────────
    def _comp_queue_refresh(self):
        for w in self.comp_queue_frame.winfo_children():
            w.destroy()

        if not self._comp_queue_jobs:
            ctk.CTkLabel(self.comp_queue_frame,
                         text="No queued jobs. Use '+ Queue' to add compress jobs.",
                         text_color="gray", justify="center").pack(pady=20)
            return

        colors = {"Pending": "gray", "Running": "#3498db",
                  "Done": "#27ae60", "Failed": "#e74c3c", "Cancelled": "#f39c12"}

        for i, job in enumerate(self._comp_queue_jobs):
            row = ctk.CTkFrame(self.comp_queue_frame)
            row.pack(fill="x", pady=1)
            ctk.CTkLabel(row, text=f"#{i+1}", width=30,
                         font=ctk.CTkFont(size=11, weight="bold")).pack(side="left", padx=(6, 4))
            ctk.CTkLabel(row, text=job.description, anchor="w",
                         font=ctk.CTkFont(size=11)).pack(side="left", fill="x", expand=True, padx=4)
            status_text = job.status
            if job.status == "Done" and job.result:
                status_text = "✓ Done"
            ctk.CTkLabel(row, text=status_text, width=75,
                         text_color=colors.get(job.status, "gray"),
                         font=ctk.CTkFont(size=11, weight="bold")).pack(side="right", padx=(4, 6))
            if job.status == "Pending":
                jid = job.id
                ctk.CTkButton(row, text="✕", width=26, height=22,
                              fg_color="#555555", hover_color="#c0392b",
                              font=ctk.CTkFont(size=11),
                              command=lambda j=jid: self._comp_queue_remove(j)
                              ).pack(side="right", padx=2)

    def _comp_queue_remove(self, job_id):
        self._comp_queue_jobs = [j for j in self._comp_queue_jobs if j.id != job_id]
        self._comp_queue_refresh()

    def _comp_queue_clear_done(self):
        self._comp_queue_jobs = [j for j in self._comp_queue_jobs if j.status in ("Pending", "Running")]
        self._comp_queue_refresh()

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
        threading.Thread(target=self._batch_compress_worker,
                         args=(ffmpeg, src_dir, files), daemon=True).start()

    def _batch_compress_worker(self, ffmpeg, src_dir, files):
        ctx = self._comp_ctx
        dst_dir = src_dir / "out"
        dst_dir.mkdir(exist_ok=True)

        if has_encoder(ffmpeg, "hevc_nvenc"):
            enc_args = ["-c:v", "hevc_nvenc", "-cq", "30", "-preset", "p6", "-tune", "hq"]
            self._ui(lambda: self._log("Encoder: NVENC GPU (hevc_nvenc)"))
        elif has_encoder(ffmpeg, "libx265"):
            enc_args = ["-c:v", "libx265", "-crf", "26", "-preset", "medium", "-tag:v", "hvc1"]
            self._ui(lambda: self._log("Encoder: H.265 CPU (libx265) — NVENC not available"))
        else:
            enc_args = ["-c:v", "libx264", "-crf", "23", "-preset", "medium"]
            self._ui(lambda: self._log("Encoder: H.264 CPU (libx264)"))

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
                f"\n[{idx}/{total}] {name}  ({ig:.2f} GB)"))

            args = ["-i", str(f)] + enc_args + [
                "-c:a", "aac", "-b:a", "128k", "-movflags", "+faststart", str(tmp)]

            success = self._run_ffmpeg(ctx, ffmpeg, args, dur, f"[{i}/{total}]",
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
                        f"  ✓ {name}: {ig:.2f} GB → {og:.2f} GB"))
                except Exception as e:
                    failed.append(f.name)
                    self._ui(lambda name=f.name, err=e: self._log(f"  ✗ Rename failed: {name} — {err}"))
            else:
                failed.append(f.name)
                tmp.unlink(missing_ok=True)
                self._ui(lambda name=f.name: self._log(f"  ✗ Failed: {name}"))

            self._ui(lambda dc=done_count: (
                self.comp_progress.set(dc / total),
                self.comp_status.configure(text=f"Batch: {dc}/{total}, {len(failed)} failed"),
            ))

        if failed:
            failed_path = dst_dir / "failed.txt"
            with open(failed_path, "a") as log_f:
                for name in failed:
                    log_f.write(name + "\n")
            self._ui(lambda: self._log(f"\n{len(failed)} failures logged to {failed_path}"))

        if not ctx.cancelled:
            self._ui(lambda: (
                self._log(f"\n═══ Batch complete: {done_count}/{total} succeeded ═══"),
                self.comp_progress.set(1.0),
                self.comp_status.configure(text=f"Batch done — {done_count}/{total}"),
            ))
        self._ui(lambda: self._set_comp_busy(False))

    # ══════════════════════════════════════════════════════════════════════
    #  MERGE TAB  (parallel tasks with per-task pause/cancel)
    # ══════════════════════════════════════════════════════════════════════
    def _build_merge_tab(self):
        tab = self.tabs.add("  Merge Audio + Video  ")

        # ── Video input ───────────────────────────────────────────────────
        row = ctk.CTkFrame(tab, fg_color="transparent")
        row.pack(fill="x", pady=(10, 4))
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
        self.merge_output = ctk.CTkEntry(row, placeholder_text="Auto-filled from video (or Browse)…")
        self.merge_output.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_merge_output).pack(side="right")

        # ── Options ───────────────────────────────────────────────────────
        opts = ctk.CTkFrame(tab)
        opts.pack(fill="x", pady=(10, 4))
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

        # ── Button row ────────────────────────────────────────────────────
        btn_row = ctk.CTkFrame(tab, fg_color="transparent")
        btn_row.pack(fill="x", pady=(4, 4))
        ctk.CTkButton(btn_row, text="▶  Merge", width=160, height=38,
                      font=ctk.CTkFont(size=14, weight="bold"),
                      command=self._merge_start).pack(side="left")
        ctk.CTkButton(btn_row, text="Clear Done", width=100, height=38,
                      fg_color="#555555", hover_color="#666666",
                      command=self._merge_clear_done).pack(side="right")

        # ── Tasks header ──────────────────────────────────────────────────
        t_header = ctk.CTkFrame(tab, fg_color="transparent")
        t_header.pack(fill="x", pady=(4, 2))
        ctk.CTkLabel(t_header, text="Tasks",
                     font=ctk.CTkFont(size=13, weight="bold")).pack(side="left")
        self._merge_count_lbl = ctk.CTkLabel(t_header, text="", text_color="gray",
                                              font=ctk.CTkFont(size=11))
        self._merge_count_lbl.pack(side="left", padx=8)

        # ── Task list (scrollable) ────────────────────────────────────────
        self.merge_task_frame = ctk.CTkScrollableFrame(tab, height=200)
        self.merge_task_frame.pack(fill="both", expand=True, pady=(2, 0))
        self._merge_empty_lbl = ctk.CTkLabel(
            self.merge_task_frame,
            text="No tasks. Click '▶ Merge' to start a merge.\nMultiple merges run simultaneously.",
            text_color="gray", justify="center")
        self._merge_empty_lbl.pack(pady=30)

    # ── Merge tab helpers ─────────────────────────────────────────────────
    def _browse_merge_video(self):
        path = filedialog.askopenfilename(
            title="Select Video",
            filetypes=[("All files", "*.*"), ("Video files", " ".join(VIDEO_EXTS))]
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
            title="Save Merged File", defaultextension=".mp4",
            filetypes=[("All files", "*.*"), ("MP4", "*.mp4"), ("MKV", "*.mkv")]
        )
        if path:
            self.merge_output.delete(0, "end")
            self.merge_output.insert(0, path)

    def _auto_fill_merge_output(self):
        video = self.merge_video.get().strip()
        if video and os.path.isfile(video):
            p = Path(video)
            self.merge_output.delete(0, "end")
            self.merge_output.insert(0, str(p.with_name(p.stem + "_merged.mp4")))

    # ── Merge: start a new parallel task ──────────────────────────────────
    def _merge_start(self):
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
            messagebox.showerror("Error", "FFmpeg not found.")
            return

        shortest = bool(self.merge_shortest.get())
        bitrate = self.merge_bitrate.get()

        # Create task context and UI row
        ctx = TaskContext()
        task_id = uuid.uuid4().hex[:8]
        desc = f"{Path(video).name} + {Path(audio).name}"

        # Build the task card UI
        card = ctk.CTkFrame(self.merge_task_frame)
        card.pack(fill="x", pady=3, padx=2)

        # Top row: index, description, status, buttons
        top = ctk.CTkFrame(card, fg_color="transparent")
        top.pack(fill="x", padx=8, pady=(6, 2))

        idx = len(self._merge_tasks) + 1
        ctk.CTkLabel(top, text=f"#{idx}", width=30,
                     font=ctk.CTkFont(size=12, weight="bold")).pack(side="left")
        ctk.CTkLabel(top, text=desc, anchor="w",
                     font=ctk.CTkFont(size=12)).pack(side="left", fill="x", expand=True, padx=6)

        status_lbl = ctk.CTkLabel(top, text="Running", width=70, text_color="#3498db",
                                   font=ctk.CTkFont(size=11, weight="bold"))
        status_lbl.pack(side="right", padx=(4, 0))

        cancel_btn = ctk.CTkButton(top, text="✕", width=28, height=24,
                                    fg_color="#c0392b", hover_color="#e74c3c",
                                    font=ctk.CTkFont(size=11))
        cancel_btn.pack(side="right", padx=2)

        pause_btn = ctk.CTkButton(top, text="⏸", width=28, height=24,
                                   fg_color="#555555", hover_color="#666666",
                                   font=ctk.CTkFont(size=11))
        pause_btn.pack(side="right", padx=2)

        # Bottom row: progress bar + status text
        bot = ctk.CTkFrame(card, fg_color="transparent")
        bot.pack(fill="x", padx=8, pady=(0, 6))

        pbar = ctk.CTkProgressBar(bot, height=12)
        pbar.pack(side="left", fill="x", expand=True, padx=(0, 8))
        pbar.set(0)

        pbar_lbl = ctk.CTkLabel(bot, text="0%  Starting…", text_color="gray",
                                 font=ctk.CTkFont(size=11), width=200, anchor="w")
        pbar_lbl.pack(side="left")

        # Remove the empty label if present
        if self._merge_empty_lbl.winfo_exists():
            self._merge_empty_lbl.destroy()

        task = {
            "id": task_id, "ctx": ctx, "description": desc, "status": "Running",
            "card": card, "pbar": pbar, "pbar_lbl": pbar_lbl,
            "status_lbl": status_lbl, "pause_btn": pause_btn, "cancel_btn": cancel_btn,
        }
        self._merge_tasks.append(task)

        # Wire up pause/cancel buttons
        pause_btn.configure(command=lambda t=task: self._merge_toggle_pause(t))
        cancel_btn.configure(command=lambda t=task: self._merge_cancel_task(t))

        # Update count
        self._merge_update_count()

        # Log
        self._log(f"Merge started: {desc}")

        # Clear output for next task
        self.merge_output.delete(0, "end")

        # Start worker thread
        threading.Thread(
            target=self._merge_worker,
            args=(ffmpeg, video, audio, output, shortest, bitrate, task),
            daemon=True
        ).start()

    def _merge_worker(self, ffmpeg, video, audio, output, shortest, bitrate, task):
        ctx = task["ctx"]
        try:
            duration = probe_duration(ffmpeg, video)

            args = ["-i", video, "-i", audio,
                    "-map", "0:v:0", "-map", "1:a:0",
                    "-c:v", "copy", "-c:a", "aac", "-b:a", bitrate]
            if shortest:
                args.append("-shortest")
            args.append(output)

            success = self._run_ffmpeg(ctx, ffmpeg, args, duration, "Merging",
                                       progress_bar=task["pbar"],
                                       status_label=task["pbar_lbl"])

            if ctx.cancelled:
                task["status"] = "Cancelled"
                self._ui(lambda: self._merge_update_task_ui(task, "Cancelled", "#f39c12"))
            elif success:
                task["status"] = "Done"
                out_size = file_size_str(output)
                self._ui(lambda: (
                    self._merge_update_task_ui(task, f"✓ {out_size}", "#27ae60"),
                    task["pbar"].set(1.0),
                    task["pbar_lbl"].configure(text=f"100%  {out_size}"),
                    self._log(f"✓ Merge done: {task['description']} → {out_size}"),
                ))
            else:
                task["status"] = "Failed"
                self._ui(lambda: (
                    self._merge_update_task_ui(task, "Failed", "#e74c3c"),
                    self._log(f"✗ Merge failed: {task['description']}"),
                ))
        except Exception as e:
            task["status"] = "Failed"
            self._ui(lambda: (
                self._merge_update_task_ui(task, "Failed", "#e74c3c"),
                self._log(f"ERROR: {e}"),
            ))
        finally:
            self._ui(self._merge_update_count)

    def _merge_update_task_ui(self, task, status_text, color):
        """Update a task card's status badge and disable buttons when finished."""
        if not task["card"].winfo_exists():
            return
        task["status_lbl"].configure(text=status_text, text_color=color)
        if task["status"] in ("Done", "Failed", "Cancelled"):
            task["pause_btn"].configure(state="disabled")
            task["cancel_btn"].configure(state="disabled")

    def _merge_toggle_pause(self, task):
        ctx = task["ctx"]
        if ctx.paused:
            ctx.resume()
            task["status"] = "Running"
            task["pause_btn"].configure(text="⏸")
            task["status_lbl"].configure(text="Running", text_color="#3498db")
            self._log(f"▶ Resumed: {task['description']}")
        else:
            ctx.pause()
            task["status"] = "Paused"
            task["pause_btn"].configure(text="▶")
            task["status_lbl"].configure(text="Paused", text_color="#f39c12")
            self._log(f"⏸ Paused: {task['description']}")

    def _merge_cancel_task(self, task):
        task["ctx"].cancel()
        task["status"] = "Cancelled"
        self._merge_update_task_ui(task, "Cancelled", "#f39c12")
        self._log(f"✕ Cancelled: {task['description']}")

    def _merge_clear_done(self):
        keep = []
        for t in self._merge_tasks:
            if t["status"] in ("Running", "Paused"):
                keep.append(t)
            else:
                if t["card"].winfo_exists():
                    t["card"].destroy()
        self._merge_tasks = keep
        self._merge_update_count()
        if not self._merge_tasks:
            self._merge_empty_lbl = ctk.CTkLabel(
                self.merge_task_frame,
                text="No tasks. Click '▶ Merge' to start a merge.\nMultiple merges run simultaneously.",
                text_color="gray", justify="center")
            self._merge_empty_lbl.pack(pady=30)

    def _merge_update_count(self):
        running = sum(1 for t in self._merge_tasks if t["status"] in ("Running", "Paused"))
        done = sum(1 for t in self._merge_tasks if t["status"] == "Done")
        total = len(self._merge_tasks)
        if total:
            self._merge_count_lbl.configure(text=f"{running} running, {done} done, {total} total")
        else:
            self._merge_count_lbl.configure(text="")

    # ══════════════════════════════════════════════════════════════════════
    #  JOIN CLIPS TAB  (concatenate 2+ videos into one)
    # ══════════════════════════════════════════════════════════════════════
    def _build_concat_tab(self):
        tab = self.tabs.add("  Join Clips  ")

        # ── File list section ─────────────────────────────────────────────
        list_header = ctk.CTkFrame(tab, fg_color="transparent")
        list_header.pack(fill="x", pady=(6, 2))
        ctk.CTkLabel(list_header, text="Video Clips (drag order = join order)",
                     font=ctk.CTkFont(size=13, weight="bold")).pack(side="left")
        self._concat_count_lbl = ctk.CTkLabel(list_header, text="0 files",
                                               text_color="gray",
                                               font=ctk.CTkFont(size=11))
        self._concat_count_lbl.pack(side="left", padx=10)

        # ── Buttons row: Add / Remove / Move ──────────────────────────────
        btn_bar = ctk.CTkFrame(tab, fg_color="transparent")
        btn_bar.pack(fill="x", pady=(2, 4))
        ctk.CTkButton(btn_bar, text="+ Add Files", width=110, height=32,
                      command=self._concat_add_files).pack(side="left")
        ctk.CTkButton(btn_bar, text="Remove", width=80, height=32,
                      fg_color="#c0392b", hover_color="#e74c3c",
                      command=self._concat_remove).pack(side="left", padx=4)
        ctk.CTkButton(btn_bar, text="▲ Up", width=60, height=32,
                      fg_color="#555555", hover_color="#666666",
                      command=self._concat_move_up).pack(side="left", padx=2)
        ctk.CTkButton(btn_bar, text="▼ Down", width=70, height=32,
                      fg_color="#555555", hover_color="#666666",
                      command=self._concat_move_down).pack(side="left", padx=2)
        ctk.CTkButton(btn_bar, text="Clear All", width=80, height=32,
                      fg_color="#555555", hover_color="#666666",
                      command=self._concat_clear_all).pack(side="right")

        # ── Scrollable file list ──────────────────────────────────────────
        self.concat_list_frame = ctk.CTkScrollableFrame(tab, height=180)
        self.concat_list_frame.pack(fill="both", expand=True, pady=(0, 4))
        self._concat_empty_lbl = ctk.CTkLabel(
            self.concat_list_frame,
            text="No clips added.\nClick '+ Add Files' to select videos to join.",
            text_color="gray", justify="center")
        self._concat_empty_lbl.pack(pady=30)
        self._concat_selected_idx: int | None = None

        # ── Output row ────────────────────────────────────────────────────
        row = ctk.CTkFrame(tab, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text="Output File:", width=100, anchor="w").pack(side="left")
        self.concat_output = ctk.CTkEntry(row, placeholder_text="Auto-filled (or Browse)…")
        self.concat_output.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_concat_output).pack(side="right")

        # ── Options ───────────────────────────────────────────────────────
        opts = ctk.CTkFrame(tab)
        opts.pack(fill="x", pady=(4, 4))
        opts_inner = ctk.CTkFrame(opts, fg_color="transparent")
        opts_inner.pack(fill="x", padx=10, pady=8)
        self.concat_reencode = ctk.CTkCheckBox(
            opts_inner,
            text="Force re-encode  (only if clips have different codecs/resolutions)")
        self.concat_reencode.pack(side="left")
        ctk.CTkLabel(opts_inner, text="Default: Instant lossless copy (original quality)",
                     text_color="gray").pack(side="right")

        # ── Progress ──────────────────────────────────────────────────────
        self.concat_progress = ctk.CTkProgressBar(tab)
        self.concat_progress.pack(fill="x", pady=(6, 2))
        self.concat_progress.set(0)
        self.concat_status = ctk.CTkLabel(tab, text="", text_color="gray")
        self.concat_status.pack(anchor="w")

        # ── Action buttons ────────────────────────────────────────────────
        action_row = ctk.CTkFrame(tab, fg_color="transparent")
        action_row.pack(fill="x", pady=(4, 4))
        self.concat_run_btn = ctk.CTkButton(
            action_row, text="▶  Join", width=160, height=38,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._concat_start)
        self.concat_run_btn.pack(side="left")
        self.concat_cancel_btn = ctk.CTkButton(
            action_row, text="Cancel", width=100, height=38,
            fg_color="#c0392b", hover_color="#e74c3c",
            command=self._concat_cancel, state="disabled")
        self.concat_cancel_btn.pack(side="left", padx=8)

    # ── Concat: file management ───────────────────────────────────────────
    def _concat_add_files(self):
        paths = filedialog.askopenfilenames(
            title="Select Video Clips",
            filetypes=[("All files", "*.*"), ("Video files", " ".join(VIDEO_EXTS))]
        )
        if paths:
            self._concat_files.extend(paths)
            self._concat_refresh_list()
            self._concat_auto_output()

    def _concat_remove(self):
        if self._concat_selected_idx is not None and 0 <= self._concat_selected_idx < len(self._concat_files):
            del self._concat_files[self._concat_selected_idx]
            self._concat_selected_idx = None
            self._concat_refresh_list()

    def _concat_move_up(self):
        idx = self._concat_selected_idx
        if idx is not None and idx > 0:
            self._concat_files[idx - 1], self._concat_files[idx] = \
                self._concat_files[idx], self._concat_files[idx - 1]
            self._concat_selected_idx = idx - 1
            self._concat_refresh_list()

    def _concat_move_down(self):
        idx = self._concat_selected_idx
        if idx is not None and idx < len(self._concat_files) - 1:
            self._concat_files[idx], self._concat_files[idx + 1] = \
                self._concat_files[idx + 1], self._concat_files[idx]
            self._concat_selected_idx = idx + 1
            self._concat_refresh_list()

    def _concat_clear_all(self):
        self._concat_files.clear()
        self._concat_selected_idx = None
        self._concat_refresh_list()

    def _concat_select(self, idx):
        self._concat_selected_idx = idx
        self._concat_refresh_list()

    def _concat_refresh_list(self):
        for w in self.concat_list_frame.winfo_children():
            w.destroy()

        if not self._concat_files:
            self._concat_empty_lbl = ctk.CTkLabel(
                self.concat_list_frame,
                text="No clips added.\nClick '+ Add Files' to select videos to join.",
                text_color="gray", justify="center")
            self._concat_empty_lbl.pack(pady=30)
            self._concat_count_lbl.configure(text="0 files")
            return

        self._concat_count_lbl.configure(text=f"{len(self._concat_files)} file(s)")

        for i, fpath in enumerate(self._concat_files):
            is_sel = (i == self._concat_selected_idx)
            fg = "#2a4d6e" if is_sel else "transparent"
            row = ctk.CTkFrame(self.concat_list_frame, fg_color=fg, corner_radius=4)
            row.pack(fill="x", pady=1, padx=2)
            row.bind("<Button-1>", lambda e, idx=i: self._concat_select(idx))

            lbl_num = ctk.CTkLabel(row, text=f"{i+1}.", width=30,
                                    font=ctk.CTkFont(size=12, weight="bold"))
            lbl_num.pack(side="left", padx=(6, 4))
            lbl_num.bind("<Button-1>", lambda e, idx=i: self._concat_select(idx))

            name = Path(fpath).name
            try:
                size = file_size_str(fpath)
            except Exception:
                size = ""
            display = f"{name}  ({size})" if size else name
            lbl = ctk.CTkLabel(row, text=display, anchor="w",
                               font=ctk.CTkFont(size=12))
            lbl.pack(side="left", fill="x", expand=True, padx=4)
            lbl.bind("<Button-1>", lambda e, idx=i: self._concat_select(idx))

    def _concat_auto_output(self):
        if self._concat_files and not self.concat_output.get().strip():
            first = Path(self._concat_files[0])
            ext = first.suffix or ".mp4"
            out = first.with_name(first.stem + "_joined" + ext)
            self.concat_output.delete(0, "end")
            self.concat_output.insert(0, str(out))

    def _browse_concat_output(self):
        path = filedialog.asksaveasfilename(
            title="Save Joined Video", defaultextension=".mp4",
            filetypes=[("All files", "*.*"), ("MP4", "*.mp4"), ("MKV", "*.mkv")]
        )
        if path:
            self.concat_output.delete(0, "end")
            self.concat_output.insert(0, path)

    # ── Concat: start / cancel ────────────────────────────────────────────
    def _set_concat_busy(self, busy: bool):
        self._concat_busy = busy
        self.concat_run_btn.configure(state="disabled" if busy else "normal")
        self.concat_cancel_btn.configure(state="normal" if busy else "disabled")

    def _concat_cancel(self):
        if hasattr(self, "_concat_ctx"):
            self._concat_ctx.cancel()

    def _concat_start(self):
        if self._concat_busy:
            return
        if len(self._concat_files) < 2:
            messagebox.showerror("Error", "Add at least 2 video clips to join.")
            return
        output = self.concat_output.get().strip()
        if not output:
            messagebox.showerror("Error", "Please specify an output file path.")
            return
        # Verify all files exist
        for f in self._concat_files:
            if not os.path.isfile(f):
                messagebox.showerror("Error", f"File not found:\n{f}")
                return

        ffmpeg = get_ffmpeg()
        if not ffmpeg:
            messagebox.showerror("Error", "FFmpeg not found.")
            return

        reencode = bool(self.concat_reencode.get())
        self._concat_ctx = TaskContext()
        self._set_concat_busy(True)
        self._log_clear()
        self._log(f"Join: {len(self._concat_files)} clips → {Path(output).name}")
        self.concat_progress.set(0)
        self.concat_status.configure(text="Starting…")

        threading.Thread(
            target=self._concat_worker,
            args=(ffmpeg, list(self._concat_files), output, reencode),
            daemon=True
        ).start()

    def _concat_worker(self, ffmpeg, files, output, reencode):
        ctx = self._concat_ctx
        try:
            # Probe all clip durations in parallel for fast startup
            with ThreadPoolExecutor(max_workers=min(len(files), 8)) as pool:
                durations = list(pool.map(lambda f: probe_duration(ffmpeg, f), files))
            total_dur = sum(durations)
            for f, d in zip(files, durations):
                self._ui(lambda name=Path(f).name, dur=d: self._log(
                    f"  {name}: {fmt_time(dur)}"))
            self._ui(lambda td=total_dur: self._log(
                f"  Total duration: {fmt_time(td)}"))

            # Build concat list file
            with tempfile.NamedTemporaryFile(mode="w", suffix=".txt",
                                              delete=False, encoding="utf-8") as tf:
                for f in files:
                    safe = f.replace("'", "'\\''")
                    tf.write(f"file '{safe}'\n")
                concat_list = tf.name

            try:
                if reencode:
                    # Re-encode: prefer GPU NVENC for max speed, fallback to fast CPU
                    if has_encoder(ffmpeg, "h264_nvenc"):
                        enc = ["-c:v", "h264_nvenc", "-cq", "20", "-preset", "p4"]
                        enc_name = "NVENC H.264 GPU"
                    elif has_encoder(ffmpeg, "hevc_nvenc"):
                        enc = ["-c:v", "hevc_nvenc", "-cq", "22", "-preset", "p4"]
                        enc_name = "NVENC HEVC GPU"
                    else:
                        enc = ["-c:v", "libx264", "-crf", "20", "-preset", "veryfast"]
                        enc_name = "libx264 veryfast CPU"
                    args = ["-f", "concat", "-safe", "0", "-i", concat_list] + enc + [
                        "-c:a", "aac", "-b:a", "192k", output]
                    self._ui(lambda en=enc_name: self._log(f"  Mode: Re-encode ({en})"))
                else:
                    # Pure lossless stream copy — max disk/I/O speed, zero quality loss
                    out_ext = Path(output).suffix.lower()
                    if out_ext == ".mp4":
                        # Drop subtitles/attachments that .mp4 cannot mux cleanly
                        map_args = ["-map", "0:v:0", "-map", "0:a?", "-sn", "-dn"]
                    else:
                        map_args = ["-map", "0"]
                    args = ["-f", "concat", "-safe", "0", "-i", concat_list] + map_args + [
                        "-c", "copy", output]
                    self._ui(lambda: self._log("  Mode: Lossless stream copy (max speed, original quality)"))

                success = self._run_ffmpeg(ctx, ffmpeg, args, total_dur, "Joining",
                                           progress_bar=self.concat_progress,
                                           status_label=self.concat_status)
            finally:
                try:
                    os.unlink(concat_list)
                except Exception:
                    pass

            if ctx.cancelled:
                self._ui(lambda: (
                    self._log("Join cancelled."),
                    self.concat_status.configure(text="Cancelled"),
                ))
            elif success:
                out_size = file_size_str(output)
                self._ui(lambda: (
                    self._log(f"\n✓ Joined {len(files)} clips → {out_size}"),
                    self.concat_progress.set(1.0),
                    self.concat_status.configure(text=f"Done — {out_size}"),
                ))
            else:
                self._ui(lambda: (
                    self._log("✗ Join failed — see log above."),
                    self.concat_status.configure(text="Failed"),
                ))
        except Exception as e:
            self._ui(lambda err=e: (
                self._log(f"ERROR: {err}"),
                self.concat_status.configure(text="Failed"),
            ))
        finally:
            self._ui(lambda: self._set_concat_busy(False))

    # ══════════════════════════════════════════════════════════════════════
    #  MP4 TO MP3 CONVERTER TAB  (single file or batch folder)
    # ══════════════════════════════════════════════════════════════════════
    def _build_mp3_tab(self):
        tab = self.tabs.add("  MP4 to MP3  ")

        # ── Single / Batch toggle ─────────────────────────────────────────
        toggle_row = ctk.CTkFrame(tab, fg_color="transparent")
        toggle_row.pack(fill="x", pady=(6, 4))
        self.mp3_type = ctk.StringVar(value="single")
        ctk.CTkRadioButton(toggle_row, text="Single File", variable=self.mp3_type,
                           value="single", command=self._mp3_type_changed).pack(side="left", padx=(0, 16))
        ctk.CTkRadioButton(toggle_row, text="Batch Folder (convert all videos)",
                           variable=self.mp3_type, value="batch",
                           command=self._mp3_type_changed).pack(side="left")

        # ── Single-file frame ─────────────────────────────────────────────
        self.mp3_single_frame = ctk.CTkFrame(tab, fg_color="transparent")
        self.mp3_single_frame.pack(fill="x")

        row = ctk.CTkFrame(self.mp3_single_frame, fg_color="transparent")
        row.pack(fill="x", pady=(4, 4))
        ctk.CTkLabel(row, text="Input Video:", width=100, anchor="w").pack(side="left")
        self.mp3_input = ctk.CTkEntry(row, placeholder_text="Select video file…")
        self.mp3_input.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_mp3_input).pack(side="right")

        row = ctk.CTkFrame(self.mp3_single_frame, fg_color="transparent")
        row.pack(fill="x", pady=4)
        ctk.CTkLabel(row, text="Output MP3:", width=100, anchor="w").pack(side="left")
        self.mp3_output = ctk.CTkEntry(row, placeholder_text="Auto-filled from input (or Browse)…")
        self.mp3_output.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_mp3_output).pack(side="right")

        # ── Batch-folder frame (hidden by default) ────────────────────────
        self.mp3_batch_frame = ctk.CTkFrame(tab, fg_color="transparent")

        row = ctk.CTkFrame(self.mp3_batch_frame, fg_color="transparent")
        row.pack(fill="x", pady=(4, 4))
        ctk.CTkLabel(row, text="Folder:", width=100, anchor="w").pack(side="left")
        self.mp3_folder = ctk.CTkEntry(row, placeholder_text="Select folder with videos…")
        self.mp3_folder.pack(side="left", fill="x", expand=True, padx=(4, 4))
        ctk.CTkButton(row, text="Browse", width=80,
                      command=self._browse_mp3_folder).pack(side="right")

        ctk.CTkLabel(self.mp3_batch_frame,
                     text="Converts all video files → subfolder 'mp3/'.  Skips already-converted files.",
                     text_color="gray", wraplength=650, justify="left"
                     ).pack(anchor="w", pady=(2, 4))

        # ── Audio options ─────────────────────────────────────────────────
        opts = ctk.CTkFrame(tab)
        opts.pack(fill="x", pady=(10, 4))
        ctk.CTkLabel(opts, text="Audio Quality", font=ctk.CTkFont(size=13, weight="bold")
                     ).pack(anchor="w", padx=10, pady=(8, 4))
        opts_inner = ctk.CTkFrame(opts, fg_color="transparent")
        opts_inner.pack(fill="x", padx=10, pady=(0, 10))
        ctk.CTkLabel(opts_inner, text="MP3 Bitrate:", anchor="w").pack(side="left", padx=(0, 8))
        self.mp3_bitrate = ctk.CTkComboBox(
            opts_inner,
            values=["128k", "192k", "256k", "320k", "VBR Best (~245k)"],
            width=160, state="readonly")
        self.mp3_bitrate.set("192k")
        self.mp3_bitrate.pack(side="left")
        ctk.CTkLabel(opts_inner, text="(higher bitrate → better audio quality)",
                     text_color="gray").pack(side="left", padx=12)

        # ── Progress ──────────────────────────────────────────────────────
        self.mp3_progress = ctk.CTkProgressBar(tab)
        self.mp3_progress.pack(fill="x", pady=(10, 2))
        self.mp3_progress.set(0)
        self.mp3_status = ctk.CTkLabel(tab, text="", text_color="gray")
        self.mp3_status.pack(anchor="w")

        # ── Action buttons ────────────────────────────────────────────────
        action_row = ctk.CTkFrame(tab, fg_color="transparent")
        action_row.pack(fill="x", pady=(6, 4))
        self.mp3_run_btn = ctk.CTkButton(
            action_row, text="▶  Convert to MP3", width=170, height=38,
            font=ctk.CTkFont(size=14, weight="bold"),
            command=self._mp3_start)
        self.mp3_run_btn.pack(side="left")
        self.mp3_cancel_btn = ctk.CTkButton(
            action_row, text="Cancel", width=100, height=38,
            fg_color="#c0392b", hover_color="#e74c3c",
            command=self._mp3_cancel, state="disabled")
        self.mp3_cancel_btn.pack(side="left", padx=8)

        self._mp3_type_changed()

    def _mp3_type_changed(self):
        if self.mp3_type.get() == "batch":
            self.mp3_single_frame.pack_forget()
            self.mp3_batch_frame.pack(fill="x", after=self.mp3_single_frame.master.winfo_children()[0])
        else:
            self.mp3_batch_frame.pack_forget()
            self.mp3_single_frame.pack(fill="x", after=self.mp3_single_frame.master.winfo_children()[0])

    def _browse_mp3_input(self):
        path = filedialog.askopenfilename(
            title="Select Video",
            filetypes=[("All files", "*.*"), ("Video files", " ".join(VIDEO_EXTS))]
        )
        if path:
            self.mp3_input.delete(0, "end")
            self.mp3_input.insert(0, path)
            p = Path(path)
            self.mp3_output.delete(0, "end")
            self.mp3_output.insert(0, str(p.with_name(p.stem + ".mp3")))

    def _browse_mp3_output(self):
        path = filedialog.asksaveasfilename(
            title="Save MP3 File", defaultextension=".mp3",
            filetypes=[("All files", "*.*"), ("MP3", "*.mp3")]
        )
        if path:
            self.mp3_output.delete(0, "end")
            self.mp3_output.insert(0, path)

    def _browse_mp3_folder(self):
        path = filedialog.askdirectory(title="Select Folder with Videos")
        if path:
            self.mp3_folder.delete(0, "end")
            self.mp3_folder.insert(0, path)

    def _set_mp3_busy(self, busy: bool):
        self._mp3_busy = busy
        self.mp3_run_btn.configure(state="disabled" if busy else "normal")
        self.mp3_cancel_btn.configure(state="normal" if busy else "disabled")

    def _mp3_cancel(self):
        if hasattr(self, "_mp3_ctx"):
            self._mp3_ctx.cancel()

    def _mp3_quality_args(self) -> list[str]:
        val = self.mp3_bitrate.get()
        if val.startswith("VBR"):
            return ["-q:a", "0"]
        return ["-b:a", val]

    def _mp3_start(self):
        if self._mp3_busy:
            return
        ffmpeg = get_ffmpeg()
        if not ffmpeg:
            messagebox.showerror("Error", "FFmpeg not found.\nInstall it or run: pip install imageio-ffmpeg")
            return

        q_args = self._mp3_quality_args()

        if self.mp3_type.get() == "batch":
            folder = self.mp3_folder.get().strip()
            if not folder or not os.path.isdir(folder):
                messagebox.showerror("Error", "Please select a valid folder.")
                return
            src_dir = Path(folder)
            exts = {e.lstrip("*").lower() for e in VIDEO_EXTS}
            files = sorted(f for f in src_dir.iterdir() if f.is_file() and f.suffix.lower() in exts)
            if not files:
                messagebox.showerror("Error", "No video files found in that folder.")
                return
            self._mp3_ctx = TaskContext()
            self._set_mp3_busy(True)
            self._log_clear()
            self._log(f"Batch MP4 → MP3: {folder}  ({len(files)} file(s))")
            self.mp3_progress.set(0)
            self.mp3_status.configure(text="Starting batch…")
            threading.Thread(
                target=self._mp3_batch_worker,
                args=(ffmpeg, src_dir, files, q_args),
                daemon=True
            ).start()
        else:
            src = self.mp3_input.get().strip()
            dst = self.mp3_output.get().strip()
            if not src or not os.path.isfile(src):
                messagebox.showerror("Error", "Please select a valid input video file.")
                return
            if not dst:
                messagebox.showerror("Error", "Please specify an output MP3 file path.")
                return
            self._mp3_ctx = TaskContext()
            self._set_mp3_busy(True)
            self._log_clear()
            self._log(f"MP4 → MP3: {Path(src).name} → {Path(dst).name}")
            self.mp3_progress.set(0)
            self.mp3_status.configure(text="Starting…")
            threading.Thread(
                target=self._mp3_single_worker,
                args=(ffmpeg, src, dst, q_args),
                daemon=True
            ).start()

    def _mp3_single_worker(self, ffmpeg, src, dst, q_args):
        ctx = self._mp3_ctx
        try:
            dur = probe_duration(ffmpeg, src)
            args = ["-i", src, "-vn", "-c:a", "libmp3lame"] + q_args + [dst]
            success = self._run_ffmpeg(ctx, ffmpeg, args, dur, "Converting",
                                       progress_bar=self.mp3_progress,
                                       status_label=self.mp3_status)
            if ctx.cancelled:
                self._ui(lambda: (
                    self._log("MP3 conversion cancelled."),
                    self.mp3_status.configure(text="Cancelled"),
                ))
            elif success:
                out_size = file_size_str(dst)
                self._ui(lambda: (
                    self._log(f"✓ Converted → {Path(dst).name} ({out_size})"),
                    self.mp3_progress.set(1.0),
                    self.mp3_status.configure(text=f"Done — {out_size}"),
                ))
            else:
                self._ui(lambda: (
                    self._log("✗ Conversion failed — see log above."),
                    self.mp3_status.configure(text="Failed"),
                ))
        except Exception as e:
            self._ui(lambda err=e: (
                self._log(f"ERROR: {err}"),
                self.mp3_status.configure(text="Failed"),
            ))
        finally:
            self._ui(lambda: self._set_mp3_busy(False))

    def _mp3_batch_worker(self, ffmpeg, src_dir, files, q_args):
        ctx = self._mp3_ctx
        dst_dir = src_dir / "mp3"
        dst_dir.mkdir(exist_ok=True)
        total = len(files)
        done_count = 0
        failed = 0

        for i, f in enumerate(files, 1):
            if ctx.cancelled:
                self._ui(lambda: self._log("Batch MP3 conversion cancelled."))
                break
            out = dst_dir / (f.stem + ".mp3")
            if out.exists():
                done_count += 1
                self._ui(lambda name=f.name, dc=done_count: (
                    self._log(f"  Skipping (exists): {name}"),
                    self.mp3_progress.set(dc / total),
                    self.mp3_status.configure(text=f"Batch: {dc}/{total} complete"),
                ))
                continue

            tmp = dst_dir / (f.stem + ".part.mp3")
            dur = probe_duration(ffmpeg, str(f))
            self._ui(lambda name=f.name, idx=i: self._log(f"\n[{idx}/{total}] {name}"))

            args = ["-i", str(f), "-vn", "-c:a", "libmp3lame"] + q_args + [str(tmp)]
            success = self._run_ffmpeg(ctx, ffmpeg, args, dur, f"[{i}/{total}]",
                                       progress_bar=self.mp3_progress,
                                       status_label=self.mp3_status)
            if ctx.cancelled:
                tmp.unlink(missing_ok=True)
                break

            if success:
                try:
                    tmp.replace(out)
                    done_count += 1
                    out_size = file_size_str(str(out))
                    self._ui(lambda name=out.name, sz=out_size: self._log(f"  ✓ {name} ({sz})"))
                except Exception as e:
                    failed += 1
                    self._ui(lambda name=f.name, err=e: self._log(f"  ✗ Rename failed: {name} — {err}"))
            else:
                failed += 1
                tmp.unlink(missing_ok=True)
                self._ui(lambda name=f.name: self._log(f"  ✗ Failed: {name}"))

            self._ui(lambda dc=done_count, fl=failed: (
                self.mp3_progress.set(dc / total),
                self.mp3_status.configure(text=f"Batch: {dc}/{total}, {fl} failed"),
            ))

        if not ctx.cancelled:
            self._ui(lambda: (
                self._log(f"\n═══ Batch MP3 complete: {done_count}/{total} succeeded, {failed} failed ═══"),
                self.mp3_progress.set(1.0),
                self.mp3_status.configure(text=f"Batch done — {done_count}/{total}"),
            ))
        self._ui(lambda: self._set_mp3_busy(False))

    # ══════════════════════════════════════════════════════════════════════
    #  SHARED FFmpeg runner  (high-perf: -threads 0, HIGH_PRIORITY_CLASS)
    # ══════════════════════════════════════════════════════════════════════
    def _run_ffmpeg(self, ctx: TaskContext, ffmpeg, args, duration, label,
                    cwd=None, progress_bar=None, status_label=None) -> bool:
        """Run a single ffmpeg command with progress tracking. Returns True on success."""
        cmd = [ffmpeg, "-y", "-threads", "0"] + args
        # Insert progress flags before the last arg (output)
        cmd = cmd[:-1] + ["-progress", "pipe:1", "-nostats", cmd[-1]]
        started = time.time()
        last_ui_update = 0.0

        with tempfile.TemporaryFile() as err:
            proc = subprocess.Popen(
                cmd, stdout=subprocess.PIPE, stderr=err,
                cwd=cwd, creationflags=_FF_FLAGS,
            )
            ctx.proc = proc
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
                                continue
                            last_ui_update = now
                            pct = min(done_sec / duration, 1.0)
                            elapsed = now - started - ctx.pause_total
                            eta = (elapsed / pct - elapsed) if pct > 0.01 else 0
                            if progress_bar and status_label:
                                self._ui(lambda p=pct, d=done_sec, e=eta, pb=progress_bar, sl=status_label: (
                                    pb.set(p) if pb.winfo_exists() else None,
                                    sl.configure(
                                        text=f"{label}  {p*100:5.1f}%  "
                                             f"{fmt_time(d)}/{fmt_time(duration)}  ETA {fmt_time(e)}"
                                    ) if sl.winfo_exists() else None,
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
