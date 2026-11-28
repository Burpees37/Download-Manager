"""Swallowed errors end up in jmdm_data/error.log."""
from jmdm_app import errlog


def test_log_error_writes_traceback(tmp_path, monkeypatch):
    monkeypatch.setattr(errlog, "app_dir", lambda: str(tmp_path))
    try:
        raise ValueError("boom")
    except ValueError:
        errlog.log_error("test")
    text = (tmp_path / "jmdm_data" / "error.log").read_text()
    assert "ValueError: boom" in text and "test" in text


def test_log_is_kept_small(tmp_path, monkeypatch):
    monkeypatch.setattr(errlog, "app_dir", lambda: str(tmp_path))
    monkeypatch.setattr(errlog, "MAX", 1000)
    for i in range(100):
        try:
            raise RuntimeError(f"n{i}")
        except RuntimeError:
            errlog.log_error("loop")
    assert (tmp_path / "jmdm_data" / "error.log").stat().st_size < 3000
