"""The room panel: bound to the room logic only, clean under its own lint in every theme and format;
and the lint finds what it should."""
import itertools

import pytest

from qsys_mcp import panel, roomlogic
from test_roomlogic import CFG

MORE_VOLUMES = {**CFG, "volumes": CFG["volumes"] + [{"name": f"Zone {i}", "block": f"Z{i}"} for i in range(3)]}
NO_SOURCES = {k: v for k, v in CFG.items() if k != "sources"}


@pytest.mark.parametrize("theme,fmt", list(itertools.product(panel.THEMES, panel.FORMATS)))
@pytest.mark.parametrize("cfg", [CFG, MORE_VOLUMES, NO_SOURCES], ids=["base", "5 volumes", "no sources"])
def test_every_theme_and_format_passes_its_own_lint(cfg, theme, fmt):
    uci = panel.build(cfg, theme=theme, fmt=fmt)
    assert panel.lint(uci) == []


def test_binds_only_to_the_logic_controls():
    uci = panel.build(MORE_VOLUMES)
    names = {c["name"] for c in roomlogic.controls(MORE_VOLUMES)}
    used = [(e["component"], e["control"]) for p in uci["pages"] for e in p["elements"] if e.get("type") == "control"]
    assert used and all(c == "ROOM_CONTROL" and ctl in names for c, ctl in used)
    assert [p["name"] for p in uci["pages"]] == ["Accueil", "Audio"]
    assert {"Mode_Off", "MicMute", "Source_2", "Volume_Salle", "Mute_Zone_2"} <= {ctl for _, ctl in used}


def test_lint_finds_problems():
    uci = {"name": "U", "width": 1280, "height": 800, "pages": [{"name": "P", "color": "#FF000000", "elements": [
        {"type": "control", "component": "A", "control": "a", "x": 0, "y": 0, "w": 100, "h": 100},
        {"type": "control", "component": "A", "control": "b", "x": 50, "y": 50, "w": 30, "h": 30, "style": "Button"},
        {"type": "control", "component": "A", "control": "c", "x": 1250, "y": 0, "w": 100, "h": 100,
         "text_color": "#FFFFFFFF", "color": "#FFEEEEEE", "style": "Button"},
        {"type": "text", "text": "dim", "x": 200, "y": 0, "w": 100, "h": 20, "color": "#FF222222"}]}]}
    what = " | ".join(f["what"] for f in panel.lint(uci))
    for bit in ("a and b overlap", "b: 30x30 px, small for a finger", "c goes off the screen",
                "c: label hard to read on the button on", "text 'dim' hard to read"):
        assert bit in what


def test_contrast():
    assert panel.contrast("#FFFFFFFF", "#FF000000") == 21.0
    assert panel.contrast("#FFFFFFFF", "#FFFFFFFF") == 1.0
    assert panel.contrast("nope", "#FF000000") is None


def test_spec_room_panel_becomes_the_panel_of_its_logic():
    from qsys_mcp import designs
    spec = {"components": [{"name": n, "class": "gain"} for n in
                           ("ROOM_VOL", "PC_VOL", "MIC_MUTE", "MIC2_MUTE", "SRC", "DISPLAY", "USB_HID")]
                          + [{"name": "LOGIC", "room_logic": CFG}],
            "snapshot_banks": [{"name": "Modes", "count": 3, "controls": [], "controller": {"name": "MODES"}}],
            "ucis": [{"name": "Salle", "room_panel": {"theme": "clair", "format": "1024x600"}}]}
    prepared, problems = designs.validate(spec)
    assert problems == []
    uci = prepared["ucis"][0]
    assert uci["name"] == "Salle" and (uci["width"], uci["height"]) == (1024, 600)
    controls = {e["control"] for p in uci["pages"] for e in p["elements"] if e["type"] == "control"}
    assert {e["component"] for p in uci["pages"] for e in p["elements"] if e["type"] == "control"} == {"LOGIC"}
    assert "MicMute" in controls


def test_spec_room_panel_needs_a_logic():
    from qsys_mcp import designs
    _, problems = designs.validate({"ucis": [{"name": "X", "room_panel": {"logic": "NOPE"}}]})
    assert any("room_panel.logic" in p for p in problems)
