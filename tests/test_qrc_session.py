"""The QRC client's kept-open session, change groups, snapshots and mixers, against a fake Core that
answers like the engine: NUL-terminated JSON-RPC, notifications pushed between answers."""
import asyncio
import json

import pytest

from qsys_mcp.qrc import client as qrc_client
from qsys_mcp.qrc.client import QrcClient, QrcError


class FakeCore:
    def __init__(self):
        self.connections = 0
        self.calls: list[tuple[int, str, object]] = []      # (connection, method, params)
        self.controls = {"GAIN": {"gain": -10.0, "mute": False}}
        self.named = {"VOL": 0.5}
        self.writers = []

    def handle(self, conn, groups, msg):
        m, p = msg["method"], msg.get("params")
        self.calls.append((conn, m, p))
        if m == "Logon":
            return True if p["Password"] == "pw" else Exception("Logon required")
        if m == "StatusGet":
            return {"DesignName": "room", "State": "Active", "IsRedundant": False, "IsEmulator": False,
                    "Status": {"Code": 0, "String": "OK"}}
        if m in ("NoOp", "Control.Set", "Mixer.SetCrossPointGain", "Mixer.SetInputMute", "Snapshot.Load", "Snapshot.Save"):
            return True
        if m == "Component.Set":
            for c in p["Controls"]:
                self.controls[p["Name"]][c["Name"]] = c.get("Value", c.get("Position"))
            return True
        if m == "Component.Get":
            return {"Name": p["Name"], "Controls": [{"Name": c["Name"], "Value": self.controls[p["Name"]][c["Name"]]}
                                                    for c in p["Controls"]]}
        if m == "Component.GetControls":
            return {"Name": p["Name"], "Controls": [
                {"Name": "gain", "Type": "Float", "Direction": "Read/Write", "Value": -10.0},
                {"Name": "meter.1", "Type": "Float", "Direction": "Read", "Value": -42.0}]}
        if m == "ChangeGroup.AddComponentControl":
            groups[p["Id"]] = {"comp": p["Component"]["Name"], "names": [c["Name"] for c in p["Component"]["Controls"]],
                               "seen": {}}
            return True
        if m == "ChangeGroup.AddControl":
            groups[p["Id"]] = {"comp": None, "names": p["Controls"], "seen": {}}
            return True
        if m == "ChangeGroup.Poll":
            g = groups[p["Id"]]
            changes = []
            for n in g["names"]:
                v = self.controls[g["comp"]][n] if g["comp"] else self.named[n]
                if g["seen"].get(n, object()) != v:
                    g["seen"][n] = v
                    changes.append({"Name": n, "Value": v, "String": str(v)})
            return {"Id": p["Id"], "Changes": changes}
        if m == "ChangeGroup.Destroy":
            groups.pop(p["Id"], None)
            return True
        return Exception(f"unknown method {m}")

    async def serve(self, host="127.0.0.1"):
        async def on_conn(reader, writer):
            self.connections += 1
            conn, groups = self.connections, {}
            self.writers.append(writer)
            writer.write(json.dumps({"jsonrpc": "2.0", "method": "EngineStatus",
                                     "params": {"State": "Active"}}).encode() + b"\0")
            while True:
                try:
                    raw = await reader.readuntil(b"\0")
                except (asyncio.IncompleteReadError, ConnectionError):
                    break
                msg = json.loads(raw[:-1])
                out = self.handle(conn, groups, msg)
                resp = {"jsonrpc": "2.0", "id": msg["id"]}
                if isinstance(out, Exception):
                    resp["error"] = {"code": 10, "message": str(out)}
                else:
                    resp["result"] = out
                writer.write(json.dumps(resp).encode() + b"\0")
                await writer.drain()
            writer.close()

        self.server = await asyncio.start_server(on_conn, host, 0)
        return self.server.sockets[0].getsockname()[1]

    def drop_all(self):
        for w in self.writers:
            w.close()
        self.writers = []


@pytest.mark.asyncio
async def test_one_session_logged_on_once_and_engine_status_kept():
    core = FakeCore()
    port = await core.serve()
    async with core.server:
        c = QrcClient(port=port, user="me", password="pw", persistent=True)
        await c.status()
        await c.set("GAIN", "gain", -6, ramp=1)
        assert (await c.get("GAIN", ["gain"]))["Controls"][0]["Value"] == -6
        assert core.connections == 1
        assert [m for _, m, _ in core.calls].count("Logon") == 1
        assert c.engine_status == {"State": "Active"} and c.info()["connected"]
        await c.close()


@pytest.mark.asyncio
async def test_reconnects_after_the_core_drops_the_connection():
    core = FakeCore()
    port = await core.serve()
    async with core.server:
        c = QrcClient(port=port, persistent=True)
        await c.status()
        core.drop_all()
        await asyncio.sleep(0.05)
        assert (await c.status())["DesignName"] == "room"
        assert core.connections == 2
        await c.close()


@pytest.mark.asyncio
async def test_bad_logon_is_reported():
    core = FakeCore()
    port = await core.serve()
    async with core.server:
        c = QrcClient(port=port, user="me", password="nope", persistent=True)
        with pytest.raises(QrcError, match="Logon required"):
            await c.status()


@pytest.mark.asyncio
async def test_keepalive_sends_noop_when_quiet(monkeypatch):
    monkeypatch.setattr(qrc_client, "KEEPALIVE_S", 0.15)
    core = FakeCore()
    port = await core.serve()
    async with core.server:
        c = QrcClient(port=port, persistent=True)
        await c.status()
        await asyncio.sleep(0.5)
        assert "NoOp" in [m for _, m, _ in core.calls]
        await c.close()


@pytest.mark.asyncio
async def test_set_many_positions_and_named_controls():
    core = FakeCore()
    port = await core.serve()
    async with core.server:
        c = QrcClient(port=port)
        await c.set_many("GAIN", [{"name": "gain", "value": -3, "ramp": 2}, {"name": "mute", "position": 1}])
        await c.named_set("VOL", position=0.25)
        sets = [p for _, m, p in core.calls if m in ("Component.Set", "Control.Set")]
        assert sets[0]["Controls"] == [{"Name": "gain", "Value": -3, "Ramp": 2}, {"Name": "mute", "Position": 1}]
        with pytest.raises(ValueError, match="value or a position"):
            await c.set("GAIN", "gain")


@pytest.mark.asyncio
async def test_snapshots_and_mixer_selectors():
    core = FakeCore()
    port = await core.serve()
    async with core.server:
        c = QrcClient(port=port)
        await c.snapshot_load("Modes", 2, ramp=1.5)
        await c.snapshot_save("Modes", 3)
        await c.mixer_set("MIX", "crosspoint_gain", -6, inputs="1-4", outputs="*", ramp=2)
        await c.mixer_set("MIX", "input_mute", True, inputs="!2", ramp=2)
        got = {m: p for _, m, p in core.calls}
        assert got["Snapshot.Load"] == {"Name": "Modes", "Bank": 2, "Ramp": 1.5}
        assert got["Snapshot.Save"] == {"Name": "Modes", "Bank": 3}
        assert got["Mixer.SetCrossPointGain"] == {"Name": "MIX", "Inputs": "1-4", "Outputs": "*", "Value": -6, "Ramp": 2}
        assert got["Mixer.SetInputMute"] == {"Name": "MIX", "Inputs": "!2", "Value": True}   # mutes don't ramp
        with pytest.raises(ValueError, match="needs outputs"):
            await c.mixer_set("MIX", "output_gain", 0)
        with pytest.raises(ValueError, match="what must be one of"):
            await c.mixer_set("MIX", "eq", 0, inputs="1")


@pytest.mark.asyncio
async def test_watch_with_a_change_group_reports_only_changes():
    core = FakeCore()
    port = await core.serve()
    async with core.server:
        c = QrcClient(port=port, persistent=True)

        async def ramp():
            await asyncio.sleep(0.12)
            core.controls["GAIN"]["gain"] = -20.0

        task = asyncio.create_task(ramp())
        res = await c.watch_changes("GAIN", ["gain", "mute"], seconds=0.3, interval=0.05)
        await task
        assert res["mode"] == "change_group"
        assert res["initial"] == {"gain": "-10.0", "mute": "False"}
        assert [(ch["control"], ch["value"]) for ch in res["changes"]] == [("gain", -20.0)]
        assert "ChangeGroup.Destroy" in [m for _, m, _ in core.calls]
        await c.close()


@pytest.mark.asyncio
async def test_watch_on_the_emulator_polls():
    core = FakeCore()
    port = await core.serve()
    async with core.server:
        c = QrcClient(port=port)
        res = await c.watch_changes("GAIN", ["gain"], seconds=0.12, interval=0.05)
        assert res["mode"] == "polling" and res["samples"][0] == {"gain": -10.0}
