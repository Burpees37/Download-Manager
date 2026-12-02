"""Shrink finished videos, HandBrake-style: re-encode to H.265 at "visually
lossless" quality with the ffmpeg that ships with the app.

Runs one video at a time in the background at low priority. The smaller
file wins: if the new one saves at least MIN_SAVING, it takes the original's
place and the original goes to the Recycle Bin; otherwise the original stays
untouched. Videos that are already H.265 or AV1 are skipped (re-encoding them
saves little and costs quality)."""
import os
import queue
import re
import subprocess
import threading

from .util import find_ffmpeg, human_size

VIDEO_EXTS = {".mp4", ".m4v", ".mov", ".mkv", ".webm", ".avi", ".flv", ".ts", ".wmv",
              ".mpg", ".mpeg", ".3gp"}
PRESETS = {"visually_lossless": ("Visually lossless", 22),
           "balanced": ("Balanced", 26)}
# the same look in H.264 (used when videos must play everywhere)
PRESETS_264 = {"visually_lossless": 20, "balanced": 24}
CONVERT_CRF = 18           # H.265/AV1/VP9 -> H.264, keeping the quality
MIN_SAVING = 0.05
SKIP_CODECS = ("hevc", "h265", "av1")
_NO_WINDOW = 0x08000000
_BELOW_NORMAL = 0x00004000


def is_video_file(path):
    return os.path.splitext(path or "")[1].lower() in VIDEO_EXTS


def output_ext(path, codec="h265"):
    """H.265 can't go in .webm/.avi/.flv…: those become .mkv/.mp4. H.264
    output is .mp4 (plays everywhere), or stays .mkv."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".mkv":
        return ".mkv"
    if ext == ".webm":
        return ".mp4" if codec == "h264" else ".mkv"
    return ".mp4"


def probe(ffmpeg, path):
    """(duration in seconds, video codec) from ffmpeg's report on the file."""
    flags = _NO_WINDOW if os.name == "nt" else 0
    r = subprocess.run([ffmpeg, "-hide_banner", "-nostdin", "-i", path], capture_output=True,
                       text=True, errors="replace", creationflags=flags)
    m = re.search(r"Duration: (\d+):(\d+):(\d+(?:\.\d+)?)", r.stderr)
    dur = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3)) if m else 0.0
    v = re.search(r"Stream #\S+.*?: Video: (\w+)", r.stderr)
    return dur, (v.group(1).lower() if v else "")


def command(ffmpeg, src, dst, crf, reencode_audio=False, codec="h265", preset="medium"):
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-i", src,
           "-map", "0:v:0", "-map", "0:a?"]
    if codec == "h264":
        cmd += ["-c:v", "libx264", "-crf", str(crf), "-preset", preset,
                "-pix_fmt", "yuv420p"]                # 8-bit 4:2:0: every player
    else:
        cmd += ["-c:v", "libx265", "-crf", str(crf), "-preset", preset,
                "-x265-params", "log-level=error"]
    cmd += ["-c:a", "aac", "-b:a", "192k"] if reencode_audio else ["-c:a", "copy"]
    if dst.lower().endswith(".mp4"):
        if codec != "h264":
            cmd += ["-tag:v", "hvc1"]                 # H.265 in Windows' apps
        cmd += ["-movflags", "+faststart"]
    return cmd + ["-progress", "pipe:1", "-nostats", dst]


def recycle(path):
    """To the Recycle Bin on Windows (can be restored); deleted elsewhere."""
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes

        class SHFILEOPSTRUCTW(ctypes.Structure):
            _fields_ = [("hwnd", wintypes.HWND), ("wFunc", wintypes.UINT),
                        ("pFrom", wintypes.LPCWSTR), ("pTo", wintypes.LPCWSTR),
                        ("fFlags", ctypes.c_uint16), ("fAnyOperationsAborted", wintypes.BOOL),
                        ("hNameMappings", ctypes.c_void_p),
                        ("lpszProgressTitle", wintypes.LPCWSTR)]
        op = SHFILEOPSTRUCTW(None, 3, os.path.abspath(path) + "\0", None,
                             0x40 | 0x10 | 0x4 | 0x400, False, None, None)
        # FO_DELETE with ALLOWUNDO | NOCONFIRMATION | SILENT | NOERRORUI
        if ctypes.windll.shell32.SHFileOperationW(ctypes.byref(op)) == 0 and \
                not os.path.exists(path):
            return
    os.remove(path)


class Compressor:
    """mgr.compressor: enqueue(d) after a video finishes; state(d) for the list."""

    def __init__(self, mgr):
        self.mgr = mgr
        self.jobs = queue.Queue()
        self.states = {}               # id -> {"state": "waiting"/"running", "pct": 0..1}
        self.proc = None
        self._stop = False
        self._thread = threading.Thread(target=self._run, name="compress", daemon=True)
        self._thread.start()

    def enqueue(self, d):
        if d.id in self.states:
            return
        self.states[d.id] = {"state": "waiting", "pct": 0.0}
        self.jobs.put(d)

    def state(self, d):
        return self.states.get(d.id)

    def stop(self):
        self._stop = True
        p = self.proc
        if p and p.poll() is None:
            try:
                p.kill()
            except OSError:
                pass

    def _run(self):
        while not self._stop:
            d = self.jobs.get()
            try:
                self.compress(d)
            except Exception as e:
                d.note = f"Couldn't compress: {e}"
                try:
                    from .errlog import log_error
                    log_error("compress " + (d.path or ""))
                except Exception:
                    pass
            finally:
                self.states.pop(d.id, None)
                self.mgr.mark_dirty()

    def compress(self, d):
        src = d.path
        if not (src and os.path.isfile(src) and is_video_file(src)):
            return
        ffmpeg = find_ffmpeg()
        if not ffmpeg:
            d.note = "Not compressed: ffmpeg is missing"
            return
        dur, codec = probe(ffmpeg, src)
        st = self.mgr.settings
        squeeze = bool(st.get("compress_videos"))
        compat = st.get("play_everywhere", True)
        # a picture Windows' own player can't show (black with sound)
        convert = bool(compat and codec and codec != "h264")
        if not squeeze and not convert:
            return
        target = "h264" if compat else "h265"
        quality = st.get("compress_quality") if st.get("compress_quality") in PRESETS \
            else "visually_lossless"
        if squeeze:
            if target == "h265" and codec in SKIP_CODECS:
                d.note = f"Already compact ({codec.upper()}), not compressed"
                return
            label = PRESETS[quality][0]
            crf = PRESETS_264[quality] if target == "h264" else PRESETS[quality][1]
            preset = "slow" if target == "h264" else "medium"
        else:
            label, crf, preset = "Converting to H.264", CONVERT_CRF, "medium"
        ext = output_ext(src, target)
        stem = os.path.splitext(src)[0]
        final = stem + ext
        tmp = stem + ".jmdm-compressing" + ext
        self.states[d.id] = {"state": "running", "pct": 0.0, "label": label,
                             "verb": "Compressing" if squeeze else "Converting"}

        def enc(re_audio):
            return self._encode(ffmpeg, src, tmp, crf, dur, d, reencode_audio=re_audio,
                                codec=target, preset=preset)
        ok = enc(False) or (not self._stop and enc(True))
        if self._stop or not ok:
            _remove(tmp)
            if not self._stop:
                d.note = "Couldn't compress this video (kept the original)"
            return
        before, after = os.path.getsize(src), os.path.getsize(tmp)
        if after > before * (1 - MIN_SAVING) and not convert:
            _remove(tmp)
            d.note = "Already small: compressing saved under 5%, kept the original"
            return
        recycle(src)
        if os.path.exists(final):
            final = _free_name(final)
        os.replace(tmp, final)
        d.path, d.filename = final, os.path.basename(final)
        d.size = d.downloaded = after
        saved = round(100 * (1 - after / before))
        if squeeze and saved > 0:
            d.note = f"Compressed −{saved}% ({human_size(before)} → {human_size(after)})"
        else:
            d.note = (f"Converted {codec.upper()} → H.264 so it plays everywhere "
                      f"({human_size(before)} → {human_size(after)})")

    def _encode(self, ffmpeg, src, dst, crf, dur, d, reencode_audio=False, codec="h265",
                preset="medium"):
        flags = (_NO_WINDOW | _BELOW_NORMAL) if os.name == "nt" else 0
        self.proc = subprocess.Popen(command(ffmpeg, src, dst, crf, reencode_audio, codec,
                                             preset),
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                     stdin=subprocess.DEVNULL, text=True, creationflags=flags)
        for line in self.proc.stdout:
            m = re.match(r"out_time_(?:us|ms)=(\d+)", line)
            if m and dur:
                st = self.states.get(d.id)
                if st:
                    st["pct"] = min(0.99, int(m.group(1)) / 1e6 / dur)
            if self._stop:
                self.proc.kill()
                break
        rc = self.proc.wait()
        self.proc = None
        return rc == 0 and os.path.isfile(dst) and os.path.getsize(dst) > 0


def _remove(path):
    try:
        os.remove(path)
    except OSError:
        pass


def _free_name(path):
    stem, ext = os.path.splitext(path)
    n = 1
    while os.path.exists(f"{stem} ({n}){ext}"):
        n += 1
    return f"{stem} ({n}){ext}"
