from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

from app.errors import AtelierError


def open_folder(path: Path) -> None:
    path = path.resolve()
    if path.is_file():
        folder = path.parent
        file_path = path
    else:
        folder = path
        file_path = None
    if not folder.exists():
        raise AtelierError(f"Folder does not exist: {folder}", code="not_found", status_code=404)

    if sys.platform.startswith("win"):
        if file_path:
            subprocess.Popen(["explorer", f"/select,{file_path}"])
        else:
            os.startfile(folder)  # type: ignore[attr-defined]
        return
    if sys.platform == "darwin":
        if file_path:
            subprocess.Popen(["open", "-R", str(file_path)])
        else:
            subprocess.Popen(["open", str(folder)])
        return
    opener = shutil.which("xdg-open")
    if not opener:
        raise AtelierError(
            f"No file manager opener found. Path: {folder}",
            code="unsupported",
            status_code=501,
        )
    subprocess.Popen([opener, str(folder)])
