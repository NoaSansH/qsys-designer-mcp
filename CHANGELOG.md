# Changelog

## 0.10.2 (2026-12-22)

Everything re-read by three independent reviews (EQ maths, iPhone page and server, room script), then fixed and tested.

- **Paging**: a Priority Ducker also mixes its Priority input into its outputs, so a page reached every zone through the music. Its Priority Gain is now -100 dB (room `paging` and template `paging_bgm`): the page only goes to the zones chosen.
- **Assisted EQ**:
  - a recording with no sweep in it (noise, silence, a hum) is refused; the sweeps must be where they were played, with silence before the first one;
  - a tap at the start no longer looks like clipping or hides the room's noise: clipping and level are measured inside the sweeps;
  - takes that differ (the phone changing its gain) are refused, and three or more takes are combined with a median;
  - only the free bands of the zone's EQ are used, so a tuning already there is kept; the old values are saved before anything is written, and `eq_revert` puts them back;
  - the whole correction is checked at every frequency against the limits, NaN and wrong ranges are refused, and the low end is more accurate.
- **iPhone page**:
  - decimal comma accepted (8,5 m);
  - a certificate that follows Apple's rules, kept between sessions;
  - one slow phone can no longer block the server; a busy port moves to the next one;
  - the screen stays on during a measure;
  - errors are in French (micro refusé, PC injoignable);
  - a result that no longer matches the measures is hidden;
  - the server stops by itself after 3 hours unused.
- **Room script**:
  - the camera keeps the person who talks on screen and goes back wide after the silence, checked 10 times a second; turning follow off cancels everything pending;
  - Sony Bravia: an "OK" answer is no longer read as "off";
  - PJLink: password digest on the first command only, refused password shown;
  - Extron: waits for the login, and a wrong password isn't tried again and again;
  - commands to a device are spaced and the latest one wins; the input is sent again once a screen has started;
  - the Off mode always mutes mics and sound;
  - a wall sensor is read at start, wins over buttons and modes, and can be inverted; opening a wall gives the joined room the same volume and mute;
  - strings with control characters are written safely;
  - inputs of screens and cameras must be numbers.
- **Panels**: a held button (Appel) is always released, even if the Core is slow to answer.
- **Designer**:
  - a Designer pid reused by Windows is no longer taken for one the tools launched;
  - a check closes only the window it opened.
- `site_check` puts each room back in the mode it was in; `training` works with one mic; level listening reads meters only.

## 0.10.1 (2026-12-22)

- **Assisted EQ from an iPhone, one page** (`eq_phone`): the PC shows a QR code; on the phone, one page served by the MCP over HTTPS on the local network (its own certificate) does it all: the room's size, the screen at the front and the speakers placed with a finger (points keep 1.5 m away from them, and the page says how far each one is from the left wall and the screen), tap a position on the plan, Mesurer (the phone's mic records, without echo cancelling, noise reduction or automatic gain, while the PC plays the sweeps), Calculer, Appliquer or Annuler. Levels go up or down by 6 dB by themselves when a take is too quiet or clipped. The phone and the PC need the same network (the PC can join the iPhone's hotspot). `eq_phone_stop` closes it.
- **Assisted EQ with a phone recording**: `eq_play` plays silence then the sweep three times from the PC into Q-SYS while the phone records (iPhone Voice Memos, or any recorder), `eq_import` reads the recording (WAV, or m4a / caf / mp3 with PyAV, now in the `[measure]` extra; a folder gives its newest recording), finds the takes, deconvolves and averages them, and refuses a clipped, noisy or empty one. A phone mic isn't calibrated, so `eq_fit` then corrects only 100 Hz to 8 kHz, cuts at most 8 dB and boosts at most 2 dB.

## 0.10.0 (2026-12-22)

- **Readable schematics**: the signal reads left to right; taps such as the AEC reference sit under the block they come from, and in the meeting rooms the reference visibly leaves the limiter (joined by signal name, no wire back across the page). Notes are sized for their text.
- **New rooms in `room_from_brief`**: `divisible` from 2 to 8 rooms with movable walls (buttons, or GPIO sensors), each group of joined rooms hearing its leader's source at one volume; `paging` (1 to 8 zones, music ducked under a page, page buttons for all zones or one); `training` (1 to 6 mics, an AEC each, camera following whoever speaks).
- **Room script**: free buttons (`switches`, toggle or held), movable walls (`partitions`), equipment over TCP (`devices`: PJLink, Samsung MDC, Sony Bravia, Extron SIS, VISCA, raw), with power and input per mode, reconnection and status on the panels; camera following (`camera_follow`). The UCI and HTML5 panels get a "Commandes" page for them. All of it tested in the Lua bench, binary protocols included.
- **Assisted EQ** (tool set `measure`, `pip install qsys-designer-mcp[measure]`): sweep and deconvolution, 1/6-octave smoothing (finer under 300 Hz), multi-position power average with outliers flagged, a target (flat or tilted), peaking filters fitted within guard rails, written into the zone's parametric EQ over QRC with the previous values kept for `eq_revert`; levels start at -40 dBFS and never exceed -10 dBFS, clipped or noisy takes are refused; a page follows the session on a phone. Curves from Smaart, REW or a phone app can be added instead.
- **`site_check`**: on the real Core, Flex outputs enabled, every I/O meter listened to (silent, ok, hot, clipping), every mode pressed and read back.
- **`crestron_plan`**: the QscQsys modules and joins for a design, as JSON or Markdown; `room_logic` `"crestron": true` opens its blocks to QRC.
- Two Claude sessions on the same PC no longer close each other's Designer windows: each Designer the tools launch is remembered with the server that launched it, and only taken over once that server has stopped.
- Fixed after the trial in Designer 10.5: the training room missed its USB speakerphone bridge; pressing the active mode of a divisible room again now puts its walls back; the paging room's default levels were too low at the speakers (-47 dBFS); a device's status reads "hors ligne" until it answers.
- `audit_design` no longer takes the `feedback_breaker` block (a wiring-loop breaker) for feedback control.

## 0.9.0 (2026-12-21)

- **The tools never close a Designer you opened.** `open_design`, `emulate_design`, `deliver_design` and the calibration tools only close the Designer windows they started (remembered across restarts), even when they discard their own test copy's changes; before, they closed every Designer, and an unsaved design could be lost. `close_design(include_others=True)` closes the others when you ask. They stop if your Designer is emulating.
- **Audio rules reviewed by four independent experts** (AEC, gain and mics, PA and zones, Teams/USB) and made automatic in `audit_design` and `deliver_design`, on the links Designer really compiles (wires and signal names, either way round):
  - the AEC reference is traced from each reference input back to its tap, which must feed the speaker outputs (after volume, EQ and limiter); the trace is returned (`aec_reference_trace`) as the proof; a reference fed from the mix, or not connected, is blocking;
  - mics mixed or automixed before the AEC, a mic reaching the far end without echo cancelling, a far-end speaker channel missing from the reference;
  - mics are found on Flex and Dante channels (what feeds an AEC or an automixer), not only on Mic/Line cards; speech reinforcement (`roles.reinforced_mics`) is checked for an automixer and feedback control instead of being refused;
  - a Flex channel used as input and output; no limiter as the last block before the amp;
  - every room-logic mode is checked like a snapshot, and the idle mode must be silent (nothing to the speakers, no mic open, nothing to the far end).
- Generated rooms fixed by the review: auditorium mics automixed and sent to the main zone only, closed for a film, volumes stored; divisible "Combined" plays room A's source in both rooms instead of summing two programs; Flex channels never shared between inputs and outputs; paging mic muted until a page; a Teams call wakes the room, and the Teams mute is pressed at most twice. The design guide said the AEC reference is taken before non-linear processing: it now says after the limiter, exactly what goes to the amp.
- **`room_from_brief`**: a whole room from a short brief (`{"type": "meeting", "name": "Salle Léman"}`): meeting room (Teams/Zoom, AEC in the Core or a Dante mic), divisible room or auditorium (sources, speech mics, several speaker zones). Audio from the verified templates, the room script and its panel, as a short spec; `logic`, `panel` and `extra` adapt it to any room.
- **`make_room_web`**: the room's touch panel as one HTML5 page (offline, no build) driving the room script over QRWC, the Core's WebSocket API (Designer 10+): themes `nuit`, `clair`, `marine`, phone to wall screen, `?demo=1` to look at it without a Core.
- **`deliver_design`**: build, then check, audit, bindings, panel lint, Designer's Check Design, emulation, stored values and a scenario per mode, in one call, with a verdict (`ok` / `to fix`) and what to fix.
- **Standard room script** (`make_room_logic`, or `room_logic` in a spec): modes, volumes, mic mute synced with Teams/Zoom over USB HID, sources, idle mode, in one Text Controller whose Lua has five commented sections; only the settings table is generated. Self-tested in the Lua bench. The blocks it drives get Script Access.
- **Touch panels** (`make_room_panel`, or `room_panel` in a spec): themes `sombre`, `clair`, `marine`, the usual screen sizes and portrait, bound only to the room script's controls. `lint_uci` checks any UCI (overlaps, off-screen, finger size, labels that don't fit, WCAG contrast); `preview_panel` draws a UCI spec before it is built, with its colours.

## 0.8.0 (2026-12-21)

- **QRC session for a Core**: `qrc_connect` opens one session, logged on once, kept open with `NoOp` and reconnected by itself; the last EngineStatus the Core pushes is kept. The emulator keeps a connection per call. Credentials can be given to `qrc_connect` (`user`, `password`) as well as by environment.
- **QRC tools regrouped and extended**: `qrc_get` (component controls, meters only, or Named Controls) and `qrc_set` (several controls in one call, values or positions, ramps, or a Named Control) replace `qrc_get_controls`, `qrc_set_control`, `qrc_named_controls` and `qrc_set_named_control`. New: `qrc_mixer` (Mixer.Set*: crosspoints, inputs, outputs, with QRC selectors such as `1-4`, `*`, `!2`), `qrc_snapshot` (Snapshot.Load/Save by bank name, no controller needed), `qrc_disconnect`. `qrc_watch` uses a change group on a Core (initial values, then each change with its time). `qrc_status` adds a summary: state, redundancy, emulator, status.
- **Tool sets**: `QSYS_MCP_TOOLSETS` exposes only some groups (`design`, `designer`, `lua`, `live`, `core`).
- `edit_design` ops `remove_inventory` (a device, once its blocks are gone) and `remove_snapshot_bank` (a bank and its saved snapshots, once its controller is gone).
- CI publishes the .NET 8 helper as an artifact (`helper-net8`); `.gitattributes` keeps line endings LF in the repository.

## 0.7.2 (2026-12-10)

- **Wires built by `build_design` and `edit_design` were drawn but connected nothing** (signal names were fine): Designer connects pins through each pin's own list of wires, which was left empty. They are now connected. `edit_design` also repairs the wires of a design built with an earlier version (`wires_repaired`), and a removed wire no longer stays connected without being drawn.
- `check_design` compares every wire and signal name with what Designer connects when it compiles the design, and `build_design` / `edit_design` report it (`connections`: drawn, connected, not_connected). Neither Designer's Check Design nor emulation shows this defect.

## 0.7.1 (2026-10-22)

- CI can be started by hand from the Actions tab (Run workflow). First release published by the CI with its package.

## 0.7.0 (2026-10-22)

- `export_design`: any saved design, including one made by hand in Designer, written back as a spec that builds the same design (positions, properties, values, wires and signal names, notes, banks, named controls, UCIs element by element), with its snapshot contents for `record_snapshots`. `read_design` now tells which device and placeable each Core or device block comes from, devices' models and settings, USB bridges, changed Design Properties, control pins, non-audio pins, and every UCI element's look. `build_design` takes a plugin's saved code (`plugin_source`) and a Text Controller's raw configuration.
- `audit_design` checks the gain structure: a nominal level from every source through gains, mixer gains and limiters, summed where sources meet; clipping, little headroom and levels lost in the noise at outputs, per state, with each output's level. A finding seen in several states is listed once.
- Dante subscriptions (`dante_subscriptions`) and AES67 streams (`aes67_stream`) set in the spec; the audit warns about Dante channels in use with no subscription and AES67 receivers in use with no stream.
- `find_cores` lists the Q-SYS Cores announcing themselves on the network; `send_to_core` first checks one has the design's Core name. `edit_design` op `rename_inventory` renames the Core or a device. README: first time with a real Core, step by step.
- `make_room_uci`: the users' UCI from the design (room modes, volume, mic mute, camera presets, privacy, page tabs, logo), laid out without overlaps.
- CI on Python 3.11, 3.13 and 3.14; a tag makes a GitHub release with the package; PyPI publishing ready to switch on.

## 0.6.1 (2026-10-22)

- `edit_design` op `set_uci_element`: one element of a saved UCI moved, resized or relabelled, found by its text or its control (exactly one must match), without rebuilding the UCI.
- `screenshot`: the picture drawn by Windows is copied before its buffer is freed (parts of a capture could come out black).

## 0.6.0 (2026-10-22)

- `read_snapshots`: what every snapshot sets, read straight from the design file (the engine's snapshot files are decoded), without Designer or emulation. `audit_design`, `document_design` and `compare_designs` use it; `compare_designs` compares snapshot values and ignores the ids Designer makes up for each block. `read_design` gives each block's GUID.
- One helper process per Designer version stays open and takes the requests in turn: reading a design takes a quarter of a second instead of about two, the test suite runs four times faster. `QSYS_MCP_PERSISTENT=0` goes back to one process per request.
- `screenshot` draws Designer's own window (PrintWindow): Designer can stay behind other windows, and a page already open is framed without a click. `preview_design` draws a schematic page or a UCI page from the file, without Designer.
- `lua_test` simulates TcpSocket, UdpSocket, HttpClient, rapidjson / json, System, Design, Notifications, Uci and Crypto (Base64), and runs a plugin (.qplug) as Designer does: design-time functions with its properties (layout entries without a control are reported), then its runtime code.
- UCIs: page navigation (`navigation`, `tab_style`, `navigation_size`...), `image` elements (PNG, JPG, GIF, BMP, SVG), `page_link` touch areas, buttons drawn with images. The test UCI declares its navigation bar.
- Real Core: `compare_with_core` (which design runs, every stored value against the Core), `pull_core_snapshots` (snapshots made on site read back over QRC, the room put back as it was, and recorded into a copy of the design), `send_to_core` and `load_from_core` (Designer's Save to Core & Run and Load from Core & Connect, only with `confirm=True`; a Core that doesn't answer is given up on with the reason).
- Templates `divisible_room` (two rooms and a movable wall) and `paging_bgm` (music ducked by paging, two zones). Templates share the Core's inputs as `FLEX_IN` (was `MICS` in `conference_core_aec`).
- Automatic layout counts the pins a block will show (highest pin wired, all channels of a Flex block), so a note under a multi-channel I/O block is no longer drawn under the block.

## 0.5.0 (2026-10-22)

- `check_simpl`: what a Crestron SIMPL program expects of the design, read from the program itself. Module instances, parameters and wired joins come from the `.smw`, their meaning from the modules' `.usp` (QscQsys library described: Fader, Meter, Camera, Snapshot Controller, Generic Boolean/Integer/String Component Control; others can be described), and the resulting contract is checked like `check_contract`.
- `audit_design`: automatic review of the signal paths in the stored state and in every snapshot (mic to speakers, PC loop, AEC reference before the volume) and of the design's hygiene (unconnected blocks, limiter thresholds, high gains, blocks open to QRC).
- Template library and `list_templates`: `conference_usb_dante_mic`, `conference_core_aec` and `speaker_zone`, included by name. Templates can share a block (`"shared": true`, placed once), carry inventory, Core settings and zones, and substitute params in keys.
- A Core or device block placed twice is refused with a clear message (it made Designer fail).
- List properties take the choice's name (`"output_choice": "Mix Only"`).
- Designer 10.5: `probe_components` gives the choices' names again (fields that became properties are read either way).
- Install commands and project links point to github.com/NoaSansH/qsys-designer-mcp.

## 0.4.1 (2026-10-21)

- Designer 10.5 (on .NET 10): the helper loads Designer's own System.Runtime.Serialization.Formatters (BinaryFormatter left the framework), sets up Designer's DesignRuntime before loading files, and finds the plugin catalog where 10.5 moved it. Builds, reading, editing, calibration, snapshots, scenarios and Check Design tested on 10.5.0.
- Cached .NET helpers are redone when the helper changes (the whole helper is hashed, not its header).
- Helper commands `types` and `members`, to follow Designer's classes when a version moves them.

## 0.4.0 (2026-10-21)

- `check_contract` and `list_controls`: what a control system or script expects of a design (blocks, Script Access, controls read or written), with near-miss suggestions.
- `document_design`: an HTML document of a design, optionally with what every snapshot sets (read in emulation). `compare_designs`: what changed between two versions.
- `make_test_uci`: a test UCI generated from the design (snapshot buttons, meters, gains and mutes, Text Controller states); `edit_design` gains `add_uci` and `remove_uci`.
- `lua_test`: Text Controller scripts run outside Designer in a real Lua interpreter, against simulated Controls, Component.New, Timer (simulated clock), NamedControl and print.
- Named Controls (`named_controls`, edit ops) and the number of Global Snapshots (`global_snapshot_count`).
- Templates: `include` merges spec fragments with a prefix, parameters and an offset.
- Real Core: `qrc_connect` and `save_snapshot_live`; changes to a real Core need `allow_changes`, and emulation tools always use the local emulator.
- The .NET 8 helper for Designer 10 is rebuilt with every addition since 0.1.

## 0.3.0 (2026-10-21)

- `edit_design`: changes a saved design operation by operation (values, properties, moves, blocks, wires, signal names, notes, snapshot banks) without rebuilding it, so snapshot contents and UCIs stay.
- `designer_check`: Designer's own Check Design, with its errors, warnings and licences.
- `run_scenario`: scripted tests in emulation (set, recall a snapshot, wait, expect), reported step by step.
- Automatic layout (spec `layout`, `zone`, `note`): blocks in columns along the signal flow, zone frames and notes; block sizes learned from Designer (`learn_block_sizes`, `record_snapshots`).
- `screenshot` can open a schematic page or a UCI first, fitted to the window. Clicks and screenshots are refused unless Designer is the window in front.
- UCIs: size, group boxes and headers, taken from the outil-v0.2-distante branch with their tests.
- A loaded design's plugin blocks get their controls back from the plugin code saved in the file (reading, editing, patching values).
- Emulation waits for "Compiling Design" and acknowledges the licence notice in either order.

## 0.2.0 (2026-10-20)

- Spec: USB bridge settings of the Core and of I/O-USB Bridges (`usb_bridge`: Speakerphone, EC mode, video bridge, bridge name), inventory items built from a model (cameras: `model`), and `design_properties` (PTP, QoS, Software Dante).
- Spec: control pins on any block (`control_pins`), wired by pin name or control id.
- Spec: installed schematic plugins (`plugin`, or `plugin_file` for a `.qplug`). The plugin's code is saved in the design.
- Spec: signal names on wires (a wire's third element), and connections by signal name with no wire (`signals`).
- Spec: notes and group boxes on the schematic (`graphics`).
- Spec: snapshot banks with their Snapshot Controllers (`snapshot_banks`). New tool `record_snapshots` saves each snapshot's contents in emulation and copies them into the design.
- `read_design` returns signal names, signal-name connections, notes, snapshot banks (and which snapshots hold data) and block sizes. Snapshot Controllers are read like any other block.
- `probe_components` explains list properties (`property_choices`).
- The prebuilt .NET 8 helper (Designer 10) isn't rebuilt with these additions yet: `dotnet publish helper-net8 -c Release -o src/qsys_mcp/helper/net8`. Tested with Designer 9.13.2.

## 0.1.0 (2026-10-13)

First public release.

- Headless design building through Designer's own libraries: a JSON spec in, a `.qsys` file out, no Designer window. Handles components, properties, Core and inventory I/O (Flex, Mic/Line, USB audio and HID, Software Dante, AES67), wires, stored control values, Text Controllers with Lua, multi-page schematics and multi-page UCIs.
- `read_design` and `check_design` read any saved design back and check names, unconnected pins, stored values and signal paths over the real wiring.
- `emulate_design` runs a test copy in Designer's emulator. The `qrc_*` tools then test it live.
- `calibrate_values` measures stored values on the engine, fixes their stored positions and caches the measurements per Designer version.
- Works with Designer 9.x (.NET Framework, helper compiled on first use) and 10.x (.NET 8, prebuilt helper). Tested with 9.13.1 and 10.3.0.
- The Designer app is driven through UI Automation patterns only. No mouse or keyboard input is injected.
- Removed: the earlier GUI-editing tools (canvas wiring, property panes, UCI editing through the GUI).
