"""The generated room logic: readable settings, the same engine everywhere, and it does what its settings
say (run in the Lua bench when an interpreter is there)."""
import pytest

from qsys_mcp import designs, luatest, roomlogic

CFG = {"name": "Salle Léman",
       "volumes": [{"name": "Salle", "block": "ROOM_VOL"}, {"name": "PC", "block": "PC_VOL", "min": -30, "max": 6}],
       "mic_mute": {"blocks": ["MIC_MUTE", "MIC2_MUTE"], "hid": "USB_HID"},
       "sources": {"block": "SRC", "control": "select", "choices": [{"label": "PC", "value": 1}, {"label": "HDMI", "value": 2}]},
       "modes": [{"name": "Off", "label": "Éteint", "mic_mute": True, "volumes_muted": True,
                  "set": [{"block": "DISPLAY", "control": "power", "value": False}], "snapshot": {"controller": "MODES", "number": 1}},
                 {"name": "Meeting", "label": "Réunion", "mic_mute": False, "volumes_muted": False, "source": 1},
                 {"name": "Presentation", "label": "Présentation", "volumes_muted": False, "source": 2}],
       "idle_mode": "Off"}

try:
    luatest.find_lua()
    HAVE_LUA = True
except FileNotFoundError:
    HAVE_LUA = False


def test_settings_are_the_only_generated_part():
    code = roomlogic.lua(CFG)
    head, engine = code.split("-- 2. OUTILS")
    assert 'name = "Salle Léman"' in head and 'controller = "MODES", number = 1' in head
    assert engine == roomlogic.lua({**CFG, "name": "Autre"}).split("-- 2. OUTILS")[1]


def test_controls_and_blocks_used():
    names = [c["name"] for c in roomlogic.controls(CFG)]
    assert names[:5] == ["Mode", "Status", "Mode_Off", "Mode_Meeting", "Mode_Presentation"]
    assert {"Volume_Salle", "VolumeUp_PC", "Mute_PC", "MicMute", "Source", "Source_2"} <= set(names)
    used = roomlogic.blocks_used(CFG)
    assert used["MODES"] == {"load_1"} and used["USB_HID"] >= {"spk_phone_mute"} and used["SRC"] == {"select"}


def test_validation():
    bad = {"modes": [{"name": "A"}, {"name": "A", "source": 3}], "idle_mode": "Z",
           "volumes": [{"name": "V", "block": "G", "min": 0, "max": -10}], "sources": {"block": "S", "choices": [{"label": "x", "value": 1}]}}
    problems = roomlogic.validate(bad)
    assert any("unique name" in p for p in problems) and any("idle_mode" in p for p in problems)
    assert any("min must be below max" in p for p in problems) and any("source 3" in p for p in problems)


def test_spec_room_logic_expands_and_opens_blocks_to_scripts():
    spec = {"components": [{"name": n, "class": "gain", "script_access": a} for n, a in
                           (("ROOM_VOL", "None"), ("PC_VOL", "External"), ("MIC_MUTE", "All"), ("MIC2_MUTE", "None"),
                            ("SRC", "None"), ("DISPLAY", "None"), ("USB_HID", "None"))]
                          + [{"name": "LOGIC", "room_logic": CFG, "x": 10, "y": 20}],
            "snapshot_banks": [{"name": "Modes", "count": 3, "controls": [], "controller": {"name": "MODES"}}]}
    prepared, problems = designs.validate(spec)
    assert problems == []
    comps = {c["name"]: c for c in prepared["components"]}
    assert comps["LOGIC"]["class"] == "device_controller_script" and comps["LOGIC"]["x"] == 10
    assert "local REGLAGES" in comps["LOGIC"]["text_controller"]["lua"]
    assert [comps[n]["script_access"] for n in ("ROOM_VOL", "PC_VOL", "MIC_MUTE")] == ["Script", "All", "All"]
    assert prepared["snapshot_banks"][0]["controller"]["script_access"] == "Script"


def test_spec_room_logic_names_missing_blocks():
    _, problems = designs.validate({"components": [{"name": "LOGIC", "room_logic": CFG}]})
    assert any("room_logic uses ROOM_VOL, which is not a component" in p for p in problems)


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_the_logic_does_what_its_settings_say():
    c = roomlogic.component(CFG)
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], roomlogic.self_test(CFG))
    assert r["ok"], r
    assert r["checks"] >= 20


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_teams_mute_follows_the_room_and_back():
    c = roomlogic.component(CFG)
    steps = [{"set": {"control": "Mode_Meeting", "value": 1}},
             {"set": {"component": "USB_HID", "control": "spk_led_off_hook", "value": True}},
             {"set": {"component": "USB_HID", "control": "spk_led_mute", "value": True}},   # muted in Teams
             {"expect": {"component": "MIC_MUTE", "control": "mute", "value": True}},
             {"expect": {"component": "MIC2_MUTE", "control": "mute", "value": True}},
             {"expect": {"control": "MicMute", "value": True}},
             {"set": {"control": "MicMute", "value": 0}},                                     # unmuted on the panel
             {"expect": {"component": "USB_HID", "control": "spk_phone_mute", "value": True}},  # presses Teams' mute
             {"advance": 0.3},
             {"expect": {"component": "USB_HID", "control": "spk_phone_mute", "value": False}}]
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], steps)
    assert r["ok"], r


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_a_call_wakes_the_room_and_teams_mute_is_not_pressed_forever():
    cfg = {**CFG, "mic_mute": {**CFG["mic_mute"], "wake_mode": "Meeting"}}
    c = roomlogic.component(cfg)
    steps = [{"expect": {"control": "Mode_Off", "value": True}},
             {"set": {"component": "USB_HID", "control": "spk_led_off_hook", "value": True}},   # call from the console
             {"expect": {"control": "Mode_Meeting", "value": True}},
             {"expect": {"component": "MIC_MUTE", "control": "mute", "value": False}},
             {"set": {"control": "MicMute", "value": 1}},              # muted in the room; Teams never follows
             {"advance": 1.6}, {"advance": 1.6}, {"advance": 1.6}, {"advance": 1.6},
             {"expect": {"component": "USB_HID", "control": "spk_phone_mute", "value": False}}]
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], steps)
    assert r["ok"], r
    lua = c["text_controller"]["lua"]
    assert "hidTries >= 2" in lua
