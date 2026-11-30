"""Updates: yt-dlp (quietly, daily) and the app itself (asks first)."""
import os
import sys
import re
import json
import shutil
import threading
import http.client
import urllib.request
import urllib.parse
import urllib.error
from .config import APP_NAME, BUILD, VERSION
from .util import app_dir
from .net import _ssl_ctx

REPO = "Burpees37/Download-Manager"
# update.json (from 1.11.0, the folder build). version.json stays frozen at
# 1.10.4 for older copies: their updater copies only loose files, which would
# break the folder build, so they are not offered it (install 1.11 by hand once).
APP_UPDATE_INFO = f"https://github.com/{REPO}/releases/download/latest/update.json"
APP_UPDATE_ZIP = f"https://github.com/{REPO}/releases/download/latest/JM-Download-Manager-Windows.zip"
YTDLP_LATEST = "https://github.com/yt-dlp/yt-dlp/releases/latest"
YTDLP_FILE = "https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp"
_ytdlp_lock = threading.Lock()
_ytdlp_source = ["bundled"]


def ytdlp_zip():
    """A newer yt-dlp downloaded by the app. Python imports it straight from
    the file, so the .exe doesn't need rebuilding when YouTube changes."""
    return os.path.join(app_dir(), "jmdm_data", "yt-dlp", "yt-dlp.zip")


def _forget_ytdlp():
    for k in [k for k in sys.modules if k == "yt_dlp" or k.startswith("yt_dlp.")]:
        del sys.modules[k]


def _inside(path, folder):
    a = os.path.normcase(os.path.abspath(path or ""))
    return a.startswith(os.path.normcase(os.path.abspath(folder)) + os.sep)


def _set_aside(z):
    sys.path_importer_cache.pop(z, None)
    try:
        os.replace(z, z + ".bad")
    except OSError:
        pass


def load_ytdlp():
    """Import yt-dlp, preferring the updated copy; falls back to the one built
    into the app if the update can't load (then it is set aside)."""
    with _ytdlp_lock:
        if "yt_dlp" in sys.modules:
            return sys.modules["yt_dlp"]
        z = ytdlp_zip()
        if os.path.isfile(z):
            sys.path.insert(0, z)
            try:
                import yt_dlp
                if _inside(yt_dlp.__file__, z):
                    _ytdlp_source[0] = "updated"
                    return yt_dlp
                # The file held no usable yt-dlp, so Python quietly took the
                # built-in one: keep that, but set the file aside.
                sys.path.remove(z)
                _set_aside(z)
                _ytdlp_source[0] = "bundled"
                return yt_dlp
            except Exception:
                if z in sys.path:
                    sys.path.remove(z)
                _forget_ytdlp()
                _set_aside(z)
        _ytdlp_source[0] = "bundled"
        import yt_dlp
        _ytdlp_source[0] = "bundled"
        return yt_dlp


def have_ytdlp():
    try:
        load_ytdlp()
        return True
    except Exception:
        return False


def ytdlp_version():
    try:
        return load_ytdlp().version.__version__
    except Exception:
        return ""


def _ver_tuple(v):
    return tuple(int(x) for x in re.findall(r"\d+", v or "")) or (0,)


def _get(url, timeout=30):
    req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{VERSION}"})
    return urllib.request.urlopen(req, timeout=timeout, context=_ssl_ctx())


def download_resumable(url, path, progress=lambda done, total: None, tries=6):
    """Download url to path. A dropped connection resumes where it stopped
    (HTTP Range) instead of leaving a cut-off file: a cut-off zip used to
    fail as "File is not a zip file". Returns the bytes saved."""
    import time
    done, total = 0, 0
    with open(path, "wb"):
        pass
    for attempt in range(1, tries + 1):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"{APP_NAME}/{VERSION}"})
            if done:
                req.add_header("Range", f"bytes={done}-")
            with urllib.request.urlopen(req, timeout=60, context=_ssl_ctx()) as r:
                if done and r.status != 206:           # no resume: start over
                    done = 0
                    open(path, "wb").close()
                if not total:
                    n = int(r.headers.get("Content-Length") or 0)
                    total = n + done if n else 0
                with open(path, "ab") as fh:
                    while True:
                        chunk = r.read(1 << 20)
                        if not chunk:
                            break
                        fh.write(chunk)
                        done += len(chunk)
                        progress(done, total)
            if not total or done >= total:
                return done
            _log(f"download cut off at {done} of {total} bytes (try {attempt}); resuming")
        except urllib.error.HTTPError as e:
            if e.code in (403, 404, 410):              # not there: retrying won't help
                raise
            _log(f"download interrupted at {done} bytes (try {attempt}): {e}")
            if attempt == tries:
                raise
        except (OSError, http.client.HTTPException) as e:
            _log(f"download interrupted at {done} bytes (try {attempt}): {e}")
            if attempt == tries:
                raise
        time.sleep(min(2 * attempt, 8))
    raise OSError(f"the download stopped at {done} of {total} bytes")


def latest_ytdlp_version():
    # The releases/latest page redirects to .../tag/<version>; no API limits.
    class Stop(urllib.request.HTTPRedirectHandler):
        def redirect_request(self, *a, **kw):
            return None
    opener = urllib.request.build_opener(
        Stop, urllib.request.HTTPSHandler(context=_ssl_ctx()))
    try:
        r = opener.open(urllib.request.Request(YTDLP_LATEST, method="HEAD"), timeout=20)
        loc = r.geturl()
    except urllib.error.HTTPError as e:
        loc = e.headers.get("Location", "")
    m = re.search(r"/tag/([\w.]+)", loc or "")
    if m:
        return m.group(1)
    with _get("https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest") as r:
        return json.load(r)["tag_name"]


def _zip_ytdlp_version(path):
    import zipfile
    with zipfile.ZipFile(path) as zf:
        text = zf.read("yt_dlp/version.py").decode("utf-8", "replace")
    m = re.search(r"__version__\s*=\s*['\"]([^'\"]+)", text)
    return m.group(1) if m else ""


def update_ytdlp(busy=lambda: False):
    """Download a newer yt-dlp if there is one. Returns the new version, or
    "" when already current. busy(): True while a video download runs."""
    latest = latest_ytdlp_version()
    if _ver_tuple(latest) <= _ver_tuple(ytdlp_version()):
        return ""
    z = ytdlp_zip()
    os.makedirs(os.path.dirname(z), exist_ok=True)
    tmp = z + ".part"
    with _get(YTDLP_FILE, timeout=120) as r, open(tmp, "wb") as fh:
        shutil.copyfileobj(r, fh)
    got = _zip_ytdlp_version(tmp)                 # also proves it's a real zip
    if _ver_tuple(got) < _ver_tuple(latest):
        os.remove(tmp)
        raise ValueError("downloaded yt-dlp looks wrong")
    os.replace(tmp, z)
    with _ytdlp_lock:
        if not busy():
            _forget_ytdlp()                       # next video uses the new one
    return got


def app_update_available():
    """{"version", "build"} of a newer build on GitHub, or None. Only for the
    .exe made by the GitHub build (BUILD > 0); hand-built copies are skipped."""
    if not getattr(sys, "frozen", False) or os.name != "nt" or BUILD <= 0:
        return None
    with _get(APP_UPDATE_INFO) as r:
        info = json.load(r)
    if int(info.get("build", 0)) > BUILD:
        return {"version": str(info.get("version", "")), "build": int(info["build"])}
    return None


def _manifest_version(folder):
    try:
        with open(os.path.join(folder, "extension", "manifest.json"), encoding="utf-8") as fh:
            return json.load(fh).get("version", "")
    except Exception:
        return ""


def _log(msg):
    """One line in jmdm_data/update.log (the swap script appends to it too)."""
    import datetime
    try:
        folder = os.path.join(app_dir(), "jmdm_data")
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, "update.log"), "a", encoding="ascii",
                  errors="replace") as fh:
            fh.write(f"[{datetime.datetime.now():%Y-%m-%d %H:%M:%S}] {msg}\n")
    except OSError:
        pass


def log_started():
    """Called by the app after an update restarted it."""
    _log(f"app started: {VERSION} (build {BUILD})")


def _in_job():
    try:
        import ctypes
        res = ctypes.c_int(0)
        k = ctypes.windll.kernel32
        k.IsProcessInJob(k.GetCurrentProcess(), None, ctypes.byref(res))
        return bool(res.value)
    except Exception:
        return None


def prepare_app_update(progress=lambda done, total: None, pid=None):
    """Download and unpack the new build, then write a script that swaps the
    files once this app has closed and starts it again. Returns
    (script path, extension_changed). jmdm_data (list, settings) is untouched."""
    import zipfile
    import tempfile
    here = app_dir()
    work = os.path.join(tempfile.gettempdir(), "jmdm-update")
    shutil.rmtree(work, ignore_errors=True)
    os.makedirs(work)
    zpath = os.path.join(work, "update.zip")
    _log(f"---- update from {VERSION} (build {BUILD}), app in {here}")
    done = download_resumable(APP_UPDATE_ZIP, zpath, progress)
    if not zipfile.is_zipfile(zpath):
        with open(zpath, "rb") as fh:
            head = fh.read(80)
        _log(f"the download isn't a zip ({done} bytes, starts with {head[:40]!r})")
        raise ValueError("the update didn't download completely — check your connection "
                         "and try again")
    new = os.path.join(work, "new")
    with zipfile.ZipFile(zpath) as zf:
        zf.extractall(new)
    if not os.path.isfile(os.path.join(new, APP_NAME + ".exe")):
        _log("the downloaded update is missing the app")
        raise ValueError("the update is missing the app")
    _log(f"downloaded {done // 1048576} MB and unpacked it to {new}")
    ext_changed = _manifest_version(new) != _manifest_version(here)
    exe = os.path.join(here, APP_NAME + ".exe")
    bat = os.path.join(work, "update.bat")
    log = os.path.join(here, "jmdm_data", "update.log")
    # Waits use "ping", not "timeout": timeout quits at once when the script has
    # no console ("Input redirection is not supported"), which made the old
    # script skip its waits and try to replace the app while it was still open.
    wait1 = "ping -n 2 127.0.0.1 >nul"
    lines = [
        "@echo off",
        f'set LOG="{log}"',
        f'echo [%date% %time%] Updating {here} >> %LOG%',
        f"set PID={pid or os.getpid()}",
        "set W=0",
        ":wait",
        # tasklist names the .exe only while that exact process still runs
        'tasklist /FI "PID eq %PID%" /NH 2>nul | find /i ".exe" >nul || goto closed',
        "set /a W+=1",
        f"if %W% lss 90 ({wait1} & goto wait)",
        # it saved everything before closing; something kept it open: end it
        "echo the app was still running after 90 s - ending it >> %LOG%",
        "taskkill /F /PID %PID% >> %LOG% 2>&1",
        ":closed",
        "echo the app has closed >> %LOG%",
        f"{wait1}",                                   # let the launcher process finish too
    ]
    files = sorted(f for f in os.listdir(new) if os.path.isfile(os.path.join(new, f)))
    err = os.path.join(work, "copy-error.txt")
    ours = (APP_NAME + ".exe", "jmdm-host.exe")       # safe to end if still running
    for i, f in enumerate(files):
        src, dst = os.path.join(new, f), os.path.join(here, f)
        # retry: the app's launcher, the browser helper or ffmpeg may still be closing
        lines += ["set N=0",
                  f":copy{i}",
                  f'copy /y "{src}" "{here}" >nul 2>"{err}" && goto next{i}',
                  "set /a N+=1"]
        if f in ours:
            lines.append(f'if %N% equ 20 (echo {f} still in use - ending it >> %LOG% '
                         f'& taskkill /F /IM "{f}" >> %LOG% 2>&1)')
        lines += [f"if %N% lss 60 ({wait1} & goto copy{i})",
                  f'echo FAILED to replace {f}: >> %LOG%',
                  f'type "{err}" >> %LOG% 2>nul',
                  f'tasklist /FI "IMAGENAME eq {f}" >> %LOG% 2>&1',
                  f"goto done{i}",
                  f":next{i}",
                  (f'fc /b "{src}" "{dst}" >nul && echo replaced {f} >> %LOG% '
                   f'|| echo FAILED: {f} differs after copying >> %LOG%')
                  if f in (APP_NAME + ".exe", "jmdm-host.exe")       # the ones that matter
                  else f"echo replaced {f} >> %LOG%",
                  f":done{i}"]
    if os.path.isdir(os.path.join(new, "extension")):
        lines.append(f'xcopy /e /i /y /q "{os.path.join(new, "extension")}" '
                     f'"{os.path.join(here, "extension")}" >nul && echo replaced extension >> %LOG%')
    # the app's own folders (_internal: the app's parts; _host: the browser
    # helper's): mirrored, so files the new version dropped go too
    dirs = sorted(d for d in os.listdir(new) if os.path.isdir(os.path.join(new, d))
                  and d not in ("extension", "jmdm_data"))
    for d in dirs:
        if d == "_host":
            lines.append('taskkill /F /IM "jmdm-host.exe" >nul 2>&1')
        mode = "/MIR" if d.startswith("_") else "/E"
        lines += [f'robocopy "{os.path.join(new, d)}" "{os.path.join(here, d)}" {mode} '
                  f'/R:30 /W:1 /NFL /NDL /NJH /NJS /NP >nul',
                  f'if errorlevel 8 (echo FAILED to replace folder {d} >> %LOG%) '
                  f'else (echo replaced folder {d} >> %LOG%)']
    # start the new app, then remove this folder (the script included)
    lines += ["echo starting the app >> %LOG%", f'start "" "{exe}"', 'cd /d "%TEMP%"',
              f'(goto) 2>nul & rd /s /q "{work}"']
    with open(bat, "w", encoding="mbcs" if os.name == "nt" else "utf-8") as fh:
        fh.write("\r\n".join(lines) + "\r\n")
    return bat, ext_changed


def run_app_update(bat):
    import subprocess
    # A hidden console (CREATE_NO_WINDOW), not DETACHED_PROCESS: commands in the
    # script need a console. Break away from any job the app runs in (e.g. when
    # the browser started it), so closing the app can't take the script with it.
    flags = 0x08000000 | 0x00000200                # CREATE_NO_WINDOW | NEW_PROCESS_GROUP
    job = _in_job()
    try:
        p = subprocess.Popen(["cmd", "/c", bat], creationflags=flags | 0x01000000,
                             close_fds=True)
        how = "outside the app's job" if job else "normally"
    except OSError as e:
        _log(f"couldn't start the script outside the app's job ({e}); starting it inside")
        p = subprocess.Popen(["cmd", "/c", bat], creationflags=flags, close_fds=True)
        how = "inside the app's job"
    _log(f"started the swap script {how} (pid {p.pid}); the app now closes")


def update_log_tail(lines=12):
    try:
        with open(os.path.join(app_dir(), "jmdm_data", "update.log"), encoding="mbcs"
                  if os.name == "nt" else "utf-8", errors="replace") as fh:
            return "".join(fh.readlines()[-lines:]).strip()
    except OSError:
        return ""
