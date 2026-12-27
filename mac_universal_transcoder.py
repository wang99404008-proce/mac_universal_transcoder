"""
mac_universal_transcoder.py
影片轉檔 / 聲音等化 工具 (全新分頁式工作台版 - 支援暫停/繼續與動態調整順序)
- 針對 Intel Xeon Silver 4114 + NVIDIA Quadro P2000 最佳化
- 不內建 ffmpeg，自動讀取程式同目錄下的 ffmpeg.exe / ffprobe.exe
- 四大分頁：檔案佇列 / 視訊與剪輯 / 聲音等化 / 輸出設定
- 底部常駐進度條與開始/繼續、暫停、停止/取消控制列
- 支援狀態驅動佇列：轉檔進行中仍可調整「等待中」影片的順序、刪除或修改檔名
- 輸出檔案自動放入 OK 子資料夾
- 莫蘭迪藍灰配色
"""

import os
import sys
import re
import json
import signal
import ctypes
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

if getattr(sys, 'frozen', False):
    BUNDLE_DIR = os.path.dirname(sys.executable)
    os.environ["PATH"] = BUNDLE_DIR + os.pathsep + os.environ.get("PATH", "")
    meipass = sys._MEIPASS if hasattr(sys, '_MEIPASS') else BUNDLE_DIR
    os.environ['TKDND_LIBRARY'] = os.path.join(meipass, 'tkinterdnd2')
else:
    BUNDLE_DIR = os.path.dirname(os.path.abspath(__file__))

from tkinterdnd2 import DND_FILES, TkinterDnD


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

# EBU R128 loudnorm 預設方案
LOUDNORM_PRESETS = {
    "廣播電視 (-23 LUFS / TP -6 dB)": "loudnorm=I=-23:TP=-6:LRA=11",
    "網路 / YouTube (-16 LUFS / TP -1.5 dB)": "loudnorm=I=-16:TP=-1.5:LRA=11",
    "對話均勻 (-16 LUFS / TP -6 dB)": "loudnorm=I=-16:TP=-6:LRA=11",
}

# 莫蘭迪藍灰配色
COLORS = {
    "bg": "#EAEFF3",           # 主視窗背景（霧藍灰）
    "card_bg": "#FFFFFF",      # 卡片底色
    "panel_bg": "#F6F8FA",     # 分頁內頁底色
    "header_bg": "#3A506B",    # 頂部橫幅與表頭（深灰藍）
    "header_fg": "#FFFFFF",    # 橫幅文字
    "tab_bg": "#D9E2EC",       # 未選中分頁底色
    "tab_active": "#FFFFFF",   # 選中分頁底色
    "accent_blue": "#4A6FA5",  # 主要動作（藍）
    "accent_teal": "#4F8A8B",  # 輔助動作（青綠）
    "accent_purple": "#6B6F99",# 排序按鈕（灰紫）
    "accent_amber": "#C47D4E", # 刪除所選 / 暫停（赭橘）
    "accent_red": "#C85A53",   # 清空 / 停止（磚紅）
    "accent_green": "#4A8F6B", # 開始轉換（翠綠）
    "row_even": "#FFFFFF",
    "row_odd": "#F4F7FA",
    "text_dark": "#2C3E50",
    "text_muted": "#607080",
    "border": "#CBD5E1",
}


def suspend_process(proc):
    """暫停子程序（Windows 使用 NtSuspendProcess，Mac/Linux 使用 SIGSTOP）"""
    if not proc:
        return
    try:
        if sys.platform == "win32":
            handle = ctypes.windll.kernel32.OpenProcess(0x1F0FFF, False, proc.pid)
            if handle:
                ctypes.windll.ntdll.NtSuspendProcess(handle)
                ctypes.windll.kernel32.CloseHandle(handle)
        else:
            os.kill(proc.pid, signal.SIGSTOP)
    except Exception:
        pass


def resume_process(proc):
    """繼續子程序（Windows 使用 NtResumeProcess，Mac/Linux 使用 SIGCONT）"""
    if not proc:
        return
    try:
        if sys.platform == "win32":
            handle = ctypes.windll.kernel32.OpenProcess(0x1F0FFF, False, proc.pid)
            if handle:
                ctypes.windll.ntdll.NtResumeProcess(handle)
                ctypes.windll.kernel32.CloseHandle(handle)
        else:
            os.kill(proc.pid, signal.SIGCONT)
    except Exception:
        pass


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


def sanitize_filename(name):
    return re.sub(r'[\\/:*?"<>|]', '_', name).strip()


def probe_video_info(file_path):
    base_name = os.path.basename(file_path)
    stem = os.path.splitext(base_name)[0]
    info = {
        "path": file_path,
        "name": base_name,
        "output_name": stem,
        "status": "等待中",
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
        self.title("影片轉檔 / 聲音等化 工具")
        self.geometry("1180x690")
        self.minsize(980, 580)
        self.configure(bg=COLORS["bg"])

        self.jobs = []
        self.is_running = False
        self.is_paused = False
        self.stop_requested = False
        self.current_process = None
        self.current_job = None
        self.time_pattern = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")

        self._setup_styles()
        self._build_ui()

    def _setup_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure("TNotebook", background=COLORS["bg"], borderwidth=0)
        style.configure(
            "TNotebook.Tab",
            background=COLORS["tab_bg"],
            foreground=COLORS["text_dark"],
            font=("Microsoft JhengHei", 10, "bold"),
            padding=(18, 8),
            borderwidth=0
        )
        style.map(
            "TNotebook.Tab",
            background=[("selected", COLORS["card_bg"]), ("active", "#E2E8F0")],
            foreground=[("selected", COLORS["header_bg"])]
        )

        style.configure(
            "Custom.Treeview",
            background=COLORS["card_bg"],
            foreground=COLORS["text_dark"],
            fieldbackground=COLORS["card_bg"],
            rowheight=28,
            font=("Microsoft JhengHei", 9)
        )
        style.configure(
            "Custom.Treeview.Heading",
            background=COLORS["header_bg"],
            foreground=COLORS["header_fg"],
            font=("Microsoft JhengHei", 9, "bold"),
            relief="flat"
        )
        style.map("Custom.Treeview.Heading", background=[("active", "#2D4057")])
        style.map("Custom.Treeview", background=[("selected", "#D6E4F0")], foreground=[("selected", "#1A252F")])

        style.configure(
            "Green.Horizontal.TProgressbar",
            troughcolor="#DCE4EC",
            background=COLORS["accent_green"],
            thickness=16
        )

    def _make_btn(self, parent, text, cmd, bg, fg="#FFFFFF", width=None, bold=False, padx=10, pady=5):
        if isinstance(padx, (tuple, list)):
            padx = padx[0] if padx else 10
        font = ("Microsoft JhengHei", 9, "bold" if bold else "normal")
        kwargs = {
            "text": text, "command": cmd, "bg": bg, "fg": fg,
            "activebackground": "#2D4057", "activeforeground": "#FFFFFF",
            "font": font, "relief": "flat", "cursor": "hand2",
            "padx": padx, "pady": pady, "bd": 0
        }
        if width:
            kwargs["width"] = width
        return tk.Button(parent, **kwargs)

    def _build_ui(self):
        # 頂部深藍灰標題橫幅
        banner = tk.Frame(self, bg=COLORS["header_bg"], pady=12, padx=18)
        banner.pack(fill="x")
        tk.Label(
            banner, text="影片轉檔 / 聲音等化 工具",
            font=("Microsoft JhengHei", 16, "bold"),
            bg=COLORS["header_bg"], fg=COLORS["header_fg"]
        ).pack(side="left")
        tk.Label(
            banner, text="Quadro P2000 NVENC 最佳化",
            font=("Microsoft JhengHei", 9),
            bg="#4A6583", fg="#EAF2F8", padx=10, pady=3
        ).pack(side="right")

        # 主分頁容器
        self.notebook = ttk.Notebook(self)
        self.notebook.pack(fill="both", expand=True, padx=14, pady=(10, 6))

        self.tab_queue = tk.Frame(self.notebook, bg=COLORS["card_bg"], padx=12, pady=10)
        self.tab_video = tk.Frame(self.notebook, bg=COLORS["card_bg"], padx=20, pady=16)
        self.tab_audio = tk.Frame(self.notebook, bg=COLORS["card_bg"], padx=20, pady=16)
        self.tab_output = tk.Frame(self.notebook, bg=COLORS["card_bg"], padx=20, pady=16)

        self.notebook.add(self.tab_queue, text="  1. 檔案佇列  ")
        self.notebook.add(self.tab_video, text="  2. 視訊與剪輯  ")
        self.notebook.add(self.tab_audio, text="  3. 聲音等化  ")
        self.notebook.add(self.tab_output, text="  4. 輸出設定  ")

        self._build_queue_tab()
        self._build_video_tab()
        self._build_audio_tab()
        self._build_output_tab()

        # 底部常駐控制列（進度條 + 開始/暫停/停止取消）
        footer = tk.Frame(self, bg=COLORS["card_bg"], bd=1, relief="solid", padx=16, pady=10)
        footer.pack(fill="x", padx=14, pady=(0, 12))

        left_prog = tk.Frame(footer, bg=COLORS["card_bg"])
        left_prog.pack(side="left", fill="x", expand=True, padx=(0, 16))

        self.progress_bar = ttk.Progressbar(
            left_prog, orient="horizontal", mode="determinate",
            maximum=100, style="Green.Horizontal.TProgressbar"
        )
        self.progress_bar.pack(fill="x", pady=(0, 4))

        self.status_label = tk.Label(
            left_prog, text="就緒（請在「1. 檔案佇列」加入影片）",
            bg=COLORS["card_bg"], fg=COLORS["text_dark"],
            font=("Microsoft JhengHei", 9), anchor="w"
        )
        self.status_label.pack(fill="x")

        right_btns = tk.Frame(footer, bg=COLORS["card_bg"])
        right_btns.pack(side="right")

        self.btn_start = self._make_btn(
            right_btns, "▶ 開始轉換", self.start_conversion,
            COLORS["accent_green"], width=12, bold=True, pady=7
        )
        self.btn_start.config(disabledforeground="#FFFFFF")
        self.btn_start.pack(side="left", padx=(0, 6))

        self.btn_pause = self._make_btn(
            right_btns, "⏸ 暫停", self.pause_conversion,
            COLORS["accent_amber"], width=9, bold=True, pady=7
        )
        self.btn_pause.config(
            state="disabled",
            fg="#FFFFFF",
            disabledforeground="#FFFFFF",
        )
        self.btn_pause.pack(side="left", padx=(0, 6))

        self.btn_stop = self._make_btn(
            right_btns, "■ 停止/取消", self.stop_conversion,
            COLORS["accent_red"], width=11, bold=True, pady=7
        )
        self.btn_stop.config(
            state="disabled",
            fg="#FFFFFF",
            disabledforeground="#FFFFFF",
        )
        self.btn_stop.pack(side="left")

    # === 分頁 1：檔案佇列 ===
    def _build_queue_tab(self):
        toolbar = tk.Frame(self.tab_queue, bg=COLORS["card_bg"])
        toolbar.pack(fill="x", pady=(0, 8))

        self._make_btn(toolbar, "＋ 加入影片", self.add_files, COLORS["accent_blue"], bold=True).pack(side="left", padx=(0, 5))
        self._make_btn(toolbar, "＋ 加入資料夾", self.add_folder, COLORS["accent_teal"]).pack(side="left", padx=(0, 12))

        self._make_btn(toolbar, "✎ 修改檔名", self.rename_selected, "#3B7A8C", bold=True).pack(side="left", padx=(0, 5))
        self._make_btn(toolbar, "刪除所選", self.delete_selected, COLORS["accent_amber"]).pack(side="left", padx=(0, 5))
        self._make_btn(toolbar, "整批清空", self.clear_list, COLORS["accent_red"]).pack(side="left", padx=(0, 12))

        self._make_btn(toolbar, "⤒ 置頂", self.move_top, COLORS["accent_purple"], padx=8).pack(side="left", padx=(0, 4))
        self._make_btn(toolbar, "↑ 上移", self.move_up, COLORS["accent_purple"], padx=8).pack(side="left", padx=(0, 4))
        self._make_btn(toolbar, "↓ 下移", self.move_down, COLORS["accent_purple"], padx=8).pack(side="left", padx=(0, 4))
        self._make_btn(toolbar, "⤓ 置底", self.move_bottom, COLORS["accent_purple"], padx=8).pack(side="left")

        table_wrap = tk.Frame(self.tab_queue, bg=COLORS["card_bg"])
        table_wrap.pack(fill="both", expand=True)

        columns = ("order", "status", "file", "out_name", "duration", "size", "res", "fps", "vcodec", "acodec", "bitrate")
        self.tree = ttk.Treeview(table_wrap, columns=columns, show="headings", selectmode="extended", style="Custom.Treeview")
        self.tree.tag_configure("even", background=COLORS["row_even"])
        self.tree.tag_configure("odd", background=COLORS["row_odd"])

        headers = [
            ("order", "#", 36, "center"),
            ("status", "狀態", 72, "center"),
            ("file", "原始檔案", 270, "w"),
            ("out_name", "輸出檔名 (雙擊修改)", 180, "w"),
            ("duration", "長度", 72, "center"),
            ("size", "大小", 78, "center"),
            ("res", "解析度", 88, "center"),
            ("fps", "FPS", 58, "center"),
            ("vcodec", "影片編碼", 78, "center"),
            ("acodec", "音訊編碼", 78, "center"),
            ("bitrate", "Bitrate", 92, "center"),
        ]
        for col, text, width, anchor in headers:
            self.tree.heading(col, text=text)
            self.tree.column(col, width=width, anchor=anchor)

        y_scroll = ttk.Scrollbar(table_wrap, orient="vertical", command=self.tree.yview)
        x_scroll = ttk.Scrollbar(table_wrap, orient="horizontal", command=self.tree.xview)
        self.tree.configure(yscrollcommand=y_scroll.set, xscrollcommand=x_scroll.set)

        self.tree.grid(row=0, column=0, sticky="nsew")
        y_scroll.grid(row=0, column=1, sticky="ns")
        x_scroll.grid(row=1, column=0, sticky="ew")
        table_wrap.grid_rowconfigure(0, weight=1)
        table_wrap.grid_columnconfigure(0, weight=1)

        self.tree.drop_target_register(DND_FILES)
        self.tree.dnd_bind('<<Drop>>', self.handle_drop)
        self.tree.bind("<Double-1>", lambda e: self.rename_selected())
        self.tree.bind("<Delete>", lambda e: self.delete_selected())
        self.tree.bind("<BackSpace>", lambda e: self.delete_selected())

        tk.Label(
            self.tab_queue,
            text="提示：轉檔進行中仍可調整「等待中」項目的順序、刪除或雙擊修改輸出檔名，下一支將依最新順序執行。",
            font=("Microsoft JhengHei", 8), bg=COLORS["card_bg"], fg=COLORS["text_muted"]
        ).pack(anchor="w", pady=(6, 0))

    # === 分頁 2：視訊與剪輯 ===
    def _build_video_tab(self):
        card1 = tk.LabelFrame(
            self.tab_video, text=" 編碼與畫質設定 ",
            font=("Microsoft JhengHei", 10, "bold"),
            bg=COLORS["panel_bg"], fg=COLORS["header_bg"], padx=18, pady=14
        )
        card1.pack(fill="x", pady=(0, 14))

        lbl_kw = {"bg": COLORS["panel_bg"], "fg": COLORS["text_dark"], "font": ("Microsoft JhengHei", 10)}

        tk.Label(card1, text="輸出格式", **lbl_kw).grid(row=0, column=0, sticky="w", padx=(0, 10), pady=8)
        self.format_var = tk.StringVar(value="mp4")
        ttk.Combobox(card1, textvariable=self.format_var, values=["mp4", "mov", "mpeg"], state="readonly", width=22).grid(row=0, column=1, sticky="w", padx=(0, 36), pady=8)

        tk.Label(card1, text="壓縮模式", **lbl_kw).grid(row=0, column=2, sticky="w", padx=(0, 10), pady=8)
        self.quality_var = tk.StringVar(value="標準")
        ttk.Combobox(card1, textvariable=self.quality_var, values=["高畫質", "標準", "輕量快速"], state="readonly", width=22).grid(row=0, column=3, sticky="w", pady=8)

        tk.Label(card1, text="硬體加速", bg=COLORS["panel_bg"], fg=COLORS["accent_blue"], font=("Microsoft JhengHei", 10, "bold")).grid(row=1, column=0, sticky="w", padx=(0, 10), pady=8)
        self.hw_var = tk.StringVar(value="GPU (NVIDIA NVENC)")
        ttk.Combobox(card1, textvariable=self.hw_var, values=["GPU (NVIDIA NVENC)", "CPU"], state="readonly", width=22).grid(row=1, column=1, sticky="w", padx=(0, 36), pady=8)

        tk.Label(card1, text="解析度", **lbl_kw).grid(row=1, column=2, sticky="w", padx=(0, 10), pady=8)
        self.res_var = tk.StringVar(value="原始")
        ttk.Combobox(card1, textvariable=self.res_var, values=["原始", "1920x1080", "1280x720"], state="readonly", width=22).grid(row=1, column=3, sticky="w", pady=8)

        tk.Label(card1, text="影格率 (FPS)", **lbl_kw).grid(row=2, column=0, sticky="w", padx=(0, 10), pady=8)
        self.fps_var = tk.StringVar(value="原始")
        ttk.Combobox(card1, textvariable=self.fps_var, values=["原始", "29.97", "30", "59.94", "60"], state="readonly", width=22).grid(row=2, column=1, sticky="w", padx=(0, 36), pady=8)

        card2 = tk.LabelFrame(
            self.tab_video, text=" 片段裁切（留空代表不裁切，轉出完整影片） ",
            font=("Microsoft JhengHei", 10, "bold"),
            bg=COLORS["panel_bg"], fg=COLORS["header_bg"], padx=18, pady=14
        )
        card2.pack(fill="x")

        tk.Label(card2, text="裁切起點", **lbl_kw).grid(row=0, column=0, sticky="w", padx=(0, 10), pady=8)
        self.trim_start_var = tk.StringVar(value="")
        tk.Entry(card2, textvariable=self.trim_start_var, width=22, bg="#FFFFFF", relief="solid", bd=1).grid(row=0, column=1, sticky="w", padx=(0, 36), pady=8)

        tk.Label(card2, text="裁切終點", **lbl_kw).grid(row=0, column=2, sticky="w", padx=(0, 10), pady=8)
        self.trim_end_var = tk.StringVar(value="")
        tk.Entry(card2, textvariable=self.trim_end_var, width=22, bg="#FFFFFF", relief="solid", bd=1).grid(row=0, column=3, sticky="w", pady=8)

        tk.Label(
            card2, text="格式範例：00:01:00（代表 1 分鐘處）。若選 mpeg 格式，程式會自動使用多核心 CPU 編碼。",
            bg=COLORS["panel_bg"], fg=COLORS["text_muted"], font=("Microsoft JhengHei", 9)
        ).grid(row=1, column=0, columnspan=4, sticky="w", pady=(6, 0))

    # === 分頁 3：聲音等化 ===
    def _build_audio_tab(self):
        card_ln = tk.LabelFrame(
            self.tab_audio, text=" EBU R128 響度標準化 (推薦用於廣播 / 剪輯) ",
            font=("Microsoft JhengHei", 10, "bold"),
            bg=COLORS["panel_bg"], fg=COLORS["accent_teal"], padx=18, pady=16
        )
        card_ln.pack(fill="x", pady=(0, 14))

        self.loudnorm_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            card_ln, text="啟用 EBU R128 響度標準化 (loudnorm)",
            variable=self.loudnorm_var, command=self._toggle_loudnorm,
            bg=COLORS["panel_bg"], fg=COLORS["text_dark"],
            activebackground=COLORS["panel_bg"], font=("Microsoft JhengHei", 10, "bold")
        ).pack(anchor="w", pady=(0, 10))

        row_preset = tk.Frame(card_ln, bg=COLORS["panel_bg"])
        row_preset.pack(fill="x", pady=(0, 6))
        tk.Label(row_preset, text="標準化目標：", bg=COLORS["panel_bg"], fg=COLORS["text_dark"], font=("Microsoft JhengHei", 10)).pack(side="left", padx=(0, 8))

        self.loudnorm_preset_var = tk.StringVar(value="廣播電視 (-23 LUFS / TP -6 dB)")
        self.loudnorm_combo = ttk.Combobox(
            row_preset, textvariable=self.loudnorm_preset_var,
            values=list(LOUDNORM_PRESETS.keys()),
            state="disabled", width=38
        )
        self.loudnorm_combo.pack(side="left")

        tk.Label(
            card_ln,
            text="說明：啟用後 FFmpeg 會自動均衡整支影片的平均聽感響度，並限制峰值上限避免爆音。",
            bg=COLORS["panel_bg"], fg=COLORS["text_muted"], font=("Microsoft JhengHei", 9)
        ).pack(anchor="w", pady=(6, 0))

        card_vol = tk.LabelFrame(
            self.tab_audio, text=" 手動音量調整 (未啟用響度標準化時生效) ",
            font=("Microsoft JhengHei", 10, "bold"),
            bg=COLORS["panel_bg"], fg=COLORS["header_bg"], padx=18, pady=16
        )
        card_vol.pack(fill="x")

        row_v = tk.Frame(card_vol, bg=COLORS["panel_bg"])
        row_v.pack(fill="x")
        tk.Label(row_v, text="音量百分比 (%)：", bg=COLORS["panel_bg"], fg=COLORS["text_dark"], font=("Microsoft JhengHei", 10)).pack(side="left", padx=(0, 8))
        self.vol_var = tk.StringVar(value="100")
        self.vol_entry = tk.Entry(row_v, textvariable=self.vol_var, width=12, bg="#FFFFFF", relief="solid", bd=1)
        self.vol_entry.pack(side="left")
        tk.Label(row_v, text="（100 為原音量，150 為放大 1.5 倍，50 為縮小一半）", bg=COLORS["panel_bg"], fg=COLORS["text_muted"], font=("Microsoft JhengHei", 9)).pack(side="left", padx=(10, 0))

    # === 分頁 4：輸出設定 ===
    def _build_output_tab(self):
        card_out = tk.LabelFrame(
            self.tab_output, text=" 輸出資料夾設定 ",
            font=("Microsoft JhengHei", 10, "bold"),
            bg=COLORS["panel_bg"], fg=COLORS["header_bg"], padx=18, pady=16
        )
        card_out.pack(fill="x", pady=(0, 14))

        self.same_dir_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            card_out, text="輸出到各原始檔案所在資料夾（自動在其下建立 OK 子資料夾）",
            variable=self.same_dir_var, command=self._toggle_out_entry,
            bg=COLORS["panel_bg"], fg=COLORS["text_dark"],
            activebackground=COLORS["panel_bg"], font=("Microsoft JhengHei", 10)
        ).pack(anchor="w", pady=(0, 12))

        row_path = tk.Frame(card_out, bg=COLORS["panel_bg"])
        row_path.pack(fill="x", pady=(0, 8))
        tk.Label(row_path, text="指定資料夾：", bg=COLORS["panel_bg"], fg=COLORS["text_dark"], font=("Microsoft JhengHei", 10)).pack(side="left", padx=(0, 8))

        self.out_dir_var = tk.StringVar(value="")
        self.out_entry = tk.Entry(row_path, textvariable=self.out_dir_var, bg="#FFFFFF", relief="solid", bd=1)
        self.out_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.btn_browse = self._make_btn(row_path, "瀏覽...", self.browse_output, COLORS["accent_blue"], width=10)
        self.btn_browse.pack(side="left")

        tk.Label(
            card_out,
            text="說明：所有轉檔完成的檔案，皆會自動存放於目標路徑下的「OK」資料夾內，並使用「檔案佇列」中的輸出檔名。",
            bg=COLORS["panel_bg"], fg=COLORS["text_muted"], font=("Microsoft JhengHei", 9)
        ).pack(anchor="w", pady=(6, 0))

        card_act = tk.LabelFrame(
            self.tab_output, text=" 完成後動作 ",
            font=("Microsoft JhengHei", 10, "bold"),
            bg=COLORS["panel_bg"], fg=COLORS["header_bg"], padx=18, pady=14
        )
        card_act.pack(fill="x")

        self.auto_open_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            card_act, text="轉檔完成後自動開啟 OK 資料夾",
            variable=self.auto_open_var, bg=COLORS["panel_bg"], fg=COLORS["text_dark"],
            activebackground=COLORS["panel_bg"], font=("Microsoft JhengHei", 10)
        ).pack(side="left")

        self._make_btn(card_act, "立即開啟 OK 資料夾", self.open_output_dir, "#5C6F82").pack(side="right")

    def _toggle_loudnorm(self):
        if self.loudnorm_var.get():
            self.loudnorm_combo.config(state="readonly")
            self.vol_entry.config(state="disabled")
        else:
            self.loudnorm_combo.config(state="disabled")
            self.vol_entry.config(state="normal")

    def _toggle_out_entry(self):
        state = "disabled" if self.same_dir_var.get() else "normal"
        self.out_entry.config(state=state)
        self.btn_browse.config(state=state)

    def _refresh_tree(self, select_indices=None):
        for item in self.tree.get_children():
            self.tree.delete(item)
        new_iids = []
        for idx, info in enumerate(self.jobs):
            tag = "even" if idx % 2 == 0 else "odd"
            iid = self.tree.insert("", "end", values=(
                idx + 1, info.get("status", "等待中"), info["path"], info["output_name"],
                info["duration_str"], info["size_str"],
                info["resolution"], info["fps"], info["v_codec"],
                info["a_codec"], info["bitrate"]
            ), tags=(tag,))
            new_iids.append(iid)
        if select_indices:
            to_select = [new_iids[i] for i in select_indices if 0 <= i < len(new_iids)]
            if to_select:
                self.tree.selection_set(to_select)
                self.tree.see(to_select[0])

    def _get_selected_indices(self):
        return sorted(self.tree.index(item) for item in self.tree.selection())

    def _is_locked_index(self, idx):
        """只有正在轉檔中或已暫停的那一支任務鎖定，其餘皆可調整順序"""
        return 0 <= idx < len(self.jobs) and self.jobs[idx].get("status") in ("轉檔中", "已暫停")

    def rename_selected(self):
        indices = self._get_selected_indices()
        if not indices:
            messagebox.showinfo("提示", "請先點選一個要修改檔名的檔案。")
            return
        idx = indices[0]
        if self._is_locked_index(idx):
            messagebox.showwarning("提示", "此檔案正在轉檔中或已暫停，無法修改輸出檔名。")
            return
        job = self.jobs[idx]
        new_name = simpledialog.askstring(
            "修改輸出檔名",
            f"原始檔案：{job['name']}\n\n請輸入新的輸出檔名（不需包含副檔名）：",
            initialvalue=job["output_name"],
            parent=self
        )
        if new_name is None:
            return
        cleaned = sanitize_filename(new_name)
        if not cleaned:
            messagebox.showwarning("提示", "檔名不能為空白或僅含不允許的符號。")
            return
        job["output_name"] = cleaned
        self._refresh_tree([idx])
        self.status_label.config(text=f"已修改輸出檔名為：{cleaned}")

    def move_up(self):
        indices = self._get_selected_indices()
        if not indices or indices[0] == 0:
            return
        new_indices = []
        for i in indices:
            if i == 0 or self._is_locked_index(i) or self._is_locked_index(i - 1):
                new_indices.append(i)
                continue
            self.jobs[i - 1], self.jobs[i] = self.jobs[i], self.jobs[i - 1]
            new_indices.append(i - 1)
        self._refresh_tree(new_indices)

    def move_down(self):
        indices = self._get_selected_indices()
        if not indices or indices[-1] == len(self.jobs) - 1:
            return
        new_indices = []
        for i in reversed(indices):
            if i == len(self.jobs) - 1 or self._is_locked_index(i) or self._is_locked_index(i + 1):
                new_indices.append(i)
                continue
            self.jobs[i + 1], self.jobs[i] = self.jobs[i], self.jobs[i + 1]
            new_indices.append(i + 1)
        self._refresh_tree(new_indices)

    def move_top(self):
        indices = self._get_selected_indices()
        if not indices:
            return
        if any(self._is_locked_index(i) for i in indices):
            messagebox.showinfo("提示", "正在轉檔中或已暫停的檔案無法移動，請僅選取等待中的檔案。")
            return
        idx_set = set(indices)
        selected = [self.jobs[i] for i in indices]
        remaining = [j for idx, j in enumerate(self.jobs) if idx not in idx_set]

        insert_at = 0
        for i, j in enumerate(remaining):
            if j.get("status") in ("已完成", "轉檔中", "已暫停"):
                insert_at = i + 1
            else:
                break

        self.jobs = remaining[:insert_at] + selected + remaining[insert_at:]
        self._refresh_tree(list(range(insert_at, insert_at + len(selected))))

    def move_bottom(self):
        indices = self._get_selected_indices()
        if not indices:
            return
        if any(self._is_locked_index(i) for i in indices):
            messagebox.showinfo("提示", "正在轉檔中或已暫停的檔案無法移動，請僅選取等待中的檔案。")
            return
        idx_set = set(indices)
        selected = [self.jobs[i] for i in indices]
        remaining = [j for idx, j in enumerate(self.jobs) if idx not in idx_set]
        self.jobs = remaining + selected
        start = len(remaining)
        self._refresh_tree(list(range(start, start + len(selected))))

    def delete_selected(self):
        indices = self._get_selected_indices()
        if not indices:
            return
        if any(self._is_locked_index(i) for i in indices):
            messagebox.showwarning("提示", "無法刪除正在轉檔中或已暫停的檔案，請先停止/取消轉檔。")
            return
        idx_set = set(indices)
        self.jobs = [j for idx, j in enumerate(self.jobs) if idx not in idx_set]
        next_sel = [min(indices[0], len(self.jobs) - 1)] if self.jobs else None
        self._refresh_tree(next_sel)
        self.status_label.config(text=f"已刪除 {len(indices)} 個檔案（剩餘 {len(self.jobs)} 個）")

    def clear_list(self):
        if self.is_running:
            messagebox.showwarning("提示", "轉檔進行中或暫停中，請先停止/取消後再整批清空。")
            return
        if not self.jobs:
            return
        self.jobs.clear()
        self._refresh_tree()
        self.progress_bar["value"] = 0
        self.status_label.config(text="已清空所有清單，就緒")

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
            self.jobs.append(probe_video_info(f))
        self._refresh_tree()
        self.status_label.config(text=f"已加入清單（共 {len(self.jobs)} 個檔案），就緒")

    def browse_output(self):
        res = filedialog.askdirectory()
        if res:
            self.out_dir_var.set(res)

    def open_output_dir(self):
        base = self.out_dir_var.get().strip()
        if not base and self.jobs:
            base = os.path.dirname(self.jobs[0]["path"])
        ok_dir = os.path.join(base, "OK") if base else ""
        target = ok_dir if ok_dir and os.path.isdir(ok_dir) else base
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

        if use_gpu and fmt != "mpeg":
            cmd += ["-hwaccel", "cuda"]

        if trim_s:
            cmd += ["-ss", trim_s]
        if trim_e:
            cmd += ["-to", trim_e]

        cmd += ["-i", job["path"]]

        if res_opt != "原始":
            w, h = res_opt.split("x")
            vf = f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"
            cmd += ["-vf", vf]

        if fps_opt != "原始":
            cmd += ["-r", fps_opt]

        if self.loudnorm_var.get():
            af_filter = LOUDNORM_PRESETS[self.loudnorm_preset_var.get()]
            cmd += ["-af", af_filter]
        else:
            try:
                vol_pct = float(vol_str)
                if vol_pct != 100.0 and vol_pct >= 0:
                    cmd += ["-af", f"volume={vol_pct / 100.0:.2f}"]
            except Exception:
                pass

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
        # 若處於暫停狀態，按下開始轉換直接從中斷處繼續
        if self.is_running and self.is_paused:
            resume_process(self.current_process)
            self.is_paused = False
            if self.current_job:
                self.current_job["status"] = "轉檔中"
                self._refresh_tree()
            self.btn_start.config(text="▶ 開始轉換", state="disabled")
            self.btn_pause.config(state="normal")
            self.status_label.config(text=f"繼續轉檔中：{self.current_job['output_name'] if self.current_job else ''}")
            return

        if not self.jobs:
            self.notebook.select(self.tab_queue)
            messagebox.showwarning("提示", "清單目前是空的，請先加入影片。")
            return
        if not self.same_dir_var.get() and not self.out_dir_var.get().strip():
            self.notebook.select(self.tab_output)
            messagebox.showwarning("提示", "請先設定輸出資料夾，或勾選「輸出到各原始檔案所在資料夾」。")
            return
        if not os.path.exists(FFMPEG_BIN) and sys.platform == "win32":
            messagebox.showerror("找不到轉檔核心", f"請將 ffmpeg.exe 與 ffprobe.exe 放入此資料夾：\n{BUNDLE_DIR}")
            return

        if not any(j.get("status") == "等待中" for j in self.jobs):
            for j in self.jobs:
                j["status"] = "等待中"
            self._refresh_tree()

        self.is_running = True
        self.is_paused = False
        self.stop_requested = False
        self.btn_start.config(text="▶ 開始轉換", state="disabled")
        self.btn_pause.config(state="normal")
        self.btn_stop.config(state="normal")

        threading.Thread(target=self._run_queue_thread, daemon=True).start()

    def pause_conversion(self):
        if not self.is_running or self.is_paused or not self.current_process:
            return
        suspend_process(self.current_process)
        self.is_paused = True
        if self.current_job:
            self.current_job["status"] = "已暫停"
            self._refresh_tree()
        self.btn_start.config(text="▶ 繼續轉換", state="normal")
        self.btn_pause.config(state="disabled")
        self.status_label.config(text="已暫停（點擊「▶ 繼續轉換」可從停止處接續）")

    def stop_conversion(self):
        self.stop_requested = True
        # 若處於暫停狀態，先解除凍結再終止，避免背景程序卡死
        if self.is_paused and self.current_process:
            resume_process(self.current_process)
            self.is_paused = False
        if self.current_process:
            try:
                self.current_process.terminate()
            except Exception:
                pass
        self.status_label.config(text="正在停止/取消轉檔...")

    def _run_queue_thread(self):
        fmt_ext = {"mp4": ".mp4", "mov": ".mov", "mpeg": ".mpg"}[self.format_var.get()]
        last_ok_dir = ""

        while not self.stop_requested:
            target_job = None
            for job in self.jobs:
                if job.get("status") == "等待中":
                    target_job = job
                    break

            if target_job is None:
                break

            self.current_job = target_job
            target_job["status"] = "轉檔中"
            self.after(0, self._refresh_tree)

            base_out_dir = os.path.dirname(target_job["path"]) if self.same_dir_var.get() else self.out_dir_var.get().strip()
            ok_dir = os.path.join(base_out_dir, "OK")
            os.makedirs(ok_dir, exist_ok=True)
            last_ok_dir = ok_dir

            out_path = os.path.join(ok_dir, f"{target_job['output_name']}{fmt_ext}")
            cmd = self._build_ffmpeg_cmd(target_job, out_path)

            done_cnt = sum(1 for j in self.jobs if j.get("status") == "已完成")
            total_cnt = len(self.jobs)
            self.after(0, lambda d=done_cnt + 1, t=total_cnt, n=f"{target_job['output_name']}{fmt_ext}": self.status_label.config(text=f"轉檔中 ({d}/{t})：{n}"))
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
                    if m and target_job["duration_sec"] > 0:
                        h, mi, sec = int(m.group(1)), int(m.group(2)), float(m.group(3))
                        pct = min((h * 3600 + mi * 60 + sec) / target_job["duration_sec"] * 100, 100)
                        self.after(0, lambda p=pct: self.progress_bar.config(value=p))
                rc = self.current_process.wait()
                if self.stop_requested:
                    target_job["status"] = "等待中"
                else:
                    target_job["status"] = "已完成" if rc == 0 else "失敗"
            except Exception as e:
                target_job["status"] = "失敗"
                self.after(0, lambda err=str(e): messagebox.showerror("轉檔錯誤", err))
            finally:
                self.current_process = None
                self.current_job = None
                self.after(0, self._refresh_tree)

        self.after(0, lambda d=last_ok_dir: self._on_finish(d))

    def _on_finish(self, last_ok_dir):
        self.is_running = False
        self.is_paused = False
        self.btn_start.config(text="▶ 開始轉換", state="normal")
        self.btn_pause.config(state="disabled")
        self.btn_stop.config(state="disabled")
        if self.stop_requested:
            self.status_label.config(text="已停止/取消轉檔")
        else:
            self.progress_bar["value"] = 100
            self.status_label.config(text="全部轉檔完成（檔案已輸出至 OK 資料夾）")
            if self.auto_open_var.get() and last_ok_dir and os.path.isdir(last_ok_dir):
                if sys.platform == "win32":
                    os.startfile(last_ok_dir)


if __name__ == "__main__":
    TranscoderV5App().mainloop()
