import os
from pathlib import Path
import stat

CONFIG = Path(".config")
ROOT = CONFIG / "firstmate"
CACHE = ROOT / "cache"
RECEIPTS = ROOT / "receipts"
UPDATES = ROOT / "updates"
DIRECTORY_MODE = 0o700
PUBLIC_BITS = 0o077
UNSAFE = "Không thể sử dụng thư mục dữ liệu Firstmate."


def private(info):
    return info.st_uid == os.getuid() and not info.st_mode & PUBLIC_BITS


def directory(relative):
    user = Path.home().resolve(strict=True)
    path = user
    for part in relative.parts:
        path = path / part
        path.mkdir(mode=DIRECTORY_MODE, exist_ok=True)
        info = path.lstat()
        if not stat.S_ISDIR(info.st_mode) or (
            path != user / CONFIG and not private(info)
        ):
            raise PermissionError(UNSAFE)
    return path
