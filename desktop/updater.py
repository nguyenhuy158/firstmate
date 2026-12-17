import ctypes
import hashlib
import io
import json
import os
from pathlib import Path
import platform
import plistlib
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from urllib import request
from urllib.parse import urlsplit
import zipfile

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import storage

REPO = "nguyenhuy158/firstmate"
RELEASES = f"https://api.github.com/repos/{REPO}/releases?per_page=100"
TAG_PREFIX = "desktop-v"
VERSION = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
ASSET = "Firstmate-macos-arm64.zip"
REDIRECT_HOSTS = {
    "release-assets.githubusercontent.com",
    "objects.githubusercontent.com",
}
SHA256_PREFIX = "sha256:"
DIGEST = re.compile(SHA256_PREFIX + "[a-f0-9]{64}")
HTTPS = "https"
ZIP_UNIX_SHIFT = 16
EXECUTABLE_MODE = 0o755
TAG, DRAFT, PREVIEW, BODY = "tag_name", "draft", "prerelease", "body"
ASSETS, NAME, HASH, URL = "assets", "name", "digest", "browser_download_url"
HTTP_HEADERS = {"User-Agent": "Firstmate-Desktop", "Cache-Control": "no-cache"}
METADATA_LIMIT = 4 * 1024**2
ARCHIVE_LIMIT = 64 * 1024**2
UNPACK_LIMIT = 256 * 1024**2
NOTES_LIMIT = 1200
TIMEOUT = 30
APP_NAME = "Firstmate"
TARGET = Path.home() / "Applications" / f"{APP_NAME}.app"
BINARY = Path("Contents/MacOS") / APP_NAME
INFO = "Contents/Info.plist"
BUNDLE_ID = "io.github.firstmate.fleet"
ID_KEY = "CFBundleIdentifier"
EXECUTABLE_KEY = "CFBundleExecutable"
VERSION_KEY = "CFBundleShortVersionString"
MAC = "darwin"
ARM = "arm64"
STAGE_PREFIX = ".firstmate-update-"
RENAME_SWAP = 2
PROC_PIDPATHINFO_MAXSIZE = 4096
VERIFY = ("/usr/bin/codesign", "--verify", "--deep", "--strict")
LAUNCH = ("/usr/bin/open", "-n")
FIND_APP = ("/usr/bin/pgrep", "-x", APP_NAME)
EXIT_WAIT = 45
LAUNCH_WAIT = 12
STARTUP_GRACE = 2
POLL = 0.25
INSTALL, CHECK, APPLY = "install", "check", "_apply"
HELPER = Path("Contents/Resources/updater.py")
HELPER_FLAGS = ("-I", "-B")
PIPES = dict(
    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
)


class UpdateError(Exception):
    pass


class SafeRedirect(request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        target = urlsplit(newurl)
        if (
            req.full_url == RELEASES
            or target.scheme != HTTPS
            or target.netloc not in REDIRECT_HOSTS
        ):
            raise UpdateError("Địa chỉ tải bản cập nhật không hợp lệ.")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def fetch(url, limit):
    opener = request.build_opener(SafeRedirect)
    req = request.Request(url, headers=HTTP_HEADERS)
    try:
        with opener.open(req, timeout=TIMEOUT) as response:
            data = response.read(limit + 1)
    except OSError as error:
        raise UpdateError(
            "Không kết nối được GitHub. Kiểm tra mạng và thử lại."
        ) from error
    if len(data) > limit:
        raise UpdateError("Dữ liệu cập nhật vượt giới hạn.")
    return data


def version_key(version):
    match = VERSION.fullmatch(version)
    if not match:
        raise UpdateError("Phiên bản không hợp lệ.")
    return tuple(map(int, match.groups()))


def latest():
    releases = json.loads(fetch(RELEASES, METADATA_LIMIT))
    if not isinstance(releases, list):
        raise UpdateError("Không đọc được danh sách phiên bản.")
    stable = {}
    for item in releases:
        tag = item[TAG]
        if item[DRAFT] or item[PREVIEW] or not tag.startswith(TAG_PREFIX):
            continue
        version = tag.removeprefix(TAG_PREFIX)
        if VERSION.fullmatch(version):
            stable[version] = item
    version = max(stable, key=version_key, default="")
    return version, stable.get(version, {})


def download(release):
    assets = [a for a in release[ASSETS] if a[NAME] == ASSET]
    url = f"https://github.com/{REPO}/releases/download/{release[TAG]}/{ASSET}"
    if len(assets) != 1 or assets[0].get(URL) != url:
        raise UpdateError("Thiếu gói cập nhật macOS hợp lệ.")
    digest = assets[0].get(HASH) or ""
    if not DIGEST.fullmatch(digest):
        raise UpdateError("GitHub chưa có SHA-256 của gói cập nhật.")
    data = fetch(url, ARCHIVE_LIMIT)
    if digest != SHA256_PREFIX + hashlib.sha256(data).hexdigest():
        raise UpdateError("SHA-256 không khớp. Đã hủy cập nhật.")
    return data


def unpack(data, directory):
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(entry.file_size for entry in archive.infolist()) > UNPACK_LIMIT:
            raise UpdateError("Bản giải nén quá lớn.")
        for entry in archive.infolist():
            path = Path(entry.filename)
            mode = entry.external_attr >> ZIP_UNIX_SHIFT
            if (
                not path.is_relative_to(TARGET.name)
                or ".." in path.parts
                or stat.S_IFMT(mode) not in (0, stat.S_IFREG, stat.S_IFDIR)
            ):
                raise UpdateError("Cấu trúc gói cập nhật không hợp lệ.")
        archive.extractall(directory)
    candidate = directory / TARGET.name
    (candidate / BINARY).chmod(EXECUTABLE_MODE)
    return candidate


def verify(bundle, version):
    if bundle.resolve() != bundle or not bundle.is_dir():
        raise UpdateError("Chỉ hỗ trợ ứng dụng trong ~/Applications/Firstmate.app.")
    with (bundle / INFO).open("rb") as source:
        info = plistlib.load(source)
    if (info.get(ID_KEY), info.get(EXECUTABLE_KEY), info.get(VERSION_KEY)) != (
        BUNDLE_ID,
        APP_NAME,
        version,
    ):
        raise UpdateError("Sai ứng dụng hoặc phiên bản trong gói.")
    subprocess.run([*VERIFY, bundle], check=True, timeout=TIMEOUT, **PIPES)


def app_running(pid):
    path = ctypes.create_string_buffer(PROC_PIDPATHINFO_MAXSIZE)
    size = ctypes.CDLL(None).proc_pidpath(pid, path, len(path))
    return size > 0 and os.fsdecode(path.value) == str(TARGET / BINARY)


def swap(candidate):
    libc = ctypes.CDLL(None, use_errno=True)
    if libc.renamex_np(os.fsencode(candidate), os.fsencode(TARGET), RENAME_SWAP):
        raise OSError(ctypes.get_errno(), "Không đổi được gói ứng dụng.")


def launch():
    subprocess.run([*LAUNCH, TARGET], check=True, timeout=TIMEOUT, **PIPES)
    deadline = time.monotonic() + LAUNCH_WAIT
    while time.monotonic() < deadline:
        pids = subprocess.run(
            FIND_APP, capture_output=True, timeout=TIMEOUT
        ).stdout.split()
        for pid in map(int, pids):
            if app_running(pid):
                time.sleep(STARTUP_GRACE)
                if app_running(pid):
                    return
        time.sleep(POLL)
    raise UpdateError("Ứng dụng mới không khởi động.")


def replace(candidate, current, version):
    verify(TARGET, current)
    swapped = False
    try:
        verify(candidate, version)
        swap(candidate)
        swapped = True
        launch()
    except Exception:
        if swapped:
            swap(candidate)
        launch()
        raise
    shutil.rmtree(candidate)
    candidate.parent.rmdir()


def apply(directory, pid, current, version):
    if (
        version_key(current) >= version_key(version)
        or pid <= 1
        or directory.parent != storage.directory(storage.UPDATES)
        or not directory.name.startswith(STAGE_PREFIX)
        or directory.resolve() != directory
        or list(directory.iterdir()) != [directory / TARGET.name]
    ):
        raise UpdateError("Sai thư mục tạm.")
    deadline = time.monotonic() + EXIT_WAIT
    while app_running(pid):
        if time.monotonic() >= deadline:
            raise UpdateError("Ứng dụng cũ chưa thoát.")
        time.sleep(POLL)
    replace(directory / TARGET.name, current, version)


def stage(release, pid, current, version):
    if sys.platform != MAC or platform.machine() != ARM:
        raise UpdateError("Chỉ hỗ trợ nâng cấp macOS trên Apple Silicon.")
    if pid <= 1 or not app_running(pid):
        raise UpdateError("Mở Firstmate từ ~/Applications để nâng cấp.")
    verify(TARGET, current)
    if Path(__file__).resolve() != TARGET / HELPER:
        raise UpdateError("Không tìm thấy trình cập nhật trong ứng dụng.")
    data = download(release)
    directory = Path(tempfile.mkdtemp(dir=storage.directory(storage.UPDATES), prefix=STAGE_PREFIX))
    try:
        verify(unpack(data, directory), version)
        subprocess.Popen(
            [
                sys.executable,
                *HELPER_FLAGS,
                str(TARGET / HELPER),
                APPLY,
                str(directory),
                str(pid),
                current,
                version,
            ],
            start_new_session=True,
            **PIPES,
        )
    except Exception:
        shutil.rmtree(directory)
        raise


def run(action, current, pid="", expected=""):
    version_key(current)
    version, release = latest()
    available = bool(version) and version_key(version) > version_key(current)
    if action == INSTALL:
        if not available or (expected and expected != version):
            raise UpdateError("Danh sách phiên bản đã đổi. Vui lòng kiểm tra lại.")
        stage(release, int(pid), current, version)
    elif action != CHECK:
        raise UpdateError("Thao tác không hợp lệ.")
    return dict(
        version=version,
        notes=(release.get(BODY) or "")[:NOTES_LIMIT],
        available=available,
        error="",
        staged=action == INSTALL,
    )


if __name__ == "__main__":
    if sys.argv[1:2] == [APPLY]:
        _, _, folder, process, installed, requested = sys.argv
        apply(Path(folder), int(process), installed, requested)
    else:
        try:
            result = run(*sys.argv[1:])
        except Exception as error:
            message = (
                str(error)
                if isinstance(error, UpdateError)
                else "Không thể cập nhật. Kiểm tra mạng, quyền cài đặt và chữ ký ứng dụng."
            )
            result = dict(
                version="", notes="", available=False, error=message, staged=False
            )
        print(json.dumps(result))
