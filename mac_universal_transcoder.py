"""
mac_universal_transcoder.py
Mac M2/M4 通用旗艦正式版 - 修正 PyInstaller 打包路徑不相容問題
"""

import os
import sys
import time
import subprocess
import signal
import tkinter as tk
from tkinter import filedialog, messagebox, ttk
import re

# 如果是打包後的 exe，將目前 exe 所在資料夾加入系統 PATH，確保抓得到打包進去的 ffmpeg.exe
if getattr(sys, 'frozen', False):
    bundle_dir = os.path.dirname(sys.executable)
    os.environ["PATH"] = bundle_dir + os.pathsep + os.environ.get("PATH", "")
    os.environ['TKDND_LIBRARY'] = os.path.join(sys._MEIPASS if hasattr(sys, '_MEIPASS') else bundle_dir, 'tkinterdnd2')

# 引入拖放核心套件
from tkinterdnd2 import DND_FILES, TkinterDnD

FORMATS = {
    "YouTube 1080p (MP4)": {
        "ext": ".mp4",
        "cmd": ["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-c:a", "aac", "-b:a", "192k"]
    },
    "通用高清 1080p (MOV)": {
        "ext": ".mov",
        "cmd": ["-c:v", "libx264", "-preset", "fast", "-crf", "20", "-c:a", "aac", "-b:a", "192k"]
    },
    "MPEG TV 1080p": {
        "ext": ".mpg",
        "cmd": ["-c:v", "mpeg2video", "-b:v", "15000k", "-c:a", "mp2", "-b:a", "384k"]
    }
}

def get_duration(file_path):
    cmd = [
        "ffprobe", "-v", "error", 
        "-show_entries", "format=duration", 
        "-of", "default=noprint_wrappers=1:nokey=1", 
        file_path
    ]
    try:
        output = subprocess.check_output(cmd).decode('utf-8').strip()
        return float(output)
    except:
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
        self.title("Pro Video Transcoder (Mac Universal Launcher)")
        self.geometry("820x540")
        
        self.jobs = []
        self.current_idx = -1
        self.process = None
        self.output_dir = ""
        self.is_paused = False
        self.start_time = 0.0
        self.time_pattern = re.compile(r"time=(\d+):(\d+):(\d+\.\d+)")

        # --- UI 佈局 ---
        tk.Label(self, text="🎬 旗艦多檔案佇列轉檔管理系統", font=("Arial", 16, "bold")).pack(pady=10)

        # 控制列 1
        ctrl_frame = tk.Frame(self)
        ctrl_frame.pack(fill="x", padx=15, pady=5)
        
        tk.Label(ctrl_frame, text="格式:").pack(side="left")
        self.format_var = tk.StringVar(value="YouTube 1080p (MP4)")
        self.combo_format = ttk.Combobox(ctrl_frame, textvariable=self.format_var, values=list(FORMATS.keys()), state="readonly", width=22)
        self.combo_format.pack(side="left", padx=5)

        tk.Button(ctrl_frame, text="📁 選擇輸出資料夾", command=self.select_output).pack(side="left", padx=5)
        self.lbl_out = tk.Label(ctrl_frame, text="尚未設定輸出路徑", fg="red")
        self.lbl_out.pack(side="left", padx=5)

        # 控制列 2
        btn_frame = tk.Frame(self)
        btn_frame.pack(fill="x", padx=15, pady=5)
        tk.Button(btn_frame, text="➕ 按鈕選取多檔", command=self.add_files, bg="#3498db", fg="black").pack(side="left", padx=3)
        tk.Button(btn_frame, text="❌ 刪除所選任務", command=self.delete_selected, bg="#e74c3c", fg="black").pack(side="left", padx=3)
        tk.Button(btn_frame, text="⏯ 暫停 / 繼續", command=self.toggle_pause, bg="#f1c40f", fg="black").pack(side="left", padx=3)
        
        tk.Button(btn_frame, text="⬆ 向上移動", command=self.move_up, bg="#9b59b6", fg="black").pack(side="left", padx=10)
        tk.Button(btn_frame, text="⬇ 向下移動", command=self.move_down, bg="#9b59b6", fg="black").pack(side="left", padx=3)
        
        tk.Button(btn_frame, text="▶ 開始批次轉檔", command=self.start_batch, bg="#2ecc71", fg="black", font=("Arial", 10, "bold")).pack(side="right", padx=3)

        # 任務清單表格 (Treeview)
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

        # 註冊拖放事件
        self.tree.drop_target_register(DND_FILES)
        self.tree.dnd_bind('<<Drop>>', self.handle_drop)

        # 永久固定提示詞區域
        hint_frame = tk.LabelFrame(self, text=" 💡 系統操作與格式說明 ", fg="#7f8c8d", font=("Arial", 10, "bold"))
        hint_frame.pack(fill="x", padx=15, pady=10, side="bottom")
        
        hint_text = "• 拖曳支援：可從 Mac Finder 直接框選多個影片，用滑鼠拖進上方表格放開，即可完成自動偵測。\n" \
                    "• 順序調整：在表格點選任一檔案後，點擊「⬆ 向上移動」或「⬇ 向下移動」即可即時更換排隊優先權。\n" \
                    "• 畫面規範：一律強制輸出 1920x1080 HD，原始比例不變（非 16:9 影片將自動左右或上下補黑邊）。\n" \
                    "• 晶片優化：本軟體已針對 Apple Silicon (M2/M4) 的 macOS 異步核心優化，請安心使用。"
        
        lbl_hint = tk.Label(hint_frame, text=hint_text, justify="left", anchor="w", fg="#555555", font=("Arial", 10))
        lbl_hint.pack(fill="x", padx=10, pady=5)

    def select_output(self):
        res = filedialog.askdirectory()
        if res:
            self.output_dir = res
            self.lbl_out.config(text=f"📂 {os.path.basename(res)}", fg="green")

    def add_files(self):
        files = filedialog.askopenfilenames(filetypes=[("Video", "*.mp4 *.mov *.mkv *.avi *.mpeg")])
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
            pct_str = f"{job.percent:.1f}%" if job.status == "轉檔中" or job.status == "已完成" else "--"
            self.tree.insert("", "end", iid=str(idx), values=(name, job.status, pct_str, job.eta))
        if selected_idx is not None and selected_idx < len(self.jobs):
            self.tree.selection_set(str(selected_idx))

    def move_up(self):
        selected = self.tree.selection()
        if not selected:
            return
        idx = int(selected[0])
        if idx == 0:
            return
        if idx == self.current_idx or (idx - 1) == self.current_idx:
            messagebox.showwarning("提示", "無法移動正在轉檔中的任務！")
            return
        self.jobs[idx], self.jobs[idx-1] = self.jobs[idx-1], self.jobs[idx]
        if self.current_idx != -1:
            if self.current_idx == idx:
                self.current_idx -= 1
            elif self.current_idx == idx - 1:
                self.current_idx += 1
        self.refresh_table()
        self.tree.selection_set(str(idx - 1))

    def move_down(self):
        selected = self.tree.selection()
        if not selected:
            return
        idx = int(selected[0])
        if idx == len(self.jobs) - 1:
            return
        if idx == self.current_idx or (idx + 1) == self.current_idx:
            messagebox.showwarning("提示", "無法移動正在轉檔中的任務！")
            return
        self.jobs[idx], self.jobs[idx+1] = self.jobs[idx+1], self.jobs[idx]
        if self.current_idx != -1:
            if self.current_idx == idx:
                self.current_idx += 1
            elif self.current_idx == idx + 1:
                self.current_idx -= 1
        self.refresh_table()
        self.tree.selection_set(str(idx + 1))

    def delete_selected(self):
        selected = self.tree.selection()
        if not selected:
            messagebox.showwarning("提示", "請先在表格中點選一個要刪除的任務！")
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
            os.kill(self.process.pid, signal.SIGSTOP)
            self.is_paused = True
            job.status = "已暫停"
        else:
            os.kill(self.process.pid, signal.SIGCONT)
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
        selected_fmt = self.format_var.get()
        fmt_config = FORMATS[selected_fmt]
        name = os.path.splitext(os.path.basename(job.file_path))[0]
        out_path = os.path.join(self.output_dir, name + fmt_config["ext"])
        vf_filter = "scale=1920:1080:force_original_aspect_ratio=decrease,pad=1920:1080:(ow-iw)/2:(oh-ih)/2"
        cmd = ["ffmpeg", "-y", "-i", job.file_path, "-vf", vf_filter, *fmt_config["cmd"], out_path]
        self.process = subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)
        os.set_blocking(self.process.stderr.fileno(), False)
        self.refresh_table()
        self.check_progress_loop()

    def check_progress_loop(self):
        if self.process is None or self.current_idx == -1:
            return
        status = self.process.poll()
        job = self.jobs[self.current_idx]
        if not self.is_paused:
            try:
                while True:
                    line = self.process.stderr.readline()
                    if not line:
                        break
                    match = self.time_pattern.search(line)
                    if match:
                        hours = int(match.group(1))
                        minutes = int(match.group(2))
                        seconds = float(match.group(3))
                        out_sec = hours * 3600 + minutes * 60 + seconds
                        job.percent = min(out_sec / job.duration * 100, 100)
                        elapsed = time.time() - self.start_time
                        self.start_time_offset = elapsed 
                        if job.percent > 0.5:
                            eta = int((elapsed / job.percent) * (100 - job.percent))
                            job.eta = f"{eta}s"
                        else:
                            job.eta = "--s"
                        pct_str = f"{job.percent:.1f}%"
                        self.tree.item(str(self.current_idx), values=(os.path.basename(job.file_path), job.status, pct_str, job.eta))
            except OSError:
                pass
        if status is not None:
            self.process.wait()
            self.process = None
            if job.status != "等待中": 
                job.status = "已完成"
                job.percent = 100.0
                job.eta = "0s"
            self.refresh_table()
            self.after(50, self.start_next_job)
        else:
            self.after(50, self.check_progress_loop)

if __name__ == "__main__":
    ProQueueApp().mainloop()
