# qsys-designer-mcp

An MCP server that lets Claude, or any other MCP client, build Q-SYS designs. You describe a system, and it writes a real `.qsys` file through Designer's own libraries, reads it back to check the wiring, runs it in Designer's emulator and tests the control logic live over QRC.

> **Unofficial.** This project is not made, endorsed or supported by QSC. "Q-SYS" is a trademark of QSC, LLC. Read [Licensing and QSC](#licensing-and-qsc) before using it.

![A boardroom design built by the server, opened in Designer 10.3](docs/images/boardroom-schematic.png)

## What it can do

- **Build designs headlessly.** A JSON spec in, a `.qsys` file out, in about a second, with no Designer window. It supports:
  - components by class name and their properties
  - Core and inventory I/O: Flex, Mic/Line, USB audio and HID, Software Dante, AES67
  - wires, by pin number or pin name
  - stored control values
  - Text Controllers with your Lua, custom controls and control pins
  - USB bridges of the Core and of I/O-USB Bridges (Speakerphone, soundcard, video), cameras and Design Properties
  - control pins on any block, and installed schematic plugins
  - signal names, on wires or instead of wires
  - notes and group boxes on the schematic
  - snapshot banks with their Snapshot Controllers, and their contents (`record_snapshots`)
  - multi-page schematics, and multi-page UCIs with their size, frames and headers
  - automatic layout along the signal flow, with zones and notes
  - Dante subscriptions of Software Dante receivers and the AES67 stream a receiver takes, so they're set in the design, not on site
- **Look things up.** `probe_components` tells you a component class's properties, pins and controls, and what I/O a Core offers. Claude doesn't have to guess names.
- **Export any design as a spec** (`export_design`), including one drawn by hand in Designer: build the spec again and you get the same design, positions, UCIs and snapshot contents included. Change the spec to rework the design.
- **Edit a saved design** operation by operation (`edit_design`): move, rewire, set a value or a plugin's IP, add or remove blocks, without rebuilding and without losing snapshot contents.
- **Read any design back,** including ones it didn't build: components, properties, stored values, pins, wires and UCIs, and what each snapshot sets (`read_snapshots`), straight from the file without emulation.
- **Check signal flow statically** over the real wiring, for example "mic 1 reaches the USB send", "the laptop never reaches the far end", "the echo canceller's reference carries the far end", or "no unconnected pins".
- **A whole room from a brief** (`room_from_brief`): meeting room (Teams/Zoom), divisible room (2 to 8 rooms, movable walls with or without sensors), auditorium, multi-zone sound with paging, or training room whose camera follows whoever speaks, from `{"type": "meeting", "name": "Salle Léman"}` up: audio from the verified templates, the room script and its panel, as a short spec to adapt and deliver.
- **Deliver a design proven to work** (`deliver_design`): build, then check, audit, bindings, panel lint, Designer's Check Design, emulation, stored values and a scenario per mode, in one call, with a verdict and what to fix.
- **A standard room script** (`make_room_logic`, or `room_logic` in a spec): modes, volumes, mic mute with Teams/Zoom sync, sources and an idle mode, in one Text Controller whose Lua has five commented sections; only the settings table changes from room to room, and it is tested in the Lua bench.
- **Drive the room's equipment from the room script**: displays and projectors (PJLink, Samsung MDC, Sony Bravia), Extron switchers, VISCA cameras or any TCP device, switched on and set to the right input by each mode, with their state on the panel; free buttons and movable walls too.
- **Assisted EQ** (`eq_session`, `eq_measure`, `eq_fit`, `eq_apply`, `eq_revert`, `eq_page`): a sweep from the PC into Q-SYS, a measurement mic walked over several positions, the positions averaged and outliers shown, then a correction in the zone's parametric EQ within safe limits (cuts first, boost ≤ 3 dB, narrow filters only for room modes); the EQ's previous values are kept for `eq_revert`. A page shows the positions and curves on a phone while walking a big room. No measurement mic? An iPhone works, from one page: `eq_phone` shows a QR code on the PC, then everything (positions, measuring, applying, undoing) is done on the phone; or `eq_play` plays the sweeps while any recorder records and `eq_import` reads the file; and the corrections stay gentle and within the band a phone's mic can be trusted for. Needs `pip install qsys-designer-mcp[measure]` (numpy, sounddevice, PyAV, cryptography, segno).
- **Check on site** (`site_check`): on the real Core, what emulation can't show: Flex outputs enabled, levels heard on every input and output while someone talks and plays (silent, ok, hot, clipping), and every mode pressed and read back.
- **Crestron bridge** (`crestron_plan`): the QscQsys modules and joins a Crestron program needs for a Q-SYS design (faders, mutes, modes, sources, walls), and the Script Access the blocks need.
- **HTML5 touch panels** (`make_room_web`): one offline page that drives the room script over QRWC, the Core's WebSocket API (Designer 10+), on any tablet, touch screen or phone; `?demo=1` shows it without a Core.
- **Good-looking touch panels** (`make_room_panel`, or `room_panel` in a spec): three themes, the usual touch screen sizes and portrait, bound only to the room script's controls, checked by `lint_uci` (overlaps, off-screen, finger size, text that doesn't fit, contrast) and drawn by `preview_panel`.
- **Generate the users' UCI** (`make_room_uci`): room modes, volume, mic mute, camera presets and privacy, page tabs and a logo, found in the design or named in `roles`.
- **Picture a design without Designer** (`preview_design`): a schematic page or a UCI page drawn from the file, to check a layout without opening anything.
- **Check a design against a control system's needs** (`check_contract`, or `check_simpl` straight from a SIMPL program), **document it** as an HTML page with every setting and what each snapshot sets (`document_design`), **compare two versions** (`compare_designs`) and **generate a test UCI** (`make_test_uci`).
- **Test Lua outside Designer** (`lua_test`): a Text Controller's script, or a plugin's code, runs against simulated controls, blocks, timers, TCP and UDP sockets (the device's replies are steps, what the script sends is checked), HTTP (simulated replies), JSON, System and notifications, in milliseconds. A plugin runs as Designer runs it: properties, controls and layout first (layout entries without a control are reported), then its runtime code.
- **Templates**: reusable spec fragments included with a prefix, parameters and an offset, and a library of ready-made ones (`list_templates`): conference room with a USB PC and a Dante mic that cancels echo itself, conference room with the AEC in the Core, speaker zone.
- **Read a Crestron SIMPL program** (`check_simpl`): the blocks and controls its Q-SYS modules use are taken from the `.smw` and its `.usp` files and checked against the design.
- **Audit a design** (`audit_design`): a mic reaching the speakers, a PC getting its own audio back, an AEC reference taken before the volume, the gain structure (clipping, headroom, levels lost in the noise at each output), unconnected blocks, limiter thresholds, blocks open to QRC, in the stored state and in every snapshot.
- **Check in Designer and test scenarios.** `designer_check` runs Designer's Check Design; `run_scenario` emulates and checks control state step by step (recall a snapshot, expect values).
- **Emulate and test.** It opens a test copy in Designer's emulator with every block visible to QRC, then reads and sets controls to test modes, mutes and script logic.
- **Work with a real Core, with confirmations.** `compare_with_core` checks which design a Core runs and every stored value against it (read only); `pull_core_snapshots` brings snapshots made on site (camera positions...) back into a copy of the design, putting the room back as it was; `send_to_core` runs File > Save to Core & Run and `load_from_core` File > Load from Core & Connect, each only with `confirm=True`. Logins and the choice of Core stay the user's.
- **Calibrate stored values.** It measures what the engine actually loads for each stored value and fixes the file if needed (more on why below).

It works with Designer **9.x** and **10.x**, and is tested with **9.13.2 LTS** and **10.5.0** (which runs on .NET 10). Several versions can be installed side by side: a file is read and edited with the version that saved it, and new designs use the newest install unless `designer_version` (or `QSYS_DESIGNER_DIR`) says otherwise. Files are read with the version that saved them. New builds use the newest install unless you pick one.

## Requirements

- Windows 10 or 11
- Q-SYS Designer 9.x or later, installed normally. 10.x brings its own .NET 8 runtime with it.
- Python 3.11 or later, or [uv](https://docs.astral.sh/uv/)
- For `lua_test`: a Lua 5.3 or 5.4 interpreter (`winget install DEVCOM.Lua`, or set `QSYS_LUA`)

## Install

The commands below use `uvx`, which comes with [uv](https://docs.astral.sh/uv/). If you don't have it, install it first (`winget install astral-sh.uv`) and restart your terminal or Claude app so it's on PATH. Without it, the client reports the server as failing with "Connection closed".

### Claude Code

```bash
claude mcp add qsys -- uvx --from git+https://github.com/NoaSansH/qsys-designer-mcp qsys-designer-mcp
```

### Claude Desktop

Add this to `claude_desktop_config.json` (Settings > Developer > Edit Config), then restart Claude Desktop:

```json
{
  "mcpServers": {
    "qsys": {
      "command": "uvx",
      "args": ["--from", "git+https://github.com/NoaSansH/qsys-designer-mcp", "qsys-designer-mcp"]
    }
  }
}
```

### Without uv

```bash
pip install git+https://github.com/NoaSansH/qsys-designer-mcp
```

Then point your client at the `qsys-designer-mcp` command that pip installs. Any MCP client that can start a stdio server works the same way: Cursor, VS Code and so on.

### Settings (environment variables, all optional)

| Variable | What it does |
|---|---|
| `QSYS_DESIGNER_DIR` | Use this Designer folder instead of picking one automatically |
| `QSYS_QRC_HOST`, `QSYS_QRC_PORT` | Where QRC is (default `127.0.0.1:1710`, i.e. Designer's emulator) |
| `QSYS_QRC_USER`, `QSYS_QRC_PASSWORD` | For a Core with access control turned on |
| `QSYS_MCP_TOOLSETS` | Only expose these tool sets, comma-separated: `design`, `designer`, `lua`, `live`, `core`, `measure` (default: all). Fewer tools help the model pick the right one, e.g. `design,live` to work on files and a running system only |
| `QSYS_MCP_CACHE` | Where the compiled helper, measured positions and test copies go (default `%LOCALAPPDATA%\qsys-designer-mcp`) |

## Using it

Ask for a system the way you'd brief a programmer. For example:

- "Design a boardroom for 12 people: two ceiling mics with echo cancelling, a Teams PC on USB, a laptop input, four ceiling speakers and a touch panel with Meeting, Presentation and Room Off. Save it as a new file and test it."
- "Read `C:\Jobs\Hall.qsys` and tell me whether the AEC references are wired correctly."
- "Add a lectern mic to this spec and rebuild it as v2."

Claude will usually:

1. Read `qsys://spec-format` and probe the classes it needs.
2. Write a spec and build it to a new file.
3. Read the file back and run `check_design` on it.
4. Emulate it and test the control logic over QRC.
5. Calibrate stored values if any are unconfirmed.

[`examples/boardroom.json`](examples/boardroom.json) is a complete spec: 30 blocks, 51 wires, a 41-element UCI and a Lua state machine. Its checks and runtime tests are next to it. The results from both Designer versions are in [`docs/example-results`](docs/example-results).

[`docs/showcase-prompt.md`](docs/showcase-prompt.md) is a much bigger brief: a divisible ballroom with about 220 components. Paste it into a new conversation to see what the server can do.

## How it works

Designer has no public API for editing designs. It does ship as a .NET program, though, and its own classes can create, save and load designs. This server uses them through a small helper program:

- **Designer 9.x (.NET Framework):** the helper is compiled from the C# source in [`src/qsys_mcp/helper`](src/qsys_mcp/helper) on first use. It uses the compiler that comes with Windows, and is built against the Designer version you have.
- **Designer 10.x (.NET 8):** a prebuilt helper is used. It loads Designer purely by reflection, and runs on the same .NET runtime as Designer.

The helper takes JSON requests. One helper process per Designer version stays open and answers them in turn, so Designer's libraries load once: reading a design takes a quarter of a second after the first call. `QSYS_MCP_PERSISTENT=0` runs one process per request instead. Nothing from QSC is included in this repo or the package.

The Designer app itself is only used to run designs: opening, emulating, stopping, answering dialogs and taking screenshots. Menus and dialog buttons are pressed through Windows UI Automation, so the server doesn't move your mouse or type, and screenshots are drawn from Designer's own window, so Designer can stay behind the window you're working in and nothing else is ever captured. The one exception is `screenshot` with a `view` that isn't already shown: Designer's Design Elements panel has no UI Automation, so opening another page or a UCI takes a click, and only while Designer is the window in front (otherwise it stops and says so). `preview_design` draws a schematic page or a UCI page from the file without Designer at all. Designer opens every file in its own window. `open_design`, `emulate_design` and `deliver_design` only close the Designer windows the tools opened themselves: a Designer you opened is never closed, even when a tool is asked to discard changes, and your unsaved work stays. If one of the tools' own designs has unsaved changes, they stop and say so instead; if your Designer is emulating, they stop and ask you to stop it (the emulator runs once at a time).

### Stored values

When a design starts, the engine applies each stored control's position (0 to 1 along the control's range), not its value. The mapping from value to position differs between controls. Get it wrong and a value reads back fine from the file but comes up wrong when the design runs.

The builder uses measured rules where they're known, and lists anything else as unconfirmed. `calibrate_values` then sets each value on the engine, reads the position back, fixes the file, restarts and checks every value came up as stored. The measurements are cached per Designer version, so a control only has to be measured once.

Some controls are linked. For example, the Flex inputs' preamp gain and sensitivity move together. Calibration reports these, because the value looks right when set live but is wrong after a restart.

## Safety and privacy

- **It won't overwrite your files.** `build_design` won't replace an existing file unless it's explicitly told to. Calibration only changes stored positions, in the file you point it at. Testing uses a copy in the cache folder.
- **It won't throw away your work.** It never discards unsaved changes in Designer unless told to (`discard_changes=True`). Claude should only do that when you've said the changes don't matter. Stopping emulation counts as a change, because Designer records the control values from the run.
- **A real Core is read-only by default.** Emulation tools always talk to Designer's emulator on this PC. `qrc_connect` points the `qrc_*` tools at a real Core, and changing it (`qrc_set`, `qrc_mixer`, `qrc_snapshot`, `save_snapshot_live`...) is refused unless `allow_changes=True` was given, which only the user should decide.
- **QRC can change a live system.** `qrc_set`, `qrc_mixer` and `qrc_snapshot` change live values. Against the emulator that's harmless. If you point `QSYS_QRC_HOST` at a real Core, they change a working system.
- **Screenshots leave your machine.** The `screenshot` tool sends a picture of the Designer window to the AI model you're using. Design files themselves are read locally, and only what a tool returns is sent.
- **Every tool is labelled.** Each one is marked read-only, writes files, or changes live state, so your client can ask before the risky ones.

### QRC sessions

On the emulator, each QRC call opens its own connection, because Designer restarts the emulation under the server. A real Core gets one session from `qrc_connect`: it logs on once, says `NoOp` every 30 seconds (a Core drops a connection that is quiet for 60), and reconnects by itself if the Core or the network drops it. On that session `qrc_watch` uses a change group, so the Core only sends what changed. `qrc_disconnect` closes it and goes back to the emulator.

## Licensing and QSC

The code in this repo is MIT-licensed (see [LICENSE](LICENSE)).

To build and read designs, it loads Q-SYS Designer's own assemblies at run time and calls internal classes that QSC doesn't document or support. QSC's licence agreement for Designer may restrict reverse engineering or this kind of use. I'm not a lawyer and this isn't legal advice: read the agreement that came with your copy of Designer and decide for yourself whether your use is acceptable.

Because it relies on undocumented internals, any Designer update could break it. No QSC code or binaries are distributed here: the helper is built against, or loads, the Designer you already have installed. If QSC objects, the project will be changed or taken down.

## Tools

| Area | Tools |
|---|---|
| Learn | `designer_versions`, `probe_components`, `list_templates` |
| Build, edit and check | `deliver_design`, `build_design`, `edit_design`, `export_design`, `read_design`, `read_snapshots`, `list_controls`, `check_design`, `check_contract`, `check_simpl`, `audit_design`, `designer_check`, `learn_block_sizes` |
| Rooms, logic and panels | `room_from_brief`, `make_room_logic`, `make_room_panel`, `make_room_web`, `lint_uci`, `preview_panel` |
| Document | `document_design`, `compare_designs`, `make_test_uci`, `make_room_uci`, `preview_design` |
| Run (`designer`, with calibration, snapshots and scenarios) | `run_scenario`, `designer_status`, `open_design`, `close_design`, `emulate_design`, `stop_emulation`, `list_dialogs`, `dialog_button`, `screenshot` |
| Stored values and snapshots | `calibrate_values`, `record_snapshots` |
| Real Core | `site_check`, `crestron_plan`, `find_cores`, `compare_with_core`, `pull_core_snapshots`, `save_snapshot_live`, `send_to_core`, `load_from_core` |
| Runtime (QRC) | `qrc_connect`, `qrc_disconnect`, `qrc_status`, `qrc_list_components`, `qrc_get`, `qrc_set`, `qrc_mixer`, `qrc_snapshot`, `qrc_watch` |
| Lua | `lua_check`, `lua_test`, `new_plugin` |
| Assisted EQ (`measure`) | `eq_phone`, `eq_phone_stop`, `eq_session`, `eq_audio_devices`, `eq_measure`, `eq_play`, `eq_import`, `eq_add_curve`, `eq_fit`, `eq_page`, `eq_apply`, `eq_revert` |

There are three resources, `qsys://spec-format`, `qsys://lua-api` and `qsys://design-guide`, plus a `review_design` prompt.

## First time with a real Core

The real-Core tools were tested against Designer's emulator. On a real Core, take them in this order, on a test Core or a room that isn't in use:

1. `find_cores`: the Core is heard on the network, and its name is the one in the design (`read_design` → `core.name`). If not, rename the design's Core first.
2. `qrc_connect` with the Core's address, without `allow_changes`, then `compare_with_core` on the design it should run: read only.
3. `send_to_core` with `confirm=True` once the user agrees: Designer asks for the Core's login if it has one; the user types it.
4. `compare_with_core` again: the same design name and no differences.
5. After the site work (camera positions, levels saved in snapshots), `qrc_connect` with `allow_changes=True` and `pull_core_snapshots` with an `out_path`: the snapshots come back into a copy of the design, which `compare_designs` shows next to the original.

## Limits

- Emulation has no audio. It can't prove that signal flows, that an AEC converges, or that a gate or limiter acts. Signal paths are checked from the wiring.
- USB HID call control (Teams/Zoom mute sync) can't be tested in emulation, because the PC side can't be simulated.
- A plugin must be installed (or given as a `.qplug` file) to be placed.
- Snapshot contents are written in emulation (the engine signs its snapshot files), so the controls they hold must be settable there. Reading them needs no emulation.
- Block sizes are Designer's own: a long label is cut, so keep labels short.
- Designer must be in English. Only menu and dialog names depend on the language.
- The real-Core tools were tested against Designer's emulator standing in for a Core, and `send_to_core` with no Core on the network (it gives up and says why). Designer finds a Core by the name in the design, so that name must be the real Core's.
- Tested on Designer 9.13.2 LTS and 10.5.0. Other versions should work, but they use the same undocumented internals, so try them on a copy first.

## Development

```bash
python -m venv .venv
.venv\Scripts\python -m pip install -e .[dev]
.venv\Scripts\python -m pytest -q
```

The tests that need Designer build, read and check the boardroom example with every installed version. They're skipped when Designer isn't installed, as on CI.

CI (GitHub Actions) runs the tests on Python 3.11, 3.13 and 3.14, builds the .NET 8 helper and the package. Pushing a tag `vX.Y.Z` also makes a GitHub release with the package and that version's notes from CHANGELOG.md. Publishing to PyPI is ready but off: register the project on PyPI with this repository as its trusted publisher (workflow `ci.yml`, environment `pypi`), then set the repository variable `PYPI_PUBLISH` to `true`. After that, `uvx qsys-designer-mcp` installs a release in one command.

To rebuild the .NET 8 helper after changing the C# (this needs the .NET 8 SDK):

```bash
dotnet publish helper-net8 -c Release -o src/qsys_mcp/helper/net8
```

`examples/make_boardroom_spec.py` regenerates `examples/boardroom.json`. `examples/boardroom_runtime_test.py` runs the runtime tests against an emulating copy.
