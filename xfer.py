#!/usr/bin/env python3
"""
xfer — A minimal, fast SCP/SFTP file transfer GUI for macOS.

Launch from terminal:  xfer
"""

import json
import os
import stat
import sys
import threading
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

import paramiko

# ---------------------------------------------------------------------------
# Persistent settings (last-used host, remote path)
# ---------------------------------------------------------------------------

CONFIG_PATH = Path.home() / ".xfer_config.json"


def load_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return {}


def save_config(data: dict):
    try:
        CONFIG_PATH.write_text(json.dumps(data, indent=2))
    except OSError:
        pass


# ---------------------------------------------------------------------------
# SFTP helper – wraps paramiko for connection & file operations
# ---------------------------------------------------------------------------


class SFTPClient:
    def __init__(self):
        self.transport: paramiko.Transport | None = None
        self.sftp: paramiko.SFTPClient | None = None

    @property
    def connected(self) -> bool:
        return self.sftp is not None and self.transport is not None and self.transport.is_active()

    def connect(self, host: str, username: str, port: int = 22,
                password: str | None = None, key_path: str | None = None):
        self.disconnect()
        self.transport = paramiko.Transport((host, port))

        if key_path and os.path.isfile(key_path):
            pkey = paramiko.RSAKey.from_private_key_file(os.path.expanduser(key_path))
            self.transport.connect(username=username, pkey=pkey)
        elif password:
            self.transport.connect(username=username, password=password)
        else:
            # Try the default SSH key locations
            for default_key in ("~/.ssh/id_rsa", "~/.ssh/id_ed25519"):
                expanded = os.path.expanduser(default_key)
                if os.path.isfile(expanded):
                    try:
                        pkey = paramiko.RSAKey.from_private_key_file(expanded)
                    except paramiko.ssh_exception.SSHException:
                        try:
                            pkey = paramiko.Ed25519Key.from_private_key_file(expanded)
                        except Exception:
                            continue
                    self.transport.connect(username=username, pkey=pkey)
                    break
            else:
                raise ValueError("No password or SSH key provided, and no default key found.")

        self.sftp = paramiko.SFTPClient.from_transport(self.transport)

    def disconnect(self):
        if self.sftp:
            try:
                self.sftp.close()
            except Exception:
                pass
            self.sftp = None
        if self.transport:
            try:
                self.transport.close()
            except Exception:
                pass
            self.transport = None

    def listdir(self, remote_path: str) -> list[paramiko.SFTPAttributes]:
        return self.sftp.listdir_attr(remote_path)

    def download(self, remote_path: str, local_path: str, callback=None):
        self.sftp.get(remote_path, local_path, callback=callback)

    def upload(self, local_path: str, remote_path: str, callback=None):
        self.sftp.put(local_path, remote_path, callback=callback)

    def stat(self, path: str) -> paramiko.SFTPAttributes:
        return self.sftp.stat(path)

    def mkdir_p(self, remote_dir: str):
        """Create remote directory tree, like mkdir -p."""
        dirs_to_create = []
        d = remote_dir
        while True:
            try:
                self.sftp.stat(d)
                break
            except FileNotFoundError:
                dirs_to_create.append(d)
                parent = os.path.dirname(d)
                if parent == d:
                    break
                d = parent
        for d in reversed(dirs_to_create):
            self.sftp.mkdir(d)

    def upload_dir(self, local_dir: str, remote_dir: str, status_cb=None):
        """Recursively upload a local directory to the remote."""
        self.mkdir_p(remote_dir)
        count = 0
        for root, dirs, files in os.walk(local_dir):
            rel = os.path.relpath(root, local_dir)
            dest = remote_dir if rel == "." else remote_dir.rstrip("/") + "/" + rel.replace(os.sep, "/")
            self.mkdir_p(dest)
            for fname in files:
                local_file = os.path.join(root, fname)
                remote_file = dest.rstrip("/") + "/" + fname
                self.sftp.put(local_file, remote_file)
                count += 1
                if status_cb:
                    status_cb(count, fname)
        return count

    def download_dir(self, remote_dir: str, local_dir: str, status_cb=None):
        """Recursively download a remote directory to local."""
        os.makedirs(local_dir, exist_ok=True)
        count = 0
        for attr in self.sftp.listdir_attr(remote_dir):
            remote_path = remote_dir.rstrip("/") + "/" + attr.filename
            local_path = os.path.join(local_dir, attr.filename)
            if stat.S_ISDIR(attr.st_mode or 0):
                n = self.download_dir(remote_path, local_path, status_cb)
                count += n
            else:
                self.sftp.get(remote_path, local_path)
                count += 1
                if status_cb:
                    status_cb(count, attr.filename)
        return count


# ---------------------------------------------------------------------------
# Utility formatters
# ---------------------------------------------------------------------------


def human_size(nbytes: int) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(nbytes) < 1024:
            return f"{nbytes:.1f} {unit}" if unit != "B" else f"{nbytes} {unit}"
        nbytes /= 1024
    return f"{nbytes:.1f} PB"


def format_mtime(epoch: float) -> str:
    return datetime.fromtimestamp(epoch).strftime("%Y-%m-%d %H:%M")


# ---------------------------------------------------------------------------
# Main application
# ---------------------------------------------------------------------------


class XferApp:
    FONT = ("SF Pro Text", 13)
    FONT_SMALL = ("SF Pro Text", 11)
    MONO = ("SF Mono", 12)

    # macOS-friendly colour palette
    BG = "#f5f5f7"
    PANE_BG = "#ffffff"
    ACCENT = "#0071e3"
    ACCENT_HOVER = "#0077ED"
    TEXT = "#1d1d1f"
    TEXT_SECONDARY = "#6e6e73"
    BORDER = "#d2d2d7"
    STATUS_BG = "#1d1d1f"
    STATUS_FG = "#f5f5f7"
    SUCCESS = "#34c759"
    ERROR = "#ff3b30"
    SELECTED_BG = "#0071e3"
    SELECTED_FG = "#ffffff"

    def __init__(self, root: tk.Tk):
        self.root = root
        self.root.title("xfer")
        self.root.geometry("1080x720")
        self.root.minsize(860, 520)
        self.root.configure(bg=self.BG)

        self.sftp_client = SFTPClient()
        self.local_path = Path.home()
        self.remote_path = "/"

        cfg = load_config()
        self._last_host = cfg.get("host", "")
        self._last_remote = cfg.get("remote_path", "/")
        self._last_key = cfg.get("key_path", "")

        self._build_ui()
        self._refresh_local()

    # -----------------------------------------------------------------------
    # UI construction
    # -----------------------------------------------------------------------

    def _build_ui(self):
        self.root.grid_rowconfigure(1, weight=1)
        self.root.grid_columnconfigure(0, weight=1)

        self._build_toolbar()
        self._build_panes()
        self._build_status_bar()

    def _build_toolbar(self):
        toolbar = tk.Frame(self.root, bg=self.BG, pady=10, padx=16)
        toolbar.grid(row=0, column=0, sticky="ew")
        toolbar.grid_columnconfigure(1, weight=1)

        # --- Row 0: Host, remote path, connect ---
        lbl_host = tk.Label(toolbar, text="Host", font=self.FONT_SMALL,
                            bg=self.BG, fg=self.TEXT_SECONDARY)
        lbl_host.grid(row=0, column=0, sticky="w", padx=(0, 4))

        self.host_var = tk.StringVar(value=self._last_host)
        entry_host = tk.Entry(toolbar, textvariable=self.host_var,
                              font=self.MONO, bd=1, relief="solid",
                              highlightthickness=1, highlightcolor=self.ACCENT,
                              highlightbackground=self.BORDER)
        entry_host.grid(row=0, column=1, sticky="ew", padx=4)
        entry_host.bind("<Return>", lambda _: self._connect())

        lbl_path = tk.Label(toolbar, text="Path", font=self.FONT_SMALL,
                            bg=self.BG, fg=self.TEXT_SECONDARY)
        lbl_path.grid(row=0, column=2, sticky="w", padx=(12, 4))

        self.remote_path_var = tk.StringVar(value=self._last_remote)
        entry_path = tk.Entry(toolbar, textvariable=self.remote_path_var,
                              font=self.MONO, width=20, bd=1, relief="solid",
                              highlightthickness=1, highlightcolor=self.ACCENT,
                              highlightbackground=self.BORDER)
        entry_path.grid(row=0, column=3, sticky="ew", padx=4)
        entry_path.bind("<Return>", lambda _: self._connect())

        self.btn_connect = tk.Button(toolbar, text="Connect", font=self.FONT,
                                     bg=self.ACCENT, fg="white",
                                     activebackground=self.ACCENT_HOVER,
                                     activeforeground="white",
                                     bd=0, padx=18, pady=4,
                                     cursor="hand2",
                                     command=self._connect)
        self.btn_connect.grid(row=0, column=4, padx=(8, 0))

        # --- Row 1: SSH key, password, action buttons ---
        lbl_key = tk.Label(toolbar, text="Key", font=self.FONT_SMALL,
                           bg=self.BG, fg=self.TEXT_SECONDARY)
        lbl_key.grid(row=1, column=0, sticky="w", padx=(0, 4), pady=(6, 0))

        self.key_var = tk.StringVar(value=self._last_key)
        entry_key = tk.Entry(toolbar, textvariable=self.key_var,
                             font=self.MONO, bd=1, relief="solid",
                             highlightthickness=1, highlightcolor=self.ACCENT,
                             highlightbackground=self.BORDER)
        entry_key.grid(row=1, column=1, sticky="ew", padx=4, pady=(6, 0))

        lbl_pw = tk.Label(toolbar, text="Password", font=self.FONT_SMALL,
                          bg=self.BG, fg=self.TEXT_SECONDARY)
        lbl_pw.grid(row=1, column=2, sticky="w", padx=(12, 4), pady=(6, 0))

        self.pw_var = tk.StringVar()
        entry_pw = tk.Entry(toolbar, textvariable=self.pw_var,
                            font=self.MONO, show="•", width=20, bd=1,
                            relief="solid", highlightthickness=1,
                            highlightcolor=self.ACCENT,
                            highlightbackground=self.BORDER)
        entry_pw.grid(row=1, column=3, sticky="ew", padx=4, pady=(6, 0))

        btn_frame = tk.Frame(toolbar, bg=self.BG)
        btn_frame.grid(row=1, column=4, padx=(8, 0), pady=(6, 0))

        self.btn_upload = tk.Button(btn_frame, text="Upload ▲", font=self.FONT_SMALL,
                                    bg=self.PANE_BG, fg=self.ACCENT,
                                    activebackground=self.ACCENT,
                                    activeforeground="white",
                                    bd=1, relief="solid", padx=8, pady=2,
                                    cursor="hand2", command=self._upload)
        self.btn_upload.pack(side="left", padx=(0, 4))

        self.btn_download = tk.Button(btn_frame, text="Download ▼", font=self.FONT_SMALL,
                                      bg=self.PANE_BG, fg=self.ACCENT,
                                      activebackground=self.ACCENT,
                                      activeforeground="white",
                                      bd=1, relief="solid", padx=8, pady=2,
                                      cursor="hand2", command=self._download)
        self.btn_download.pack(side="left")

    def _build_panes(self):
        pane_frame = tk.Frame(self.root, bg=self.BG, padx=16)
        pane_frame.grid(row=1, column=0, sticky="nsew")
        pane_frame.grid_rowconfigure(1, weight=1)
        pane_frame.grid_columnconfigure(0, weight=1)
        pane_frame.grid_columnconfigure(1, weight=1)

        # Headers
        local_header = tk.Frame(pane_frame, bg=self.BG)
        local_header.grid(row=0, column=0, sticky="ew", padx=(0, 6))

        self.local_label = tk.Label(local_header, text="Local", font=self.FONT,
                                    bg=self.BG, fg=self.TEXT, anchor="w")
        self.local_label.pack(side="left")
        self.local_path_label = tk.Label(local_header, text=str(self.local_path),
                                         font=self.FONT_SMALL, bg=self.BG,
                                         fg=self.TEXT_SECONDARY, anchor="w")
        self.local_path_label.pack(side="left", padx=(8, 0))

        remote_header = tk.Frame(pane_frame, bg=self.BG)
        remote_header.grid(row=0, column=1, sticky="ew", padx=(6, 0))

        self.remote_label = tk.Label(remote_header, text="Remote", font=self.FONT,
                                     bg=self.BG, fg=self.TEXT, anchor="w")
        self.remote_label.pack(side="left")
        self.remote_path_label = tk.Label(remote_header, text="(not connected)",
                                          font=self.FONT_SMALL, bg=self.BG,
                                          fg=self.TEXT_SECONDARY, anchor="w")
        self.remote_path_label.pack(side="left", padx=(8, 0))

        # Tree style
        style = ttk.Style()
        style.theme_use("clam")
        style.configure("Pane.Treeview",
                        font=self.MONO,
                        rowheight=26,
                        background=self.PANE_BG,
                        fieldbackground=self.PANE_BG,
                        foreground=self.TEXT,
                        borderwidth=1,
                        relief="solid")
        style.configure("Pane.Treeview.Heading",
                        font=self.FONT_SMALL,
                        background=self.BG,
                        foreground=self.TEXT_SECONDARY,
                        borderwidth=0)
        style.map("Pane.Treeview",
                  background=[("selected", self.SELECTED_BG)],
                  foreground=[("selected", self.SELECTED_FG)])

        columns = ("name", "size", "modified")

        # Local tree
        local_frame = tk.Frame(pane_frame, bg=self.BORDER, bd=1, relief="solid")
        local_frame.grid(row=1, column=0, sticky="nsew", padx=(0, 6), pady=(4, 0))
        local_frame.grid_rowconfigure(0, weight=1)
        local_frame.grid_columnconfigure(0, weight=1)

        self.local_tree = ttk.Treeview(local_frame, columns=columns,
                                       show="headings", style="Pane.Treeview",
                                       selectmode="browse")
        self.local_tree.heading("name", text="Name")
        self.local_tree.heading("size", text="Size")
        self.local_tree.heading("modified", text="Modified")
        self.local_tree.column("name", width=260, minwidth=120)
        self.local_tree.column("size", width=80, minwidth=60, anchor="e")
        self.local_tree.column("modified", width=130, minwidth=100)
        self.local_tree.grid(row=0, column=0, sticky="nsew")

        local_scroll = ttk.Scrollbar(local_frame, orient="vertical",
                                     command=self.local_tree.yview)
        local_scroll.grid(row=0, column=1, sticky="ns")
        self.local_tree.configure(yscrollcommand=local_scroll.set)
        self.local_tree.bind("<Double-1>", self._local_double_click)

        # Remote tree
        remote_frame = tk.Frame(pane_frame, bg=self.BORDER, bd=1, relief="solid")
        remote_frame.grid(row=1, column=1, sticky="nsew", padx=(6, 0), pady=(4, 0))
        remote_frame.grid_rowconfigure(0, weight=1)
        remote_frame.grid_columnconfigure(0, weight=1)

        self.remote_tree = ttk.Treeview(remote_frame, columns=columns,
                                        show="headings", style="Pane.Treeview",
                                        selectmode="browse")
        self.remote_tree.heading("name", text="Name")
        self.remote_tree.heading("size", text="Size")
        self.remote_tree.heading("modified", text="Modified")
        self.remote_tree.column("name", width=260, minwidth=120)
        self.remote_tree.column("size", width=80, minwidth=60, anchor="e")
        self.remote_tree.column("modified", width=130, minwidth=100)
        self.remote_tree.grid(row=0, column=0, sticky="nsew")

        remote_scroll = ttk.Scrollbar(remote_frame, orient="vertical",
                                      command=self.remote_tree.yview)
        remote_scroll.grid(row=0, column=1, sticky="ns")
        self.remote_tree.configure(yscrollcommand=remote_scroll.set)
        self.remote_tree.bind("<Double-1>", self._remote_double_click)

        # Drag-and-drop: start drag from either tree
        self.local_tree.bind("<ButtonPress-1>", lambda e: self._drag_start(e, "local"))
        self.remote_tree.bind("<ButtonPress-1>", lambda e: self._drag_start(e, "remote"))
        self.root.bind("<ButtonRelease-1>", self._drag_end)

        self._drag_source = None

    def _build_status_bar(self):
        status_frame = tk.Frame(self.root, bg=self.STATUS_BG, height=28)
        status_frame.grid(row=2, column=0, sticky="ew")
        status_frame.grid_propagate(False)

        self.status_var = tk.StringVar(value="Ready")
        self.status_label = tk.Label(status_frame, textvariable=self.status_var,
                                     font=self.FONT_SMALL, bg=self.STATUS_BG,
                                     fg=self.STATUS_FG, anchor="w", padx=16)
        self.status_label.pack(fill="both", expand=True)

    # -----------------------------------------------------------------------
    # Status helpers
    # -----------------------------------------------------------------------

    def _set_status(self, msg: str, color: str | None = None):
        self.status_var.set(msg)
        self.status_label.config(fg=color or self.STATUS_FG)

    def _set_status_threadsafe(self, msg: str, color: str | None = None):
        self.root.after(0, self._set_status, msg, color)

    # -----------------------------------------------------------------------
    # Connection
    # -----------------------------------------------------------------------

    def _connect(self):
        host_str = self.host_var.get().strip()
        if not host_str:
            self._set_status("Enter a host (user@host)", self.ERROR)
            return

        if "@" in host_str:
            username, host = host_str.split("@", 1)
        else:
            username, host = os.getlogin(), host_str

        port = 22
        if ":" in host:
            host, port_str = host.rsplit(":", 1)
            try:
                port = int(port_str)
            except ValueError:
                port = 22

        password = self.pw_var.get() or None
        key_path = self.key_var.get().strip() or None

        self.remote_path = self.remote_path_var.get().strip() or "/"
        self._set_status("Connecting…")
        self.btn_connect.config(state="disabled")

        def do_connect():
            try:
                self.sftp_client.connect(host, username, port, password, key_path)
                save_config({"host": host_str, "remote_path": self.remote_path,
                             "key_path": key_path or ""})
                self.root.after(0, self._on_connected)
            except Exception as exc:
                self.root.after(0, self._on_connect_error, str(exc))

        threading.Thread(target=do_connect, daemon=True).start()

    def _on_connected(self):
        self.btn_connect.config(state="normal", text="Disconnect",
                                command=self._disconnect)
        self._set_status("Connected", self.SUCCESS)
        self._refresh_remote()

    def _on_connect_error(self, msg: str):
        self.btn_connect.config(state="normal")
        self._set_status(f"Connection failed: {msg}", self.ERROR)

    def _disconnect(self):
        self.sftp_client.disconnect()
        self.btn_connect.config(text="Connect", command=self._connect)
        self.remote_tree.delete(*self.remote_tree.get_children())
        self.remote_path_label.config(text="(not connected)")
        self._set_status("Disconnected")

    # -----------------------------------------------------------------------
    # Local file listing
    # -----------------------------------------------------------------------

    def _refresh_local(self):
        self.local_tree.delete(*self.local_tree.get_children())
        self.local_path_label.config(text=str(self.local_path))

        try:
            entries = sorted(self.local_path.iterdir(),
                             key=lambda p: (not p.is_dir(), p.name.lower()))
        except PermissionError:
            self._set_status("Permission denied", self.ERROR)
            return

        # Parent directory entry
        if self.local_path != self.local_path.root:
            self.local_tree.insert("", "end", values=("📁 ..", "", ""))

        for entry in entries:
            if entry.name.startswith("."):
                continue
            try:
                st = entry.stat()
                is_dir = entry.is_dir()
                icon = "📁" if is_dir else "📄"
                size = "" if is_dir else human_size(st.st_size)
                mtime = format_mtime(st.st_mtime)
                self.local_tree.insert("", "end",
                                       values=(f"{icon} {entry.name}", size, mtime))
            except OSError:
                continue

    def _local_double_click(self, event):
        sel = self.local_tree.selection()
        if not sel:
            return
        name = self.local_tree.item(sel[0], "values")[0]
        # Strip the icon prefix
        name = name.split(" ", 1)[1] if " " in name else name

        if name == "..":
            self.local_path = self.local_path.parent
            self._refresh_local()
            return

        target = self.local_path / name
        if target.is_dir():
            self.local_path = target
            self._refresh_local()

    # -----------------------------------------------------------------------
    # Remote file listing
    # -----------------------------------------------------------------------

    def _refresh_remote(self):
        if not self.sftp_client.connected:
            return

        self.remote_tree.delete(*self.remote_tree.get_children())
        self.remote_path_label.config(text=self.remote_path)

        try:
            entries = self.sftp_client.listdir(self.remote_path)
        except Exception as exc:
            self._set_status(f"Error listing remote: {exc}", self.ERROR)
            return

        dirs = []
        files = []
        for attr in entries:
            if attr.filename.startswith("."):
                continue
            if stat.S_ISDIR(attr.st_mode or 0):
                dirs.append(attr)
            else:
                files.append(attr)

        dirs.sort(key=lambda a: a.filename.lower())
        files.sort(key=lambda a: a.filename.lower())

        if self.remote_path != "/":
            self.remote_tree.insert("", "end", values=("📁 ..", "", ""))

        for attr in dirs:
            mtime = format_mtime(attr.st_mtime) if attr.st_mtime else ""
            self.remote_tree.insert("", "end",
                                    values=(f"📁 {attr.filename}", "", mtime))

        for attr in files:
            mtime = format_mtime(attr.st_mtime) if attr.st_mtime else ""
            size = human_size(attr.st_size) if attr.st_size is not None else ""
            self.remote_tree.insert("", "end",
                                    values=(f"📄 {attr.filename}", size, mtime))

    def _remote_double_click(self, event):
        sel = self.remote_tree.selection()
        if not sel:
            return
        name = self.remote_tree.item(sel[0], "values")[0]
        name = name.split(" ", 1)[1] if " " in name else name

        if name == "..":
            self.remote_path = str(Path(self.remote_path).parent)
            if not self.remote_path.startswith("/"):
                self.remote_path = "/" + self.remote_path
            self.remote_path_var.set(self.remote_path)
            self._refresh_remote()
            return

        full = self.remote_path.rstrip("/") + "/" + name
        try:
            attr = self.sftp_client.stat(full)
            if stat.S_ISDIR(attr.st_mode or 0):
                self.remote_path = full
                self.remote_path_var.set(self.remote_path)
                self._refresh_remote()
        except Exception:
            pass

    # -----------------------------------------------------------------------
    # File transfer
    # -----------------------------------------------------------------------

    def _get_selected_local(self) -> tuple[str, str] | None:
        """Return (path, 'file'|'dir') for the selected local entry, or None."""
        sel = self.local_tree.selection()
        if not sel:
            return None
        raw = self.local_tree.item(sel[0], "values")[0]
        name = raw.split(" ", 1)[1] if " " in raw else raw
        if name == "..":
            return None
        path = self.local_path / name
        if path.is_file():
            return (str(path), "file")
        if path.is_dir():
            return (str(path), "dir")
        return None

    def _get_selected_remote(self) -> tuple[str, str] | None:
        """Return (path, 'file'|'dir') for the selected remote entry, or None."""
        sel = self.remote_tree.selection()
        if not sel:
            return None
        raw = self.remote_tree.item(sel[0], "values")[0]
        icon = raw.split(" ", 1)[0] if " " in raw else ""
        name = raw.split(" ", 1)[1] if " " in raw else raw
        if name == "..":
            return None
        full = self.remote_path.rstrip("/") + "/" + name
        kind = "dir" if icon == "📁" else "file"
        return (full, kind)

    def _upload(self):
        if not self.sftp_client.connected:
            self._set_status("Not connected to a remote server", self.ERROR)
            return

        selected = self._get_selected_local()
        if not selected:
            self._set_status("Select a local file or folder to upload", self.ERROR)
            return

        local_src, kind = selected
        name = os.path.basename(local_src)
        self._set_status(f"Uploading {name}…")

        def do_upload():
            try:
                if kind == "file":
                    remote_dest = self.remote_path.rstrip("/") + "/" + name
                    file_size = os.path.getsize(local_src)

                    def progress(transferred, total):
                        pct = int(transferred / total * 100) if total else 0
                        self._set_status_threadsafe(f"Uploading {name}… {pct}%")

                    self.sftp_client.upload(local_src, remote_dest, callback=progress)
                    self._set_status_threadsafe(
                        f"Uploaded {name} ({human_size(file_size)})", self.SUCCESS)
                else:
                    remote_dest = self.remote_path.rstrip("/") + "/" + name

                    def on_file(count, fname):
                        self._set_status_threadsafe(f"Uploading {name}/… {count} files ({fname})")

                    total = self.sftp_client.upload_dir(local_src, remote_dest, status_cb=on_file)
                    self._set_status_threadsafe(
                        f"Uploaded {name}/ ({total} files)", self.SUCCESS)

                self.root.after(0, self._refresh_remote)
            except Exception as exc:
                self._set_status_threadsafe(f"Upload failed: {exc}", self.ERROR)

        threading.Thread(target=do_upload, daemon=True).start()

    def _download(self):
        if not self.sftp_client.connected:
            self._set_status("Not connected to a remote server", self.ERROR)
            return

        selected = self._get_selected_remote()
        if not selected:
            self._set_status("Select a remote file or folder to download", self.ERROR)
            return

        remote_src, kind = selected
        name = os.path.basename(remote_src)
        self._set_status(f"Downloading {name}…")

        def do_download():
            try:
                if kind == "file":
                    local_dest = str(self.local_path / name)

                    def progress(transferred, total):
                        pct = int(transferred / total * 100) if total else 0
                        self._set_status_threadsafe(f"Downloading {name}… {pct}%")

                    self.sftp_client.download(remote_src, local_dest, callback=progress)
                    size = os.path.getsize(local_dest)
                    self._set_status_threadsafe(
                        f"Downloaded {name} ({human_size(size)})", self.SUCCESS)
                else:
                    local_dest = str(self.local_path / name)

                    def on_file(count, fname):
                        self._set_status_threadsafe(f"Downloading {name}/… {count} files ({fname})")

                    total = self.sftp_client.download_dir(remote_src, local_dest, status_cb=on_file)
                    self._set_status_threadsafe(
                        f"Downloaded {name}/ ({total} files)", self.SUCCESS)

                self.root.after(0, self._refresh_local)
            except Exception as exc:
                self._set_status_threadsafe(f"Download failed: {exc}", self.ERROR)

        threading.Thread(target=do_download, daemon=True).start()

    # -----------------------------------------------------------------------
    # Drag-and-drop between panes
    # -----------------------------------------------------------------------

    def _drag_start(self, event, source: str):
        self._drag_source = source

    def _drag_end(self, event):
        if self._drag_source is None:
            return

        # Determine which widget received the drop
        widget = event.widget
        source = self._drag_source
        self._drag_source = None

        try:
            target_widget_name = str(widget)
        except Exception:
            return

        # If dragged from local tree and released over remote tree → upload
        if source == "local" and self.remote_tree.winfo_containing(event.x_root, event.y_root) == self.remote_tree:
            self._upload()
        # If dragged from remote tree and released over local tree → download
        elif source == "remote" and self.local_tree.winfo_containing(event.x_root, event.y_root) == self.local_tree:
            self._download()


# ---------------------------------------------------------------------------
# Entry point
# ---------------------------------------------------------------------------

def main():
    root = tk.Tk()

    # macOS-specific tweaks
    if sys.platform == "darwin":
        try:
            root.tk.call("::tk::unsupported::MacWindowStyle", "style",
                         root._w, "document", "closeBox collapseBox resizable")
        except tk.TclError:
            pass

    app = XferApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
