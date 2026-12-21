"""Q-SYS Remote Control (QRC) client.

QRC is JSON-RPC 2.0 over TCP port 1710; each message is terminated by a NUL byte. Designer exposes it
on localhost while a design is emulating. Components are only visible over QRC when their "Script
Access" property allows it (External or All).

Two ways of talking to the engine:

- ``persistent=False`` (the emulator): a connection per call, which survives Designer restarting the
  emulation between calls.
- ``persistent=True`` (a Core): one session, logged on once, kept open with ``NoOp`` (the Core closes a
  connection that says nothing for 60 s), reconnected on its own when it drops. Change groups live on
  that session, so the Core sends only what changed.
"""

from __future__ import annotations

import asyncio
import itertools
import json
import time
from typing import Any


class QrcError(RuntimeError):
    pass


KEEPALIVE_S = 30.0          # the Core drops a silent connection after 60 s
MIXER_METHODS = {           # mixer_set "what" -> (QRC method, takes inputs, takes outputs, ramp allowed)
    "crosspoint_gain": ("Mixer.SetCrossPointGain", True, True, True),
    "crosspoint_mute": ("Mixer.SetCrossPointMute", True, True, False),
    "crosspoint_delay": ("Mixer.SetCrossPointDelay", True, True, True),
    "crosspoint_solo": ("Mixer.SetCrossPointSolo", True, True, False),
    "input_gain": ("Mixer.SetInputGain", True, False, True),
    "input_mute": ("Mixer.SetInputMute", True, False, False),
    "input_solo": ("Mixer.SetInputSolo", True, False, False),
    "output_gain": ("Mixer.SetOutputGain", False, True, True),
    "output_mute": ("Mixer.SetOutputMute", False, True, False),
}


class QrcClient:
    def __init__(self, host: str = "127.0.0.1", port: int = 1710, timeout: float = 5.0,
                 user: str | None = None, password: str | None = None, persistent: bool = False):
        self.host, self.port, self.timeout = host, port, timeout
        self.user, self.password = user, password
        self.persistent = persistent
        self._ids = itertools.count(1)
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._pending: dict[int, asyncio.Future] = {}
        self._tasks: list[asyncio.Task] = []
        self._lock: asyncio.Lock | None = None
        self._last_sent = 0.0
        self.engine_status: dict | None = None      # last EngineStatus the engine pushed
        self.connected_at: float | None = None
        self.reconnects = 0

    # ---- calls ------------------------------------------------------------------------------

    async def call(self, method: str, params: Any = None) -> Any:
        if not self.persistent:
            return await self._call_once(method, params)
        try:
            return await self._call_session(method, params)
        except (ConnectionError, asyncio.IncompleteReadError, OSError) as e:
            # the session dropped (Core rebooted, cable, idle timeout): one fresh session, one retry
            await self.close()
            self.reconnects += 1
            try:
                return await self._call_session(method, params)
            except (ConnectionError, asyncio.IncompleteReadError, OSError) as e2:
                raise QrcError(f"Lost QRC at {self.host}:{self.port} ({e2 or e}).") from e2

    async def _call_once(self, method, params):
        """Open a connection, (optionally log on), make one call, close."""
        reader, writer = await self._open()
        try:
            if self.user:
                await self._send_wait(reader, writer, "Logon", {"User": self.user, "Password": self.password or ""})
            return await self._send_wait(reader, writer, method, params)
        finally:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass

    async def _open(self):
        try:
            return await asyncio.wait_for(asyncio.open_connection(self.host, self.port), self.timeout)
        except (OSError, asyncio.TimeoutError) as e:
            raise QrcError(
                f"Cannot reach QRC at {self.host}:{self.port} ({e}). "
                "Is the design emulating or running?") from e

    async def _send_wait(self, reader, writer, method, params):
        msg_id = next(self._ids)
        writer.write(_encode(method, params, msg_id))
        await writer.drain()
        while True:
            raw = await asyncio.wait_for(reader.readuntil(b"\0"), self.timeout)
            resp = json.loads(raw[:-1])
            if resp.get("id") != msg_id:
                self._notification(resp)
                continue
            return _result(method, resp)

    # ---- persistent session -----------------------------------------------------------------

    @property
    def is_connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def _ensure(self):
        loop = asyncio.get_running_loop()
        if self._loop is not loop:          # a session belongs to one event loop
            self._drop()
            self._loop, self._lock = loop, asyncio.Lock()
        if self.is_connected:
            return
        async with self._lock:
            if self.is_connected:
                return
            self._reader, self._writer = await self._open()
            self.connected_at = time.time()
            self._tasks = [loop.create_task(self._read_loop()), loop.create_task(self._keepalive())]
            if self.user:
                try:
                    await self._request("Logon", {"User": self.user, "Password": self.password or ""})
                except QrcError:
                    await self.close()
                    raise

    async def _call_session(self, method, params):
        await self._ensure()
        return await self._request(method, params)

    async def _request(self, method, params):
        msg_id = next(self._ids)
        fut = self._loop.create_future()
        self._pending[msg_id] = fut
        try:
            self._writer.write(_encode(method, params, msg_id))
            self._last_sent = time.monotonic()
            await self._writer.drain()
            resp = await asyncio.wait_for(fut, self.timeout)
        except asyncio.TimeoutError as e:
            raise QrcError(f"{method}: no answer from {self.host} within {self.timeout:g} s") from e
        finally:
            self._pending.pop(msg_id, None)
        return _result(method, resp)

    async def _read_loop(self):
        try:
            while True:
                raw = await self._reader.readuntil(b"\0")
                msg = json.loads(raw[:-1])
                fut = self._pending.get(msg.get("id")) if "id" in msg else None
                if fut and not fut.done():
                    fut.set_result(msg)
                else:
                    self._notification(msg)
        except (asyncio.IncompleteReadError, ConnectionError, OSError, asyncio.CancelledError) as e:
            err = e if not isinstance(e, asyncio.CancelledError) else ConnectionError("closed")
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError(f"QRC connection closed ({err})"))
            if self._writer:
                self._writer.close()
            if isinstance(e, asyncio.CancelledError):
                raise

    async def _keepalive(self):
        while True:
            await asyncio.sleep(KEEPALIVE_S / 3)
            if self.is_connected and time.monotonic() - self._last_sent >= KEEPALIVE_S:
                try:
                    await self._request("NoOp", {})
                except (QrcError, ConnectionError, OSError):
                    pass

    def _notification(self, msg: dict):
        if msg.get("method") == "EngineStatus":
            self.engine_status = msg.get("params")

    def _drop(self):
        for t in self._tasks:
            t.cancel()
        self._tasks = []
        if self._writer:
            try:
                self._writer.close()
            except RuntimeError:            # its loop is gone
                pass
        self._reader = self._writer = None
        self._pending.clear()

    async def close(self):
        """Close the session (persistent mode). The next call opens a new one."""
        writer = self._writer
        self._drop()
        if writer:
            try:
                await writer.wait_closed()
            except (OSError, RuntimeError):
                pass

    def info(self) -> dict:
        return {"host": self.host, "port": self.port, "persistent": self.persistent, "connected": self.is_connected,
                "logged_on_as": self.user if self.user else None, "reconnects": self.reconnects,
                "engine_status_pushed": self.engine_status}

    # ---- engine and components ----------------------------------------------------------------

    async def status(self):
        return await self.call("StatusGet", 0)

    async def components(self):
        return await self.call("Component.GetComponents")

    async def controls(self, component: str):
        return await self.call("Component.GetControls", {"Name": component})

    async def get(self, component: str, controls: list[str]):
        return await self.call("Component.Get", {"Name": component, "Controls": [{"Name": c} for c in controls]})

    async def set(self, component: str, control: str, value: Any = None, ramp: float | None = None,
                  position: float | None = None):
        return await self.set_many(component, [_ctl(control, value, ramp, position)])

    async def set_many(self, component: str, controls: list[dict]):
        """Several controls of one component in one call. Each: {"Name", "Value" or "Position", "Ramp"?};
        "name"/"value"/"position"/"ramp" are accepted too."""
        rows = [_ctl(c.get("Name", c.get("name")), c.get("Value", c.get("value")), c.get("Ramp", c.get("ramp")),
                     c.get("Position", c.get("position"))) for c in controls]
        return await self.call("Component.Set", {"Name": component, "Controls": rows})

    async def named_get(self, names: list[str]):
        return await self.call("Control.Get", names)

    async def named_set(self, name: str, value: Any = None, ramp: float | None = None, position: float | None = None):
        p = _ctl(name, value, ramp, position)
        return await self.call("Control.Set", p)

    # ---- snapshots and mixers ---------------------------------------------------------------

    async def snapshot_load(self, bank: str, number: int, ramp: float | None = None):
        p: dict[str, Any] = {"Name": bank, "Bank": int(number)}
        if ramp:
            p["Ramp"] = ramp
        return await self.call("Snapshot.Load", p)

    async def snapshot_save(self, bank: str, number: int):
        return await self.call("Snapshot.Save", {"Name": bank, "Bank": int(number)})

    async def mixer_set(self, mixer: str, what: str, value: Any, inputs: str | None = None,
                        outputs: str | None = None, ramp: float | None = None):
        """Mixer.Set* by its short name (see MIXER_METHODS). inputs/outputs take QRC's selectors:
        "1", "1 3 5", "1-4", "*", "!2"."""
        if what not in MIXER_METHODS:
            raise ValueError(f"what must be one of {sorted(MIXER_METHODS)}, not {what!r}")
        method, takes_in, takes_out, can_ramp = MIXER_METHODS[what]
        p: dict[str, Any] = {"Name": mixer}
        for key, takes, sel in (("Inputs", takes_in, inputs), ("Outputs", takes_out, outputs)):
            if takes:
                if sel in (None, ""):
                    raise ValueError(f"{what} needs {key.lower()} (e.g. \"1\", \"1-4\" or \"*\")")
                p[key] = str(sel)
        p["Value"] = value
        if ramp and can_ramp:
            p["Ramp"] = ramp
        return await self.call(method, p)

    # ---- change groups and watching -----------------------------------------------------------

    async def group_add(self, group: str, component: str | None, controls: list[str]):
        if component:
            return await self.call("ChangeGroup.AddComponentControl",
                                   {"Id": group, "Component": {"Name": component, "Controls": [{"Name": c} for c in controls]}})
        return await self.call("ChangeGroup.AddControl", {"Id": group, "Controls": list(controls)})

    async def group_poll(self, group: str):
        return await self.call("ChangeGroup.Poll", {"Id": group})

    async def group_destroy(self, group: str):
        return await self.call("ChangeGroup.Destroy", {"Id": group})

    async def watch(self, component: str | None, controls: list[str], seconds: float, interval: float = 0.25):
        """Sample controls over time (polling Component.Get, or Control.Get for Named Controls)."""
        samples = []
        loop = asyncio.get_running_loop()
        end = loop.time() + seconds
        while loop.time() < end:
            if component:
                rows = (await self.get(component, controls)).get("Controls", [])
            else:
                rows = await self.named_get(controls) or []
            samples.append({c["Name"]: c.get("String", c.get("Value")) for c in rows})
            await asyncio.sleep(interval)
        return samples

    async def watch_changes(self, component: str | None, controls: list[str], seconds: float,
                            interval: float = 0.25) -> dict:
        """What changed during `seconds`, through a change group: the first poll gives every control's
        value, later ones only what moved, each with the time since the start. Needs a persistent session
        (a change group lives on its connection); otherwise falls back to polling Component.Get."""
        if not self.persistent:
            return {"mode": "polling", "samples": await self.watch(component, controls, seconds, interval)}
        group = f"mcp-watch-{next(self._ids)}"
        await self.group_add(group, component, controls)
        loop = asyncio.get_running_loop()
        start = loop.time()
        initial, changes = None, []
        try:
            while True:
                res = await self.group_poll(group)
                rows = [{"control": (f"{c['Component']}.{c['Name']}" if c.get("Component") and not component else c.get("Name")),
                         "value": c.get("Value"), "string": c.get("String")} for c in (res or {}).get("Changes", [])]
                t = round(loop.time() - start, 3)
                if initial is None:
                    initial = {r["control"]: r["string"] if r["string"] is not None else r["value"] for r in rows}
                else:
                    changes += [{"t": t, **r} for r in rows]
                if loop.time() - start >= seconds:
                    break
                await asyncio.sleep(interval)
        finally:
            try:
                await self.group_destroy(group)
            except (QrcError, ConnectionError, OSError):
                pass
        return {"mode": "change_group", "initial": initial or {}, "changes": changes}


def _ctl(name: str, value: Any, ramp: float | None, position: float | None) -> dict:
    if not name:
        raise ValueError("a control needs a name")
    c: dict[str, Any] = {"Name": name}
    if position is not None:
        c["Position"] = position
    elif value is not None:
        c["Value"] = value
    else:
        raise ValueError(f"{name}: give a value or a position")
    if ramp:
        c["Ramp"] = ramp
    return c


def _encode(method: str, params: Any, msg_id: int) -> bytes:
    msg = {"jsonrpc": "2.0", "method": method, "id": msg_id}
    if params is not None:
        msg["params"] = params
    return json.dumps(msg).encode() + b"\0"


def _result(method: str, resp: dict) -> Any:
    if "error" in resp:
        err = resp["error"]
        raise QrcError(f"{method}: {err.get('message')} (code {err.get('code')})")
    return resp.get("result")
