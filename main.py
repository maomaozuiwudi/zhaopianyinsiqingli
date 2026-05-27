"""
照片隐私清理器 - 主界面
"""
import os
import json
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from datetime import datetime

from privacy_engine import (
    SUPPORTED_EXTENSIONS, ALL_EXTENSIONS,
    PhotoScanThread, PhotoCleanThread, restore_from_backup, clean_backups,
    get_backup_dir,
)

HAS_PYSTRAY = False
try:
    import pystray
    from PIL import Image as PILImage, ImageDraw as PILDraw
    HAS_PYSTRAY = True
except ImportError:
    pass


class App:
    def __init__(self):
        self.root = tk.Tk()
        self.root.title("照片隐私清理器")
        self.root.geometry("960x680")
        self.root.minsize(760, 520)

        self._photos = []
        self._selected_indices = set()
        self._clean_mode = tk.StringVar(value="完全清除")
        self._output_mode = tk.StringVar(value="覆盖原文件")
        self._output_dir = ""
        self._scan_thread = None
        self._clean_thread = None
        self._verify_thread = None
        self._backup_map = {}
        self._log_lines = []
        self._tray = None
        self._closing = False

        self._load_config()
        self._build_ui()
        self._setup_tray()
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

    def run(self):
        self.root.mainloop()

    def _appdata_dir(self):
        d = os.path.join(os.environ.get('APPDATA', os.path.expanduser('~')), 'PhotoPrivacyCleaner')
        os.makedirs(d, exist_ok=True)
        return d

    def _load_config(self):
        try:
            p = os.path.join(self._appdata_dir(), 'config.json')
            if os.path.isfile(p):
                with open(p, 'r', encoding='utf-8') as f:
                    cfg = json.load(f)
                if cfg.get('output_dir'):
                    self._output_dir = cfg['output_dir']
        except Exception:
            pass

    def _save_config(self):
        try:
            p = os.path.join(self._appdata_dir(), 'config.json')
            with open(p, 'w', encoding='utf-8') as f:
                json.dump({'output_dir': self._output_dir}, f)
        except Exception:
            pass

    def _build_ui(self):
        main = ttk.Frame(self.root, padding=8)
        main.pack(fill="both", expand=True)

        self._build_toolbar(main)
        self._build_content(main)
        self._build_log_panel(main)
        self._build_bottom_bar(main)

    def _build_toolbar(self, parent):
        toolbar = ttk.Frame(parent)
        toolbar.pack(fill="x", pady=(0, 6))

        left = ttk.Frame(toolbar)
        left.pack(side="left")
        ttk.Button(left, text="添加照片", command=self._add_photos).pack(side="left", padx=(0, 4))
        ttk.Button(left, text="添加文件夹", command=self._add_folder).pack(side="left", padx=(0, 4))
        ttk.Button(left, text="清空列表", command=self._clear_photos).pack(side="left", padx=(0, 10))

        right = ttk.Frame(toolbar)
        right.pack(side="right")

        ttk.Label(right, text="输出:").pack(side="left", padx=(0, 2))
        cb_out = ttk.Combobox(right, textvariable=self._output_mode, width=14,
                              values=["覆盖原文件", "输出到新文件夹", "文件名加后缀"],
                              state="readonly")
        cb_out.pack(side="left", padx=(0, 8))
        cb_out.bind('<<ComboboxSelected>>', self._on_output_mode_change)

        ttk.Label(right, text="模式:").pack(side="left", padx=(0, 2))
        cb_mode = ttk.Combobox(right, textvariable=self._clean_mode, width=14,
                               values=["完全清除", "保留安全信息"], state="readonly")
        cb_mode.pack(side="left", padx=(0, 8))


    def _on_output_mode_change(self, event=None):
        mode = self._output_mode.get()
        if mode == '输出到新文件夹' and not self._output_dir:
            self._select_output_dir()
        if mode != '输出到新文件夹':
            self._output_dir = ""

    def _select_output_dir(self):
        d = filedialog.askdirectory(title="选择输出文件夹", parent=self.root)
        if d:
            self._output_dir = d
            self._save_config()

    def _build_content(self, parent):
        pw = ttk.PanedWindow(parent, orient="horizontal")
        pw.pack(fill="both", expand=True, pady=(0, 6))

        # left: treeview
        tree_frame = ttk.Frame(pw)
        pw.add(tree_frame, weight=3)

        columns = ("filename", "type", "size", "risk", "status")
        self._tree = ttk.Treeview(tree_frame, columns=columns, show="headings",
                                  selectmode="extended")
        self._tree.heading("filename", text="文件名", command=lambda: self._sort_by('filename'))
        self._tree.heading("type", text="类型")
        self._tree.heading("size", text="大小")
        self._tree.heading("risk", text="隐私风险")
        self._tree.heading("status", text="状态")

        self._tree.column("filename", width=220, minwidth=120)
        self._tree.column("type", width=50, minwidth=40, stretch=False)
        self._tree.column("size", width=70, minwidth=60, stretch=False)
        self._tree.column("risk", width=80, minwidth=70, stretch=False)
        self._tree.column("status", width=80, minwidth=60, stretch=False)

        vsb = ttk.Scrollbar(tree_frame, orient="vertical", command=self._tree.yview)
        hsb = ttk.Scrollbar(tree_frame, orient="horizontal", command=self._tree.xview)
        self._tree.configure(yscrollcommand=vsb.set, xscrollcommand=hsb.set)
        self._tree.grid(row=0, column=0, sticky="nsew")
        vsb.grid(row=0, column=1, sticky="ns")
        hsb.grid(row=1, column=0, sticky="ew")
        tree_frame.grid_rowconfigure(0, weight=1)
        tree_frame.grid_columnconfigure(0, weight=1)

        self._tree.bind("<<TreeviewSelect>>", self._on_tree_select)
        self._tree.bind("<Button-3>", self._on_tree_right_click)
        self._tree.tag_configure("danger", background="#ffe0e0")
        self._tree.tag_configure("warning", background="#fff3cd")
        self._tree.tag_configure("safe", background="#e0f5e0")
        self._tree.tag_configure("error", background="#f0f0f0")
        self._tree.tag_configure("cleaned", background="#d4edda")

        # right: detail panel
        detail_frame = ttk.Frame(pw)
        pw.add(detail_frame, weight=2)

        thumb_frame = ttk.LabelFrame(detail_frame, text="预览", padding=4)
        thumb_frame.pack(fill="x", pady=(0, 6))
        self._thumb_label = ttk.Label(thumb_frame, text="选择照片查看详情", anchor="center")
        self._thumb_label.pack(fill="both", expand=True, ipady=40)

        meta_frame = ttk.LabelFrame(detail_frame, text="元数据详情", padding=4)
        meta_frame.pack(fill="both", expand=True)
        self._detail_text = tk.Text(meta_frame, wrap="word", state="disabled",
                                    font=("Microsoft YaHei UI", 9), height=14)
        self._detail_text.pack(fill="both", expand=True)

    def _build_log_panel(self, parent):
        log_frame = ttk.LabelFrame(parent, text="处理日志", padding=2)
        log_frame.pack(fill="x", pady=(0, 6))
        self._log_text = tk.Text(log_frame, wrap="word", state="disabled",
                                 font=("Consolas", 9), height=4)
        self._log_text.pack(fill="x")

    def _build_bottom_bar(self, parent):
        bar = ttk.Frame(parent)
        bar.pack(fill="x")

        ttk.Button(bar, text="开始清理", command=self._execute_clean).pack(side="left", padx=(0, 6))
        self._undo_btn = ttk.Button(bar, text="撤销全部", command=self._undo_all, state="disabled")
        self._undo_btn.pack(side="left", padx=(0, 10))

        self._progress = ttk.Progressbar(bar, length=260, mode="determinate")
        self._progress.pack(side="left", padx=(0, 10))

        self._status_label = ttk.Label(bar, text="就绪")
        self._status_label.pack(side="left")

    def _setup_tray(self):
        if not HAS_PYSTRAY:
            return
        try:
            img = PILImage.new("RGB", (32, 32), "#4a90d9")
            draw = PILDraw.Draw(img)
            draw.text((10, 4), "P", fill="white")
            menu = pystray.Menu(
                pystray.MenuItem("显示主窗口", self._show_window, default=True),
                pystray.MenuItem("退出", self._tray_quit),
            )
            self._tray = pystray.Icon("PhotoPrivacyCleaner", img, "照片隐私清理器", menu)
        except Exception:
            pass

    def _show_window(self, *args):
        self.root.deiconify()
        self.root.lift()

    def _tray_quit(self, *args):
        self._closing = True
        if self._tray:
            self._tray.stop()
        self.root.destroy()

    def _on_close(self):
        if self._tray:
            self._log("窗口已隐藏到系统托盘")
            self.root.withdraw()
        else:
            self._closing = True
            self.root.destroy()

    def _add_photos(self):
        exts = [(f"{e.upper().lstrip('.')} 图片", f"*{e}") for e in sorted(ALL_EXTENSIONS)]
        exts.insert(0, ("所有图片", " ".join(f"*{e}" for e in sorted(ALL_EXTENSIONS))))
        paths = filedialog.askopenfilenames(title="选择照片", parent=self.root, filetypes=exts)
        if paths:
            self._import_files(list(paths))

    def _add_folder(self):
        d = filedialog.askdirectory(title="选择文件夹", parent=self.root)
        if not d:
            return
        paths = []
        for root_dir, _, files in os.walk(d):
            for f in files:
                ext = os.path.splitext(f)[1].lower()
                if ext in ALL_EXTENSIONS:
                    paths.append(os.path.join(root_dir, f))
        if paths:
            self._import_files(paths)
        else:
            messagebox.showinfo("提示", "所选文件夹中没有找到支持的图片文件")

    def _import_files(self, paths):
        existing = {p['filepath'] for p in self._photos}
        new_paths = [p for p in paths if p not in existing]
        if not new_paths:
            return
        self._log(f"正在扫描 {len(new_paths)} 个文件...")
        self._status_label.config(text=f"扫描中... ({len(new_paths)} 个文件)")
        self._scan_thread = PhotoScanThread(new_paths)
        self._scan_thread.start()
        self.root.after(100, self._poll_scan)

    def _poll_scan(self):
        if self._scan_thread is None:
            return
        for msg in self._scan_thread.poll():
            tp = msg[0]
            if tp == "progress":
                _, pct, name = msg
                self._progress["value"] = pct
                self._status_label.config(text=f"扫描: {name}")
            elif tp == "result":
                data = msg[1]
                for photo in data.get('photos', []):
                    self._photos.append(photo)
                    self._insert_tree_row(photo)
                self._log(f"扫描完成，共 {len(data.get('photos', []))} 个文件")
                self._status_label.config(text=f"共 {len(self._photos)} 张照片")
                self._progress["value"] = 0
                self._scan_thread = None
                return
            elif tp == "error":
                self._log(f"[错误] {msg[1]}", "ERROR")
        if self._scan_thread and self._scan_thread.is_alive():
            self.root.after(100, self._poll_scan)
        elif self._scan_thread:
            self._scan_thread = None
            self._progress["value"] = 0

    def _insert_tree_row(self, photo):
        risk = photo.get('has_privacy_risk', False)
        has_gps = photo.get('has_gps', False)
        error = photo.get('error', '')
        has_privacy = photo.get('has_privacy_risk', False)
        gps = photo.get('has_gps', False)

        if error:
            risk_text = "错误"
            tag = "error"
        elif gps:
            risk_text = "GPS定位"
            tag = "danger"
        elif has_privacy:
            risk_text = f"{len(photo.get('privacy_tags', []))}项信息"
            tag = "warning"
        else:
            risk_text = "安全"
            tag = "safe"

        size_str = _format_size(photo.get('filesize', 0))
        ftype = photo.get('format', '')
        values = (photo.get('filename', ''), ftype, size_str, risk_text, "")
        iid = self._tree.insert("", "end", values=values, tags=(tag,))
        photo['_iid'] = iid

    def _on_tree_select(self, event=None):
        sel = self._tree.selection()
        self._selected_indices = set(sel)
        if len(sel) == 1:
            iid = sel[0]
            photo = self._find_photo_by_iid(iid)
            if photo:
                self._update_detail_panel(photo)
        else:
            self._detail_text.config(state="normal")
            self._detail_text.delete("1.0", "end")
            self._detail_text.config(state="disabled")
            self._thumb_label.config(text=f"已选择 {len(sel)} 张照片", image="")

    def _find_photo_by_iid(self, iid):
        for p in self._photos:
            if p.get('_iid') == iid:
                return p
        return None

    def _update_detail_panel(self, photo):
        self._detail_text.config(state="normal")
        self._detail_text.delete("1.0", "end")

        lines = []
        lines.append(f"文件名: {photo.get('filename', '')}")
        lines.append(f"路径: {photo.get('filepath', '')}")
        lines.append(f"尺寸: {photo.get('width', 0)} x {photo.get('height', 0)} ({photo.get('mode', '')})")
        lines.append(f"格式: {photo.get('format', '')}")
        lines.append(f"文件大小: {_format_size(photo.get('filesize', 0))}")

        error = photo.get('error', '')
        if error:
            lines.append(f"\n[错误] {error}")
            self._detail_text.insert("1.0", "\n".join(lines))
            self._detail_text.config(state="disabled")
            self._thumb_label.config(text="无法预览", image="")
            return

        dt_orig = photo.get('datetime_original')
        if dt_orig:
            lines.append(f"\n拍摄时间: {dt_orig}")

        make = photo.get('camera_make')
        model = photo.get('camera_model')
        if make or model:
            lines.append(f"拍摄设备: {make or ''} {model or ''}".strip())

        sw = photo.get('software')
        if sw:
            lines.append(f"处理软件: {sw}")

        artist = photo.get('artist')
        if artist:
            lines.append(f"作者: {artist}")
        copyright_ = photo.get('copyright')
        if copyright_:
            lines.append(f"版权: {copyright_}")

        if photo.get('has_gps'):
            lat = photo.get('gps_lat')
            lon = photo.get('gps_lon')
            alt = photo.get('gps_alt')
            lines.append(f"\nGPS 坐标: {lat}, {lon}")
            if alt:
                lines.append(f"海拔: {alt} 米")
        else:
            lines.append(f"\nGPS 坐标: 无")

        orientation = photo.get('orientation')
        if orientation:
            orient_names = {1: "正常", 2: "水平翻转", 3: "旋转180°", 4: "垂直翻转",
                            5: "顺时针90°+翻转", 6: "顺时针90°", 7: "逆时针90°+翻转", 8: "逆时针90°"}
            lines.append(f"方向: {orient_names.get(orientation, str(orientation))}")

        privacy_tags = photo.get('privacy_tags', [])
        if privacy_tags:
            lines.append(f"\n隐私标签 ({len(privacy_tags)}项):")
            for t in privacy_tags:
                lines.append(f"  - {t}")
        else:
            lines.append(f"\n隐私标签: 无")

        exif_count = photo.get('exif_raw_count', 0)
        lines.append(f"\nEXIF 标签总数: {exif_count}")

        if photo.get('has_icc'):
            lines.append(f"ICC 色彩配置: {photo.get('icc_profile_size', 0)} 字节")

        self._detail_text.insert("1.0", "\n".join(lines))
        self._detail_text.config(state="disabled")

        self._thumb_label.config(text=f"{photo.get('filename', '')}\n"
                                      f"{photo.get('width', 0)}x{photo.get('height', 0)}",
                                 image="")

    def _on_tree_right_click(self, event):
        sel = self._tree.selection()
        if not sel:
            return
        menu = tk.Menu(self.root, tearoff=0)
        menu.add_command(label="从列表移除", command=self._remove_selected)
        menu.add_command(label="打开文件位置", command=self._open_file_location)
        menu.post(event.x_root, event.y_root)

    def _remove_selected(self):
        for iid in list(self._selected_indices):
            photo = self._find_photo_by_iid(iid)
            if photo:
                self._photos.remove(photo)
            self._tree.delete(iid)
        self._selected_indices.clear()
        self._status_label.config(text=f"共 {len(self._photos)} 张照片")

    def _open_file_location(self):
        for iid in list(self._selected_indices)[:1]:
            photo = self._find_photo_by_iid(iid)
            if photo:
                fp = photo.get('filepath', '')
                if fp and os.path.isfile(fp):
                    os.startfile(os.path.dirname(fp))
                break

    def _clear_photos(self):
        if not self._photos:
            return
        if not messagebox.askyesno("确认", f"确定清空全部 {len(self._photos)} 张照片？", parent=self.root):
            return
        self._tree.delete(*self._tree.get_children())
        self._photos.clear()
        self._selected_indices.clear()
        self._status_label.config(text="就绪")

    def _execute_clean(self):
        if not self._photos:
            messagebox.showinfo("提示", "请先添加照片")
            return

        mode = self._clean_mode.get()
        output_mode = self._output_mode.get()

        if output_mode == '输出到新文件夹':
            if not self._output_dir:
                self._select_output_dir()
            if not self._output_dir:
                return

        items = self._photos

        out_desc = output_mode if output_mode != '输出到新文件夹' else f'输出到: {self._output_dir}'
        msg = (f"即将清理 {len(items)} 张照片\n\n"
               f"清理模式: {mode}\n"
               f"输出方式: {out_desc}\n\n"
               f"清理前会自动备份，支持撤销。\n确定继续？")
        if not messagebox.askyesno("确认清理", msg, parent=self.root):
            return

        self._log(f"开始清理 {len(items)} 张照片 (模式: {mode}, 输出: {output_mode})")
        self._status_label.config(text="清理中...")
        self._undo_btn.config(state="disabled")
        self._backup_map = {}

        clean_items = [{'filepath': p['filepath'], 'meta': p} for p in items]
        self._clean_thread = PhotoCleanThread(clean_items, mode, output_mode, self._output_dir)
        self._clean_thread.start()
        self.root.after(100, self._poll_clean)

    def _poll_clean(self):
        if self._clean_thread is None:
            return
        for msg in self._clean_thread.poll():
            tp = msg[0]
            if tp == "progress":
                _, pct, name = msg
                self._progress["value"] = pct
                self._status_label.config(text=f"清理: {name}")
            elif tp == "result":
                data = msg[1]
                cleaned = data.get('cleaned', [])
                success = sum(1 for _, _, _, ok, _ in cleaned if ok)
                failed = len(cleaned) - success

                for orig, out, backup, ok, err in cleaned:
                    if ok:
                        self._backup_map[orig] = backup
                        self._log(f"已清理: {os.path.basename(orig)}")
                        for p in self._photos:
                            if p['filepath'] == orig:
                                iid = p.get('_iid')
                                if iid:
                                    self._tree.set(iid, "status", "已清理")
                                    self._tree.item(iid, tags=("cleaned",))
                    else:
                        self._log(f"失败: {os.path.basename(orig)} - {err}", "ERROR")
                        for p in self._photos:
                            if p['filepath'] == orig:
                                iid = p.get('_iid')
                                if iid:
                                    self._tree.set(iid, "status", "失败")

                self._log(f"清理完成: 成功 {success}, 失败 {failed}")
                self._status_label.config(text=f"验证中... 重新扫描已清理文件")
                self._progress["value"] = 0
                if self._backup_map:
                    self._undo_btn.config(state="normal")
                    self._log(f"已备份 {len(self._backup_map)} 个文件，可点击撤销恢复")
                self._clean_thread = None

                # 自动重新扫描已清理的文件，刷新元数据显示
                verify_paths = [out for _, out, _, ok, _ in cleaned if ok and out]
                if verify_paths:
                    self._verify_path_map = {out: orig for orig, out, _, ok, _ in cleaned if ok and out}
                    self._verify_thread = PhotoScanThread(verify_paths)
                    self._verify_thread.start()
                    self.root.after(100, self._poll_verify)
                return
            elif tp == "error":
                self._log(f"[错误] {msg[1]}", "ERROR")
        if self._clean_thread and self._clean_thread.is_alive():
            self.root.after(100, self._poll_clean)
        elif self._clean_thread:
            self._clean_thread = None
            self._progress["value"] = 0

    def _poll_verify(self):
        if self._verify_thread is None:
            return
        for msg in self._verify_thread.poll():
            tp = msg[0]
            if tp == "progress":
                _, pct, name = msg
                self._progress["value"] = pct
                self._status_label.config(text=f"验证: {name}")
            elif tp == "result":
                data = msg[1]
                photos = data.get('photos', [])
                for new_meta in photos:
                    out_path = new_meta.get('filepath', '')
                    orig = self._verify_path_map.get(out_path, '')
                    if orig:
                        for p in self._photos:
                            if p['filepath'] == orig:
                                p.update({k: v for k, v in new_meta.items() if k != 'filepath'})
                                iid = p.get('_iid')
                                if iid:
                                    self._tree.delete(iid)
                                    self._insert_tree_row(p)
                                break
                cleaned_count = sum(1 for p in photos if not p.get('has_privacy_risk'))
                total = len(photos)
                self._log(f"验证完成: {cleaned_count}/{total} 张照片隐私信息已清除")
                self._status_label.config(text=f"完成: {cleaned_count}/{total} 已清除隐私")
                self._progress["value"] = 0
                self._verify_thread = None
                if hasattr(self, '_verify_path_map'):
                    del self._verify_path_map
                return
            elif tp == "error":
                self._log(f"[验证错误] {msg[1]}", "ERROR")
        if self._verify_thread and self._verify_thread.is_alive():
            self.root.after(100, self._poll_verify)
        elif self._verify_thread:
            self._verify_thread = None
            self._progress["value"] = 0

    def _undo_all(self):
        if not self._backup_map:
            return
        if not messagebox.askyesno("确认撤销",
                                   f"将恢复 {len(self._backup_map)} 个文件到清理前状态，确定？",
                                   parent=self.root):
            return
        restored = 0
        for orig, backup in list(self._backup_map.items()):
            try:
                restore_from_backup(backup, orig)
                restored += 1
                self._log(f"已恢复: {os.path.basename(orig)}")
            except Exception as e:
                self._log(f"恢复失败: {os.path.basename(orig)} - {e}", "ERROR")
        self._log(f"撤销完成: {restored}/{len(self._backup_map)} 个文件已恢复")
        self._backup_map.clear()
        self._undo_btn.config(state="disabled")
        for p in self._photos:
            iid = p.get('_iid')
            if iid:
                self._tree.set(iid, "status", "")
                risk_tag = "danger" if p.get('has_gps') else ("warning" if p.get('has_privacy_risk') else "safe")
                self._tree.item(iid, tags=(risk_tag,))

    def _log(self, message, level="INFO"):
        ts = datetime.now().strftime("%H:%M:%S")
        line = f"[{ts}] {message}\n"
        self._log_lines.append(line)
        self._log_text.config(state="normal")
        self._log_text.insert("end", line)
        self._log_text.see("end")
        self._log_text.config(state="disabled")

    def _sort_by(self, col):
        reverse = getattr(self, '_sort_reverse', False)
        key_map = {
            'filename': lambda p: p.get('filename', ''),
            'type': lambda p: p.get('format', ''),
            'size': lambda p: p.get('filesize', 0),
            'risk': lambda p: (p.get('has_gps', False), p.get('has_privacy_risk', False)),
        }
        key = key_map.get(col, lambda p: p.get('filename', ''))
        self._photos.sort(key=key, reverse=reverse)
        self._sort_reverse = not reverse

        for item in self._tree.get_children():
            self._tree.delete(item)
        for p in self._photos:
            self._insert_tree_row(p)


def _format_size(size_bytes):
    if size_bytes < 1024:
        return f"{size_bytes} B"
    elif size_bytes < 1024 * 1024:
        return f"{size_bytes / 1024:.1f} KB"
    elif size_bytes < 1024 * 1024 * 1024:
        return f"{size_bytes / (1024 * 1024):.1f} MB"
    else:
        return f"{size_bytes / (1024 * 1024 * 1024):.2f} GB"
