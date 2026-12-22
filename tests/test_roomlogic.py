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


ROOMS3 = {"name": "Salles 1-3",
          "volumes": [{"name": r, "block": f"VOL_{i}"} for i, r in enumerate(("Salle 1", "Salle 2", "Salle 3"), 1)],
          "partitions": {"block": "ROUTE", "rooms": ["Salle 1", "Salle 2", "Salle 3"], "link_volumes": True,
                         "walls": [{"name": "Mur 1-2", "sensor": {"block": "GPIO", "control": "input_1"}}, {"name": "Mur 2-3"}]},
          "switches": [{"name": "Appel", "block": "PAGE", "control": "mute", "on": False, "off": True, "momentary": True}],
          "devices": [{"name": "Écran", "driver": "samsung_mdc", "host": "10.0.0.20", "inputs": {"On": 33}},
                      {"name": "Projecteur", "driver": "pjlink", "host": "10.0.0.21", "inputs": {"On": "31"}},
                      {"name": "Caméra", "driver": "visca", "host": "10.0.0.22", "inputs": {"On": 2}}],
          "modes": [{"name": "Off", "volumes_muted": True, "walls": [False, False]},
                    {"name": "On", "volumes_muted": False},
                    {"name": "All", "volumes_muted": False, "walls": [True, True]}],
          "idle_mode": "Off"}


def test_walls_route_each_room_to_its_group_leader():
    part = roomlogic.settings(ROOMS3)["partitions"]
    r = roomlogic.wall_routing(part, [False, True])          # rooms 2 and 3 joined: 3 hears room 2's source
    assert r["ROUTE.input_2_output_3_mute"] is False and r["ROUTE.input_3_output_3_mute"] is True
    assert r["ROUTE.input_1_output_1_mute"] is False and r["ROUTE.input_1_output_2_mute"] is True
    states, idle = roomlogic.mode_states(ROOMS3)
    assert states["mode All"]["ROUTE.input_1_output_3_mute"] is False and idle == ["mode Off"]
    assert {"Wall_Mur_1_2", "Switch_Appel", "Dev_Ecran_Power", "Dev_Projecteur_Status"} <= {c["name"] for c in roomlogic.controls(ROOMS3)}
    assert roomlogic.blocks_used(ROOMS3)["GPIO"] == {"input_1"}


def test_bad_partitions_and_devices_are_named():
    bad = {**ROOMS3, "partitions": {**ROOMS3["partitions"], "walls": [{"name": "Mur"}]},
           "devices": [{"name": "X", "driver": "telnet", "host": "1.2.3.4", "on_in": ["Nope"]}]}
    p = roomlogic.validate(bad)
    assert any("3 rooms in a row have 2 walls" in x for x in p) and any("driver must be one of" in x for x in p)
    assert any("'Nope' is not one of the modes" in x for x in p)


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_walls_switches_and_devices_in_the_bench():
    c = roomlogic.component(ROOMS3)
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], roomlogic.self_test(ROOMS3))
    assert r["ok"], r
    steps = [{"set": {"control": "Mode_On", "value": 1}},
             {"expect": {"connected": True, "to": "10.0.0.20:1515"}},
             {"socket": {"to": "10.0.0.21:4352", "data": "PJLINK 0\r"}},                          # projector greets
             {"advance": 0.5},                                                                   # one command at a time
             {"expect": {"sent": "%1POWR 1\r%1INPT 31\r", "to": "10.0.0.21:4352"}},
             {"advance": 8.5},                                                                   # warmed up: input again
             {"expect": {"sent": "%1INPT 31\r", "to": "10.0.0.21:4352"}},
             {"socket": {"to": "10.0.0.21:4352", "data": "%1POWR=0\r"}},                          # it says it is off
             {"expect": {"control": "Dev_Projecteur_Power", "value": False}},
             {"set": {"component": "GPIO", "control": "input_1", "value": True}},                 # sensor: wall 1-2 open
             {"expect": {"control": "Wall_Mur_1_2", "value": True}},
             {"expect": {"component": "ROUTE", "control": "input_1_output_2_mute", "value": False}},
             {"set": {"control": "Volume_Salle_2", "value": -12}},                                # joined rooms follow
             {"expect": {"component": "VOL_1", "control": "gain", "value": -12}},
             {"expect": {"component": "VOL_3", "control": "gain", "value": -20}},                # room 3 stays apart
             {"set": {"control": "Switch_Appel", "value": 1}},
             {"expect": {"component": "PAGE", "control": "mute", "value": False}},
             {"set": {"control": "Switch_Appel", "value": 0}},
             {"expect": {"component": "PAGE", "control": "mute", "value": True}}]
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], steps)
    assert r["ok"], r


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_pressing_the_active_mode_puts_its_walls_back():
    c = roomlogic.component(ROOMS3)
    steps = [{"set": {"control": "Mode_All", "value": 1}},
             {"set": {"control": "Wall_Mur_2_3", "value": 0}},                                     # wall closed by hand
             {"expect": {"component": "ROUTE", "control": "input_2_output_3_mute", "value": True}},
             {"set": {"control": "Mode_All", "value": 1}},                                         # pressed again
             {"expect": {"control": "Wall_Mur_2_3", "value": True}},
             {"expect": {"control": "Wall_Mur_1_2", "value": False}},                              # its sensor says closed
             {"expect": {"component": "ROUTE", "control": "input_2_output_3_mute", "value": False}},
             {"set": {"component": "GPIO", "control": "input_1", "value": True}},                  # the wall really opens
             {"expect": {"component": "ROUTE", "control": "input_1_output_3_mute", "value": False}},
             {"expect": {"control": "Mode_All", "value": True}}]
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], steps)
    assert r["ok"], r


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_binary_device_commands(tmp_path):
    """Samsung MDC and VISCA frames, byte for byte (checksum, preset number)."""
    import subprocess
    engine = roomlogic.ENGINE
    drivers = engine[engine.index("local function mdc"):engine.index("local function devFlush")]
    code = drivers + """
print(hex(DRIVERS.samsung_mdc.power({id = 1}, true)), hex(DRIVERS.samsung_mdc.input({id = 1}, 0x21)),
      hex(DRIVERS.visca.input({}, 2)), hex(DRIVERS.visca.power({}, false)),
      DRIVERS.sony_bravia.input({}, 2), DRIVERS.samsung_mdc.parse({}, string.char(0xAA, 0xFF, 1, 3, 0x41, 0x11, 1, 0x57)))
"""
    f = tmp_path / "drivers.lua"
    f.write_text(code, encoding="utf-8")
    out = subprocess.run([luatest.find_lua(), str(f)], capture_output=True, text=True, check=True).stdout.split()
    assert out[:4] == ["aa1101010114", "aa1401012137", "8101043f0202ff", "81010400 03ff".replace(" ", "")]
    assert out[4] == "*SCINPT0000000100000002" and out[5] == "true"


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_the_camera_follows_who_speaks():
    from qsys_mcp import roombrief
    logic = next(c for c in roombrief.build({"type": "training", "camera": {"host": "10.0.0.60"}})["spec"]["components"]
                 if "room_logic" in c)["room_logic"]
    c = roomlogic.component(logic)
    cam = "10.0.0.60:5678"
    steps = [{"set": {"control": "Mode_Meeting", "value": 1}}, {"advance": 0.1},
             {"expect": {"connected": True, "to": cam}},
             {"set": {"component": "AMX", "control": "channel_3_open", "value": True}},
             {"advance": 1.0}, {"set": {"component": "AMX", "control": "channel_3_open", "value": False}},   # a cough
             {"set": {"component": "AMX", "control": "channel_2_open", "value": True}},
             {"advance": 1.6},
             {"expect": {"control": "CameraFollow", "value": True}},
             {"set": {"component": "AMX", "control": "channel_2_open", "value": False}},
             {"advance": 5.1}]
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], steps)
    assert r["ok"], r
    import re
    presets = re.findall(r"\\1\\4\?\\2\\(\d+)", r["sent"][cam])               # VISCA preset recalls, in order
    assert presets == ["0", "2", "0"], r["sent"][cam]     # wide (boot and Meeting, sent once), mic 2 (not the cough on 3), wide again


def test_lua_strings_keep_every_control_character():
    assert roomlogic._lua("a\r\nb\t\x01\"\\") == '"a\\r\\nb\\t\\001\\"\\\\"'
    with pytest.raises(ValueError):
        roomlogic._lua(float("nan"))


def test_screen_inputs_must_be_numbers():
    bad = {**ROOMS3, "devices": [{"name": "Écran", "driver": "samsung_mdc", "host": "10.0.0.20", "inputs": {"On": "HDMI1"}}]}
    assert any("must be a number" in p for p in roomlogic.validate(bad))


DEV = {"name": "Dev", "volumes": [{"name": "Salle", "block": "VOL"}],
       "mic_mute": {"blocks": ["MIC"]},
       "devices": [{"name": "TV", "driver": "sony_bravia", "host": "10.0.0.30", "inputs": {"On": 1}},
                   {"name": "Proj", "driver": "pjlink", "host": "10.0.0.31", "password": "x", "inputs": {"On": 31}},
                   {"name": "Sel", "driver": "extron_sis", "host": "10.0.0.32", "password": "bad", "inputs": {"On": 2}}],
       "modes": [{"name": "Off", "volumes_muted": True}, {"name": "On", "volumes_muted": False, "mic_mute": False},
                 {"name": "Odd", "mic_mute": False, "volumes_muted": False}],
       "idle_mode": "Odd"}


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_devices_acks_passwords_and_queue():
    c = roomlogic.component(DEV)
    tv, pj, sel = "10.0.0.30:20060", "10.0.0.31:4352", "10.0.0.32:23"
    steps = [{"set": {"control": "Mode_On", "value": 1}}, {"advance": 1},
             {"socket": {"to": tv, "data": "*SAPOWR0000000000000000\n"}},                 # "done" for the power command
             {"expect": {"control": "Dev_TV_Power", "value": True}},                      # not read as "off"
             {"socket": {"to": tv, "data": "*SNPOWR0000000000000000\n"}},                 # the TV says it went off
             {"expect": {"control": "Dev_TV_Power", "value": False}},
             {"socket": {"to": pj, "data": "PJLINK 1 498e4a67\r"}}, {"advance": 1},
             {"expect": {"sent": "%1POWR 1\r", "to": pj}},                                # bench has no md5: digest empty
             {"socket": {"to": pj, "data": "PJLINK ERRA\r"}},
             {"expect": {"control": "Dev_Proj_Status", "string": "Proj : mot de passe refusé"}},
             {"socket": {"to": sel, "data": "Password:"}},
             {"expect": {"sent": "bad\r", "to": sel}},
             {"socket": {"to": sel, "data": "Password:"}},                                # asked again: wrong
             {"expect": {"control": "Dev_Sel_Status", "string": "Sel : mot de passe refusé"}},
             {"advance": 10},
             {"expect": {"sent": "", "to": sel}}]                                         # never tries it again
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], steps)
    assert r["ok"], r


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_the_off_mode_mutes_everything_whatever_it_says():
    c = roomlogic.component(DEV)
    steps = [{"set": {"control": "Mode_On", "value": 1}},
             {"expect": {"component": "MIC", "control": "mute", "value": False}},
             {"set": {"control": "Mode_Odd", "value": 1}},
             {"expect": {"component": "MIC", "control": "mute", "value": True}},
             {"expect": {"component": "VOL", "control": "mute", "value": True}}]
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], steps)
    assert r["ok"], r


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_opening_a_wall_joins_volumes_and_an_inverted_sensor_is_read_at_start():
    cfg = {**ROOMS3, "devices": [], "partitions": {**ROOMS3["partitions"], "walls": [
        {"name": "Mur 1-2", "sensor": {"block": "GPIO", "control": "input_1", "invert": True}}, {"name": "Mur 2-3"}]}}
    c = roomlogic.component(cfg)
    steps = [{"expect": {"control": "Wall_Mur_1_2", "value": True}},                       # input low = open
             {"set": {"component": "GPIO", "control": "input_1", "value": True}},
             {"expect": {"control": "Wall_Mur_1_2", "value": False}},
             {"set": {"control": "Mode_On", "value": 1}},
             {"set": {"control": "Volume_Salle_2", "value": -6}},
             {"set": {"control": "Mute_Salle_3", "value": 1}},
             {"set": {"control": "Wall_Mur_2_3", "value": 1}},                               # room 3 joins room 2
             {"expect": {"component": "VOL_3", "control": "gain", "value": -6}},
             {"expect": {"component": "VOL_3", "control": "mute", "value": False}}]
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], steps)
    assert r["ok"], r


@pytest.mark.skipif(not HAVE_LUA, reason="no Lua interpreter")
def test_camera_follow_off_cancels_and_the_speaker_on_screen_is_kept():
    from qsys_mcp import roombrief
    logic = next(c for c in roombrief.build({"type": "training", "camera": {"host": "10.0.0.60"}})["spec"]["components"]
                 if "room_logic" in c)["room_logic"]
    c = roomlogic.component(logic)
    cam = "10.0.0.60:5678"
    amx = lambda n, v: {"set": {"component": "AMX", "control": f"channel_{n}_open", "value": v}}
    steps = [{"set": {"control": "Mode_Meeting", "value": 1}}, {"advance": 0.5},
             amx(1, True), {"advance": 2},                       # mic 1 on screen
             amx(2, True), {"advance": 3},                       # mic 2 talks too: mic 1 still talks, stay
             amx(1, False), {"advance": 0.3},                    # mic 1 stops: mic 2 has talked long enough
             {"set": {"control": "CameraFollow", "value": 0}},   # follow off: wide, and nothing pending
             amx(2, False), amx(3, True), {"advance": 8}]
    r = luatest.run(c["text_controller"]["lua"], c["text_controller"]["controls"], steps)
    assert r["ok"], r
    import re
    assert re.findall(r"\\1\\4\?\\2\\(\d+)", r["sent"][cam]) == ["0", "1", "2", "0"], r["sent"][cam]
