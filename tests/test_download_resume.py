"""The update download survives a dropped connection (it used to leave a
cut-off zip: "File is not a zip file")."""
import http.server
import io
import threading
import zipfile

import pytest

from jmdm_app import updates


def make_zip():
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_STORED) as z:
        z.writestr("JM Download Manager.exe", bytes(range(256)) * 4000)
    return buf.getvalue()


@pytest.fixture
def cutting_server():
    data = make_zip()
    calls = []

    class H(http.server.BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def do_GET(self):
            rng = self.headers.get("Range")
            calls.append(rng)
            if rng:
                start = int(rng.split("=")[1].split("-")[0])
                self.send_response(206)
                self.send_header("Content-Length", str(len(data) - start))
                self.end_headers()
                self.wfile.write(data[start:])
            else:                      # first try: promises everything, sends half
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data[: len(data) // 2])
                self.wfile.flush()
                self.close_connection = True

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), H)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_port}/u.zip", data, calls
    srv.shutdown()


def test_resumes_after_cut(cutting_server, tmp_path, monkeypatch):
    url, data, calls = cutting_server
    monkeypatch.setattr(updates, "app_dir", lambda: str(tmp_path))
    monkeypatch.setattr("time.sleep", lambda s: None)
    out = tmp_path / "u.zip"
    n = updates.download_resumable(url, str(out))
    assert n == len(data) and out.read_bytes() == data and zipfile.is_zipfile(out)
    assert calls[0] is None and calls[1] == f"bytes={len(data) // 2}-"
    assert "resuming" in (tmp_path / "jmdm_data" / "update.log").read_text()


def test_missing_file_fails_fast(tmp_path, monkeypatch, server):
    monkeypatch.setattr(updates, "app_dir", lambda: str(tmp_path))
    slept = []
    monkeypatch.setattr("time.sleep", slept.append)
    with pytest.raises(OSError):
        updates.download_resumable(server.url("/nothing-here-404"), str(tmp_path / "x"))
    assert slept == []
