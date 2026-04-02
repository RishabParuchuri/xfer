# xfer — Minimal SCP/SFTP File Transfer GUI

A lightweight, fast desktop GUI for transferring files between your local machine and remote servers over SSH/SFTP.

## Install

```bash
pip install .
```

That's it. Now run `xfer` from any terminal window.

To uninstall later: `pip uninstall xfer`

## Usage

1. Enter the remote host in `user@host` format (e.g. `deploy@192.168.1.50`).
2. Optionally set the remote starting path (defaults to `/`).
3. Provide a password or path to your SSH private key (leave both blank to use `~/.ssh/id_rsa` or `~/.ssh/id_ed25519` automatically).
4. Click **Connect**.
5. Navigate directories by double-clicking folders in either pane.
6. Select a file, then click **Upload** or **Download** — or drag from one pane to the other.

## Features

- Two-pane file browser (local + remote)
- Password and SSH key authentication
- Upload and download with progress
- Drag-and-drop between panes
- Remembers last-used host and path (`~/.xfer_config.json`)
- Opens instantly from terminal

## Requirements

- Python 3.10+
- macOS (Tkinter ships with Python; if missing run `brew install python-tk`)
