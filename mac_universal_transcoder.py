"""
video_transcoder_v5.py
影片轉檔工具 V5.2 專業版 - 針對 Intel Xeon Silver 4114 + NVIDIA Quadro P2000 最佳化
- 不內建 ffmpeg，自動讀取程式同目錄下的 ffmpeg.exe / ffprobe.exe
- 預設啟用 NVIDIA NVENC 硬體加速，支援手動切換 GPU / CPU
"""

import os
import sys
import re
import json
import time
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

if getattr(sys, 'frozen', False):
    BUNDLE_DIR = os.path.dirname(sys.executable)
    os.environ["PATH"] = BUNDLE_DIR + os.pathsep + os.environ.get("PATH", "")
    meipass = sys._MEIPASS if hasattr(sys, '_MEIPASS') else BUNDLE_DIR
    os.environ['TKDND_LIBRARY'] = os.path.join(meipass, 'tkinterdnd2')
else:
    BUNDLE_DIR = os.path.dirname(os.path.abspath(__file__))

from tkinterdnd2 import DND_FILES, TkinterDnD

# 強制優先讀取與程式同一資料夾內的 ffmpeg.exe / ffprobe.exe
def get_binary_path(name):
    exe_name = f"{name}.exe" if sys.platform == "win32" else name
    local_path = os.path.join(BUNDLE_DIR, exe_name)
    if os.path.exists(local_path):
        return local_path
    return name

FFMPEG_BIN = get_binary_path("ffmpeg")
FFPROBE_BIN = get_binary_path("ffprobe")

CREATE_NO_WINDOW = 0x08000000 if sys.platform == "win32" else 0
VALID_EXTS = ('.mp4', '.mov', '.mkv', '.avi', '.mpeg', '.mpg', '.mxf', '.ts', '.mts', '.wmv')


def format_duration(seconds):
    try:
        s = int(float(seconds))
        h, rem = divmod(s, 3600)
        m, sec = divmod(rem, 60)
        return f"{h:02d}:{m:02d}:{sec:02d}"
    except Exception:
        return "00:00:00"


def format_size(bytes_size):
    try:
        b = float(bytes_size)
        if b >= 1024 ** 3:
            return f"{b / (1024 ** 3):.2f} GB"
        elif b >= 1024 ** 2:
            return f"{b / (1024 ** 2):.1f} MB"
        return f"{b / 1024:.0f} KB"
    except Exception:
        return "--"


def probe_video_info(file_path):
    """使用 ffprobe 取得影片完整資訊"""
    info = {
        "path": file_path,
        "name": os.path.basename(file_path),
        "duration_sec": 1.0,
        "duration_str": "--:--:--",
        "size_str": format_size(os.path.getsize(file_path)) if os.path.exists(file_path) else "--",
        "resolution": "--",
        "fps": "--",
        "v_codec": "--",
        "a_codec": "--",
        "bitrate": "--"
    }
    cmd = [
        FFPROBE_BIN, "-v", "quiet", "-print_format", "json",
        "-show_format", "-show_streams", file_path
    ]
    try:
        out = subprocess.check_output(cmd, creationflags=CREATE_NO_WINDOW, stderr=subprocess.DEVNULL)
        data = json.loads(out.decode("utf-8", errors="ignore"))
        fmt = data.get("format", {})
        dur = float(fmt.get("duration", 0))
        if dur > 0:
            info["duration_sec"] = dur
            info["duration_str"] = format_duration(dur)
        br = fmt.get("bit_rate")
        if br:
            info["bitrate"] = f"{int(br) // 1000} kbps"

        for st in data.get("streams", []):
            codec_type = st.get("codec_type")
            if codec_type == "video" and info["v_codec"] == "--":
                info["v_codec"] = st.get("codec_name", "--")
                w, h = st.get("width"), st.get("height")
                if w and h:
                    info["resolution"] = f"{w}x{h}"
                r_fps = st.get("r_frame_rate", "0/1")
                if "/" in r_fps:
                    num, den = r_fps.split("/")
                    if float(den) > 0:
                        info["fps"] = f"{float(num) / float(den):.2f}"
            elif codec_type == "audio" and info["a_codec"] == "--":
                info["a_codec"] = st.get("codec_name", "--")
    except Exception:
        pass
    return info


class TranscoderV5App(TkinterDnD.Tk):
    def __init__(self):
        super().__init__()
        self.title("影片轉檔工具 V5.2 專業版")
        self.geometry("1120x740")
        self.configure(bg="#f0f0f0")

        self.jobs = []
        self.is_running = False
        self.stop_requested = False
        self.current_process = None
        self.time_pattern = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")

        self._build_ui()

    def _build_ui(self):
        # 標題
        tk.Label(self, text="影片轉檔工具 V5.2 專業版", font=("Microsoft JhengHei", 18, "bold"), bg="#f0f0f0").pack(anchor="w", padx=12, pady=(10, 4))

        # 頂部按鈕列
        top_btn_frame = tk.Frame(self, bg="#f0f0f0")
        top_btn_frame.pack(fill="x", padx=12, pady=2)

        btn_specs = [
            ("選擇影片檔案", self.add_files),
            ("選擇整個資料夾", self.add_folder),
            ("清除清單", self.clear_list),
            ("選擇輸出資料夾", self.browse_output),
            ("開啟輸出資料夾", self.open_output_dir),
        ]
        for text, cmd in btn_specs:
            tk.Button(top_btn_frame, text=text, command=cmd, font=("Microsoft JhengHei", 9), padx=8, pady=2).pack(side="left", padx=(0, 6))

        tk.Label(self, text="可拖曳影片到清單中", font=("Microsoft JhengHei", 9), bg="#f0f0f0", fg="#333333").pack(anchor="w", padx=14, pady=(2, 4))

        # 待轉換檔案 / 影片資訊表格
        list_group = tk.LabelFrame(self, text="待轉換檔案 / 影片資訊", font=("Microsoft JhengHei", 9), bg="#f0f0f0")
        list_group.pack(fill="both", expand=True, padx=12, pady=4)

        columns = ("file", "duration", "size", "res", "fps", "vcodec", "acodec", "bitrate")
        self.tree = ttk.Treeview(list_group, columns=columns, show="headings", selectmode="extended")
        headers = [
            ("file", "檔案", 380, "w"),
            ("duration", "長度", 85, "center"),
            ("size", "大小", 90, "center"),
            ("res", "解析度", 100, "center"),
            ("fps", "FPS", 70, "center"),
            ("vcodec", "影片編碼", 95, "center"),
            ("acodec", "音訊編碼", 95, "center"),
            ("bitrate", "Bitrate", 110, "center"),
        ]
        for col, text, width, anchor in headers:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor=anchor)

        y_scroll = ttk.Scrollbar(list_group, orient="vertical", command=self.tree.yview)
        x_scroll = ttk.Scrollbar(list_group, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        y_scroll.grid(row=0, column=1, sticky="ns")
        x_scroll.grid(row=1, column=0, sticky="ew")
        list_group.grid_rowconfigure(0, weight=1)
        list_group.grid_columnconfigure(0, weight=1)

        # 註冊拖放
        self.tree.drop_target_register(DND_FILES)
        self.tree.dnd_bind('<<Drop>>', self.handle_drop)

        # 轉換設定區塊
        cfg_group = tk.LabelFrame(self, text="轉換設定", font=("Microsoft JhengHei", 9), bg="#f0f0f0", padx=10, pady=8)
        cfg_group.pack(fill="x", padx=12, pady=6)

        # 第一列
        tk.Label(cfg_group, text="輸出格式", bg="#f0f0f0", font=("Microsoft JhengHei", 9)).grid(row=0, column=0, sticky="w", padx=(0, 6), pady=4)
        self.format_var = tk.StringVar(value="mp4")
        ttk.Combobox(cfg_group, textvariable=self.format_var, values=["mp4", "mov", "mpeg"], state="readonly", width=16).grid(row=0, column=1, sticky="w", padx=(0, 24), pady=4)

        tk.Label(cfg_group, text="壓縮模式", bg="#f0f0f0", font=("Microsoft JhengHei", 9)).grid(row=0, column=2, sticky="w", padx=(0, 6), pady=4)
        self.quality_var = tk.StringVar(value="標準")
        ttk.Combobox(cfg_group, textvariable=self.quality_var, values=["高畫質", "標準", "輕量快速"], state="readonly", width=16).grid(row=0, column=3, sticky="w", padx=(0, 24), pady=4)

        tk.Label(cfg_group, text="硬體加速", bg="#f0f0f0", font=("Microsoft JhengHei", 9)).grid(row=0, column=4, sticky="w", padx=(0, 6), pady=4)
        # 針對 Quadro P2000 預設選用 GPU (NVIDIA NVENC)
        self.hw_var = tk.StringVar(value="GPU (NVIDIA NVENC)")
        ttk.Combobox(cfg_group, textvariable=self.hw_var, values=["GPU (NVIDIA NVENC)", "CPU"], state="readonly", width=20).grid(row=0, column=5, sticky="w", pady=4)

        # 第二列
        tk.Label(cfg_group, text="解析度", bg="#f0f0f0", font=("Microsoft JhengHei", 9)).grid(row=1, column=0, sticky="w", padx=(0, 6), pady=4)
        self.res_var = tk.StringVar(value="原始")
        ttk.Combobox(cfg_group, textvariable=self.res_var, values=["原始", "1920x1080", "1280x720"], state="readonly", width=16).grid(row=1, column=1, sticky="w", padx=(0, 24), pady=4)

        tk.Label(cfg_group, text="FPS", bg="#f0f0f0", font=("Microsoft JhengHei", 9)).grid(row=1, column=2, sticky="w", padx=(0, 6), pady=4)
        self.fps_var = tk.StringVar(value="原始")
        ttk.Combobox(cfg_group, textvariable=self.fps_var, values=["原始", "29.97", "30", "59.94", "60"], state="readonly", width=16).grid(row=1, column=3, sticky="w", padx=(0, 24), pady=4)

        tk.Label(cfg_group, text="音量 %", bg="#f0f0f0", font=("Microsoft JhengHei", 9)).grid(row=1, column=4, sticky="w", padx=(0, 6), pady=4)
        self.vol_var = tk.StringVar(value="100")
        tk.Entry(cfg_group, textvariable=self.vol_var, width=10).grid(row=1, column=5, sticky="w", pady=4)

        # 第三列
        tk.Label(cfg_group, text="裁切起點", bg="#f0f0f0", font=("Microsoft JhengHei", 9)).grid(row=2, column=0, sticky="w", padx=(0, 6), pady=4)
        self.trim_start_var = tk.StringVar(value="")
        tk.Entry(cfg_group, textvariable=self.trim_start_var, width=18).grid(row=2, column=1, sticky="w", padx=(0, 24), pady=4)

        tk.Label(cfg_group, text="裁切終點", bg="#f0f0f0", font=("Microsoft JhengHei", 9)).grid(row=2, column=2, sticky="w", padx=(0, 6), pady=4)
        self.trim_end_var = tk.StringVar(value="")
        tk.Entry(cfg_group, textvariable=self.trim_end_var, width=18).grid(row=2, column=3, sticky="w", padx=(0, 24), pady=4)

        self.auto_open_var = tk.BooleanVar(value=True)
        tk.Checkbutton(cfg_group, text="完成後自動開啟輸出資料夾", variable=self.auto_open_var, bg="#f0f0f0", font=("Microsoft JhengHei", 9)).grid(row=2, column=4, columnspan=2, sticky="w", pady=4)

        tk.Label(
            cfg_group,
            text="裁切格式可填 00:01:00 ；留空代表不裁切。輸出檔名前方會自動加 ok- 。(本機最佳化：預設啟用 Quadro P2000 NVENC 加速)",
            bg="#f0f0f0", fg="#444444", font=("Microsoft JhengHei", 8)
        ).grid(row=3, column=0, columnspan=6, sticky="w", pady=(4, 0))

        # 輸出位置區塊
        out_group = tk.LabelFrame(self, text="輸出位置", font=("Microsoft JhengHei", 9), bg="#f0f0f0", padx=10, pady=6)
        out_group.pack(fill="x", padx=12, pady=4)

        self.same_dir_var = tk.BooleanVar(value=False)
        tk.Checkbutton(out_group, text="輸出到各原始檔案所在資料夾", variable=self.same_dir_var, command=self._toggle_out_entry, bg="#f0f0f0", font=("Microsoft JhengHei", 9)).pack(side="left", padx=(0, 8))

        self.out_dir_var = tk.StringVar(value="")
        self.out_entry = tk.Entry(out_group, textvariable=self.out_dir_var)
        self.out_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.btn_browse = tk.Button(out_group, text="瀏覽", command=self.browse_output, width=10)
        self.btn_browse.pack(side="left")

        # 進度區塊
        prog_group = tk.LabelFrame(self, text="進度", font=("Microsoft JhengHei", 9), bg="#f0f0f0", padx=10, pady=6)
        prog_group.pack(fill="x", padx=12, pady=4)

        self.progress_bar = ttk.Progressbar(prog_group, orient="horizontal", mode="determinate", maximum=100)
        self.progress_bar.pack(fill="x", pady=(2, 4))

        self.status_label = tk.Label(prog_group, text="就緒", bg="#f0f0f0", font=("Microsoft JhengHei", 9), anchor="w")
        self.status_label.pack(fill="x")

        # 底部操作按鈕
        bot_frame = tk.Frame(self, bg="#f0f0f0")
        bot_frame.pack(fill="x", padx=12, pady=(4, 12))

        self.btn_start = tk.Button(bot_frame, text="開始轉換", command=self.start_conversion, width=12, pady=3)
        self.btn_start.pack(side="left", padx=(0, 8))

        self.btn_stop = tk.Button(bot_frame, text="停止", command=self.stop_conversion, width=12, pady=3, state="disabled")
        self.btn_stop.pack(side="left")

    def _toggle_out_entry(self):
        state = "disabled" if self.same_dir_var.get() else "normal"
        self.out_entry.config(state=state)
        self.btn_browse.config(state=state)

    def add_files(self):
        files = filedialog.askopenfilenames(filetypes=[("Video files", "*.mp4 *.mov *.mkv *.avi *.mpeg *.mpg *.mxf *.ts *.mts *.wmv"), ("All files", "*.*")])
        if files:
            self._append_files(files)

    def add_folder(self):
        folder = filedialog.askdirectory()
        if not folder:
            return
        files = []
        for root, _, names in os.walk(folder):
            for n in names:
                if n.lower().endswith(VALID_EXTS):
                    files.append(os.path.join(root, n))
        if files:
            self._append_files(files)

    def handle_drop(self, event):
        data = event.data
        raw_items = re.findall(r'\{(.*?)\}', data) if '{' in data else data.split()
        files = []
        for item in raw_items:
            p = item.strip('"').strip("'")
            if os.path.isdir(p):
                for root, _, names in os.walk(p):
                    for n in names:
                        if n.lower().endswith(VALID_EXTS):
                            files.append(os.path.join(root, n))
            elif os.path.isfile(p) and p.lower().endswith(VALID_EXTS):
                files.append(p)
        self._append_files(files)

    def _append_files(self, file_list):
        existing = {j["path"] for j in self.jobs}
        new_files = [f for f in file_list if f not in existing]
        if not new_files:
            return
        self.status_label.config(text=f"正在讀取 {len(new_files)} 個影片資訊...")
        self.update_idletasks()
        for f in new_files:
            info = probe_video_info(f)
            self.jobs.append(info)
            self.tree.insert("", "end", values=(
                info["path"], info["duration_str"], info["size_str"],
                info["resolution"], info["fps"], info["v_codec"],
                info["a_codec"], info["bitrate"]
            ))
        self.status_label.config(text=f"已加入清單（共 {len(self.jobs)} 個檔案），就緒")

    def clear_list(self):
        if self.is_running:
            messagebox.showwarning("提示", "轉檔進行中，請先停止後再清除清單。")
            return
        self.jobs.clear()
        for item in self.tree.get_children():
            self.tree.delete(item)
        self.progress_bar["value"] = 0
        self.status_label.config(text="就緒")

    def browse_output(self):
        res = filedialog.askdirectory()
        if res:
            self.out_dir_var.set(res)

    def open_output_dir(self):
        target = self.out_dir_var.get().strip()
        if not target and self.jobs:
            target = os.path.dirname(self.jobs[0]["path"])
        if target and os.path.isdir(target):
            if sys.platform == "win32":
                os.startfile(target)
            elif sys.platform == "darwin":
                subprocess.Popen(["open", target])
            else:
                subprocess.Popen(["xdg-open", target])

    def _build_ffmpeg_cmd(self, job, out_path):
        fmt = self.format_var.get()
        quality = self.quality_var.get()
        use_gpu = "GPU" in self.hw_var.get()
        res_opt = self.res_var.get()
        fps_opt = self.fps_var.get()
        vol_str = self.vol_var.get().strip()
        trim_s = self.trim_start_var.get().strip()
        trim_e = self.trim_end_var.get().strip()

        cmd = [FFMPEG_BIN, "-y"]

        # 硬體解碼（僅在使用 NVIDIA GPU 時啟用）
        if use_gpu and fmt != "mpeg":
            cmd += ["-hwaccel", "cuda"]

        if trim_s:
            cmd += ["-ss", trim_s]
        if trim_e:
            cmd += ["-to", trim_e]

        cmd += ["-i", job["path"]]

        # 濾鏡（解析度縮放、補黑邊）
        if res_opt != "原始":
            w, h = res_opt.split("x")
            vf = f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
            cmd += ["-vf", vf]

        if fps_opt != "原始":
            cmd += ["-r", fps_opt]

        # 音量濾鏡
        try:
            vol_pct = float(vol_str)
            if vol_pct != 100.0 and vol_pct >= 0:
                cmd += ["-af", f"volume={vol_pct / 100.0:.2f}"]
        except Exception:
            pass

        # 編碼器與壓縮模式參數（針對 Quadro P2000 NVENC 與 Xeon 4114 多核心調校）
        if fmt == "mpeg":
            b_map = {"高畫質": "20000k", "標準": "15000k", "輕量快速": "8000k"}
            cmd += ["-c:v", "mpeg2video", "-b:v", b_map[quality], "-threads", "0", "-c:a", "mp2", "-b:a", "384k"]
        else:
            if use_gpu:
                cq_map = {"高畫質": "19", "標準": "23", "輕量快速": "27"}
                preset_map = {"高畫質": "p5", "標準": "p4", "輕量快速": "p1"}
                cmd += [
                    "-c:v", "h264_nvenc",
                    "-preset", preset_map[quality],
                    "-rc", "vbr",
                    "-cq", cq_map[quality],
                    "-b:v", "0",
                    "-c:a", "aac", "-b:a", "192k"
                ]
            else:
                crf_map = {"高畫質": "18", "標準": "22", "輕量快速": "26"}
                preset_map = {"高畫質": "medium", "標準": "veryfast", "輕量快速": "superfast"}
                cmd += [
                    "-c:v", "libx264",
                    "-preset", preset_map[quality],
                    "-crf", crf_map[quality],
                    "-threads", "0",
                    "-c:a", "aac", "-b:a", "192k"
                ]

        cmd.append(out_path)
        return cmd

    def start_conversion(self):
        if not self.jobs:
            messagebox.showwarning("提示", "清單目前是空的，請先加入影片。")
            return
        if not self.same_dir_var.get() and not self.out_dir_var.get().strip():
            messagebox.showwarning("提示", "請先設定輸出資料夾，或勾選「輸出到各原始檔案所在資料夾」。")
            return
        if not os.path.exists(FFMPEG_BIN) and sys.platform == "win32":
            messagebox.showerror("找不到轉檔核心", f"請將 ffmpeg.exe 與 ffprobe.exe 放入此資料夾：\n{BUNDLE_DIR}")
            return

        self.is_running = True
        self.stop_requested = False
        self.btn_start.config(state="disabled")
        self.btn_stop.config(state="normal")

        threading.Thread(target=self._run_queue_thread, daemon=True).start()

    def stop_conversion(self):
        self.stop_requested = True
        if self.current_process:
            try:
                self.current_process.terminate()
            except Exception:
                pass
        self.status_label.config(text="正在停止轉檔...")

    def _run_queue_thread(self):
        total = len(self.jobs)
        fmt_ext = {"mp4": ".mp4", "mov": ".mov", "mpeg": ".mpg"}[self.format_var.get()]
        last_out_dir = ""

        for idx, job in enumerate(self.jobs, start=1):
            if self.stop_requested:
                break

            out_dir = os.path.dirname(job["path"]) if self.same_dir_var.get() else self.out_dir_var.get().strip()
            os.makedirs(out_dir, exist_ok=True)
            last_out_dir = out_dir

            base_name = os.path.splitext(job["name"])[0]
            out_path = os.path.join(out_dir, f"ok-{base_name}{fmt_ext}")
            cmd = self._build_ffmpeg_cmd(job, out_path)

            self.after(0, lambda i=idx, t=total, n=job["name"]: self.status_label.config(text=f"轉檔中 ({i}/{t})：{n}"))
            self.after(0, lambda: self.progress_bar.config(value=0))

            try:
                self.current_process = subprocess.Popen(
                    cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                    text=True, encoding="utf-8", errors="ignore",
                    creationflags=CREATE_NO_WINDOW
                )
                for line in self.current_process.stderr:
                    if self.stop_requested:
                        break
                    m = self.time_pattern.search(line)
                    if m and job["duration_sec"] > 0:
                        h, mi, sec = int(m.group(1)), int(m.group(2)), float(m.group(3))
                        pct = min((h * 3600 + mi * 60 + sec) / job["duration_sec"] * 100, 100)
                        self.after(0, lambda p=pct: self.progress_bar.config(value=p))
                self.current_process.wait()
            except Exception as e:
                self.after(0, lambda err=str(e): messagebox.showerror("轉檔錯誤", err))
            finally:
                self.current_process = None

        self.after(0, lambda d=last_out_dir: self._on_finish(d))

    def _on_finish(self, last_out_dir):
        self.is_running = False
        self.btn_start.config(state="normal")
        self.btn_stop.config(state="disabled")
        if self.stop_requested:
            self.status_label.config(text="已停止轉檔")
        else:
            self.progress_bar["value"] = 100
            self.status_label.config(text="全部轉檔完成")
            if self.auto_open_var.get() and last_out_dir and os.path.isdir(last_out_dir):
                if sys.platform == "win32":
                    os.startfile(last_out_dir)


if __name__ == "__main__":
    TranscoderV5App().mainloop()
