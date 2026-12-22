import os
from pathlib import Path

import pytest

from qsys_mcp import app, headless


def fake_installs(monkeypatch, versions):
    found = [headless.Install(Path(f"C:/QSC/Q-SYS Designer {v}"), v) for v in versions]
    monkeypatch.setattr(headless, "installs", lambda: sorted(found, key=lambda i: headless._vkey(i.version), reverse=True))
    monkeypatch.delenv("QSYS_DESIGNER_DIR", raising=False)


def test_pick_newest_explicit_and_by_file(monkeypatch, tmp_path):
    fake_installs(monkeypatch, ["9.13.1.0", "10.3.0.0", "9.12.0.0"])
    assert headless.pick().version == "10.3.0.0"
    assert headless.pick("9.13").version == "9.13.1.0"
    f = tmp_path / "old.qsys"
    f.write_bytes(b"\x00\x01Q-Sys Designer, Version=9.12.0.0, Culture=neutral")
    assert headless.file_designer_version(f) == "9.12.0.0"
    assert headless.pick(for_file=f).version == "9.12.0.0"
    with pytest.raises(headless.HelperError, match="not installed"):
        headless.pick("8.4")


def test_pick_with_nothing_installed(monkeypatch):
    fake_installs(monkeypatch, [])
    with pytest.raises(headless.HelperError, match="No Q-SYS Designer"):
        headless.pick()


def test_positions_cache_roundtrip(monkeypatch, tmp_path):
    monkeypatch.setenv("QSYS_MCP_CACHE", str(tmp_path))
    inst = headless.Install(tmp_path, "9.13.1.0")
    e = {"class": "gain", "control": "gain", "min": -100.0, "max": 20.0, "value": -6.0, "position": 0.7833}
    headless.save_positions(inst, [e])
    headless.save_positions(inst, [dict(e, position=0.78333)])   # same key: replaced, not duplicated
    assert headless.load_positions(inst) == [dict(e, position=0.78333)]


class FakeWindow:
    def __init__(self, title, pid):
        self.title, self.pid, self.closed = title, pid, False

    def window_text(self):
        return self.title

    def process_id(self):
        return self.pid

    def close(self):
        self.closed = True


def test_title_and_choice_helpers():
    assert app._title_unsaved("Room* - Q-SYS Designer [10.3.0]")
    assert not app._title_unsaved("Room - Q-SYS Designer [9.13.1]")
    assert app._norm("_Don't Save") == app._norm("Don\u2019t save") == "don't save"
    assert app._norm("&No") == "no"
    notice = {"title": "MessageBox", "text": ["Design License Requirements Have Changed", "OK"], "buttons": ["OK"]}
    assert app.Designer.is_license_notice(notice)
    assert not app.Designer.is_license_notice({**notice, "buttons": ["OK", "Cancel"]})


@pytest.fixture
def launched(monkeypatch, tmp_path):
    monkeypatch.setattr(app, "LAUNCHED_FILE", str(tmp_path / "launched.json"))


def mine(*pids):
    d = app.Designer()
    d._launched = set(pids)
    return d


def test_close_refuses_on_unsaved_and_closes_nothing(monkeypatch, launched):
    wins = [FakeWindow("Saved - Q-SYS Designer [9.13.1]", 1), FakeWindow("Edited* - Q-SYS Designer [9.13.1]", 2)]
    monkeypatch.setattr(app, "_designer_windows", lambda: wins)
    with pytest.raises(app.AppError, match="Edited"):
        mine(1, 2).close_designs()
    assert not any(w.closed for w in wins)


def test_close_only_what_the_tools_opened(monkeypatch, launched):
    """Noa lost unsaved work: a tool closed the Designer being worked in. Never again, even with discard."""
    wins = [FakeWindow("Ours - Q-SYS Designer [9.13.1]", 1), FakeWindow("His work* - Q-SYS Designer [10.5.0]", 2)]
    monkeypatch.setattr(app, "_designer_windows", lambda: wins)
    monkeypatch.setattr(app.Designer, "_close_instance", lambda self, w, discard: (w.close(), w.title)[1])
    d = mine(1)
    assert d.close_designs(discard_changes=True) == ["Ours - Q-SYS Designer [9.13.1]"]
    assert not wins[1].closed and d._launched == set()


def test_close_all_when_asked(monkeypatch, launched):
    wins = [FakeWindow("A - Q-SYS Designer [9.13.1]", 1), FakeWindow("B - Q-SYS Designer [10.3.0]", 2)]
    monkeypatch.setattr(app, "_designer_windows", lambda: wins)
    monkeypatch.setattr(app.Designer, "_close_instance", lambda self, w, discard: (w.close(), w.title)[1])
    assert mine().close_designs(include_others=True) == [w.title for w in wins]
    assert all(w.closed for w in wins)


def test_launched_pids_survive_a_restart(monkeypatch, launched):
    monkeypatch.setattr(app, "_designer_windows", lambda: [FakeWindow("A - Q-SYS Designer [9.13.1]", 7)])
    app.Designer()._remember(7)
    assert app.Designer()._launched == {7}


def test_another_live_session_keeps_its_designers(monkeypatch, launched):
    """Two Claude sessions each run a server: one must never close a Designer the other launched."""
    wins = [FakeWindow("Mine - Q-SYS Designer [10.5.0]", 7), FakeWindow("EPFL - Q-SYS Designer [10.5.0]", 8)]
    monkeypatch.setattr(app, "_designer_windows", lambda: wins)
    monkeypatch.setattr(app, "_process_alive", lambda pid: pid == 4242)       # the other server is running
    app._save_launched({8: 4242, 9: 1111})                                      # 9: its server has stopped
    d = app.Designer()
    assert d._launched == {9}
    d._remember(7)
    assert app._load_launched() == {7: os.getpid(), 8: 4242}                    # its entry kept, 9 gone with its window
    assert app.Designer()._launched == {7}


def test_open_rejects_missing_file(tmp_path):
    with pytest.raises(app.AppError, match="No .qsys file"):
        app.Designer().open_design(str(tmp_path / "missing.qsys"))


def test_scenario_rejects_steps_without_one_action():
    import asyncio
    import pytest
    from qsys_mcp import runtime
    with pytest.raises(ValueError) as e:
        asyncio.run(runtime.run_scenario(None, None, "x.qsys", [{"set": {}, "wait": 1}, {"label": "nothing"}]))
    assert "steps[0]" in str(e.value) and "steps[1]" in str(e.value)


def test_scenario_value_comparison():
    from qsys_mcp.runtime import _close_enough
    assert _close_enough(1.0, True, 1e-3) and not _close_enough(0.0, True, 1e-3)
    assert _close_enough(-6.0004, -6, 1e-3) and not _close_enough(-5.9, -6, 1e-3)
    assert _close_enough("Manual", "Manual", 0) and not _close_enough(None, 0, 1)


def test_edit_validates_ops(tmp_path):
    import pytest
    from qsys_mcp import designs
    f = tmp_path / "x.qsys"
    f.write_bytes(b"")
    with pytest.raises(designs.SpecError) as e:
        designs.edit(str(f), [{"op": "explode"}, {"op": "add_component", "component": {"name": "bad name"}},
                              {"op": "set_lua", "component": "TC", "lua": "if then"}])
    text = str(e.value)
    assert "ops[0]: op must be one of" in text and "ops[1]: the new component needs a valid name" in text
    assert "ops[2]: Lua syntax error" in text


def test_edit_validates_remove_ops(tmp_path):
    import pytest
    from qsys_mcp import designs
    f = tmp_path / "x.qsys"
    f.write_bytes(b"")
    with pytest.raises(designs.SpecError) as e:
        designs.edit(str(f), [{"op": "remove_inventory"}, {"op": "remove_snapshot_bank", "name": ""}])
    text = str(e.value)
    assert "ops[0]: remove_inventory needs `item`" in text and "ops[1]: remove_snapshot_bank needs `name`" in text


def test_never_falls_back_to_the_users_window(monkeypatch, launched):
    """If the design the tools opened is closed under them, they stop instead of acting on another Designer."""
    class Gone(FakeWindow):
        handle = 0
    users = FakeWindow("EPFL - Q-SYS Designer [10.5.0]", 2)
    monkeypatch.setattr(app, "_designer_windows", lambda: [users])
    monkeypatch.setattr(app.ctypes, "windll", type("W", (), {"user32": type("U", (), {"IsWindow": staticmethod(lambda h: False)})}), raising=False)
    d = mine(1)
    d._win, d._mine_pid = Gone("Ours - Q-SYS Designer [10.5.0]", 1), 1
    with pytest.raises(app.AppError, match="closed by someone else"):
        d.window()
    assert d.window() is users          # once reported, a later explicit call may look at what is open


def test_menu_waits_until_designer_fills_it(monkeypatch):
    """Seen in Designer 10.5: 'Emulate' not found just after the design opened; there a second later."""
    calls = []
    def menu(self, path):
        calls.append(path)
        if len(calls) < 3:
            raise app.AppError(f"Menu item 'Emulate' not found in {path!r}")
    monkeypatch.setattr(app.Designer, "menu", menu)
    monkeypatch.setattr(app.time, "sleep", lambda s: None)
    app.Designer().menu_when_ready("File->Emulate")
    assert calls == ["File->Emulate"] * 3


def test_a_reused_pid_is_not_taken_for_a_launched_designer(monkeypatch, launched):
    """Windows gives a dead Designer's pid to another program: never close that program's window."""
    starts = {7: 100, 8: 200, os.getpid(): 1}
    monkeypatch.setattr(app, "_start_time", lambda pid: starts.get(pid))
    app._save_launched({7: os.getpid(), 8: os.getpid()})
    starts[8] = 999                                                       # pid 8 is now another process
    assert app._load_launched() == {7: os.getpid()}


def test_close_only_the_given_window(monkeypatch, launched):
    wins = [FakeWindow("Check - Q-SYS Designer [10.5.0]", 1), FakeWindow("Opened earlier - Q-SYS Designer [10.5.0]", 2)]
    monkeypatch.setattr(app, "_designer_windows", lambda: wins)
    monkeypatch.setattr(app.Designer, "_close_instance", lambda self, w, discard: (w.close(), w.title)[1])
    assert mine(1, 2).close_designs(True, pids=[1]) == [wins[0].title] and not wins[1].closed
