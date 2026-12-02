"""Compressing finished videos (H.265, visually lossless)."""
import os
import shutil
import subprocess
import types

import pytest

from jmdm_app import compress

FF = shutil.which("ffmpeg")


def has_x265():
    if not FF:
        return False
    r = subprocess.run([FF, "-hide_banner", "-encoders"], capture_output=True, text=True)
    return "libx265" in r.stdout


need = pytest.mark.skipif(not has_x265(), reason="needs ffmpeg with libx265")


def make_video(path, codec="libx264", extra=("-crf", "4")):
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=640x360:rate=30:duration=4", "-f", "lavfi", "-i",
                    "sine=frequency=440:duration=4", "-c:v", codec, *extra,
                    "-c:a", "aac", "-shortest", str(path)], check=True)


def fake(mgr_settings, path):
    mgr = types.SimpleNamespace(settings=mgr_settings, mark_dirty=lambda: None)
    c = compress.Compressor.__new__(compress.Compressor)
    c.mgr, c.states, c.proc, c._stop = mgr, {}, None, False
    d = types.SimpleNamespace(id="1", path=str(path), filename=os.path.basename(path),
                              size=os.path.getsize(path), downloaded=0, note="")
    return c, d


@need
def test_compresses_and_replaces(tmp_path, monkeypatch):
    monkeypatch.setattr(compress, "find_ffmpeg", lambda: FF)
    src = tmp_path / "clip.mp4"
    make_video(src)
    before = os.path.getsize(src)
    c, d = fake({"compress_videos": True, "play_everywhere": False,
                 "compress_quality": "visually_lossless"}, src)
    c.compress(d)
    assert d.note.startswith("Compressed −"), d.note
    assert d.path == str(src) and os.path.getsize(src) < before * 0.95
    assert compress.probe(FF, str(src))[1] == "hevc"
    assert not [f for f in os.listdir(tmp_path) if "jmdm-compressing" in f]


@need
def test_skips_h265(tmp_path, monkeypatch):
    monkeypatch.setattr(compress, "find_ffmpeg", lambda: FF)
    src = tmp_path / "already.mp4"
    make_video(src, "libx265", ("-crf", "28", "-x265-params", "log-level=error"))
    data = src.read_bytes()
    c, d = fake({"compress_videos": True, "play_everywhere": False}, src)
    c.compress(d)
    assert "Already compact" in d.note and src.read_bytes() == data


@need
def test_webm_becomes_mkv(tmp_path, monkeypatch):
    monkeypatch.setattr(compress, "find_ffmpeg", lambda: FF)
    src = tmp_path / "clip.webm"
    subprocess.run([FF, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                    "testsrc2=size=640x360:rate=30:duration=3", "-c:v", "libvpx", "-b:v", "8M",
                    str(src)], check=True)
    c, d = fake({"compress_videos": True, "play_everywhere": False}, src)
    c.compress(d)
    if d.note.startswith("Compressed"):
        assert d.path.endswith(".mkv") and not src.exists()
    else:
        assert src.exists()                         # kept when it didn't help


def test_helpers():
    assert compress.is_video_file("a.MP4") and not compress.is_video_file("a.zip")
    assert compress.output_ext("x.webm") == ".mkv" and compress.output_ext("x.flv") == ".mp4"
    cmd = compress.command("ffmpeg", "in.mp4", "out.mp4", 22)
    assert "libx265" in cmd and "22" in cmd and "hvc1" in cmd and cmd[-1] == "out.mp4"


def test_finished_video_is_queued_when_switched_on(tmp_path, monkeypatch):
    from jmdm_app import manager
    m = manager.Manager(data_dir=str(tmp_path))
    try:
        queued = []
        monkeypatch.setattr(m.compressor, "enqueue", queued.append)
        d = types.SimpleNamespace(id="v1", status="Downloading", path=str(tmp_path / "v.mp4"))
        m._compress_new([d])                       # first look: remembers what's done
        d.status = "Complete"
        m.settings["compress_videos"] = False
        m.settings["play_everywhere"] = False
        m._compress_new([d])
        assert queued == []
        d2 = types.SimpleNamespace(id="v2", status="Complete", path=str(tmp_path / "w.mkv"))
        m.settings["compress_videos"] = True
        m._compress_new([d2])
        assert queued == [d2]
    finally:
        m.shutdown()


@need
def test_h265_is_converted_to_h264_to_play_everywhere(tmp_path, monkeypatch):
    """Black picture with sound in Windows' player: H.265 becomes H.264."""
    monkeypatch.setattr(compress, "find_ffmpeg", lambda: FF)
    src = tmp_path / "black.mp4"
    make_video(src, "libx265", ("-crf", "26", "-x265-params", "log-level=error"))
    c, d = fake({"play_everywhere": True}, src)          # compression off
    c.compress(d)
    assert d.note.startswith("Converted HEVC → H.264"), d.note
    assert compress.probe(FF, d.path)[1] == "h264" and d.path.endswith(".mp4")


@need
def test_h264_is_left_alone_when_only_playing_everywhere(tmp_path, monkeypatch):
    monkeypatch.setattr(compress, "find_ffmpeg", lambda: FF)
    src = tmp_path / "ok.mp4"
    make_video(src)
    data = src.read_bytes()
    c, d = fake({"play_everywhere": True}, src)
    c.compress(d)
    assert d.note == "" and src.read_bytes() == data


@need
def test_compress_with_play_everywhere_saves_h264(tmp_path, monkeypatch):
    monkeypatch.setattr(compress, "find_ffmpeg", lambda: FF)
    src = tmp_path / "big.mp4"
    make_video(src)
    c, d = fake({"compress_videos": True, "play_everywhere": True}, src)
    c.compress(d)
    assert compress.probe(FF, d.path)[1] == "h264", d.note


def test_removing_an_unfinished_video_cleans_its_pieces(tmp_path):
    from jmdm_app import manager
    m = manager.Manager(data_dir=str(tmp_path / "data"))
    try:
        pieces = [tmp_path / "clip [x].f137.mp4", tmp_path / "clip [x].f140.m4a"]
        for p in pieces:
            p.write_bytes(b"1")
            (tmp_path / (p.name + ".part")).write_bytes(b"1")
        (tmp_path / "clip [x].f137.mp4.ytdl").write_bytes(b"1")
        d = types.SimpleNamespace(id="u1", status="Downloading", path="", note="",
                                  partials=[str(p) for p in pieces],
                                  pause=lambda: None, join=lambda t=None: None)
        m.downloads.append(d)
        m.remove(d, delete_file=False)               # "Remove from list"
        assert os.listdir(tmp_path) == ["data"]
    finally:
        m.shutdown()
