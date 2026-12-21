"""The qrc_* tools of the server against a fake Core: read only until the user allows changes, one kept-open
session, back to the emulator on disconnect; and the tool sets chosen with QSYS_MCP_TOOLSETS."""
import json
import os
import subprocess
import sys

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from qsys_mcp import server
from test_qrc_session import FakeCore

CORE_IP = "127.0.0.2"      # a loopback address that isn't one of the emulator's: a "real" Core


@pytest.fixture
def restore_server():
    saved = server.qrc, server.live_changes_allowed
    yield
    server.qrc, server.live_changes_allowed = saved


@pytest.mark.asyncio
async def test_a_core_is_read_only_until_allowed(restore_server):
    core = FakeCore()
    try:
        port = await core.serve(CORE_IP)
    except OSError:
        pytest.skip(f"{CORE_IP} isn't usable here")
    async with core.server:
        r = await server.qrc_connect(CORE_IP, port)
        assert r["real_core"] and not r["changes_allowed"] and r["session"]["persistent"]
        st = await server.qrc_status()
        assert st["summary"] == {"design": "room", "state": "Active", "redundant": False, "emulator": False,
                                 "ok": True, "status": "OK"}
        meters = await server.qrc_get("GAIN", meters_only=True)
        assert [c["Name"] for c in meters["Controls"]] == ["meter.1"]
        for call in (server.qrc_set("GAIN", [{"name": "gain", "value": -3}]),
                     server.qrc_mixer("MIX", "crosspoint_gain", -6, inputs="1", outputs="1"),
                     server.qrc_snapshot("Modes", 1)):
            with pytest.raises(ToolError, match="real Core"):
                await call
        assert not [m for _, m, _ in core.calls if m.startswith(("Component.Set", "Mixer.", "Snapshot."))]

        await server.qrc_connect(CORE_IP, port, allow_changes=True)
        await server.qrc_set("GAIN", [{"name": "gain", "value": -3}])
        await server.qrc_mixer("MIX", "crosspoint_gain", -6, inputs="1", outputs="1")
        await server.qrc_snapshot("Modes", 1, ramp=2)
        assert core.controls["GAIN"]["gain"] == -3
        watched = await server.qrc_watch(["gain"], component="GAIN", seconds=0.1, interval=0.05)
        assert watched["mode"] == "change_group"
        assert core.connections == 2          # one session per qrc_connect, not one per call

        out = await server.qrc_disconnect()
        assert out["disconnected_from"] == CORE_IP and server.qrc.host == "127.0.0.1"
        assert not server.live_changes_allowed


@pytest.mark.asyncio
async def test_qrc_get_and_set_need_a_target(restore_server):
    with pytest.raises(ToolError, match="give a component"):
        await server.qrc_get()
    with pytest.raises(ToolError, match="give component and controls"):
        await server.qrc_set()


def _tools_with(toolsets):
    env = {**os.environ, "QSYS_MCP_TOOLSETS": toolsets}
    code = "import json; from qsys_mcp import server; print(json.dumps(server.REGISTERED))"
    out = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True)
    return out


def test_toolsets_limit_the_tools():
    out = _tools_with("design,live")
    assert out.returncode == 0, out.stderr
    tools = json.loads(out.stdout)
    assert set(tools.values()) == {"design", "live"}
    assert "build_design" in tools and "preview_design" in tools and "qrc_mixer" in tools
    assert "emulate_design" not in tools and "send_to_core" not in tools and "lua_test" not in tools
    everything = json.loads(_tools_with("all").stdout)
    assert set(everything.values()) == set(server.TOOLSETS) and len(everything) > len(tools)


def test_unknown_toolset_is_refused():
    out = _tools_with("design,nope")
    assert out.returncode != 0 and "unknown ['nope']" in out.stderr
