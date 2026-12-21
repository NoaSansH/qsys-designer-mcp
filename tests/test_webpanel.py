"""The HTML5 room panel: built from the room logic, drives only its controls, and its script parses."""

import json
import re
import shutil
import subprocess

import pytest

from qsys_mcp import roombrief, roomlogic, webpanel
from test_roomlogic import CFG


def _room(page):
    return json.loads(re.search(r'<script type="application/json" id="room">(.*?)</script>', page, re.S).group(1))


@pytest.mark.parametrize("theme", list(webpanel.THEMES))
def test_page_holds_the_room_and_only_its_controls(theme):
    page = webpanel.build(CFG, "LOGIC", theme, core="10.0.0.5")
    room = _room(page)
    assert room["component"] == "LOGIC" and room["core"] == "10.0.0.5" and room["name"] == "Salle Léman"
    logic = {c["name"] for c in roomlogic.controls(CFG)}
    assert set(webpanel.controls(CFG)) <= logic
    assert [m["control"] for m in room["modes"]] == ["Mode_Off", "Mode_Meeting", "Mode_Presentation"]
    assert room["modes"][0]["idle"] and room["mic"]
    assert "http://" not in page.replace("http://www.w3.org", "") and "https://" not in page   # nothing from the internet
    assert "/qrc-public-api/v0" in page


def test_every_brief_makes_a_page():
    for brief in ({"type": "meeting"}, {"type": "divisible"}, {"type": "auditorium", "mics": []}):
        cfg = next(c for c in roombrief.build(brief)["spec"]["components"] if "room_logic" in c)["room_logic"]
        room = _room(webpanel.build(cfg))
        assert room["modes"] and room["mic"] == (brief["type"] == "meeting")


def test_closing_tags_in_names_stay_inside_the_json():
    cfg = {**CFG, "name": "Salle </script><b>x"}
    page = webpanel.build(cfg)
    assert _room(page)["name"] == "Salle </script><b>x"


def test_unknown_theme():
    with pytest.raises(ValueError):
        webpanel.build(CFG, theme="rose")


@pytest.mark.skipif(not shutil.which("node"), reason="no node to parse the script")
def test_script_parses(tmp_path):
    page = webpanel.build(CFG)
    js = re.findall(r"<script>(.*?)</script>", page, re.S)[-1]
    f = tmp_path / "page.js"
    f.write_text(js, encoding="utf-8")
    r = subprocess.run(["node", "--check", str(f)], capture_output=True, text=True)
    assert r.returncode == 0, r.stderr
