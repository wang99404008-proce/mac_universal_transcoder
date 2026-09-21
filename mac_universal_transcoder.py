"""
mac_universal_transcoder.py
Windows & Mac 雙系統旗艦通用版 (自動 GPU 硬體加速版)
- Mac M 系列晶片：自動啟用 VideoToolbox 硬體編碼
- Windows 電腦：自動依序探測 NVENC (NVIDIA) / QSV (Intel) / AMF (AMD)，無顯卡則安全降級 CPU 超快模式
"""

import os
import sys
import time
import subprocess
import signal
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import re
import ctypes

# 💡 自動解析執行路徑與環境變數
if getattr(sys, 'frozen', False):
    BUNDLE_DIR = os.path.dirname(sys.executable)
    os.environ["PATH"] = BUNDLE_DIR + os.pathsep + os.environ.get("PATH", "")
    os.environ['TKDND_LIBRARY'] = os.path.join(sys._MEIPASS if hasattr(sys, '_MEIPASS') else BUNDLE_DIR, 'tkinterdnd2')
else:
    BUNDLE_DIR = os.path.dirname(os.path.abspath(__file__))

FFMPEG_BIN = os.path.join(BUNDLE_DIR, "ffmpeg.exe") if sys.platform == "win32" and os.path.exists(os.path.join(BUNDLE_DIR, "ffmpeg.exe")) else "ffmpeg"
FFPROBE_BIN = os.path.join(BUNDLE_DIR, "ffprobe.exe") if sys.platform == "win32" and os.path.exists(os.path.join(BUNDLE_DIR, "ffprobe.exe")) else "ffprobe"

from tkinterdnd2 import DND_FILES, TkinterDnD

# 🚀 放在這裡：自動探測當前硬體最適編碼器
def get_best_encoder():
    """自動偵測目前環境最適用的硬體編碼器"""
    if sys.platform == "darwin":
        return "h264_videotoolbox", ["-b:v", "8000k"]
    
    encoders_to_test = [
        ("h264_nvenc", ["-preset", "p4", "-b:v", "8000k"]),     # NVIDIA
        ("h264_qsv", ["-preset", "veryfast", "-b:v", "8000k"]), # Intel
        ("h264_amf", ["-usage", "transcoding", "-b:v", "8000k"])# AMD
    ]
    
    creationflags = 0x08000000 if sys.platform == "win32" else 0
    for enc, extra_args in encoders_to_test:
        try:
            test_cmd = [FFMPEG_BIN, "-f", "lavfi", "-i", "nullsrc=s=64x64:d=0.1", "-c:v", enc, "-f", "null", "-"]
            res = subprocess.run(test_cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=creationflags)
            if res.returncode == 0:
                return enc, extra_args
        except Exception:
            continue

    return "libx264", ["-preset", "veryfast", "-crf", "22"]

# 預先偵測一次硬體編碼器
BEST_ENCODER, BEST_ENCODER_ARGS = get_best_encoder()

FORMATS = {
    "YouTube 1080p (MP4)": {
        "ext": ".mp4",
        "audio": ["-c:a", "aac", "-b:a", "192k"]
    },
    "通用高清 1080p (MOV)": {
        "ext": ".mov",
        "audio": ["-c:a", "aac", "-b:a", "192k"]
    },
    "MPEG TV 1080p": {
        "ext": ".mpg",
        "cmd": ["-c:v", "mpeg2video", "-b:v", "15000k", "-c:a", "mp2", "-b:a", "384k"]
    }
}

def get_duration(file_path):
    cmd = [
        FFPROBE_BIN, "-v", "error", 
        "-show_entries", "format=duration", 
        "-of", "default=noprint_wrappers=1:nokey=1", 
        file_path
    ]
    try:
        creationflags = 0x08000000 if sys.platform == "win32" else 0
        output = subprocess.check_output(cmd, creationflags=creationflags, stderr=subprocess.DEVNULL).decode('utf-8').strip()
        val = float(output)
        return val if val > 0 else 1.0
    except Exception:
        return 1.0

class Job:
    def __init__(self, file_path):
        self.file_path = file_path
        self.status = "等待中"
        self.percent = 0.0
        self.eta = "--s"
        self.duration = 1.0

class ProQueueApp(TkinterDnD.Tk):
    def __init__(self):
        super().__init__()
        self.title("Pro Video Transcoder (Hardware Accelerated)")
        self.geometry("820x540")
        
        self.jobs = []
        self.current_idx = -1
        self.process = None
        self.output_dir = ""
        self.is_paused = False
        self.start_time = 0.0
        self.time_pattern = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")

        tk.Label(self, text="🎬 旗艦多檔案佇列轉檔管理系統", font=("Arial", 16, "bold")).pack(pady=10)

        ctrl_frame = tk.Frame(self)
        ctrl_frame.pack(fill="x", padx=15, pady=5)
        
        tk.Label(ctrl_frame, text="格式:").pack(side="left")
        self.format_var = tk.StringVar(value="YouTube 1080p (MP4)")
        self.combo_format = ttk.Combobox(ctrl_frame, textvariable=self.format_var, values=list(FORMATS.keys()), state="readonly", width=22)
        self.combo_format.pack(side="left", padx=5)

        tk.Button(ctrl_frame, text="📁 選擇輸出資料夾", command=self.select_output).pack(side="left", padx=5)
        self.lbl_out = tk.Label(ctrl_frame, text="尚未設定輸出路徑", fg="red")
        self.lbl_out.pack(side="left", padx=5)

        btn_frame = tk.Frame(self)
        btn_frame.pack(fill="x", padx=15, pady=5)
        tk.Button(btn_frame, text="➕ 按鈕選取多檔", command=self.add_files, bg="#3498db", fg="black").pack(side="left", padx=3)
        tk.Button(btn_frame, text="❌ 刪除所選任務", command=self.delete_selected, bg="#e74c3c", fg="black").pack(side="left", padx=3)
        tk.Button(btn_frame, text="⏯ 暫停 / 繼續", command=self.toggle_pause, bg="#f1c40f", fg="black").pack(side="left", padx=3)
        
        tk.Button(btn_frame, text="⬆ 向上移動", command=self.move_up, bg="#9b59b6", fg="black").pack(side="left", padx=10)
        tk.Button(btn_frame, text="⬇ 向下移動", command=self.move_down, bg="#9b59b6", fg="black").pack(side="left", padx=3)
        
        tk.Button(btn_frame, text="▶ 開始批次轉檔", command=self.start_batch, bg="#2ecc71", fg="black", font=("Arial", 10, "bold")).pack(side="right", padx=3)

        table_frame = tk.Frame(self)
        table_frame.pack(fill="both", expand=True, padx=15, pady=5)
        
        columns = ("name", "status", "progress", "eta")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        self.tree.heading("name", text="檔案名稱 (支援直接拖曳影片到此處放開)")
        self.tree.heading("status", text="狀態")
        self.tree.heading("progress", text="進度")
        self.tree.heading("eta", text="剩餘時間")
        
        self.tree.column("name", width=370, anchor="w")
        self.tree.column("status", width=100, anchor="center")
        self.tree.column("progress", width=100, anchor="center")
        self.tree.column("eta", width=100, anchor="center")
        self.tree.pack(fill="both", expand=True, side="left")

        scrollbar = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scrollbar.set)
        scrollbar.pack(fill="y", side="right")

        self.tree.drop_target_register(DND_FILES)
        self.tree.dnd_bind('<<Drop>>', self.handle_drop)

        hint_frame = tk.LabelFrame(self, text=" 💡 系統運行狀態 ", fg="#7f8c8d", font=("Arial", 10, "bold"))
        hint_frame.pack(fill="x", padx=15, pady=10, side="bottom")
        
        hint_text = f"• 編碼引擎：目前使用硬體加速 [{BEST_ENCODER}]。\n" \
                    "• 畫面規範：強制輸出 1920x1080 HD，非 16:9 自動補黑邊。\n" \
                    "• 支援拖曳：直接將多部影片拖曳至上方列表即可排入轉檔佇列。"
        
        lbl_hint = tk.Label(hint_frame, text=hint_text, justify="left", anchor="w", fg="#333333", font=("Arial", 10))
        lbl_hint.pack(fill="x", padx=10, pady=5)

    def select_output(self):
        res = filedialog.askdirectory()
        if res:
            self.output_dir = res
            self.lbl_out.config(text=f"📂 {os.path.basename(res)}", fg="green")

    def add_files(self):
        files = filedialog.askopenfilenames(filetypes=[("Video", "*.mp4 *.mov *.mkv *.avi *.mpeg *.mpg")])
        self.process_incoming_files(files)

    def handle_drop(self, event):
        data = event.data
        files = []
        if data.startswith('{'):
            files = re.findall(r'\{(.*?)\}', data)
        else:
            files = data.split()
        clean_files = [f.strip('"').strip("'") for f in files if f]
        self.process_incoming_files(clean_files)

    def process_incoming_files(self, file_list):
        valid_extensions = ('.mp4', '.mov', '.mkv', '.avi', '.mpeg', '.mpg')
        added_count = 0
        for f in file_list:
            if os.path.isfile(f) and f.lower().endswith(valid_extensions):
                if any(j.file_path == f for j in self.jobs):
                    continue
                job = Job(f)
                self.jobs.append(job)
                added_count += 1
        if added_count > 0:
            self.refresh_table()

    def refresh_table(self):
        selected = self.tree.selection()
        selected_idx = int(selected[0]) if selected else None
        for item in self.tree.get_children():
            self.tree.delete(item)
        for idx, job in enumerate(self.jobs):
            name = os.path.basename(job.file_path)
            pct_str = f"{job.percent:.1f}%" if job.status in ("轉檔中", "已完成") else "--"
            self.tree.insert("", "end", iid=str(idx), values=(name, job.status, pct_str, job.eta))
        if selected_idx is not None and selected_idx < len(self.jobs):
            self.tree.selection_set(str(selected_idx))

    def move_up(self):
        selected = self.tree.selection()
        if not selected:
            return
        idx = int(selected[0])
        if idx == 0 or idx == self.current_idx or (idx - 1) == self.current_idx:
            return
        self.jobs[idx], self.jobs[idx-1] = self.jobs[idx-1], self.jobs[idx]
        self.refresh_table()
        self.tree.selection_set(str(idx - 1))

    def move_down(self):
        selected = self.tree.selection()
        if not selected:
            return
        idx = int(selected[0])
        if idx == len(self.jobs) - 1 or idx == self.current_idx or (idx + 1) == self.current_idx:
            return
        self.jobs[idx], self.jobs[idx+1] = self.jobs[idx+1], self.jobs[idx]
        self.refresh_table()
        self.tree.selection_set(str(idx + 1))

    def delete_selected(self):
        selected = self.tree.selection()
        if not selected:
            return
        idx_to_del = int(selected[0])
        if idx_to_del == self.current_idx:
            if self.process:
                self.process.terminate()
                self.process = None
            self.is_paused = False
            self.current_idx = -1
            del self.jobs[idx_to_del]
            self.refresh_table()
            self.after(10, self.start_next_job)
        else:
            del self.jobs[idx_to_del]
            if self.current_idx > idx_to_del:
                self.current_idx -= 1
            self.refresh_table()

    def toggle_pause(self):
        if self.process is None or self.current_idx == -1:
            return
        
        job = self.jobs[self.current_idx]
        if not self.is_paused:
            if sys.platform == "win32":
                handle = ctypes.windll.kernel32.OpenProcess(0x1F0FFF, False, self.process.pid)
                ctypes.windll.ntdll.NtSuspendProcess(handle)
                ctypes.windll.kernel32.CloseHandle(handle)
            else:
                os.kill(self.process.pid, signal.SIGSTOP)[cite: 1, 3]
            self.is_paused = True
            job.status = "已暫停"
        else:
            if sys.platform == "win32":
                handle = ctypes.windll.kernel32.OpenProcess(0x1F0FFF, False, self.process.pid)
                ctypes.windll.ntdll.NtResumeProcess(handle)
                ctypes.windll.kernel32.CloseHandle(handle)
            else:
                os.kill(self.process.pid, signal.SIGCONT)[cite: 1, 3]
            self.is_paused = False
            job.status = "轉檔中"
            self.start_time = time.time() - (self.start_time_offset if hasattr(self, 'start_time_offset') else 0)
        self.refresh_table()

    def start_batch(self):
        if not self.output_dir:
            messagebox.showwarning("提示", "請先設定輸出資料夾！")
            return
        if not self.jobs:
            messagebox.showwarning("提示", "佇列中目前沒有任何檔案！")
            return
        if self.current_idx != -1:
            messagebox.showwarning("提示", "批次轉檔已經在運行中！")
            return
        self.current_idx = -1
        self.start_next_job()

    def start_next_job(self):
        next_idx = -1
        for i, job in enumerate(self.jobs):
            if job.status == "等待中":
                next_idx = i
                break
        if next_idx == -1:
            self.current_idx = -1
            messagebox.showinfo("完成", "所有批次佇列轉檔完成！")
            return

        self.current_idx = next_idx
        job = self.jobs[self.current_idx]
        job.status = "轉檔中"
        job.duration = get_duration(job.file_path)
        self.start_time = time.time()
        self.is_paused = False
        
        fmt_config = FORMATS[self.format_var.get()]
        name = os.path.splitext(os.path.basename(job.file_path))[0]
        out_path = os.path.join(self.output_dir, name + fmt_config["ext"])
        vf_filter = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2"
        
        # 動態判斷：如果是 MPEG TV 保持原始參數，其餘格式啟用 GPU 硬體加速
        if "cmd" in fmt_config:
            video_encoding_args = fmt_config["cmd"]
        else:
            video_encoding_args = ["-c:v", BEST_ENCODER, *BEST_ENCODER_ARGS, *fmt_config["audio"]]

        cmd = [FFMPEG_BIN, "-y", "-i", job.file_path, "-vf", vf_filter, *video_encoding_args, out_path]
        
        creationflags = 0x08000000 if sys.platform == "win32" else 0
        try:
            self.process = subprocess.Popen(
                cmd, 
                stdout=subprocess.DEVNULL, 
                stderr=subprocess.PIPE, 
                text=True,
                encoding="utf-8",
                errors="ignore",
                creationflags=creationflags
            )
            if sys.platform != "win32":
                os.set_blocking(self.process.stderr.fileno(), False)
        except Exception as e:
            messagebox.showerror("轉檔啟動失敗", f"無法啟動轉檔程序：\n{str(e)}")
            job.status = "失敗"
            self.current_idx = -1
            self.refresh_table()
            return
            
        self.refresh_table()
        self.check_progress_loop()

    def check_progress_loop(self):
        if self.process is None or self.current_idx == -1:
            return

        status = self.process.poll()
        job = self.jobs[self.current_idx]
        
        if not self.is_paused:
            try:
                for _ in range(5):
                    line = self.process.stderr.readline()
                    if not line:
                        break
                    match = self.time_pattern.search(line)
                    if match:
                        hours, minutes, seconds = int(match.group(1)), int(match.group(2)), float(match.group(3))
                        out_sec = hours * 3600 + minutes * 60 + seconds
                        job.percent = min(out_sec / job.duration * 100, 100)
                        elapsed = time.time() - self.start_time
                        self.start_time_offset = elapsed 

                        if job.percent > 0.5:
                            eta = int((elapsed / job.percent) * (100 - job.percent))
                            job.eta = f"{eta}s"
                        else:
                            job.eta = "--s"
                        self.tree.item(str(self.current_idx), values=(os.path.basename(job.file_path), job.status, f"{job.percent:.1f}%", job.eta))
            except Exception:
                pass

        if status is not None:
            self.process.wait()
            self.process = None
            if status == 0:
                job.status = "已完成"
                job.percent = 100.0
                job.eta = "0s"
            else:
                job.status = "失敗"
            self.refresh_table()
            self.after(50, self.start_next_job)
        else:
            self.after(50, self.check_progress_loop)

if __name__ == "__main__":
    ProQueueApp().mainloop()
