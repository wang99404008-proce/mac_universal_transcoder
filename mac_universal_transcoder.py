"""
mac_universal_transcoder.py
影片轉檔 / 聲音等化 工具 - 針對 Intel Xeon Silver 4114 + NVIDIA Quadro P2000 最佳化
- 不內建 ffmpeg，自動讀取程式同目錄下的 ffmpeg.exe / ffprobe.exe
- 預設啟用 NVIDIA NVENC 硬體加速，支援手動切換 GPU / CPU
- 輸出檔案自動放入 OK 子資料夾，支援點選檔案自訂輸出檔名（按鈕或雙擊）
- 支援清單排序（上移 / 下移 / 置頂 / 置底）與刪除所選（含 Delete 鍵）/ 整批清空
- 支援 EBU R128 loudnorm 響度標準化（廣播 / 網路 / 峰值 -6 dB）
- 莫蘭迪藍灰高辨識度分層介面
"""

import os
import sys
import re
import json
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

# EBU R128 loudnorm 預設方案
LOUDNORM_PRESETS = {
    "廣播電視 (-23 LUFS / TP -6 dB)": "loudnorm=I=-23:TP=-6:LRA=11",
    "網路 / YouTube (-16 LUFS / TP -1.5 dB)": "loudnorm=I=-16:TP=-1.5:LRA=11",
    "對話均勻 (-16 LUFS / TP -6 dB)": "loudnorm=I=-16:TP=-6:LRA=11",
}

# 介面配色（低飽和莫蘭迪藍灰系）
COLORS = {
    "bg": "#EAEFF3",           # 主視窗背景（霧藍灰）
    "card_bg": "#FFFFFF",      # 區塊卡片底色
    "header_bg": "#3A506B",    # 頂部標題列與表頭（深灰藍）
    "header_fg": "#FFFFFF",    # 標題文字
    "accent_blue": "#4A6FA5",  # 選擇檔案 / 瀏覽
    "accent_teal": "#4F8A8B",  # 選擇資料夾 / 修改檔名
    "accent_purple": "#6B6F99",# 排序按鈕（上移/下移/置頂/置底）
    "accent_amber": "#C47D4E", # 刪除所選
    "accent_red": "#C85A53",   # 整批清空 / 停止
    "accent_green": "#4A8F6B", # 開始轉換
    "row_even": "#FFFFFF",     # 表格偶數列
    "row_odd": "#F4F7FA",      # 表格奇數列
    "text_dark": "#2C3E50",    # 主要文字
    "text_muted": "#607080",   # 輔助說明文字
}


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
    """移除 Windows 檔名不允許的字元"""
    cleaned = re.sub(r'[\\/:*?"<>|]', '_', name).strip()
    return cleaned


def probe_video_info(file_path):
    """使用 ffprobe 取得影片完整資訊"""
    base_name = os.path.basename(file_path)
    stem = os.path.splitext(base_name)[0]
    info = {
        "path": file_path,
        "name": base_name,
        "output_name": stem,   # 預設輸出檔名（不含副檔名），可由使用者修改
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
        self.geometry("1240x820")
        self.configure(bg=COLORS["bg"])

        self.jobs = []
        self.is_running = False
        self.stop_requested = False
        self.current_process = None
        self.time_pattern = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")

        self._setup_styles()
        self._build_ui()

    def _setup_styles(self):
        style = ttk.Style()
        try:
            style.theme_use("clam")
        except Exception:
            pass

        style.configure(
            "Custom.Treeview",
            background=COLORS["card_bg"],
            foreground=COLORS["text_dark"],
            fieldbackground=COLORS["card_bg"],
            rowheight=26,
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
            thickness=18
        )

    def _make_btn(self, parent, text, cmd, bg, fg="#FFFFFF", width=None, bold=False, padx=9):
        if isinstance(padx, (tuple, list)):
            padx = padx[0] if padx else 9
        font = ("Microsoft JhengHei", 9, "bold" if bold else "normal")
        kwargs = {
            "text": text, "command": cmd, "bg": bg, "fg": fg,
            "activebackground": "#2D4057", "activeforeground": "#FFFFFF",
            "font": font, "relief": "flat", "cursor": "hand2",
            "padx": padx, "pady": 4, "bd": 0
        }
        if width:
            kwargs["width"] = width
        return tk.Button(parent, **kwargs)

    def _build_ui(self):
        # 頂部深藍灰標題橫幅
        banner = tk.Frame(self, bg=COLORS["header_bg"], pady=10, padx=16)
        banner.pack(fill="x")
        tk.Label(
            banner, text="影片轉檔 / 聲音等化 工具",
            font=("Microsoft JhengHei", 17, "bold"),
            bg=COLORS["header_bg"], fg=COLORS["header_fg"]
        ).pack(side="left")
        tk.Label(
            banner, text="Quadro P2000 NVENC 最佳化版",
            font=("Microsoft JhengHei", 9),
            bg="#4A6583", fg="#EAF2F8", padx=8, pady=2
        ).pack(side="right")

        # 頂部按鈕列（加入 / 改名 / 刪除 / 排序 / 輸出資料夾）
        top_btn_frame = tk.Frame(self, bg=COLORS["bg"])
        top_btn_frame.pack(fill="x", padx=12, pady=(10, 4))

        self._make_btn(top_btn_frame, "＋ 選擇影片檔案", self.add_files, COLORS["accent_blue"], bold=True).pack(side="left", padx=(0, 5))
        self._make_btn(top_btn_frame, "＋ 選擇整個資料夾", self.add_folder, COLORS["accent_teal"]).pack(side="left", padx=(0, 12))

        self._make_btn(top_btn_frame, "✎ 修改檔名", self.rename_selected, "#3B7A8C", bold=True).pack(side="left", padx=(0, 5))
        self._make_btn(top_btn_frame, "刪除所選", self.delete_selected, COLORS["accent_amber"]).pack(side="left", padx=(0, 5))
        self._make_btn(top_btn_frame, "整批清空", self.clear_list, COLORS["accent_red"]).pack(side="left", padx=(0, 12))

        self._make_btn(top_btn_frame, "⤒ 置頂", self.move_top, COLORS["accent_purple"], padx=7).pack(side="left", padx=(0, 4))
        self._make_btn(top_btn_frame, "↑ 上移", self.move_up, COLORS["accent_purple"], padx=7).pack(side="left", padx=(0, 4))
        self._make_btn(top_btn_frame, "↓ 下移", self.move_down, COLORS["accent_purple"], padx=7).pack(side="left", padx=(0, 4))
        self._make_btn(top_btn_frame, "⤓ 置底", self.move_bottom, COLORS["accent_purple"], padx=7).pack(side="left", padx=(0, 12))

        self._make_btn(top_btn_frame, "開啟 OK 資料夾", self.open_output_dir, "#5C6F82").pack(side="right")
        self._make_btn(top_btn_frame, "設定輸出資料夾", self.browse_output, "#5C6F82").pack(side="right", padx=(0, 5))

        tk.Label(
            self, text="可直接拖曳影片或資料夾至清單；點選檔案後按「✎ 修改檔名」或雙擊該列即可自訂輸出檔名；按 Delete 鍵刪除所選項目",
            font=("Microsoft JhengHei", 9), bg=COLORS["bg"], fg=COLORS["text_muted"]
        ).pack(anchor="w", padx=14, pady=(2, 4))

        # 待轉換檔案 / 影片資訊表格
        list_group = tk.LabelFrame(
            self, text=" 待轉換檔案 / 影片資訊 ",
            font=("Microsoft JhengHei", 9, "bold"),
            bg=COLORS["card_bg"], fg=COLORS["header_bg"],
            bd=1, relief="solid", padx=6, pady=6
        )
        list_group.pack(fill="both", expand=True, padx=12, pady=4)

        columns = ("order", "file", "out_name", "duration", "size", "res", "fps", "vcodec", "acodec", "bitrate")
        self.tree = ttk.Treeview(list_group, columns=columns, show="headings", selectmode="extended", style="Custom.Treeview")
        self.tree.tag_configure("even", background=COLORS["row_even"])
        self.tree.tag_configure("odd", background=COLORS["row_odd"])

        headers = [
            ("order", "#", 40, "center"),
            ("file", "原始檔案", 320, "w"),
            ("out_name", "輸出檔名 (雙擊可修改)", 210, "w"),
            ("duration", "長度", 80, "center"),
            ("size", "大小", 85, "center"),
            ("res", "解析度", 95, "center"),
            ("fps", "FPS", 65, "center"),
            ("vcodec", "影片編碼", 90, "center"),
            ("acodec", "音訊編碼", 90, "center"),
            ("bitrate", "Bitrate", 105, "center"),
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

        # 註冊拖放、雙擊改名與 Delete 快捷鍵
        self.tree.drop_target_register(DND_FILES)
        self.tree.dnd_bind('<<Drop>>', self.handle_drop)
        self.tree.bind("<Double-1>", lambda e: self.rename_selected())
        self.tree.bind("<Delete>", lambda e: self.delete_selected())
        self.tree.bind("<BackSpace>", lambda e: self.delete_selected())

        # 轉換設定區塊
        cfg_group = tk.LabelFrame(
            self, text=" 轉換設定 ",
            font=("Microsoft JhengHei", 9, "bold"),
            bg=COLORS["card_bg"], fg=COLORS["header_bg"],
            bd=1, relief="solid", padx=12, pady=8
        )
        cfg_group.pack(fill="x", padx=12, pady=6)

        lbl_kw = {"bg": COLORS["card_bg"], "fg": COLORS["text_dark"], "font": ("Microsoft JhengHei", 9)}

        # 第一列
        tk.Label(cfg_group, text="輸出格式", **lbl_kw).grid(row=0, column=0, sticky="w", padx=(0, 6), pady=4)
        self.format_var = tk.StringVar(value="mp4")
        ttk.Combobox(cfg_group, textvariable=self.format_var, values=["mp4", "mov", "mpeg"], state="readonly", width=16).grid(row=0, column=1, sticky="w", padx=(0, 24), pady=4)

        tk.Label(cfg_group, text="壓縮模式", **lbl_kw).grid(row=0, column=2, sticky="w", padx=(0, 6), pady=4)
        self.quality_var = tk.StringVar(value="標準")
        ttk.Combobox(cfg_group, textvariable=self.quality_var, values=["高畫質", "標準", "輕量快速"], state="readonly", width=16).grid(row=0, column=3, sticky="w", padx=(0, 24), pady=4)

        tk.Label(cfg_group, text="硬體加速", bg=COLORS["card_bg"], fg=COLORS["accent_blue"], font=("Microsoft JhengHei", 9, "bold")).grid(row=0, column=4, sticky="w", padx=(0, 6), pady=4)
        self.hw_var = tk.StringVar(value="GPU (NVIDIA NVENC)")
        ttk.Combobox(cfg_group, textvariable=self.hw_var, values=["GPU (NVIDIA NVENC)", "CPU"], state="readonly", width=20).grid(row=0, column=5, sticky="w", pady=4)

        # 第二列
        tk.Label(cfg_group, text="解析度", **lbl_kw).grid(row=1, column=0, sticky="w", padx=(0, 6), pady=4)
        self.res_var = tk.StringVar(value="原始")
        ttk.Combobox(cfg_group, textvariable=self.res_var, values=["原始", "1920x1080", "1280x720"], state="readonly", width=16).grid(row=1, column=1, sticky="w", padx=(0, 24), pady=4)

        tk.Label(cfg_group, text="FPS", **lbl_kw).grid(row=1, column=2, sticky="w", padx=(0, 6), pady=4)
        self.fps_var = tk.StringVar(value="原始")
        ttk.Combobox(cfg_group, textvariable=self.fps_var, values=["原始", "29.97", "30", "59.94", "60"], state="readonly", width=16).grid(row=1, column=3, sticky="w", padx=(0, 24), pady=4)

        tk.Label(cfg_group, text="音量 %", **lbl_kw).grid(row=1, column=4, sticky="w", padx=(0, 6), pady=4)
        self.vol_var = tk.StringVar(value="100")
        self.vol_entry = tk.Entry(cfg_group, textvariable=self.vol_var, width=10, bg="#F8FAFC", relief="solid", bd=1)
        self.vol_entry.grid(row=1, column=5, sticky="w", pady=4)

        # 第三列：裁切與自動開啟
        tk.Label(cfg_group, text="裁切起點", **lbl_kw).grid(row=2, column=0, sticky="w", padx=(0, 6), pady=4)
        self.trim_start_var = tk.StringVar(value="")
        tk.Entry(cfg_group, textvariable=self.trim_start_var, width=18, bg="#F8FAFC", relief="solid", bd=1).grid(row=2, column=1, sticky="w", padx=(0, 24), pady=4)

        tk.Label(cfg_group, text="裁切終點", **lbl_kw).grid(row=2, column=2, sticky="w", padx=(0, 6), pady=4)
        self.trim_end_var = tk.StringVar(value="")
        tk.Entry(cfg_group, textvariable=self.trim_end_var, width=18, bg="#F8FAFC", relief="solid", bd=1).grid(row=2, column=3, sticky="w", padx=(0, 24), pady=4)

        self.auto_open_var = tk.BooleanVar(value=True)
        tk.Checkbutton(
            cfg_group, text="完成後自動開啟 OK 資料夾",
            variable=self.auto_open_var, bg=COLORS["card_bg"], fg=COLORS["text_dark"],
            activebackground=COLORS["card_bg"], font=("Microsoft JhengHei", 9)
        ).grid(row=2, column=4, columnspan=2, sticky="w", pady=4)

        # 第四列：EBU R128 響度標準化 (loudnorm)
        self.loudnorm_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            cfg_group, text="啟用 EBU R128 響度標準化 (loudnorm)",
            variable=self.loudnorm_var, command=self._toggle_loudnorm,
            bg=COLORS["card_bg"], fg=COLORS["accent_teal"],
            activebackground=COLORS["card_bg"], font=("Microsoft JhengHei", 9, "bold")
        ).grid(row=3, column=0, columnspan=2, sticky="w", pady=4)

        self.loudnorm_preset_var = tk.StringVar(value="廣播電視 (-23 LUFS / TP -6 dB)")
        self.loudnorm_combo = ttk.Combobox(
            cfg_group, textvariable=self.loudnorm_preset_var,
            values=list(LOUDNORM_PRESETS.keys()),
            state="disabled", width=34
        )
        self.loudnorm_combo.grid(row=3, column=2, columnspan=3, sticky="w", padx=(0, 12), pady=4)

        tk.Label(
            cfg_group,
            text="裁切格式可填 00:01:00 ；留空代表不裁切。啟用響度標準化時，將自動忽略「音量 %」欄位。",
            bg=COLORS["card_bg"], fg=COLORS["text_muted"], font=("Microsoft JhengHei", 8)
        ).grid(row=4, column=0, columnspan=6, sticky="w", pady=(2, 0))

        # 輸出位置區塊
        out_group = tk.LabelFrame(
            self, text=" 輸出位置 ",
            font=("Microsoft JhengHei", 9, "bold"),
            bg=COLORS["card_bg"], fg=COLORS["header_bg"],
            bd=1, relief="solid", padx=12, pady=8
        )
        out_group.pack(fill="x", padx=12, pady=4)

        self.same_dir_var = tk.BooleanVar(value=False)
        tk.Checkbutton(
            out_group, text="輸出到各原始檔案所在資料夾 (其下的 OK 資料夾)",
            variable=self.same_dir_var, command=self._toggle_out_entry,
            bg=COLORS["card_bg"], fg=COLORS["text_dark"],
            activebackground=COLORS["card_bg"], font=("Microsoft JhengHei", 9)
        ).pack(side="left", padx=(0, 10))

        self.out_dir_var = tk.StringVar(value="")
        self.out_entry = tk.Entry(out_group, textvariable=self.out_dir_var, bg="#F8FAFC", relief="solid", bd=1)
        self.out_entry.pack(side="left", fill="x", expand=True, padx=(0, 8))

        self.btn_browse = self._make_btn(out_group, "瀏覽", self.browse_output, COLORS["accent_blue"], width=8)
        self.btn_browse.pack(side="left")

        # 進度區塊
        prog_group = tk.LabelFrame(
            self, text=" 進度 ",
            font=("Microsoft JhengHei", 9, "bold"),
            bg=COLORS["card_bg"], fg=COLORS["header_bg"],
            bd=1, relief="solid", padx=12, pady=6
        )
        prog_group.pack(fill="x", padx=12, pady=4)

        self.progress_bar = ttk.Progressbar(prog_group, orient="horizontal", mode="determinate", maximum=100, style="Green.Horizontal.TProgressbar")
        self.progress_bar.pack(fill="x", pady=(2, 4))

        self.status_label = tk.Label(prog_group, text="就緒", bg=COLORS["card_bg"], fg=COLORS["text_dark"], font=("Microsoft JhengHei", 9), anchor="w")
        self.status_label.pack(fill="x")

        # 底部操作按鈕
        bot_frame = tk.Frame(self, bg=COLORS["bg"])
        bot_frame.pack(fill="x", padx=12, pady=(6, 12))

        self.btn_start = self._make_btn(bot_frame, "▶ 開始轉換", self.start_conversion, COLORS["accent_green"], width=14, bold=True)
        self.btn_start.pack(side="left", padx=(0, 8))

        self.btn_stop = self._make_btn(bot_frame, "■ 停止", self.stop_conversion, COLORS["accent_red"], width=12, bold=True)
        self.btn_stop.config(
            state="disabled",
            fg="#FFFFFF",
            disabledforeground="#FFFFFF",
        )
        self.btn_stop.pack(side="left")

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
        """重繪表格並更新序號與斑馬紋，保留指定選取狀態"""
        for item in self.tree.get_children():
            self.tree.delete(item)
        new_iids = []
        for idx, info in enumerate(self.jobs):
            tag = "even" if idx % 2 == 0 else "odd"
            iid = self.tree.insert("", "end", values=(
                idx + 1, info["path"], info["output_name"],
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

    def _check_not_running(self):
        if self.is_running:
            messagebox.showwarning("提示", "轉檔進行中，請先停止後再調整清單或修改檔名。")
            return False
        return True

    # === 修改輸出檔名 ===
    def rename_selected(self):
        if not self._check_not_running():
            return
        indices = self._get_selected_indices()
        if not indices:
            messagebox.showinfo("提示", "請先點選一個要修改檔名的檔案。")
            return
        idx = indices[0]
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

    # === 排序功能 ===
    def move_up(self):
        if not self._check_not_running():
            return
        indices = self._get_selected_indices()
        if not indices or indices[0] == 0:
            return
        new_indices = []
        for i in indices:
            self.jobs[i - 1], self.jobs[i] = self.jobs[i], self.jobs[i - 1]
            new_indices.append(i - 1)
        self._refresh_tree(new_indices)

    def move_down(self):
        if not self._check_not_running():
            return
        indices = self._get_selected_indices()
        if not indices or indices[-1] == len(self.jobs) - 1:
            return
        new_indices = []
        for i in reversed(indices):
            self.jobs[i + 1], self.jobs[i] = self.jobs[i], self.jobs[i + 1]
            new_indices.append(i + 1)
        self._refresh_tree(new_indices)

    def move_top(self):
        if not self._check_not_running():
            return
        indices = self._get_selected_indices()
        if not indices:
            return
        selected = [self.jobs[i] for i in indices]
        remaining = [j for idx, j in enumerate(self.jobs) if idx not in set(indices)]
        self.jobs = selected + remaining
        self._refresh_tree(list(range(len(selected))))

    def move_bottom(self):
        if not self._check_not_running():
            return
        indices = self._get_selected_indices()
        if not indices:
            return
        selected = [self.jobs[i] for i in indices]
        remaining = [j for idx, j in enumerate(self.jobs) if idx not in set(indices)]
        self.jobs = remaining + selected
        start = len(remaining)
        self._refresh_tree(list(range(start, start + len(selected))))

    # === 刪除功能 ===
    def delete_selected(self):
        if not self._check_not_running():
            return
        indices = self._get_selected_indices()
        if not indices:
            return
        idx_set = set(indices)
        self.jobs = [j for idx, j in enumerate(self.jobs) if idx not in idx_set]
        next_sel = [min(indices[0], len(self.jobs) - 1)] if self.jobs else None
        self._refresh_tree(next_sel)
        self.status_label.config(text=f"已刪除 {len(indices)} 個檔案（剩餘 {len(self.jobs)} 個）")

    def clear_list(self):
        if not self._check_not_running():
            return
        if not self.jobs:
            return
        self.jobs.clear()
        self._refresh_tree()
        self.progress_bar["value"] = 0
        self.status_label.config(text="已清空所有清單，就緒")

    # === 加入檔案 ===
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
        last_ok_dir = ""

        for idx, job in enumerate(self.jobs, start=1):
            if self.stop_requested:
                break

            base_out_dir = os.path.dirname(job["path"]) if self.same_dir_var.get() else self.out_dir_var.get().strip()
            ok_dir = os.path.join(base_out_dir, "OK")
            os.makedirs(ok_dir, exist_ok=True)
            last_ok_dir = ok_dir

            # 使用自訂的 output_name（未修改時預設為原始檔名）
            out_path = os.path.join(ok_dir, f"{job['output_name']}{fmt_ext}")
            cmd = self._build_ffmpeg_cmd(job, out_path)

            self.after(0, lambda i=idx, t=total, n=f"{job['output_name']}{fmt_ext}": self.status_label.config(text=f"轉檔中 ({i}/{t})：{n}"))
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

        self.after(0, lambda d=last_ok_dir: self._on_finish(d))

    def _on_finish(self, last_ok_dir):
        self.is_running = False
        self.btn_start.config(state="normal")
        self.btn_stop.config(state="disabled")
        if self.stop_requested:
            self.status_label.config(text="已停止轉檔")
        else:
            self.progress_bar["value"] = 100
            self.status_label.config(text="全部轉檔完成（檔案已輸出至 OK 資料夾）")
            if self.auto_open_var.get() and last_ok_dir and os.path.isdir(last_ok_dir):
                if sys.platform == "win32":
                    os.startfile(last_ok_dir)


if __name__ == "__main__":
    TranscoderV5App().mainloop()
