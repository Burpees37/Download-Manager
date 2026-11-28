"""A copy of the app moved to another PC starts fresh."""
import json

from jmdm_app import manager


def make(tmp_path, monkeypatch, pc):
    monkeypatch.setattr(manager, "machine_id", lambda: pc)
    m = manager.Manager(data_dir=str(tmp_path))
    m.shutdown()
    return m


def seed(tmp_path, download_dir):
    (tmp_path / "settings.json").write_text(json.dumps({"download_dir": download_dir,
                                                        "connections": 5}))
    (tmp_path / "downloads.json").write_text("[]")


def test_same_pc_keeps_everything(tmp_path, monkeypatch):
    seed(tmp_path, str(tmp_path))
    assert make(tmp_path, monkeypatch, "A").settings["connections"] == 5   # first run: stamped
    m = make(tmp_path, monkeypatch, "A")
    assert m.settings["connections"] == 5 and not m.notice


def test_other_pc_starts_fresh_and_keeps_a_copy(tmp_path, monkeypatch):
    seed(tmp_path, str(tmp_path))
    make(tmp_path, monkeypatch, "A")
    m = make(tmp_path, monkeypatch, "B")
    assert m.settings["connections"] != 5 and "another PC" in m.notice
    aside = tmp_path / manager.Manager.MOVED_ASIDE
    assert json.loads((aside / "settings.json").read_text())["connections"] == 5
    assert (tmp_path / "machine.txt").read_text() == "B"


def test_unstamped_copy_with_missing_drive_starts_fresh(tmp_path, monkeypatch):
    monkeypatch.setattr(manager, "folder_reachable", lambda f: not str(f).startswith("Q:"))
    seed(tmp_path, "Q:\\Downloads")             # older version, no stamp, drive gone
    m = make(tmp_path, monkeypatch, "B")
    assert m.settings["connections"] != 5 and "another PC" in m.notice


def test_missing_drive_falls_back(tmp_path, monkeypatch):
    monkeypatch.setattr(manager, "folder_reachable", lambda f: not str(f).startswith("Q:"))
    (tmp_path / "machine.txt").write_text("A")
    seed(tmp_path, "Q:\\Downloads")
    m = make(tmp_path, monkeypatch, "A")
    assert m.settings["download_dir"] == manager.default_download_dir()
    assert m.settings["connections"] == 5
