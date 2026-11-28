"""yt-dlp self-update and the app's self-update, against a fake release."""
import io
import re
import json
import os
import sys
import zipfile

import pytest

from jmdm_app import updates


def fake_ytdlp(version):
    buf = io.BytesIO()
    buf.write(b"#!/usr/bin/env python3\n")                  # real zipapps start like this
    with zipfile.ZipFile(buf, "a") as z:
        z.writestr("yt_dlp/__init__.py", "from . import version\n")
        z.writestr("yt_dlp/version.py", f"__version__ = '{version}'\n")
    return buf.getvalue()


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(updates, "app_dir", lambda: str(tmp_path))
    saved = dict(sys.modules)
    path = list(sys.path)
    updates._forget_ytdlp()
    updates._ytdlp_source[0] = "bundled"
    yield tmp_path
    updates._forget_ytdlp()
    sys.modules.update({k: v for k, v in saved.items() if k.startswith("yt_dlp")})
    sys.path[:] = path


def test_ytdlp_updates_and_loads(isolated, server, monkeypatch):
    fake_bundled(isolated, "2000.01.01")
    server.httpd.blobs["y"] = fake_ytdlp("2099.01.02")
    monkeypatch.setattr(updates, "latest_ytdlp_version", lambda: "2099.01.02")
    monkeypatch.setattr(updates, "YTDLP_FILE", server.url("/blob?b=y"))
    assert updates.update_ytdlp() == "2099.01.02"
    assert updates.ytdlp_version() == "2099.01.02"
    assert updates._ytdlp_source[0] == "updated"
    assert updates.update_ytdlp() == ""                         # already current


def fake_bundled(folder, version):
    """A yt-dlp 'built into the app', as on a PC (or CI) where it is installed."""
    pkg = folder / "bundled" / "yt_dlp"
    pkg.mkdir(parents=True)
    (pkg / "__init__.py").write_text("from . import version\n")
    (pkg / "version.py").write_text(f"__version__ = '{version}'\n")
    sys.path.insert(0, str(folder / "bundled"))       # ahead of any real yt-dlp


def test_broken_update_is_set_aside(isolated):
    fake_bundled(isolated, "2000.01.01")
    z = updates.ytdlp_zip()
    os.makedirs(os.path.dirname(z))
    with open(z, "wb") as fh:
        fh.write(b"not a zip")
    assert updates.load_ytdlp().version.__version__ == "2000.01.01"
    assert os.path.exists(z + ".bad") and not os.path.exists(z)
    assert updates._ytdlp_source[0] == "bundled"


def test_good_update_beats_bundled(isolated, server, monkeypatch):
    fake_bundled(isolated, "2000.01.01")
    server.httpd.blobs["y"] = fake_ytdlp("2099.01.02")
    monkeypatch.setattr(updates, "latest_ytdlp_version", lambda: "2099.01.02")
    monkeypatch.setattr(updates, "YTDLP_FILE", server.url("/blob?b=y"))
    assert updates.ytdlp_version() == "2000.01.01"
    assert updates.update_ytdlp() == "2099.01.02"
    assert updates.ytdlp_version() == "2099.01.02" and updates._ytdlp_source[0] == "updated"


def test_wrong_download_is_rejected(isolated, server, monkeypatch):
    fake_bundled(isolated, "2000.01.01")
    server.httpd.blobs["old"] = fake_ytdlp("2001.01.01")
    monkeypatch.setattr(updates, "latest_ytdlp_version", lambda: "2099.01.02")
    monkeypatch.setattr(updates, "YTDLP_FILE", server.url("/blob?b=old"))
    with pytest.raises(ValueError):
        updates.update_ytdlp()
    assert not os.path.exists(updates.ytdlp_zip())


def test_app_update(isolated, server, monkeypatch):
    app = isolated
    os.makedirs(app / "extension")
    (app / "extension" / "manifest.json").write_text(json.dumps({"version": "1.0.0"}))
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for n in ("JM Download Manager.exe", "jmdm-host.exe", "README.md"):
            z.writestr(n, "x")
        z.writestr("extension/manifest.json", json.dumps({"version": "1.1.0"}))
        z.writestr("_internal/python312.dll", "x")                # folder build parts
    server.httpd.blobs["zip"] = buf.getvalue()
    server.httpd.blobs["info"] = json.dumps({"version": "9.0.0", "build": 50}).encode()
    monkeypatch.setattr(updates, "APP_UPDATE_INFO", server.url("/blob?b=info"))
    monkeypatch.setattr(updates, "APP_UPDATE_ZIP", server.url("/blob?b=zip"))

    assert updates.app_update_available() is None              # not the GitHub .exe
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(updates.os, "name", "nt")
    monkeypatch.setattr(updates, "BUILD", 49)
    assert updates.app_update_available() == {"version": "9.0.0", "build": 50}
    monkeypatch.setattr(updates, "BUILD", 50)
    assert updates.app_update_available() is None
    monkeypatch.setattr(updates.os, "name", "posix")

    bat, ext_changed = updates.prepare_app_update()
    script = open(bat).read()
    assert ext_changed
    assert f"set PID={os.getpid()}" in script
    assert 'find /i ".exe"' in script                        # exact-process wait
    assert script.count("copy /y") == 3 and "xcopy" in script
    # the parts folder is mirrored (1.11 folder build), after the app closed
    assert re.search(r'robocopy "[^"]*_internal" "[^"]*_internal" /MIR', script)
    assert script.index(":closed") < script.index("robocopy")
    # Waits must work without a console: "timeout" quits at once there, which
    # made the old script give up before the app had closed (update did nothing).
    assert "timeout" not in script and script.count("ping -n 2 127.0.0.1") >= 3
    assert "update.log" in script and 'fc /b' in script        # logged and verified
    assert script.index(":closed") < script.index("copy /y")    # waits before copying
    # never copies over, moves or deletes your list/settings (only appends the log)
    risky = [ln for ln in script.splitlines()
             if re.search(r"\b(copy|xcopy|move|del|rd|rmdir)\b", ln, re.I) and "jmdm_data" in ln]
    assert not risky, risky


@pytest.mark.skipif(os.name != "nt", reason="runs the real update script (Windows)")
def test_app_update_really_swaps_files(isolated, server, monkeypatch):
    """End to end on Windows: the "app" is still running and its .exe locked
    while the script starts; the script must wait, replace the files, verify
    them and start the new copy."""
    import shutil
    import subprocess
    import time
    sysdir = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32")
    old_exe, new_exe = os.path.join(sysdir, "PING.EXE"), os.path.join(sysdir, "HOSTNAME.EXE")
    app = isolated
    os.makedirs(app / "jmdm_data")
    (app / "jmdm_data" / "settings.json").write_text('{"keep": 1}')
    exe = app / "JM Download Manager.exe"
    shutil.copy(old_exe, exe)
    shutil.copy(old_exe, app / "jmdm-host.exe")
    buf = io.BytesIO()
    os.makedirs(app / "_internal")
    (app / "_internal" / "old-only.dll").write_text("stale")
    (app / "_internal" / "python312.dll").write_text("old")
    with zipfile.ZipFile(buf, "w") as z:
        z.write(new_exe, "JM Download Manager.exe")
        z.write(new_exe, "jmdm-host.exe")
        z.writestr("README.md", "new")
        z.writestr("extension/manifest.json", json.dumps({"version": "2.0.0"}))
        z.writestr("_internal/python312.dll", "new")
        z.writestr("_internal/sub/data.txt", "new")
        z.writestr("_host/python312.dll", "new")
    server.httpd.blobs["zip"] = buf.getvalue()
    monkeypatch.setattr(updates, "APP_UPDATE_ZIP", server.url("/blob?b=zip"))
    # the running app: holds its .exe open for ~6 s
    running = subprocess.Popen([str(exe), "-n", "7", "127.0.0.1"], stdout=subprocess.DEVNULL,
                               creationflags=0x08000000)
    try:
        bat, _ = updates.prepare_app_update(pid=running.pid)
        updates.run_app_update(bat)
        log = app / "jmdm_data" / "update.log"
        deadline = time.time() + 120
        while time.time() < deadline:
            if log.exists() and "starting the app" in log.read_text(errors="replace"):
                break
            time.sleep(0.5)
        text = log.read_text(errors="replace") if log.exists() else "(no log)"
        assert "starting the app" in text and "the app has closed" in text, text
        assert "started the swap script" in text and "downloaded" in text, text
        assert running.poll() is not None, "copied while the app was still running"
        new = open(new_exe, "rb").read()
        assert exe.read_bytes() == new, text
        assert (app / "jmdm-host.exe").read_bytes() == new, text
        assert (app / "README.md").read_text() == "new"
        assert json.loads((app / "extension" / "manifest.json").read_text())["version"] == "2.0.0"
        assert (app / "jmdm_data" / "settings.json").read_text() == '{"keep": 1}'
        assert (app / "_internal" / "python312.dll").read_text() == "new", text
        assert (app / "_internal" / "sub" / "data.txt").read_text() == "new", text
        assert not (app / "_internal" / "old-only.dll").exists(), text   # mirrored
        assert (app / "_host" / "python312.dll").read_text() == "new", text
        assert "FAILED" not in text, text
    finally:
        if running.poll() is None:
            running.kill()


FAKE_APP = r'''
import sys, traceback, tkinter as tk
from jmdm_app import updates
here, zip_url = sys.argv[1], sys.argv[2]
updates.app_dir = lambda: here
updates.APP_UPDATE_ZIP = zip_url
root = tk.Tk()
def go():
    try:
        bat, _ = updates.prepare_app_update()
        updates.run_app_update(bat)
    except Exception:
        open(here + "\\fake_error.txt", "w").write(traceback.format_exc())
    root.destroy()
root.after(300, go)
root.mainloop()
'''


@pytest.mark.skipif(os.name != "nt", reason="builds and runs a real windowed .exe (Windows)")
def test_packaged_app_updates_itself(isolated, server, tmp_path_factory):
    """Like the real app: a one-file, windowed (no console) PyInstaller .exe
    that downloads the update, starts the swap script and closes."""
    import shutil
    import subprocess
    import time
    pytest.importorskip("PyInstaller")
    build = tmp_path_factory.mktemp("fakebuild")
    (build / "fakeapp.py").write_text(FAKE_APP)
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    subprocess.run([sys.executable, "-m", "PyInstaller", "--noconfirm", "--onedir", "--windowed",
                    "--name", "fakeapp", "--paths", repo, "--distpath", str(build / "dist"),
                    "--workpath", str(build / "work"), "--specpath", str(build),
                    str(build / "fakeapp.py")], check=True, capture_output=True, timeout=600)
    app = isolated
    os.makedirs(app / "jmdm_data")
    exe = app / "JM Download Manager.exe"
    shutil.copy(build / "dist" / "fakeapp" / "fakeapp.exe", exe)
    shutil.copytree(build / "dist" / "fakeapp" / "_internal", app / "_internal")
    new_exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "HOSTNAME.EXE")
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.write(new_exe, "JM Download Manager.exe")
        z.writestr("README.md", "new")
        z.writestr("_internal/marker.txt", "new parts")
    server.httpd.blobs["zip"] = buf.getvalue()
    subprocess.Popen([str(exe), str(app), server.url("/blob?b=zip")])
    log = app / "jmdm_data" / "update.log"
    deadline = time.time() + 180
    while time.time() < deadline:
        if log.exists() and "starting the app" in log.read_text(errors="replace"):
            break
        if (app / "fake_error.txt").exists():
            break
        time.sleep(0.5)
    err = (app / "fake_error.txt").read_text() if (app / "fake_error.txt").exists() else ""
    text = log.read_text(errors="replace") if log.exists() else "(no log)"
    assert not err, err
    assert "starting the app" in text and "FAILED" not in text, text
    assert exe.read_bytes() == open(new_exe, "rb").read(), text
    assert (app / "_internal" / "marker.txt").read_text() == "new parts", text
