#!/usr/bin/env python3
"""TV Remote bridge — one interface for an onn Google TV, a Samsung Frame,
and an LG webOS TV, over their local-network protocols.

Runs on any always-on device on the home LAN (Raspberry Pi, NAS, Mac, PC,
Docker). Serves the remote UI at / and a small JSON API the UI (or an assistant,
via Tailscale) can call. No cloud accounts, no manufacturer apps.

Protocols:
  onn / Google TV : Android TV Remote v2 (TLS, ports 6466/6467) via androidtvremote2
  Samsung Frame   : Tizen WebSocket (8002) + Art Mode API via samsungframetv
  LG webOS        : SSAP WebSocket (3001) via aiowebostv

Pairing state (LG client key, Samsung token, onn certificate) is stored in
./data — treat that folder as a credential: it is full control of the TVs.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import math
import os
import re
import socket
import struct
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import unquote

from aiohttp import web

ROOT = Path(__file__).resolve().parent
DATA = Path(os.environ.get("TV_REMOTE_DATA", ROOT / "data"))
DATA.mkdir(exist_ok=True)
CONFIG_PATH = Path(os.environ.get("TV_REMOTE_CONFIG", ROOT / "config.json"))
DEMO = os.environ.get("TV_REMOTE_DEMO") == "1"

# ---------------------------------------------------------------- config

DEFAULT_CONFIG = {
    "port": 8787,
    "token": "",  # optional shared secret; UI asks once and remembers it
    "tvs": [
        {"id": "onn", "name": "Bedroom", "room": "",
         "brand": "onn", "model": "onn. 4K Streaming Box", "host": "", "mac": ""},
        {"id": "frame", "name": "Living Room", "room": "", "brand": "samsung",
         "model": "QN55LS03DAFXZA", "host": "", "mac": ""},
        {"id": "lg", "name": "Den", "room": "", "brand": "lg",
         "model": "OLED65C1PUB", "host": "", "mac": ""},
    ],
}


def load_config() -> dict:
    if CONFIG_PATH.exists():
        cfg = json.loads(CONFIG_PATH.read_text())
        merged = {**DEFAULT_CONFIG, **cfg}
        return merged
    return json.loads(json.dumps(DEFAULT_CONFIG))


CONFIG = load_config()

# ---------------------------------------------------------------- helpers


def wake_on_lan(mac: str) -> None:
    mac = mac.replace("-", "").replace(":", "").strip()
    if len(mac) != 12:
        raise ValueError("MAC address not configured for this TV")
    packet = b"\xff" * 6 + bytes.fromhex(mac) * 16
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for port in (9, 7):
            s.sendto(packet, ("255.255.255.255", port))


# Separate workers, so slow downloads or a stuck art request can never hold up
# a button press (a Pi 3 has only 8 shared ones).
BUTTONS = ThreadPoolExecutor(4, "buttons")
PREVIEWS = ThreadPoolExecutor(4, "previews")
STATUS = ThreadPoolExecutor(3, "status")
DOWNLOADS = ThreadPoolExecutor(2, "downloads")


def explain(e: Exception) -> str:
    """An error as text for the phone. The TV libraries put the TV's raw reply
    in theirs, which is unreadable and can hold the pairing key."""
    if isinstance(e, TVError):
        return str(e)[:300]
    if isinstance(e, asyncio.TimeoutError):
        return "Didn't answer in time"
    text = f"{type(e).__name__}: {e}"
    if "{" in text or "token" in text.lower():
        print(f"TV error: {type(e).__name__}", flush=True)
        return f"The TV refused that ({type(e).__name__}). Try again."
    return text[:200]


async def tcp_reachable(host: str, port: int, timeout: float = 1.2) -> bool:
    try:
        _, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port), timeout)
        writer.close()
        return True
    except Exception:
        return False


from activity import ActivityLog  # noqa: E402

ACTIVITY = ActivityLog(DATA / "activity.json")
_last_seen: dict[str, str] = {}  # tv id -> "on", "art" or "off"


def note_state(tv, status: dict) -> None:
    """Log when a TV is seen to change by itself or because of us."""
    now = {"on": "on", "art": "art", "off": "off",
           "standby": "off"}.get(status.get("power"))
    before = _last_seen.get(tv.id)
    if now is None or now == before:
        return
    if now == "on" and before == "art" and not status.get("art_known", True):
        return  # the Frame just didn't say whether it's still showing art
    _last_seen[tv.id] = now
    if before is not None:
        ACTIVITY.add("TV", tv.cfg.get("name", tv.id), {
            "on": "left Art Mode" if before == "art" else "is on",
            "art": "is showing art", "off": "is off"}[now])


class TVError(Exception):
    pass


# ---------------------------------------------------------------- adapters
# One adapter per TV. Uniform surface:
#   async status() -> dict(power, volume, muted, app, reachable, paired)
#   async command(cmd, value) -> dict
#   async apps() -> [{id, name}]
#   async inputs() -> [{id, name}]
#   async pair(code=None) -> dict(state: paired|needs_code|prompt_shown, ...)


class BaseTV:
    def __init__(self, cfg: dict):
        self.cfg = cfg
        self.id = cfg["id"]
        self.host = (cfg.get("host") or "").strip()
        self.mac = (cfg.get("mac") or "").strip()
        self.lock = asyncio.Lock()
        self._status_cache: dict = {}
        self._status_at = 0.0

    @property
    def configured(self) -> bool:
        return bool(self.host) or DEMO

    def public(self) -> dict:
        return {k: self.cfg.get(k, "") for k in
                ("id", "name", "room", "brand", "model")} | {
            "configured": self.configured}

    async def status(self, fresh: bool = False) -> dict:
        if not fresh and time.time() - self._status_at < 4 and self._status_cache:
            return self._status_cache
        try:
            st = await asyncio.wait_for(self._status(), 6)
        except Exception as e:  # unreachable is a normal state for a TV
            st = {"reachable": False, "power": "unknown",
                  "error": explain(e)}
        st.setdefault("paired", self.paired())
        note_state(self, st)
        self._status_cache, self._status_at = st, time.time()
        return st

    def paired(self) -> bool:
        return False

    async def _status(self) -> dict:
        raise NotImplementedError

    async def command(self, cmd: str, value=None) -> dict:
        if cmd == "app_name":
            # Resolve "Stremio"/"Netflix" against the TV's own installed-app
            # list — app IDs differ per brand/region, names don't.
            wanted = str(value).lower()
            apps = await self.apps_for_launch()
            match = next((a for a in apps
                          if a["name"].lower() == wanted), None) or \
                    next((a for a in apps
                          if wanted in a["name"].lower()), None)
            if not match:
                raise TVError(f"{value} isn't installed on {self.cfg['name']} "
                              "— install it from the TV's app store first.")
            cmd, value = "app", match["id"]
        if cmd == "volume_set":
            try:
                value = int(str(value))
            except ValueError:
                value = -1
            if not 0 <= value <= 100:
                raise TVError("The volume must be 0 to 100")
        async with self.lock:
            result = await self._command(cmd, value)
        self._status_at = 0  # state likely changed
        return result or {"ok": True}

    async def wake(self, seconds: float = 20) -> None:
        """Turn on and wait until it is: a link sent earlier gets lost."""
        if (await self.status(fresh=True)).get("power") == "on":
            return
        await self.command("power_on")
        end = time.time() + seconds
        while time.time() < end:
            await asyncio.sleep(1)
            if (await self.status(fresh=True)).get("power") == "on":
                await asyncio.sleep(2)  # on, but not yet listening
                return
        raise TVError(f"{self.cfg['name']} didn't turn on")

    async def open_stremio(self, uri: str, pick_profile=True) -> dict:
        raise TVError(f"Stremio on {self.cfg['name']} can't be sent a title "
                      "— only the onn can")

    async def open_netflix(self, netflix_id: str, pick_profile=True) -> dict:
        raise TVError(f"Netflix on {self.cfg['name']} can't be sent a title "
                      "yet — only the onn and the Frame can")

    async def _command(self, cmd: str, value=None) -> dict:
        raise NotImplementedError

    async def apps(self) -> list:
        return []

    async def apps_for_launch(self) -> list:
        """App list used when about to launch something by name."""
        return await self.apps()

    async def inputs(self) -> list:
        return []

    async def pair(self, code: str | None = None) -> dict:
        raise TVError("Pairing not supported for this TV")

    def close(self) -> None:
        """Drop any open connection; the settings changed."""


# ---- onn / Google TV -------------------------------------------------------

ONN_KEYS = {
    "power_toggle": "POWER", "volume_up": "VOLUME_UP", "volume_down": "VOLUME_DOWN",
    "mute": "VOLUME_MUTE", "channel_up": "CHANNEL_UP", "channel_down": "CHANNEL_DOWN",
    "up": "DPAD_UP", "down": "DPAD_DOWN", "left": "DPAD_LEFT", "right": "DPAD_RIGHT",
    "ok": "DPAD_CENTER", "back": "BACK", "home": "HOME", "menu": "MENU",
    "play": "MEDIA_PLAY", "pause": "MEDIA_PAUSE", "play_pause": "MEDIA_PLAY_PAUSE",
    "stop": "MEDIA_STOP", "rewind": "MEDIA_REWIND", "fast_forward": "MEDIA_FAST_FORWARD",
    "next": "MEDIA_NEXT", "previous": "MEDIA_PREVIOUS",
    "guide": "GUIDE", "info": "INFO", "source": "TV_INPUT",
    "captions": "CAPTIONS",
    **{f"digit_{d}": f"KEYCODE_{d}" for d in range(10)},
}
ONN_APPS = [
    ("Stremio", "stremio:///"),  # its app ID doesn't open it reliably
    ("Netflix", "https://www.netflix.com/title"),
    ("YouTube", "https://www.youtube.com"),
    ("YouTube TV", "https://tv.youtube.com"),
    ("Disney+", "https://www.disneyplus.com"),
    ("Hulu", "https://www.hulu.com"),
    ("Prime Video", "https://watch.amazon.com"),
    ("Max", "https://play.max.com"),
    ("Apple TV", "https://tv.apple.com"),
    ("Peacock", "https://www.peacocktv.com"),
    ("Paramount+", "https://www.paramountplus.com"),
]


class OnnTV(BaseTV):
    def __init__(self, cfg):
        super().__init__(cfg)
        self._remote = None
        self._pairing = False
        self._connect_lock = asyncio.Lock()

    @property
    def _cert(self): return str(DATA / f"{self.id}-cert.pem")
    @property
    def _key(self): return str(DATA / f"{self.id}-key.pem")

    @property
    def _paired_marker(self): return DATA / f"{self.id}-paired"

    def paired(self) -> bool:
        # Not the certificate: that is generated on first contact, before
        # any pairing. The marker is written once the box has accepted us.
        return self._paired_marker.exists()

    async def _client(self):
        from androidtvremote2 import AndroidTVRemote
        if self._remote is None:
            self._remote = AndroidTVRemote(
                "TV Remote", self._cert, self._key, self.host)
            await self._remote.async_generate_cert_if_missing()
        return self._remote

    def close(self) -> None:
        if self._remote is not None:
            self._remote.disconnect()
            self._remote = None

    def _connected(self) -> bool:
        # The library has no public "still connected?", so look at its
        # protocol object. It notices a dead box by the missing pings.
        proto = getattr(self._remote, "_remote_message_protocol", None)
        transport = getattr(proto, "transport", None)
        return (proto is not None and not proto.on_con_lost.done()
                and transport is not None and not transport.is_closing())

    async def _connect(self):
        """One connection, kept open: reconnecting for every key is slow and
        cuts off whatever the previous key was still doing."""
        async with self._connect_lock:
            if self._connected():
                return self._remote
            return await self._reconnect()

    async def _reconnect(self):
        from androidtvremote2 import InvalidAuth
        remote = await self._client()
        try:
            await asyncio.wait_for(remote.async_connect(), 8)
        except InvalidAuth as e:
            self._paired_marker.unlink(missing_ok=True)
            raise TVError("onn isn't paired. Turn it on and run Pair.") from e
        except Exception as e:
            raise TVError(f"onn unreachable or not paired ({type(e).__name__}). "
                          "Turn it on and run Pair.") from e
        # Connecting proves we are paired (also covers boxes paired before
        # the marker existed).
        self._paired_marker.touch()
        return remote

    async def _status(self) -> dict:
        if not self._connected() and \
           not await tcp_reachable(self.host, 6466):
            return {"reachable": False, "power": "off"}
        remote = await self._connect()
        vol = remote.volume_info or {}
        level, muted = vol.get("level"), vol.get("muted")
        if not level or not vol.get("max", 1):
            # With the TV or a soundbar in charge of the sound, the box says
            # 0 and "not muted" whatever is true: count that as unknown.
            level, muted = None, muted or None
        return {"reachable": True,
                "power": "on" if remote.is_on else "standby",
                "volume": level, "muted": muted,
                "app": remote.current_app or ""}

    async def _command(self, cmd, value=None):
        if cmd == "power_on":
            if self.mac:
                wake_on_lan(self.mac)
            if await tcp_reachable(self.host, 6466):
                remote = await self._connect()
                if not remote.is_on:
                    remote.send_key_command("POWER")
            return {"ok": True, "note": "wake sent"}
        if cmd in ("volume_set", "mute_on", "mute_off"):
            raise TVError("The onn doesn't know its TV's volume. Use "
                          "volume_up, volume_down, or mute (which switches).")
        remote = await self._connect()
        if cmd == "power_off":
            if remote.is_on:
                remote.send_key_command("POWER")
        elif cmd == "app":
            remote.send_launch_app_command(str(value))
        elif cmd == "text":
            remote.send_text(str(value))
        elif cmd == "input":
            remote.send_key_command(str(value))  # e.g. HDMI_1..HDMI_4 / TV
        elif cmd in ONN_KEYS:
            remote.send_key_command(ONN_KEYS[cmd])
        elif cmd == "close_app":
            raise TVError("The onn has no close command. On the box: "
                          "Settings → Apps → the app → Force stop.")
        else:
            raise TVError(f"onn doesn't support '{cmd}'")
        return {"ok": True}

    # Seconds until an app that was closed shows its profiles, and then until
    # it is ready for a title.
    PROFILE_WAITS = {"com.stremio.one": (8, 5), "com.netflix.ninja": (10, 6)}

    async def _open_title(self, app: str, link: str, pick_profile) -> dict:
        """Both apps ask who is watching when they start, and may forget the
        title by then. So choose the highlighted profile and send it again."""
        self._title_request = mine = object()  # a newer request takes over
        await self.wake()
        was_open = (await self.status(fresh=True)).get("app") == app
        await self.command("app", link)
        if was_open or not pick_profile:
            return {"ok": True}
        for wait, cmd in zip(self.PROFILE_WAITS[app],
                             (("ok",), ("app", link))):
            await asyncio.sleep(wait)
            if self._title_request is not mine:
                raise TVError("Replaced by a newer request")
            if (await self.status(fresh=True)).get("app") != app:
                raise TVError("The app didn't open, or was closed")
            await self.command(*cmd)
        return {"ok": True, "picked_profile": True}

    async def open_stremio(self, uri, pick_profile=True):
        return await self._open_title("com.stremio.one", uri, pick_profile)

    async def open_netflix(self, netflix_id, pick_profile=True):
        # Without source=30 Netflix opens but ignores the title.
        return await self._open_title(
            "com.netflix.ninja",
            f"https://www.netflix.com/title/{netflix_id}?source=30",
            pick_profile)

    async def apps(self):
        return [{"id": url, "name": name} for name, url in ONN_APPS]

    async def inputs(self):
        return [{"id": f"HDMI_{i}", "name": f"HDMI {i}"} for i in range(1, 5)]

    async def pair(self, code=None):
        remote = await self._client()
        if not code:
            await remote.async_start_pairing()
            self._pairing = True
            return {"state": "needs_code",
                    "note": "Enter the 6-character code shown on the TV."}
        await remote.async_finish_pairing(code.strip().upper())
        self._paired_marker.touch()
        self._pairing = False
        await self._connect()
        return {"state": "paired"}


# ---- Samsung Frame ---------------------------------------------------------

SAM_KEYS = {
    "power_toggle": "KEY_POWER", "volume_up": "KEY_VOLUP",
    "volume_down": "KEY_VOLDOWN", "mute": "KEY_MUTE",
    "channel_up": "KEY_CHUP", "channel_down": "KEY_CHDOWN",
    "up": "KEY_UP", "down": "KEY_DOWN", "left": "KEY_LEFT", "right": "KEY_RIGHT",
    "ok": "KEY_ENTER", "back": "KEY_RETURN", "home": "KEY_HOME",
    "menu": "KEY_MENU", "exit": "KEY_EXIT", "info": "KEY_INFO",
    "guide": "KEY_GUIDE", "source": "KEY_SOURCE", "tools": "KEY_TOOLS",
    "captions": "KEY_CAPTION",
    "play": "KEY_PLAY", "pause": "KEY_PAUSE", "play_pause": "KEY_PLAY",
    "stop": "KEY_STOP", "rewind": "KEY_REWIND", "fast_forward": "KEY_FF",
    "red": "KEY_RED", "green": "KEY_GREEN", "yellow": "KEY_YELLOW", "blue": "KEY_BLUE",
    **{f"digit_{d}": f"KEY_{d}" for d in range(10)},
}


class SamsungTV(BaseTV):
    """Sync library; every call runs in an executor. A fresh connection per
    command is deliberate — Frame TVs drop idle sockets and a persistent
    connection is what causes repeat pairing popups when the token rotates."""

    def __init__(self, cfg):
        super().__init__(cfg)
        # The Frame copes badly with parallel art requests: one at a time.
        self._art_lock = asyncio.Lock()
        self._thumb_wanted: dict[str, asyncio.Future] = {}
        self._thumb_prefetch: list[str] = []
        self._thumb_task: asyncio.Task | None = None
        self._playing = True  # a guess: the Frame doesn't report it
        self._device_info: dict = {}
        self._device_at = 0.0
        self._mode_task: asyncio.Task | None = None
        self._mode: tuple[float, object] = (0.0, None)  # when asked, answer

    @property
    def _token_file(self): return str(DATA / f"{self.id}-token.txt")

    def paired(self) -> bool:
        p = Path(self._token_file)
        return p.exists() and bool(p.read_text().strip())

    def _require_paired(self):
        if not self.paired():
            raise TVError(f"{self.cfg['name']} isn't paired — turn it on and "
                          "tap Pair in Setup.")

    def _tv(self, port=8002, timeout=6):
        from samsungframetv import SamsungTVWS, connection, event
        # The TV may announce another connection (often our own) before it
        # greets this one. The library allows for that on the art channel
        # only; on the remote channel the button press would fail.
        connection.IGNORE_EVENTS_AT_STARTUP = event.IGNORE_EVENTS_BEFORE_READY
        # On 2024+ models the SamsungTVWS constructor itself opens the remote
        # channel when there is no token, which pops "Allow" on the TV. Only
        # pair() may do that.
        self._require_paired()
        return SamsungTVWS(host=self.host, port=port, timeout=timeout,
                           token_file=self._token_file, name="TV Remote")

    async def _run(self, fn, pool=None):
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(pool, fn)

    async def _status(self) -> dict:
        if not await tcp_reachable(self.host, 8002):
            return {"reachable": False, "power": "off"}
        sound = asyncio.create_task(self._sound())
        try:
            dev = await self._run(self._device, STATUS)
            self._device_info, self._device_at = dev, time.time()
        except Exception:
            # Its port is open, so one missed answer from a busy TV isn't news.
            if time.time() - self._device_at > 60:
                raise
            dev = self._device_info
        power = "on" if dev.get("PowerState", "on") == "on" else "standby"
        known = False
        # The art channel can take many seconds, or never answer. That must
        # not hide that the TV is on, so wait only briefly and never ask twice
        # at once; a late answer counts for the next minute.
        if self.paired():
            if not self._mode_task or self._mode_task.done():
                self._mode_task = asyncio.create_task(self._ask_mode())
            await asyncio.wait([self._mode_task], timeout=2)
            asked, mode = self._mode
            known = mode is not None and time.time() - asked < 60
            if known and mode in (True, "on"):
                power = "art"
        await asyncio.wait([sound], timeout=1)
        volume, muted = sound.result() if sound.done() else (None, None)
        return {"reachable": True, "power": power, "app": dev.get("name", ""),
                "volume": volume, "muted": muted, "art_known": known}

    VOLUME_PORT = 9197

    async def _sound(self) -> tuple:
        """(volume, muted), or (None, None) if the TV doesn't say. The remote
        channel has neither, but the TV's media (UPnP) service does."""
        try:
            return await self._run(lambda: (
                self._media("Volume"), bool(self._media("Mute"))), STATUS)
        except Exception:
            return None, None

    def _media(self, what: str, value: int | None = None) -> int | None:
        """Read "Volume" or "Mute" from the media service, or set it."""
        import urllib.request
        service = "urn:schemas-upnp-org:service:RenderingControl:1"
        action = f"Get{what}" if value is None else f"Set{what}"
        desired = "" if value is None else \
            f"<Desired{what}>{value}</Desired{what}>"
        body = (
            '<?xml version="1.0"?><s:Envelope xmlns:s='
            '"http://schemas.xmlsoap.org/soap/envelope/" s:encodingStyle='
            '"http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
            f'<u:{action} xmlns:u="{service}"><InstanceID>0</InstanceID>'
            f'<Channel>Master</Channel>{desired}</u:{action}></s:Body>'
            '</s:Envelope>')
        req = urllib.request.Request(
            f"http://{self.host}:{self.VOLUME_PORT}"
            "/upnp/control/RenderingControl1", body.encode(),
            {"Content-Type": "text/xml; charset=utf-8",
             "SOAPAction": f'"{service}#{action}"'})
        with urllib.request.urlopen(req, timeout=1.5) as reply:
            text = reply.read(20000).decode(errors="ignore")
        if value is not None:
            return None
        return int(re.search(rf"<Current{what}>(\d+)<", text)[1])

    def _set_sound(self, what: str, target: int) -> int:
        """Set it directly; if that has no effect, by remote keys. Returns
        what the TV then says."""
        try:
            self._media(what, target)
            time.sleep(0.3)
        except OSError as e:
            print(f"{self.id}: set {what}: {e!r}"[:200], flush=True)
        try:
            now = self._media(what)
            if now != target:
                tv = self._tv()
                try:
                    if what == "Mute":
                        tv.send_key("KEY_MUTE", key_press_delay=0.05)
                    else:
                        tv.send_key(
                            "KEY_VOLUP" if target > now else "KEY_VOLDOWN",
                            times=abs(target - now), key_press_delay=0.1)
                finally:
                    tv.close()
                time.sleep(0.6)
                now = self._media(what)
        except (OSError, TypeError) as e:
            raise TVError(f"{self.cfg['name']} isn't reporting its volume, so "
                          "it can't be set exactly.") from e
        if now != target:
            raise TVError(f"{self.cfg['name']} didn't take that: "
                          f"{what.lower()} is {now}.")
        return now

    async def _ask_mode(self):
        try:
            async with self._art_lock:
                mode = await self._run(
                    lambda: self._art(lambda a: a.get_artmode()), STATUS)
        except Exception as e:
            print(f"{self.id}: no Art Mode answer: {e!r}"[:200], flush=True)
            mode = None
        self._mode = (time.time(), mode)

    def _device(self) -> dict:
        from samsungframetv.rest import SamsungTVRest
        info = SamsungTVRest(self.host, 8002, 3).rest_device_info() or {}
        return info.get("device", {})

    def _probe(self) -> dict:
        from samsungframetv.rest import SamsungTVRest
        info = SamsungTVRest(self.host, 8002, 6).rest_device_info() or {}
        dev = info.get("device", {})
        state = dev.get("PowerState", "on")
        art = None
        if self.paired():  # the art channel needs a token
            try:
                art = self._art(lambda a: a.get_artmode())
            except Exception:
                pass
        return {"reachable": True,
                "power": "art" if art in (True, "on") else
                         ("on" if state == "on" else "standby"),
                "app": dev.get("name", "")}

    async def _command(self, cmd, value=None):
        if cmd == "power_on":
            if self.mac:
                wake_on_lan(self.mac)
            if await tcp_reachable(self.host, 8002):
                # In Art Mode / standby a short power press wakes to TV. When
                # the TV is already on it would switch to Art Mode instead.
                if (await self._run(self._probe))["power"] == "on":
                    return {"ok": True, "note": "already on"}
                await self._run(lambda: self._send("KEY_POWER"), BUTTONS)
            return {"ok": True, "note": "wake sent"}
        if cmd == "power_off":
            # Frame: short press = Art Mode, long press = truly off.
            await self._run(lambda: self._hold("KEY_POWER", 3.5), BUTTONS)
            return {"ok": True}
        if cmd in ("art_on", "art_off", "art_toggle"):
            return await self._switch_art(cmd)
        if cmd == "app":
            await self._run(lambda: self._launch(str(value)), BUTTONS)
            return {"ok": True}
        if cmd == "volume_set":
            return {"ok": True, "volume": await self._run(
                lambda: self._set_sound("Volume", value), BUTTONS)}
        if cmd in ("mute_on", "mute_off"):
            await self._run(lambda: self._set_sound(
                "Mute", int(cmd == "mute_on")), BUTTONS)
            return {"ok": True, "muted": cmd == "mute_on"}
        if cmd == "close_app":
            return {"ok": True, "closed":
                    await self._run(self._close_app, BUTTONS)}
        if cmd == "text":
            raise TVError("Samsung doesn't accept typed text over this API — "
                          "use the D-pad keyboard on screen.")
        if cmd == "play_pause":  # no combined key: alternate
            key = "KEY_PAUSE" if self._playing else "KEY_PLAY"
            await self._run(lambda: self._send(key), BUTTONS)
            self._playing = not self._playing
            return {"ok": True}
        if cmd in SAM_KEYS:
            await self._run(lambda: self._send(SAM_KEYS[cmd]), BUTTONS)
            return {"ok": True}
        raise TVError(f"Frame doesn't support '{cmd}'")

    async def _switch_art(self, cmd) -> dict:
        """Ask over the art channel. That often doesn't open while an app is
        playing; a short power press switches between TV and art too."""
        asked, mode = self._mode
        fresh = time.time() - asked < 60
        sent = []

        def switch(art):
            on = art.get_artmode() in (True, "on")
            target = {"art_on": True, "art_off": False}.get(cmd, not on)
            if target != on:
                sent.append(target)
                if not art.set_artmode(target):
                    raise TVError(f"{self.cfg['name']} didn't confirm the "
                                  "switch. Check the TV, then try again.")
            return target

        if not (fresh and mode is None):  # else: just failed, don't wait again
            try:
                await asyncio.wait_for(self._art_lock.acquire(), 3)
                try:
                    target = await self._run(
                        lambda: self._art(switch, timeout=4), BUTTONS)
                finally:
                    self._art_lock.release()
                self._mode = (time.time(), "on" if target else "off")
                return {"ok": True, "art_mode": target}
            except Exception as e:
                if sent:  # it may still switch: a press could undo that
                    raise
                print(f"{self.id}: art channel: {type(e).__name__}", flush=True)
        was_art = fresh and mode in (True, "on")
        if cmd == "art_on" and was_art:
            return {"ok": True, "art_mode": True}
        if cmd == "art_off" and not was_art:
            raise TVError(f"{self.cfg['name']} didn't say whether it's "
                          "showing art. Try the Art Mode button.")
        await self._run(lambda: self._send("KEY_POWER"), BUTTONS)
        self._mode = (0.0, None)
        return {"ok": True, "via": "power key"}

    def _send(self, key):
        tv = self._tv()
        try:
            # The library sleeps 1 s after each key by default, which makes
            # held buttons queue up and keep going after release.
            tv.send_key(key, key_press_delay=0.05)
        finally:
            tv.close()

    def _hold(self, key, seconds):
        tv = self._tv()
        try:
            tv.hold_key(key, seconds)
        finally:
            tv.close()

    # Well-known Tizen app IDs, newest first. The TV is asked which one it
    # has, so launching these doesn't need app_list (which can hang).
    KNOWN_APPS = {"netflix": ("3201907018807", "11101200001"),
                  "youtube": ("111299001912",),
                  "stremio": ("IkWsFHtOY9.Stremio",),
                  "prime video": ("3201910019365", "3201512006785")}

    def _rest(self):
        from samsungframetv.rest import SamsungTVRest
        return SamsungTVRest(self.host, 8002, 4)

    def _find_known(self, name: str) -> str | None:
        """ID of a well-known app, if the TV confirms it is installed."""
        for app_id in self.KNOWN_APPS.get(name, ()):
            try:
                info = self._rest().rest_app_status(app_id)
            except Exception:
                continue
            if isinstance(info, dict) and "code" not in info and \
                    name in str(info.get("name", name)).lower():
                return app_id
        return None

    def _close_app(self) -> str:
        """The Frame doesn't say which app is open, so ask about each of the
        well-known ones: the one on screen, or else those still running."""
        found = []
        for ids in self.KNOWN_APPS.values():
            for app_id in ids:
                try:
                    info = self._rest().rest_app_status(app_id)
                except Exception:
                    continue
                if isinstance(info, dict) and "code" not in info and \
                        (info.get("visible") or info.get("running")):
                    found.append((app_id, info))
        found = [f for f in found if f[1].get("visible")] or found
        if not found:
            raise TVError("Couldn't find an open app. On the Frame this works "
                          "for Netflix, YouTube, Stremio and Prime Video.")
        for app_id, _ in found:
            reply = self._rest().rest_app_close(app_id)
            if isinstance(reply, dict) and reply.get("code"):
                raise TVError(f"{self.cfg['name']} couldn't close that app "
                              f"({reply.get('message') or reply['code']}).")
        return ", ".join(str(i.get("name", a)) for a, i in found)

    def _launch(self, app_id: str) -> None:
        tv = self._tv()
        try:
            self._wake_to_tv(tv)
            try:
                reply = self._rest().rest_app_run(app_id)
            except Exception:  # no usable REST answer: older launch method
                tv.run_app(app_id)
                return
            if isinstance(reply, dict) and reply.get("code"):
                raise TVError(f"{self.cfg['name']} couldn't open that app "
                              f"({reply.get('message') or reply['code']}).")
        finally:
            tv.close()

    def _dial_url(self) -> str | None:
        """Where the TV accepts DIAL launches. A search reply gives the
        address of a description, whose Application-URL header says where."""
        import urllib.request
        from urllib.parse import urlsplit
        ask = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\n"
               'MAN: "ssdp:discover"\r\nMX: 1\r\n'
               "ST: urn:dial-multiscreen-org:service:dial:1\r\n\r\n").encode()

        def ours(url):  # never follow a reply that points somewhere else
            parts = urlsplit(url)
            return parts.scheme == "http" and parts.hostname == self.host
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            for to in ("239.255.255.250", self.host):
                try:
                    sock.sendto(ask, (to, 1900))
                except OSError:
                    pass
            end = time.time() + 3
            while (left := end - time.time()) > 0:
                sock.settimeout(left)
                try:
                    data, sender = sock.recvfrom(4096)
                except OSError:
                    break
                found = re.search(r"^location:\s*(\S+)",
                                  data.decode(errors="ignore"), re.I | re.M)
                if sender[0] != self.host or not found or \
                        not ours(found[1]):
                    continue
                try:
                    with urllib.request.urlopen(found[1], timeout=4) as r:
                        url = r.headers.get("Application-URL", "")
                except OSError:
                    continue
                if ours(url):
                    return url.rstrip("/")
        return None

    def _netflix_title(self, netflix_id: str) -> str:
        import urllib.request
        link = f"m=https://www.netflix.com/watch/{netflix_id}&source_type=4"
        try:
            url = self._dial_url()
            if url:
                with urllib.request.urlopen(urllib.request.Request(
                        url + "/Netflix", data=link.encode(), method="POST",
                        headers={"Content-Type": "text/plain"}), timeout=8):
                    return "dial"
        except OSError as e:
            print(f"Netflix by DIAL: {e}", flush=True)
        app_id = self._find_known("netflix")
        if not app_id:
            raise TVError(f"Netflix isn't installed on {self.cfg['name']}")
        tv = self._tv()
        try:
            tv.run_app(app_id, "DEEP_LINK", link)
        finally:
            tv.close()
        return "deep_link"

    async def open_netflix(self, netflix_id, pick_profile=True):
        await self.wake()
        async with self.lock:
            via = await self._run(lambda: self._netflix_title(netflix_id),
                                  BUTTONS)
        return {"ok": True, "via": via}

    async def command(self, cmd, value=None):
        if cmd == "app_name":
            app_id = await self._run(
                lambda: self._find_known(str(value).lower()))
            if app_id:
                cmd, value = "app", app_id
        return await super().command(cmd, value)

    def _wake_to_tv(self, tv):
        """App list/launch hang or no-op in Art Mode. Exit to TV mode first."""
        try:
            def leave(art):
                on = art.get_artmode() in (True, "on")
                if on:
                    art.set_artmode(False)
                return on
            if self._art(leave, timeout=4):
                time.sleep(2.5)
        except Exception:
            pass

    async def apps_for_launch(self):
        apps = await self._app_list(wake=True)
        if not apps:
            raise TVError(f"{self.cfg['name']} didn't share its app list, so "
                          "that app can't be found by name.")
        return apps

    async def apps(self):
        return await self._app_list() or [
            {"id": ids[0], "name": name.title()}
            for name, ids in self.KNOWN_APPS.items()]

    async def _app_list(self, wake: bool = False) -> list:
        """The TV's list, else the last one it gave us, else []. Only
        wake=True (launching something) may leave Art Mode."""
        cache = DATA / f"{self.id}-apps.json"
        def fetch():
            tv = self._tv(timeout=10)
            try:
                if wake:
                    self._wake_to_tv(tv)
                elif self._probe()["power"] != "on":
                    return []
                return tv.app_list() or []
            finally:
                tv.close()
        try:
            raw = await asyncio.wait_for(self._run(fetch), timeout=12)
            apps = [{"id": a.get("appId"), "name": a.get("name", "?")}
                    for a in raw if a.get("appId")]
            if apps:
                cache.write_text(json.dumps(apps))
                return apps
        except Exception:
            pass
        if cache.exists():
            return json.loads(cache.read_text())
        return []

    async def pair(self, code=None):
        # Connecting with no token pops "Allow" on the TV (must be on, not
        # in Art Mode); the library saves the token to token_file. A token
        # we already have is checked first and replaced if rejected.
        # Long timeout: a human has to walk to the TV and tap Allow.
        def connect():
            from samsungframetv.connection import SamsungTVWSConnection
            from samsungframetv.exceptions import ChannelTimeoutError
            from websocket import WebSocketTimeoutException
            conn = SamsungTVWSConnection(
                self.host, endpoint="samsung.remote.control", port=8002,
                timeout=6, token_file=self._token_file, name="TV Remote")
            try:
                conn.pair(timeout=60)
            except (ChannelTimeoutError, WebSocketTimeoutException) as e:
                raise TVError("Allow wasn't pressed on the TV in time — "
                              "tap Pair to try again.") from e
        await self._run(connect)
        if self.paired():
            return {"state": "paired"}
        return {"state": "prompt_shown",
                "note": "Press Allow on the TV, then tap Pair again."}

    # ---- Art Mode ------------------------------------------------------
    def _art(self, fn, timeout=6):
        """Run fn on a direct art connection. (Going through SamsungTVWS costs
        an extra request each time and leaves the art socket open.)"""
        from samsungframetv.art import SamsungTVArt
        self._require_paired()
        art = SamsungTVArt(self.host, port=8002, timeout=timeout,
                           token_file=self._token_file, name="TV Remote")
        try:
            return fn(art)
        finally:
            art.close()

    async def _art_op(self, fn):
        async with self._art_lock:
            return await self._run(lambda: self._art(fn))

    async def art_state(self) -> dict:
        def fetch(art):
            items = art.available() or []
            current = art.get_current() or {}
            try:
                brightness = art.get_brightness()
            except Exception:
                brightness = None
            try:
                slideshow = art.get_slideshow_status() or {}
            except Exception:
                slideshow = {}
            state = rotation_state()
            in_rotation = {i: slug for slug, i in state["uploaded"].items()}
            return {
                "art_mode": art.get_artmode() in (True, "on"),
                "current": current.get("content_id"),
                "brightness": brightness,
                "slideshow": slideshow,
                "items": [{"id": i.get("content_id"),
                           "category": i.get("category_id"),
                           "matte": i.get("matte_id"),
                           # set for pieces that came from the collections
                           "slug": in_rotation.get(i.get("content_id")),
                           # Own uploads live in MY-C0002; SAM-* ids are
                           # Art Store pieces (subscription content).
                           "mine": i.get("category_id") == "MY-C0002"
                           or not str(i.get("content_id", ""))
                           .startswith("SAM-")}
                          for i in items if i.get("content_id")],
            }
        state = await self._art_op(fetch)
        # Have your own photos' thumbnails ready before you scroll to them.
        self._thumb_prefetch = [
            i["id"] for i in state["items"]
            if i["mine"] and not self._thumb_file(i["id"]).exists()]
        self._start_thumbs()
        return state

    def _thumb_file(self, content_id: str) -> Path:
        return DATA / "thumbs" / f"{content_id}.jpg"

    def _start_thumbs(self) -> None:
        if self._thumb_task is None or self._thumb_task.done():
            self._thumb_task = asyncio.create_task(self._fetch_thumbs())

    async def _fetch_thumbs(self) -> None:
        """Fetch thumbnails in batches, one connection per batch. Those the
        page is waiting for go before the prefetched ones."""
        await asyncio.sleep(0.05)  # let requests that arrive together join
        while self._thumb_wanted or self._thumb_prefetch:
            ids = list(self._thumb_wanted)[:12]
            while self._thumb_prefetch and len(ids) < 12:
                extra = self._thumb_prefetch.pop(0)
                if extra not in ids and not self._thumb_file(extra).exists():
                    ids.append(extra)
            got = {}
            try:
                if ids:
                    raw = await self._art_op(
                        lambda art: art.get_thumbnail_list(ids))
                    got = {name.rsplit(".", 1)[0]: bytes(data)
                           for name, data in raw.items()}
            except Exception:
                pass  # e.g. Art Store items the TV has no thumbnail for
            for content_id in ids:
                data = got.get(content_id, b"")
                if data:
                    file = self._thumb_file(content_id)
                    file.parent.mkdir(exist_ok=True)
                    file.write_bytes(data)
                waiter = self._thumb_wanted.pop(content_id, None)
                if waiter and not waiter.done():
                    waiter.set_result(data)

    async def art_thumbnail(self, content_id: str) -> bytes:
        cache = self._thumb_file(content_id)
        if cache.exists():
            return cache.read_bytes()
        waiter = self._thumb_wanted.get(content_id)
        if waiter is None:
            waiter = asyncio.get_running_loop().create_future()
            self._thumb_wanted[content_id] = waiter
        self._start_thumbs()
        return await asyncio.shield(waiter)

    async def art_select(self, content_id: str) -> dict:
        await self._art_op(lambda art: art.select_image(content_id, show=True))
        return {"ok": True}

    async def art_delete(self, ids: list) -> list:
        """Delete uploads; returns the IDs that are really gone."""
        def delete(art):
            art.delete_list(ids)
            # The TV's own answer differs per model, so look again.
            left = {i.get("content_id") for i in art.available() or []}
            return [i for i in ids if i not in left]
        gone = await self._art_op(delete)
        for content_id in gone:
            self._thumb_file(content_id).unlink(missing_ok=True)
        return gone

    async def art_ids(self) -> set:
        """IDs of everything on the Frame."""
        items = await self._art_op(lambda art: art.available())
        if not items and rotation_state()["uploaded"]:
            # Don't mistake a hiccup for "everything was deleted" and upload
            # the whole set again.
            raise TVError("The Frame didn't list its artwork")
        return {i.get("content_id") for i in items or []}

    async def art_rotate(self, favourites: dict, pick: str | None,
                         slideshow_minutes: int | None) -> list:
        """Apply a rotation over one connection. favourites: {id: on/off};
        pick: artwork to make current; slideshow_minutes: 0 = off, None =
        leave alone. Returns the favourites that were set."""
        def apply(art):
            done = []
            for content_id, on in favourites.items():
                try:
                    art.set_favourite(content_id, "on" if on else "off")
                    done.append(content_id)
                except Exception as e:
                    print(f"favourite {content_id}: {e}", flush=True)
            if slideshow_minutes is not None:
                art.set_slideshow_status(duration=slideshow_minutes,
                                         type=True, category=4)
            if pick:
                # While someone is watching TV, change the artwork without
                # switching the screen to it.
                in_art_mode = art.get_artmode() in (True, "on")
                art.select_image(pick, show=in_art_mode)
            return done
        return await self._art_op(apply)

    async def art_upload(self, data: bytes, filename: str,
                         matte: str = "shadowbox_polar",
                         show: bool = True) -> dict:
        ext = filename.rsplit(".", 1)[-1].lower() if "." in filename else "jpg"
        if ext not in ("jpg", "jpeg", "png"):
            raise TVError("Frame accepts JPG or PNG photos.")
        import artfetch
        try:
            data, ext = await self._run(
                lambda: artfetch.prepare_photo(data, ext))
        except Exception as e:
            raise TVError("That file couldn't be read as a photo.") from e
        def up(art):
            # Returns the content id as a string, or None if the TV didn't
            # confirm the upload in time.
            content_id = art.upload(data, matte=matte, portrait_matte=matte,
                                    file_type=ext)
            if content_id and show:
                art.select_image(content_id, show=True)
            return {"ok": True, "content_id": content_id}
        return await self._art_op(up)

    async def art_settings(self, body: dict) -> dict:
        def apply(art):
            if "brightness" in body:
                art.set_brightness(int(body["brightness"]))
            if "matte" in body:
                current = (art.get_current() or {}).get("content_id")
                if current:
                    art.change_matte(current, body["matte"])
            if "slideshow_minutes" in body:
                minutes = int(body["slideshow_minutes"])
                # category: 2 = my photos, 4 = favourites (seasonal set)
                art.set_slideshow_status(
                    duration=minutes, type=True,
                    category=int(body.get("slideshow_category", 2)))
            if "motion_sensitivity" in body:
                art.set_motion_sensitivity(int(body["motion_sensitivity"]))
            return {"ok": True}
        return await self._art_op(apply)


# ---- LG webOS --------------------------------------------------------------

LG_BUTTONS = {
    "up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT",
    "ok": "ENTER", "back": "BACK", "home": "HOME", "menu": "MENU",
    "exit": "EXIT", "info": "INFO", "guide": "GUIDE", "captions": "CC",
    "red": "RED", "green": "GREEN", "yellow": "YELLOW", "blue": "BLUE",
    **{f"digit_{d}": str(d) for d in range(10)},
}


class LGTV(BaseTV):
    def __init__(self, cfg):
        super().__init__(cfg)
        self._client = None
        self._playing = True  # a guess, for apps that don't report it

    def close(self) -> None:
        if self._client is not None:
            asyncio.ensure_future(self._client.disconnect())
            self._client = None

    @property
    def _key_file(self): return DATA / f"{self.id}-client-key.txt"

    def paired(self) -> bool:
        return self._key_file.exists() and bool(self._key_file.read_text().strip())

    async def _connect(self):
        from aiowebostv import WebOsClient
        if self._client is not None and self._client.is_connected():
            return self._client
        key = self._key_file.read_text().strip() if self.paired() else None
        self._client = WebOsClient(self.host, key)
        await asyncio.wait_for(self._client.connect(), 12)
        if self._client.client_key and self._client.client_key != key:
            self._key_file.write_text(self._client.client_key)
            self._key_file.chmod(0o600)
        return self._client

    async def _status(self) -> dict:
        if not await tcp_reachable(self.host, 3001) and \
           not await tcp_reachable(self.host, 3000):
            return {"reachable": False, "power": "off"}
        client = await self._connect()
        vol = await client.get_volume()
        muted = await client.get_muted()
        app = await client.get_current_app()
        return {"reachable": True, "power": "on",
                "volume": vol, "muted": muted, "app": app or ""}

    async def _command(self, cmd, value=None):
        if cmd == "power_on":
            if self.mac:
                wake_on_lan(self.mac)
                return {"ok": True, "note": "wake sent"}
            raise TVError("LG needs its MAC address in config to wake "
                          "(pair once while on and it is learned automatically).")
        client = await self._connect()
        if cmd == "power_off" or cmd == "power_toggle":
            await client.power_off()
        elif cmd == "screen_off":
            # A toggle, so the same button brings the picture back.
            await client.set_screen_state(not client.tv_state.is_screen_on)
        elif cmd == "volume_up":
            await client.volume_up()
        elif cmd == "volume_down":
            await client.volume_down()
        elif cmd == "mute":
            await client.set_mute(not await client.get_muted())
        elif cmd in ("mute_on", "mute_off"):
            await client.set_mute(cmd == "mute_on")
        elif cmd == "volume_set":
            await client.set_volume(value)
        elif cmd == "channel_up":
            await client.channel_up()
        elif cmd == "channel_down":
            await client.channel_down()
        elif cmd == "play":
            await client.play()
        elif cmd == "pause":
            await client.pause()
        elif cmd == "play_pause":
            # LG has no combined key: ask what the app is doing. Apps that
            # don't say get the opposite of what we sent last.
            states = [m.get("playState") for m in
                      client.tv_state.media_state or [] if m.get("playState")]
            playing = "playing" in states if states else self._playing
            await (client.pause() if playing else client.play())
            self._playing = not playing
        elif cmd == "stop":
            await client.stop()
        elif cmd == "rewind":
            await client.rewind()
        elif cmd == "fast_forward":
            await client.fast_forward()
        elif cmd == "app":
            await client.launch_app(str(value))
        elif cmd == "close_app":
            app = await client.get_current_app()
            if not app or re.search(r"\.(home|livetv|hdmi\d+)$", app):
                raise TVError(f"No app is open on {self.cfg['name']}")
            await client.close_app(app)
        elif cmd == "input":
            await client.set_input(str(value))
        elif cmd == "text":
            await client.request(
                "com.webos.service.ime/insertText",
                {"text": str(value), "replace": True})
        elif cmd == "text_enter":
            await client.request("com.webos.service.ime/sendEnterKey")
        elif cmd in LG_BUTTONS:
            await client.button(LG_BUTTONS[cmd])
        else:
            raise TVError(f"LG doesn't support '{cmd}'")
        return {"ok": True}

    async def apps(self):
        client = await self._connect()
        raw = await client.get_apps_all() or {}
        apps = raw.get("apps", []) if isinstance(raw, dict) else raw
        return [{"id": a.get("id"), "name": a.get("title", "?")}
                for a in apps if a.get("id") and not a.get("hidden")]

    async def inputs(self):
        client = await self._connect()
        raw = await client.get_inputs() or {}
        devices = raw.get("devices", []) if isinstance(raw, dict) else raw
        return [{"id": d.get("id"), "name": d.get("label") or d.get("id")}
                for d in devices if d.get("id")]

    async def pair(self, code=None):
        client = await self._connect()  # pops the pairing prompt on the TV
        # Learn MACs for Wake-on-LAN while we can.
        try:
            macs = client.mac_addresses or {}
            first = next(iter(macs.values()), "")
            if first and not self.mac:
                self.mac = first
                self.cfg["mac"] = first
                save_config()
        except Exception:
            pass
        return {"state": "paired" if self.paired() else "prompt_shown",
                "note": "Accept the pairing prompt on the TV."}


# ---- demo adapter (UI preview with no TVs) ---------------------------------


class DemoTV(BaseTV):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.state = {"power": "on", "volume": 18, "muted": False, "app": "Netflix"}
        self.demo_uploads = set()
        self.demo_deleted = set()

    def paired(self):
        return True

    async def _status(self):
        return {"reachable": True, **self.state}

    async def _command(self, cmd, value=None):
        s = self.state
        if cmd == "power_on": s["power"] = "on"
        elif cmd == "power_off": s["power"] = "off"
        elif cmd == "art_on": s["power"] = "art"
        elif cmd == "art_off": s["power"] = "on"
        elif cmd == "art_toggle": s["power"] = "on" if s["power"] == "art" else "art"
        elif cmd == "volume_up": s["volume"] = min(100, s["volume"] + 1)
        elif cmd == "volume_down": s["volume"] = max(0, s["volume"] - 1)
        elif cmd == "mute": s["muted"] = not s["muted"]
        elif cmd in ("mute_on", "mute_off"): s["muted"] = cmd == "mute_on"
        elif cmd == "volume_set": s["volume"] = value
        elif cmd == "app": s["app"] = str(value)
        elif cmd == "close_app": s["app"] = "Home"
        return {"ok": True, "demo": True, "command": cmd}

    async def apps(self):
        return [{"id": n, "name": n} for n in
                ("Stremio", "Netflix", "YouTube", "Disney+", "Hulu",
                 "Prime Video", "Max")]

    async def inputs(self):
        return [{"id": f"HDMI_{i}", "name": f"HDMI {i}"} for i in range(1, 5)]

    async def pair(self, code=None):
        return {"state": "paired"}

    async def open_stremio(self, uri, pick_profile=True):
        if self.cfg["brand"] != "onn":
            return await super().open_stremio(uri)
        return await self.command("app", uri)

    async def open_netflix(self, netflix_id, pick_profile=True):
        if self.cfg["brand"] == "lg":
            return await super().open_netflix(netflix_id)
        return await self.command("app", f"netflix {netflix_id}")

    # Demo Art Mode so the panel can be previewed without the Frame.
    async def art_state(self):
        return {"art_mode": self.state["power"] == "art",
                "current": "DEMO-1", "brightness": 5, "slideshow": {},
                "items": [{"id": f"DEMO-{i}", "category": "MY-C0002",
                           "matte": "shadowbox_polar", "mine": True,
                           "slug": None}
                          for i in range(1, 9)
                          if f"DEMO-{i}" not in self.demo_deleted]}

    async def art_thumbnail(self, content_id):
        hue = (hash(content_id) % 360)
        svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="320" '
               f'height="180"><defs><linearGradient id="g" x1="0" y1="0" '
               f'x2="1" y2="1"><stop offset="0" '
               f'stop-color="hsl({hue},60%,45%)"/><stop offset="1" '
               f'stop-color="hsl({(hue + 80) % 360},60%,25%)"/>'
               f'</linearGradient></defs><rect width="320" height="180" '
               f'fill="url(#g)"/></svg>')
        return svg.encode()

    async def art_select(self, content_id):
        self.state["power"] = "art"
        return {"ok": True, "demo": True}

    async def art_delete(self, ids):
        self.demo_deleted |= set(ids)
        self.demo_uploads -= set(ids)
        return ids

    async def art_ids(self):
        return set(self.demo_uploads)

    async def art_rotate(self, favourites, pick, slideshow_minutes):
        return list(favourites)

    async def art_upload(self, data, filename, matte="shadowbox_polar",
                         show=True):
        self.demo_uploads.add("DEMO-" + filename.rsplit(".", 1)[0])
        return {"ok": True, "demo": True,
                "content_id": "DEMO-" + filename.rsplit(".", 1)[0]}

    async def art_settings(self, body):
        return {"ok": True, "demo": True}


ADAPTERS = {"onn": OnnTV, "samsung": SamsungTV, "lg": LGTV}
TVS: dict[str, BaseTV] = {}


def build_tvs():
    for tv in TVS.values():
        tv.close()
    TVS.clear()
    for cfg in CONFIG["tvs"]:
        cls = DemoTV if DEMO else ADAPTERS[cfg["brand"]]
        TVS[cfg["id"]] = cls(cfg)


def save_config():
    CONFIG_PATH.write_text(json.dumps(CONFIG, indent=2))


build_tvs()

# ---------------------------------------------------------------- HTTP API


def check_token(request) -> None:
    token = CONFIG.get("token") or ""
    # Pictures can't send a header, so the page also keeps it in a cookie.
    # Assistants connecting to /mcp send it as a standard bearer token.
    auth = request.headers.get("Authorization", "")
    given = request.headers.get("X-Remote-Token") or \
        (auth[7:].strip() if auth[:7].lower() == "bearer " else "") or \
        unquote(request.cookies.get("remoteToken", ""))
    if token and not hmac.compare_digest(given.encode(), token.encode()):
        raise web.HTTPUnauthorized(text=json.dumps({"error": "bad token"}),
                                   content_type="application/json")


@web.middleware
async def own_page_only(request, handler):
    """Stop other websites from sending commands through your browser. Their
    requests carry an Origin but can't add our header; scripts and curl send
    no Origin and are unaffected."""
    if request.method == "POST" and "Origin" in request.headers and \
            "X-Remote-Token" not in request.headers:
        return web.json_response({"error": "not allowed from another site"},
                                 status=403)
    return await handler(request)


def tv_or_404(request) -> BaseTV:
    tv = TVS.get(request.match_info["id"])
    if tv is None:
        raise web.HTTPNotFound(text=json.dumps({"error": "unknown tv"}),
                               content_type="application/json")
    return tv


async def describe_tvs() -> list:
    async def describe(tv):
        entry = tv.public()
        entry["status"] = await tv.status() if tv.configured else {
            "reachable": False, "power": "unconfigured", "paired": False}
        timer = SLEEP.get(tv.id)
        entry["sleep_minutes"] = max(1, math.ceil(
            (timer["at"] - time.time()) / 60)) if timer else None
        return entry
    # All at once, so one slow TV doesn't hold up the others.
    return await asyncio.gather(*map(describe, list(TVS.values())))


async def handle_tvs(request):
    check_token(request)
    return web.json_response({"tvs": await describe_tvs(), "demo": DEMO})


# ---- sleep timer: tv id -> {"at": time, "task": task}. The deadlines are
# saved, so restarting the bridge (an update, a reboot) keeps the timer.
SLEEP: dict[str, dict] = {}
SLEEP_FILE = DATA / "sleep-timers.json"


def save_sleep() -> None:
    try:
        SLEEP_FILE.write_text(json.dumps(
            {tv_id: t["at"] for tv_id, t in SLEEP.items()}))
    except OSError as e:
        print(f"sleep timer save: {e!r}", flush=True)


def restore_sleep() -> None:
    """Re-arm saved timers at startup. One that ran out while the bridge
    was down fires at once if it is only just past; a long-stale one is
    dropped, so a TV turned on days later is not switched off."""
    try:
        saved = json.loads(SLEEP_FILE.read_text())
    except (OSError, ValueError):
        return
    now = time.time()
    for tv_id, at in saved.items():
        if tv_id not in TVS or type(at) not in (int, float):
            continue
        if at < now - 900:
            continue
        SLEEP[tv_id] = {"at": at, "task": asyncio.create_task(
            sleep_then_off(tv_id, max(0.0, at - now)))}
    save_sleep()  # forget whatever was dropped


async def sleep_then_off(tv_id: str, seconds: float) -> None:
    try:
        await asyncio.sleep(seconds)
        for attempt in range(3):
            tv = TVS[tv_id]  # looked up now: saving Setup replaces it
            try:
                power = (await tv.status(fresh=True)).get("power")
                # Already off, or the Frame showing art: a power press could
                # switch it on, or take the art away.
                if power in ("off", "standby", "art"):
                    return
                await asyncio.wait_for(tv.command("power_off"), 20)
                ACTIVITY.add("sleep timer", tv.cfg["name"], "power_off")
                return
            except Exception as e:
                print(f"sleep timer, {tv_id}, try {attempt + 1}: {e!r}",
                      flush=True)
                await asyncio.sleep(10)
    finally:
        if SLEEP.get(tv_id, {}).get("task") is asyncio.current_task():
            del SLEEP[tv_id]
            save_sleep()


def set_sleep(tv, minutes) -> None:
    """Start or replace a TV's timer; 0 cancels it."""
    if type(minutes) not in (int, float) or not 0 <= minutes <= 720:
        raise TVError("minutes must be 0 to 720")
    old = SLEEP.pop(tv.id, None)
    if old:
        old["task"].cancel()
    if minutes:
        SLEEP[tv.id] = {
            "at": time.time() + minutes * 60,
            "task": asyncio.create_task(sleep_then_off(tv.id, minutes * 60))}
    save_sleep()


async def handle_sleep(request):
    """{"minutes": 30} starts or replaces the timer, 0 cancels it."""
    check_token(request)
    tv = tv_or_404(request)
    minutes = (await request.json()).get("minutes")
    try:
        set_sleep(tv, minutes)
    except TVError as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response({"ok": True, "minutes": minutes})


async def handle_command(request):
    check_token(request)
    tv = tv_or_404(request)
    body = await request.json()
    cmd, value = body.get("command"), body.get("value")
    if not cmd:
        return web.json_response({"error": "command required"}, status=400)
    try:
        result = await asyncio.wait_for(tv.command(cmd, value), 20)
    except TVError as e:
        return web.json_response({"error": str(e)}, status=502)
    except asyncio.TimeoutError:
        return web.json_response(
            {"error": f"{tv.cfg['name']} didn't respond — is it on?"}, status=504)
    except Exception as e:
        return web.json_response({"error": explain(e)},
                                 status=502)
    return web.json_response(result)


async def handle_apps(request):
    check_token(request)
    tv = tv_or_404(request)
    try:
        return web.json_response({"apps": await asyncio.wait_for(tv.apps(), 15)})
    except Exception as e:
        return web.json_response({"error": explain(e), "apps": []}, status=502)


async def handle_inputs(request):
    check_token(request)
    tv = tv_or_404(request)
    try:
        return web.json_response(
            {"inputs": await asyncio.wait_for(tv.inputs(), 15)})
    except Exception as e:
        return web.json_response({"error": explain(e), "inputs": []}, status=502)


async def handle_pair(request):
    check_token(request)
    tv = tv_or_404(request)
    body = await request.json() if request.can_read_body else {}
    try:
        # Longer than the 60 s the Frame's Allow prompt gets.
        result = await asyncio.wait_for(tv.pair(body.get("code")), 80)
    except TVError as e:
        return web.json_response({"error": str(e)}, status=502)
    except Exception as e:
        return web.json_response({"error": explain(e)},
                                 status=502)
    return web.json_response(result)


async def handle_config(request):
    """Let the UI fill in host/MAC/room without editing files by hand."""
    check_token(request)
    body = await request.json()
    for cfg in CONFIG["tvs"]:
        if cfg["id"] == body.get("id"):
            for field in ("host", "mac", "room", "name"):
                if field in body:
                    cfg[field] = str(body[field]).strip()
            save_config()
            build_tvs()
            return web.json_response({"ok": True})
    return web.json_response({"error": "unknown tv"}, status=404)


async def handle_art(request):
    check_token(request)
    tv = tv_or_404(request)
    if not hasattr(tv, "art_state"):
        return web.json_response({"error": "Art Mode is Frame-only"},
                                 status=400)
    try:
        return web.json_response(
            await asyncio.wait_for(tv.art_state(), 25))
    except Exception as e:
        return web.json_response({"error": explain(e)},
                                 status=502)


async def handle_art_thumb(request):
    check_token(request)
    tv = tv_or_404(request)
    content_id = request.match_info["content_id"]
    # The ID becomes a file name, so allow nothing that could leave the folder.
    if not hasattr(tv, "art_thumbnail") or \
            not re.fullmatch(r"[\w-]{1,64}", content_id):
        raise web.HTTPNotFound()
    try:
        data = await asyncio.wait_for(tv.art_thumbnail(content_id), 60)
    except Exception:
        raise web.HTTPNotFound()
    if not data:
        raise web.HTTPNotFound()
    ctype = "image/svg+xml" if data[:1] == b"<" else "image/jpeg"
    return web.Response(body=data, content_type=ctype,
                        headers={"Cache-Control": "max-age=86400"})


async def handle_art_select(request):
    check_token(request)
    tv = tv_or_404(request)
    body = await request.json()
    try:
        return web.json_response(await asyncio.wait_for(
            tv.art_select(body["id"]), 25))
    except Exception as e:
        return web.json_response({"error": explain(e)}, status=502)


async def handle_art_upload(request):
    check_token(request)
    tv = tv_or_404(request)
    reader = await request.multipart()
    data, filename, matte = b"", "photo.jpg", "shadowbox_polar"
    async for part in reader:
        if part.name == "photo":
            filename = part.filename or filename
            data = await part.read()
        elif part.name == "matte":
            matte = (await part.text()).strip() or matte
    if not data:
        return web.json_response({"error": "no photo received"}, status=400)
    try:
        return web.json_response(await asyncio.wait_for(
            tv.art_upload(data, filename, matte), 90))
    except TVError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        return web.json_response({"error": explain(e)},
                                 status=502)


async def handle_art_delete(request):
    """Delete own uploads from the Frame. Art Store pieces are refused."""
    check_token(request)
    tv = tv_or_404(request)
    if not hasattr(tv, "art_delete"):
        return web.json_response({"error": "Art Mode is Frame-only"},
                                 status=400)
    ids = (await request.json()).get("ids")
    if not (isinstance(ids, list) and 0 < len(ids) <= 200 and all(
            isinstance(i, str) and re.fullmatch(r"[\w-]{1,64}", i)
            and not i.startswith("SAM-") for i in ids)):
        return web.json_response(
            {"error": "Only your own uploads can be deleted"}, status=400)
    try:
        gone = await asyncio.wait_for(tv.art_delete(ids), 40)
    except Exception as e:
        return web.json_response({"error": explain(e)},
                                 status=502)
    if tv is rotation_tv():
        # Leave deleted pieces out, or the rotation would bring them back.
        state = rotation_state()
        slugs = [k for k, v in state["uploaded"].items() if v in gone]
        update_rotation(
            uploaded={k: v for k, v in state["uploaded"].items()
                      if k not in slugs},
            favourited=[i for i in state["favourited"] if i not in gone],
            hidden=sorted({*state["hidden"], *slugs}))
    return web.json_response({"ok": True, "deleted": gone})


async def handle_art_settings(request):
    check_token(request)
    tv = tv_or_404(request)
    body = await request.json()
    try:
        return web.json_response(await asyncio.wait_for(
            tv.art_settings(body), 25))
    except Exception as e:
        return web.json_response({"error": explain(e)}, status=502)


async def handle_public_art(request):
    check_token(request)
    import artfetch
    packs = artfetch.packs()
    sets = [*packs, *artfetch.COLLECTIONS, *artfetch.SEASONS]
    own = [e for _, entries in packs.values() for e in entries]
    return web.json_response({
        "sets": [{"key": k, "name": artfetch.set_name(k),
                  "season": k in artfetch.SEASONS, "own": k in packs,
                  "slugs": [e["slug"] for e in {
                      e["slug"]: e for fill in (True, False)
                      for e in artfetch.pieces_for(k, fill)}.values()]}
                 for k in sets],
        "art": [{"slug": e["slug"], "title": e["title"],
                 "artist": e["artist"],
                 "own": "file" in e, "wide": "focus" in e,
                 "fills": "file" in e or e["slug"] in artfetch.FILLS}
                for e in [*artfetch.CURATED, *own]]})


async def handle_public_thumb(request):
    import artfetch
    try:
        data = await asyncio.wait_for(asyncio.get_running_loop()
                                      .run_in_executor(
                                          PREVIEWS, artfetch.thumbnail,
                                          request.match_info["slug"]), 60)
    except Exception as e:
        print(f"no preview of {request.match_info['slug']!r}: {e!r}",
              flush=True)
        raise web.HTTPNotFound()
    return web.Response(body=data, content_type="image/jpeg",
                        headers={"Cache-Control": "max-age=604800"})


async def show_piece(tv, slug: str) -> dict:
    """Show a catalog piece, the same picture as the rotation uses: it is
    downloaded and uploaded only if the Frame doesn't have it."""
    import artfetch
    entry = artfetch.entry_for(slug)  # unknown names stop here
    content_id = await ensure_uploaded(tv, slug, await tv.art_ids())
    # Choosing a piece also brings it back into the rotation.
    update_rotation(hidden=[h for h in rotation_state()["hidden"]
                            if h != slug])
    await tv.art_select(content_id)
    return {"ok": True, "content_id": content_id, "title": entry["title"],
            "artist": entry["artist"]}


async def handle_fetch_public(request):
    """Download a public-domain work, format it for the Frame, upload it."""
    check_token(request)
    tv = tv_or_404(request)
    if not hasattr(tv, "art_upload"):
        return web.json_response({"error": "Art Mode is Frame-only"},
                                 status=400)
    body = await request.json()
    slug, mode = body.get("slug"), body.get("mode", "auto")
    import artfetch
    if mode not in ("auto", "crop", "matte"):
        return web.json_response({"error": "unknown format"}, status=400)
    try:
        if mode == "auto" and tv is rotation_tv():
            result = resolved = await show_piece(tv, slug)
        else:
            data, resolved = await asyncio.wait_for(
                asyncio.get_running_loop().run_in_executor(
                    DOWNLOADS, artfetch.fetch_formatted, slug, mode), 180)
            # Already formatted to 3840x2160, so no TV-side matte.
            result = await tv.art_upload(data, f"{slug}.jpg", matte="none")
    except Exception as e:
        return web.json_response({"error": explain(e)},
                                 status=502)
    return web.json_response({**result, "title": resolved["title"],
                              "artist": resolved["artist"]})


# ---------------------------------------------------------------- seasonal
# Rotation: the Frame shows the current season's public-domain set.
# Pieces are uploaded once and reused. Daily mode makes a different piece
# current each day; slideshow mode marks the set as favourites and lets the
# Frame rotate those. The work runs in the background (ROTATION_JOB).

ROTATION_FILE = DATA / "art-rotation.json"
OWN_AT_ONCE = 24  # pieces of a collection of your own on the Frame at a time


def season_for(month: int) -> str:
    return ("winter", "winter", "spring", "spring", "spring", "summer",
            "summer", "summer", "autumn", "autumn", "autumn",
            "holidays")[month - 1]  # December: the Christmas collection


def rotation_state() -> dict:
    import datetime
    state = {"enabled": False, "cadence": "daily", "slideshow_minutes": 60,
             "override": None, "uploaded": {}, "last_season": None,
             "last_date": None, "current_slug": None,
             "offset": 0,          # how often "Rotate now" skipped ahead
             "favourited": [],     # IDs we marked as favourites
             "slideshow_on": False,  # we started the Frame's slideshow
             "fill_only": True,    # leave out pieces that need a mat
             "hidden": [],         # deleted by the user: leave out
             "formats": {}}        # slug -> FORMAT_VERSION it was made with
    if ROTATION_FILE.exists():
        state.update(json.loads(ROTATION_FILE.read_text()))
    today = datetime.date.today()
    state["season"] = state["override"] or season_for(today.month)
    state["today"] = today.isoformat()
    return state


def save_rotation(state: dict) -> None:
    keep = {k: state[k] for k in
            ("enabled", "cadence", "slideshow_minutes", "override",
             "uploaded", "last_season", "last_date", "current_slug",
             "offset", "favourited", "slideshow_on", "hidden", "formats",
             "fill_only")}
    ROTATION_FILE.write_text(json.dumps(keep, indent=2))


def update_rotation(**changes) -> None:
    """Change some fields on disk, keeping whatever else was saved while a
    long rotation was running (e.g. the user turning it off)."""
    state = rotation_state()
    state.update(changes)
    save_rotation(state)


_upload_lock = asyncio.Lock()  # so nothing is uploaded twice at once


def rotation_tv() -> BaseTV | None:
    return next((tv for tv in TVS.values()
                 if tv.cfg.get("brand") == "samsung"), None)


async def ensure_uploaded(tv: BaseTV, slug: str, on_tv: set) -> str:
    """The content ID of a public-domain piece, uploading it (without showing
    it) only if the Frame doesn't have it."""
    import artfetch
    data, _ = await asyncio.get_running_loop().run_in_executor(
        DOWNLOADS, artfetch.fetch_formatted, slug, "auto")
    async with _upload_lock:
        content_id = rotation_state()["uploaded"].get(slug)
        # on_tv may be slightly old; an ID recorded since then isn't in it,
        # but was just uploaded.
        current = rotation_state()["formats"].get(slug) == \
            artfetch.FORMAT_VERSION
        if content_id and current and (
                content_id in on_tv or content_id in _new_ids):
            return content_id
        outdated = content_id if content_id in on_tv else None
        result = await tv.art_upload(data, f"{slug}.jpg", matte="none",
                                     show=False)
        content_id = result.get("content_id")
        if not content_id:
            raise TVError("the Frame didn't confirm the upload")
        _new_ids.add(content_id)
        # Saved right away: a later failure must not cause a re-upload.
        update_rotation(uploaded={**rotation_state()["uploaded"],
                                  slug: content_id},
                        formats={**rotation_state()["formats"],
                                 slug: artfetch.FORMAT_VERSION})
        if outdated:
            # Replace our own older version of this picture, now that the new
            # one is safely there.
            try:
                await tv.art_delete([outdated])
            except Exception as e:
                print(f"old version of {slug} not removed: {e}", flush=True)
        return content_id


_new_ids: set = set()


async def rotate_art(progress=lambda text: None) -> dict:
    """Bring the Frame in line with the rotation settings."""
    import artfetch
    import datetime
    loop = asyncio.get_running_loop()
    tv = rotation_tv()
    if tv is None:
        raise TVError("No Frame is set up")
    season = rotation_state()["season"]  # or the chosen collection
    hidden = rotation_state()["hidden"]
    pieces = [e for e in artfetch.pieces_for(season, rotation_state()["fill_only"])
              if e["slug"] not in hidden]
    if not pieces:
        raise TVError("Every piece in this set was deleted — tap one below "
                      "to bring it back")
    if season.startswith("my-") and len(pieces) > OWN_AT_ONCE:
        # Hundreds of uploads would swamp the Frame: a group at a time, the
        # next group when this one has been shown.
        groups = math.ceil(len(pieces) / OWN_AT_ONCE)
        group = datetime.date.today().toordinal() // OWN_AT_ONCE % groups
        pieces = pieces[group * OWN_AT_ONCE:][:OWN_AT_ONCE]

    # Downloads don't need the TV. One bad piece doesn't stop the others.
    ready, skipped = [], []
    for n, entry in enumerate(pieces, 1):
        progress(f"Preparing artwork {n} of {len(pieces)}")
        try:
            await loop.run_in_executor(DOWNLOADS, artfetch.fetch_formatted,
                                       entry["slug"], "auto")
            ready.append(entry)
        except Exception as e:
            print(f"rotation: {entry['slug']} skipped: {e}", flush=True)
            skipped.append(entry["title"])
    if not ready:
        raise TVError("Couldn't download any artwork — is the bridge online?")

    status = await tv.status(fresh=True)
    if status.get("power") not in ("on", "art"):
        raise TVError("Waiting for the Frame to be on or in Art Mode")
    on_tv = await tv.art_ids()
    _new_ids.clear()
    ids = {}
    for n, entry in enumerate(ready, 1):
        progress(f"Checking the Frame, piece {n} of {len(ready)}")
        try:
            ids[entry["slug"]] = await ensure_uploaded(
                tv, entry["slug"], on_tv)
        except Exception as e:
            print(f"rotation: {entry['slug']} upload: {e}", flush=True)
            skipped.append(entry["title"])
    if not ids:
        raise TVError("The Frame didn't accept any of the artwork")

    progress("Updating the Frame")
    state = rotation_state()  # settings may have changed meanwhile
    today = datetime.date.today()
    slideshow = state["cadence"] == "slideshow"
    # Only the changes: favourites from last season go, new ones come.
    mine = set(state["favourited"])
    wanted = set(ids.values()) if slideshow else set()
    changes = {i: i in wanted for i in sorted(mine ^ wanted)}
    pick, minutes = None, None
    if slideshow:
        minutes = int(state["slideshow_minutes"])
    else:
        slugs = list(ids)
        pick = slugs[(today.toordinal() + state["offset"]) % len(slugs)]
        if state["slideshow_on"]:
            minutes = 0
    done = await tv.art_rotate(changes, ids.get(pick), minutes)
    for content_id in done:
        (mine.add if changes[content_id] else mine.discard)(content_id)
    if slideshow or pick != state["current_slug"] or done:
        ACTIVITY.add("art rotation", tv.cfg["name"], "started its slideshow"
                     if slideshow else "set artwork: " + next(
                         e["title"] for e in ready if e["slug"] == pick))
    update_rotation(last_season=season, last_date=today.isoformat(),
                    current_slug=pick, favourited=sorted(mine),
                    slideshow_on=slideshow)
    return {"season": season, "current_slug": pick, "skipped": skipped}


async def stop_rotation() -> None:
    """After turning the rotation off: end the slideshow if we started it."""
    tv = rotation_tv()
    if tv is not None and rotation_state()["slideshow_on"]:
        await tv.art_rotate({}, None, 0)
        update_rotation(slideshow_on=False)


# One background job at a time; asking again while it runs repeats it after.
ROTATION_JOB: dict = {"running": False, "step": "", "error": None,
                      "skipped": [], "again": None, "task": None}


def start_rotation_job(manual: bool = False) -> None:
    job = ROTATION_JOB
    if job["running"]:
        job["again"] = bool(job["again"]) or manual
        return
    job.update(running=True, step="Starting", error=None, skipped=[],
               again=None)
    job["task"] = asyncio.create_task(_rotation_job(manual))


async def _rotation_job(manual: bool) -> None:
    job = ROTATION_JOB

    def progress(text):
        job["step"] = text
    try:
        while True:
            job["error"] = None
            try:
                if manual or rotation_state()["enabled"]:
                    job["skipped"] = (await rotate_art(progress))["skipped"]
                else:
                    await stop_rotation()
            except Exception as e:
                job["error"] = explain(e)
            if job["again"] is None:
                break
            manual, job["again"] = job["again"], None
    finally:
        job.update(running=False, step="")


async def rotation_loop(app):
    """Checks often, so the day's piece appears soon after the Frame comes on;
    a check costs nothing unless something is due."""
    await asyncio.sleep(20)
    last_error = None
    while True:
        try:
            state = rotation_state()
            due = state["enabled"] and (
                state["last_season"] != state["season"]
                or state["last_date"] != state["today"])
            if due and not ROTATION_JOB["running"]:
                start_rotation_job()
                await ROTATION_JOB["task"]
                error = ROTATION_JOB["error"]
                if error and error != last_error:
                    print(f"seasonal rotation: {error}", flush=True)
                    ACTIVITY.add("art rotation", "", "update", error)
                last_error = error
        except Exception as e:
            print(f"seasonal rotation: {e}", flush=True)
        await asyncio.sleep(300)


def job_status() -> dict:
    return {k: ROTATION_JOB[k] for k in
            ("running", "step", "error", "skipped")}


async def handle_rotation_get(request):
    check_token(request)
    import artfetch
    state = rotation_state()
    state["pieces"] = [
        {"slug": e["slug"], "title": e["title"], "artist": e["artist"],
         "hidden": e["slug"] in state["hidden"]}
        for e in artfetch.pieces_for(state["season"], state["fill_only"])]
    state["set_name"] = artfetch.set_name(state["season"])
    state["job"] = job_status()
    return web.json_response(state)


async def handle_rotation_post(request):
    """Save settings; the Frame is updated in the background."""
    check_token(request)
    body = await request.json()
    try:
        change_rotation(body)
    except TVError as e:
        return web.json_response({"error": str(e)}, status=400)
    return web.json_response({"ok": True, "job": job_status()})


def change_rotation(body: dict) -> None:
    import artfetch
    changes = {k: body[k] for k in
               ("enabled", "cadence", "slideshow_minutes", "override",
                "fill_only")
               if k in body}
    if not (isinstance(changes.get("enabled", True), bool)
            and isinstance(changes.get("fill_only", True), bool)
            and changes.get("cadence", "daily") in ("daily", "slideshow")
            and changes.get("slideshow_minutes", 60) in
            (3, 15, 60, 720, 1440)
            and changes.get("override") in (
                None, *artfetch.SEASONS, *artfetch.COLLECTIONS,
                *artfetch.packs())):
        raise TVError("invalid setting")
    update_rotation(**changes)
    start_rotation_job()


async def handle_rotate_now(request):
    """Skip ahead to the next piece, in the background."""
    check_token(request)
    tv = tv_or_404(request)
    if tv is not rotation_tv():
        return web.json_response({"error": "Rotation is Frame-only"},
                                 status=400)
    update_rotation(offset=rotation_state()["offset"] + 1)
    start_rotation_job(manual=True)
    return web.json_response({"ok": True, "job": job_status()})


# ---------------------------------------------------------------- all off
async def all_off(keep: BaseTV | None = None) -> dict:
    """Turn off every TV that is on, except keep. One showing art stays."""
    done = {"turned_off": [], "left_alone": [], "problems": []}

    async def off(tv):
        name = tv.cfg["name"]
        try:
            power = (await tv.status(fresh=True)).get("power")
            if power == "on":
                await asyncio.wait_for(tv.command("power_off"), 20)
                done["turned_off"].append(name)
            elif power == "art":
                done["left_alone"].append(f"{name} (showing art)")
            elif power == "unknown":
                done["problems"].append(f"{name} didn't answer")
        except Exception as e:
            done["problems"].append(f"{name}: {explain(e)}")
    await asyncio.gather(*(off(tv) for tv in list(TVS.values())
                           if tv is not keep and tv.configured))
    return {"ok": not done["problems"], **done}


# ---------------------------------------------------------------- scenes
# {"name", "tv": id or None, "show": "tv" | "art", "app": name or None,
#  "volume": 0-100 or None, "others_off": bool}

SCENES_FILE = DATA / "scenes.json"
_scene_lock = asyncio.Lock()


def scenes() -> list:
    try:
        return json.loads(SCENES_FILE.read_text())
    except (OSError, ValueError):
        return []


def scene_named(name) -> dict:
    wanted = str(name or "").strip().lower()
    for scene in scenes():
        if scene["name"].lower() == wanted:
            return scene
    raise TVError(f"No scene called '{name}'. There are: " + (
        ", ".join(s["name"] for s in scenes()) or "none yet"))


def save_scene(body: dict, replace: bool) -> dict:
    name = " ".join(str(body.get("name") or "").split())
    if not 0 < len(name) <= 40:
        raise TVError("Give the scene a name of up to 40 characters")
    tv = tv_named(body["tv"]) if body.get("tv") else None
    show = body.get("show") or "tv"
    app = str(body.get("app") or "").strip()[:60] or None
    volume = body.get("volume")
    others_off = body.get("others_off") is True
    if show not in ("tv", "art"):
        raise TVError("show must be tv or art")
    if tv is None and (app or volume is not None or show == "art"):
        raise TVError("Choose which TV that is for")
    if tv is None and not others_off:
        raise TVError("Choose a TV, or turning the others off")
    if show == "art" and (tv.cfg["brand"] != "samsung" or app):
        raise TVError("Art is for the Frame, and without an app")
    if volume is not None:
        if type(volume) is not int or not 0 <= volume <= 100:
            raise TVError("The volume must be 0 to 100")
        if tv.cfg["brand"] == "onn":
            raise TVError(f"{tv.cfg['name']} can't be set to an exact volume")
    scene = {"name": name, "tv": tv.id if tv else None, "show": show,
             "app": app, "volume": volume, "others_off": others_off}
    kept = [s for s in scenes() if s["name"].lower() != name.lower()]
    if len(kept) < len(scenes()) and not replace:
        raise TVError(f"There is already a scene called '{name}'")
    if len(kept) >= 20:
        raise TVError("There are already 20 scenes")
    SCENES_FILE.write_text(json.dumps([*kept, scene], indent=2))
    return scene


async def run_scene(scene: dict) -> dict:
    """Do every step that can be done, and say which couldn't."""
    did, problems = [], []
    if _scene_lock.locked():
        raise TVError("A scene is still starting. Try again in a moment.")
    async with _scene_lock:
        tv = tv_named(scene["tv"]) if scene["tv"] else None

        async def others():
            if scene["others_off"]:
                result = await all_off(keep=tv)
                did.extend(f"{n} off" for n in result["turned_off"])
                problems.extend(result["problems"])

        async def main():
            if tv is None:
                return
            name = tv.cfg["name"]
            try:
                if scene["show"] == "art":
                    if (await tv.status(fresh=True)).get("power") not in (
                            "on", "art"):
                        await tv.wake()
                    await tv.command("art_on")
                    did.append(f"{name} showing art")
                else:
                    await tv.wake()
                    did.append(f"{name} on")
            except Exception as e:
                problems.append(f"{name}: {explain(e)}")
                return
            if scene["volume"] is not None:
                try:
                    await tv.command("volume_set", scene["volume"])
                    did.append(f"volume {scene['volume']}")
                except Exception as e:
                    problems.append(f"volume: {explain(e)}")
            if scene["app"]:
                for attempt in (1, 2):  # just woken, it may not listen yet
                    try:
                        await tv.command("app_name", scene["app"])
                        did.append(scene["app"])
                        break
                    except Exception as e:
                        if attempt == 2:
                            problems.append(f"{scene['app']}: {explain(e)}")
                        else:
                            await asyncio.sleep(3)
        await asyncio.gather(others(), main())
    return {"ok": not problems, "did": did, "problems": problems}


async def handle_scenes(request):
    check_token(request)
    return web.json_response({"scenes": scenes()})


async def handle_scene_post(request):
    """action: save, run or delete."""
    check_token(request)
    body = await request.json()
    action = request.match_info["action"]
    try:
        if action == "save":
            return web.json_response(
                {"ok": True, "scene": save_scene(body, replace=True)})
        scene = scene_named(body.get("name"))
        if action == "run":
            return web.json_response(
                await asyncio.wait_for(run_scene(scene), 80))
        SCENES_FILE.write_text(json.dumps(
            [s for s in scenes() if s["name"] != scene["name"]], indent=2))
        return web.json_response({"ok": True})
    except TVError as e:
        return web.json_response({"error": str(e)}, status=400)
    except Exception as e:
        return web.json_response({"error": explain(e)}, status=502)


# ---------------------------------------------------------------- activity
def describe_command(cmd, value) -> str:
    if cmd == "text":
        return "typed text"  # what was typed is nobody's business
    return f"{cmd} {value}" if value not in (None, "") else str(cmd)


def describe_request(request, body: dict) -> tuple | None:
    """(tv name, what) for the log."""
    tv = TVS.get(request.match_info.get("id", ""))
    name = tv.cfg["name"] if tv else ""
    what = request.path.split("/", 4)[-1] if tv else request.path[5:]
    if what == "command":
        return name, describe_command(body.get("command"), body.get("value"))
    if what == "sleep":
        return name, f"sleep timer: {body.get('minutes')} min" \
            if body.get("minutes") else "sleep timer off"
    if what == "art/fetch-public":
        return name, f"show artwork {body.get('slug')}"
    if what == "art/select":
        return name, f"show artwork {body.get('id')}"
    if what == "art/delete":
        return name, f"deleted {len(body.get('ids') or [])} artworks"
    if what in ("art/settings", "art/rotation"):
        return name, f"{what.replace('/', ' ')}: " + ", ".join(
            f"{k} {v}" for k, v in body.items())
    if what.startswith("scenes/"):
        return name, f"scene {body.get('name')}: {what[7:]}"
    if what == "config":
        tv = TVS.get(str(body.get("id")))
        return (tv.cfg["name"] if tv else ""), "Setup changed"
    return name, {"pair": "pair", "art/upload": "photo uploaded",
                  "art/rotate-now": "next piece"}.get(what, what)


@web.middleware
async def log_posts(request, handler):
    response = await handler(request)  # a wrong token raises: not logged
    if request.method == "POST" and request.path.startswith("/api/") and \
            response.status != 403:
        try:
            body = {} if request.content_type.startswith("multipart") \
                else json.loads(await request.read() or b"{}")
            answer = json.loads(response.body)
            problems = answer.get("error") or \
                "; ".join(answer.get("problems") or [])
            ACTIVITY.add(
                "phone" if "X-Remote-Token" in request.headers else "script",
                *describe_request(request, body), problems or None)
        except Exception as e:  # the log must never break a button
            print(f"activity log: {e!r}"[:200], flush=True)
    return response


async def handle_activity(request):
    check_token(request)
    return web.json_response({"activity": ACTIVITY.recent(200)})


async def activity_loop(app):
    """Save the log, and look at the Frame once a minute even when nobody has
    the remote open, so that changes it makes by itself are noted."""
    while True:
        await asyncio.sleep(60)
        try:
            ACTIVITY.save()
            tv = rotation_tv()
            if tv is not None and tv.configured and not DEMO:
                await tv.status(fresh=True)
        except Exception as e:
            print(f"activity log: {e!r}"[:200], flush=True)


# ---------------------------------------------------------------- MCP
# Streamable-HTTP MCP at POST /mcp, same auth as the REST API (Cloudflare
# Access in front, optional bridge token). Stateless: every request stands
# alone, no session to keep.

MCP_VERSIONS = ("2025-06-18", "2025-03-26")

MCP_TOOLS = [
    {"name": "tv_status",
     "description": "Status and names of all TVs: power/art/standby, volume, current "
                    "app, paired state.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "tv_command",
     "description": "Send one remote command to a TV. Commands: power_on, "
                    "power_off, art_toggle, art_on, art_off, screen_off, "
                    "volume_up, volume_down, volume_set (value 0-100), "
                    "mute (switches), mute_on, mute_off, "
                    "channel_up, channel_down, up, down, left, right, ok, "
                    "back, home, menu, exit, info, guide, source, "
                    "play_pause, play, pause, stop, rewind, fast_forward, "
                    "captions, close_app (not onn), app_name (value: Stremio, "
                    "Netflix, YouTube, Prime Video...), input (value), "
                    "text (value; not Samsung). volume_set, mute_on and "
                    "mute_off don't work on the onn.",
     "inputSchema": {"type": "object",
                     "properties": {
                         "tv": {"type": "string",
                                "description": "ID (onn, frame, lg) or "
                                               "name, see tv_status"},
                         "command": {"type": "string"},
                         "value": {"type": "string"}},
                     "required": ["tv", "command"]}},
    {"name": "tv_apps",
     "description": "Installed apps on a TV.",
     "inputSchema": {"type": "object",
                     "properties": {"tv": {
                         "type": "string",
                         "description": "ID or name, see tv_status"}},
                     "required": ["tv"]}},
    {"name": "frame_art",
     "description": "Frame Art Mode state: current piece, brightness, "
                    "slideshow, artwork list.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "frame_art_select",
     "description": "Show an artwork on the Frame by content ID "
                    "(from frame_art).",
     "inputSchema": {"type": "object",
                     "properties": {"content_id": {"type": "string"}},
                     "required": ["content_id"]}},
    {"name": "play_title",
     "description": "Open a specific movie/show. service=stremio: give "
                    "title (searched via Cinemeta) or imdb_id; opens the "
                    "title's stream page on the onn. service=netflix: give "
                    "netflix_id (numeric ID from netflix.com/title/<id>); "
                    "opens that title on the onn or Frame. type=movie|series, "
                    "season/episode for series. On the onn, if the app wasn't "
                    "open, this takes about 20 s: it chooses the highlighted "
                    "profile, then sends the title again. pick_profile=false "
                    "leaves the profile to the viewer. press_ok=true also "
                    "presses OK at the end to start the top stream "
                    "(Stremio); not with pick_profile=false.",
     "inputSchema": {"type": "object",
                     "properties": {
                         "tv": {"type": "string",
                                "description": "ID (onn, frame) or "
                                               "name, see tv_status"},
                         "service": {"type": "string",
                                     "enum": ["stremio", "netflix"]},
                         "title": {"type": "string"},
                         "imdb_id": {"type": "string"},
                         "netflix_id": {"type": "string"},
                         "type": {"type": "string",
                                  "enum": ["movie", "series"]},
                         "season": {"type": "integer"},
                         "episode": {"type": "integer"},
                         "pick_profile": {"type": "boolean"},
                         "press_ok": {"type": "boolean"}},
                     "required": ["tv", "service"]}},
    {"name": "frame_art_rotation",
     "description": "The Frame's automatic art rotation. Without arguments: "
                    "its state. action=next skips to the next piece. Or "
                    "change it: enabled; collection (a key from find_art, or "
                    "'seasons' to follow the time of year); cadence daily or "
                    "slideshow, with slideshow_minutes; fill_only leaves out "
                    "pieces that need a mat. Updating the Frame continues in "
                    "the background.",
     "inputSchema": {"type": "object",
                     "properties": {
                         "action": {"type": "string",
                                    "enum": ["status", "next"]},
                         "enabled": {"type": "boolean"},
                         "collection": {"type": "string"},
                         "cadence": {"type": "string",
                                     "enum": ["daily", "slideshow"]},
                         "slideshow_minutes": {
                             "type": "integer",
                             "enum": [3, 15, 60, 720, 1440]},
                         "fill_only": {"type": "boolean"}}}},
    {"name": "find_art",
     "description": "Search the paintings the Frame can show, including ones "
                    "not on it yet: words from title, artist, collection or "
                    "season, and/or a collection key. Returns slugs for "
                    "show_art, and the list of collections.",
     "inputSchema": {"type": "object",
                     "properties": {"query": {"type": "string"},
                                    "collection": {"type": "string"}}}},
    {"name": "show_art",
     "description": "Show a painting on the Frame by slug (from find_art), "
                    "downloading it if needed, which can take a minute. "
                    "This switches the TV to art even if someone is watching. "
                    "The Frame must be on or showing art.",
     "inputSchema": {"type": "object",
                     "properties": {"slug": {"type": "string"}},
                     "required": ["slug"]}},
    {"name": "frame_art_brightness",
     "description": "Set the brightness of art on the Frame, 1 to 10. See "
                    "frame_art for the current one.",
     "inputSchema": {"type": "object",
                     "properties": {"brightness": {
                         "type": "integer", "minimum": 1, "maximum": 10}},
                     "required": ["brightness"]}},
    {"name": "sleep_timer",
     "description": "Turn a TV off after any number of minutes, 1 to 720 "
                    "(presets are 30/60/90, but custom lengths like 45 work); "
                    "0 cancels. The Frame is left alone if it is showing art "
                    "by then. Timers survive a bridge restart.",
     "inputSchema": {"type": "object",
                     "properties": {
                         "tv": {"type": "string",
                                "description": "ID or name, see tv_status"},
                         "minutes": {"type": "integer",
                                     "minimum": 0, "maximum": 720}},
                     "required": ["tv", "minutes"]}},
    {"name": "all_tvs_off",
     "description": "Turn off every TV that is on. A Frame showing art is "
                    "left alone.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "scenes",
     "description": "List the saved scenes, or start one by giving run its "
                    "name. Starting can take half a minute.",
     "inputSchema": {"type": "object",
                     "properties": {"run": {"type": "string"}}}},
    {"name": "save_scene",
     "description": "Save a scene: turn on a TV, set its volume, open an app; "
                    "or show art on the Frame (show=art); others_off turns "
                    "the other TVs off. Without tv, others_off turns all off. "
                    "Only when the user asks for one. replace=true overwrites "
                    "a scene of the same name.",
     "inputSchema": {"type": "object",
                     "properties": {
                         "name": {"type": "string"},
                         "tv": {"type": "string"},
                         "show": {"type": "string", "enum": ["tv", "art"]},
                         "app": {"type": "string",
                                 "description": "Such as Netflix"},
                         "volume": {"type": "integer",
                                    "minimum": 0, "maximum": 100},
                         "others_off": {"type": "boolean"},
                         "replace": {"type": "boolean"}},
                     "required": ["name"]}},
    {"name": "activity_log",
     "description": "What happened, newest first: who (phone, assistant, art "
                    "rotation, sleep timer, script, or the TV itself changing "
                    "state), which TV, what, and any error. The Frame's own "
                    "changes are noticed within about a minute.",
     "inputSchema": {"type": "object",
                     "properties": {
                         "tv": {"type": "string"},
                         "hours": {"type": "number"},
                         "limit": {"type": "integer",
                                   "minimum": 1, "maximum": 200}}}},
]


def _cinemeta_search(title: str, kind: str) -> dict | None:
    """Stremio's own catalog: title -> IMDb ID, no key needed."""
    import urllib.parse
    import urllib.request
    q = urllib.parse.quote(title)
    url = f"https://v3-cinemeta.strem.io/catalog/{kind}/top/search={q}.json"
    req = urllib.request.Request(url, headers={"User-Agent": "tv-remote/1.0"})
    with urllib.request.urlopen(req, timeout=10) as r:
        metas = json.loads(r.read()).get("metas") or []
    return metas[0] if metas else None


def tv_named(name) -> BaseTV:
    """By ID or by the name on its button."""
    wanted = str(name or "").strip().lower()
    for tv in TVS.values():
        if wanted in (tv.id.lower(), tv.cfg.get("name", "").strip().lower()):
            return tv
    raise TVError(f"No TV called '{name}'. There are: " + ", ".join(
        f"{tv.id} ({tv.cfg.get('name')})" for tv in TVS.values()))


async def _play_title(args: dict) -> dict:
    tv = tv_named(args.get("tv"))
    service = args.get("service")
    pick_profile = args.get("pick_profile", True) is not False
    kind = args.get("type") or "movie"
    if kind not in ("movie", "series"):
        raise TVError("type must be movie or series")
    if service == "netflix":
        nid = str(args.get("netflix_id") or "")
        if not re.fullmatch(r"[0-9]{1,12}", nid):
            raise TVError("give netflix_id (the number in "
                          "netflix.com/title/<id>)")
        result = await tv.open_netflix(nid, pick_profile)
        note = "Sent. The TV doesn't confirm that the title opened"
        if result.get("via") == "deep_link":
            note += "; it may have opened only the Netflix app"
        return {**result, "netflix_id": nid, "note": note + "."}
    if service != "stremio":
        raise TVError("service must be stremio or netflix")
    imdb_id, found = args.get("imdb_id"), {}
    if not imdb_id:
        if not args.get("title"):
            raise TVError("give title or imdb_id")
        try:
            found = await asyncio.get_running_loop().run_in_executor(
                None, _cinemeta_search, str(args["title"]), kind)
        except OSError as e:
            raise TVError(f"couldn't search Stremio's catalog: {e}") from e
        if not found:
            raise TVError(f"no {kind} match for '{args['title']}'")
        imdb_id = found["id"]
    if not re.fullmatch(r"tt[0-9]{5,10}", str(imdb_id)):
        raise TVError("imdb_id looks like tt0099785")
    uri = f"stremio:///detail/{kind}/{imdb_id}"
    if kind == "movie":
        uri += f"/{imdb_id}"
    elif args.get("season"):
        uri += (f"/{imdb_id}:{int(args['season'])}"
                f":{int(args.get('episode') or 1)}")
    result = await tv.open_stremio(uri, pick_profile)
    if args.get("press_ok") and pick_profile:
        await asyncio.sleep(5)  # the list of streams takes a moment
        await tv.command("ok")
    return {**result, "opened": uri, "imdb_id": imdb_id,
            "title": found.get("name"), "year": found.get("releaseInfo"),
            "note": "Sent. The TV doesn't confirm that the title opened."}


def find_art(query: str = "", collection: str = "") -> dict:
    import artfetch
    import unicodedata

    def plain(text):
        return "".join(c for c in unicodedata.normalize("NFD", text.lower())
                       if not unicodedata.combining(c))
    packs = artfetch.packs()
    keys = [*artfetch.COLLECTIONS, *artfetch.SEASONS, *packs]
    if collection and collection not in keys:
        raise TVError("No such collection. There are: " + ", ".join(keys))
    pieces, sets = {}, {}
    for key in [collection] if collection else keys:
        for e in artfetch.pieces_for(key):
            pieces[e["slug"]] = e
            sets.setdefault(e["slug"], []).append(artfetch.set_name(key))
    if not collection:
        pieces = {e["slug"]: e for e in artfetch.CURATED} | pieces
    also = {"snow": "winter", "snowy": "winter", "ice": "winter",
            "fall": "autumn", "ocean": "sea", "beach": "sea", "xmas":
            "christmas", "japan": "japanese", "flower": "flowers"}
    words = [w for w in re.findall(r"\w+", plain(query)) if w not in (
        "a", "an", "the", "of", "with", "by", "in", "on", "and", "some",
        "art", "painting", "paintings", "piece", "picture")]
    scored = []
    for slug, e in pieces.items():
        text = plain(" ".join([e["title"], e["artist"], slug,
                               *sets.get(slug, [])]))
        hits = sum(w in text or also.get(w, "\0") in text for w in words)
        fills = "file" in e or slug in artfetch.FILLS
        if hits or not words:
            scored.append((-hits, not fills, e["title"], {
                "slug": slug, "title": e["title"], "artist": e["artist"],
                "collections": sets.get(slug, []), "fills_screen": fills}))
    scored.sort(key=lambda x: x[:3])
    best = [x for x in scored if x[0] == scored[0][0]]
    return {"matched_every_word": bool(best) and -best[0][0] == len(words),
            "total": len(best), "art": [x[3] for x in best[:30]],
            "collections": {k: artfetch.set_name(k) for k in keys}}


def rotation_summary() -> dict:
    import artfetch
    state = rotation_state()
    try:
        current = artfetch.entry_for(state["current_slug"])["title"]
    except Exception:
        current = None
    return {**{k: state[k] for k in ("enabled", "cadence",
                                     "slideshow_minutes", "fill_only")},
            "collection": state["override"] or "seasons",
            "showing_set": artfetch.set_name(state["season"]),
            "current_piece": current,
            "pieces": len(artfetch.pieces_for(state["season"],
                                              state["fill_only"])),
            "job": job_status()}


_showing: set = set()  # keeps running downloads from being discarded


async def _show_art(frame, slug: str) -> dict:
    task = asyncio.create_task(show_piece(frame, slug))
    _showing.add(task)

    def finished(t):
        _showing.discard(t)
        if not t.cancelled() and t.exception():
            print(f"show {slug}: {explain(t.exception())}", flush=True)
    task.add_done_callback(finished)
    done, _ = await asyncio.wait([task], timeout=50)
    if done:
        return task.result()
    return {"ok": True, "note": "Still downloading; it will appear on the "
                                "Frame when ready."}


READ_ONLY = ("tv_status", "tv_apps", "frame_art", "find_art", "activity_log")


def log_call(name: str, args: dict, error: str | None) -> None:
    """Note what an assistant did, but not what it only looked at."""
    try:
        if name in READ_ONLY or name == "scenes" and not args.get("run") or \
                name == "frame_art_rotation" and (
                    args.get("action") == "status" or not args):
            return
        try:
            tv = tv_named(args["tv"]).cfg["name"]
        except (KeyError, TVError):
            tv = rotation_tv().cfg["name"] if "art" in name and \
                rotation_tv() else ""
        what = describe_command(args.get("command"), args.get("value")) \
            if name == "tv_command" else f"{name}: " + ", ".join(
                f"{k} {v}" for k, v in args.items() if k != "tv")
        ACTIVITY.add("assistant", tv, what.rstrip(": "), error)
    except Exception as e:
        print(f"activity log: {e!r}"[:200], flush=True)


async def _mcp_call(name: str, args: dict):
    if name == "sleep_timer":
        tv = tv_named(args.get("tv"))
        set_sleep(tv, args.get("minutes"))
        return {"ok": True, "tv": tv.cfg["name"],
                "minutes": args["minutes"]}
    if name == "all_tvs_off":
        return await all_off()
    if name == "scenes":
        if args.get("run"):
            return await asyncio.wait_for(
                run_scene(scene_named(args["run"])), 80)
        return {"scenes": scenes()}
    if name == "save_scene":
        return {"ok": True, "scene": save_scene(
            args, replace=args.get("replace") is True)}
    if name == "activity_log":
        import datetime
        tv = tv_named(args["tv"]).cfg["name"] if args.get("tv") else None
        limit = max(1, min(200, int(args.get("limit") or 50)))
        return {"activity": [
            {"time": datetime.datetime.fromtimestamp(e["at"]).astimezone()
             .isoformat(timespec="seconds"),
             **{k: e[k] for k in ("who", "tv", "what", "times", "error")}}
            for e in ACTIVITY.recent(limit, tv, args.get("hours"))]}
    if name == "find_art":
        return await asyncio.get_running_loop().run_in_executor(
            None, find_art, str(args.get("query") or ""),
            str(args.get("collection") or ""))
    if name == "play_title":
        return await asyncio.wait_for(_play_title(args), 75)
    if name == "tv_status":
        return {"tvs": await describe_tvs()}
    if name in ("tv_command", "tv_apps"):
        tv = tv_named(args.get("tv"))
        if name == "tv_apps":
            return {"apps": await asyncio.wait_for(tv.apps(), 35)}
        return await asyncio.wait_for(
            tv.command(str(args.get("command")), args.get("value")), 45)
    frame = rotation_tv()
    if frame is None:
        raise TVError("No Frame is set up")
    if name == "frame_art":
        return await asyncio.wait_for(frame.art_state(), 25)
    if name == "frame_art_select":
        return await asyncio.wait_for(
            frame.art_select(str(args.get("content_id"))), 25)
    if name == "show_art":
        return await _show_art(frame, str(args.get("slug")))
    if name == "frame_art_brightness":
        level = args.get("brightness")
        if type(level) is not int or not 1 <= level <= 10:
            raise TVError("brightness must be 1 to 10")
        return await asyncio.wait_for(
            frame.art_settings({"brightness": level}), 25)
    if name == "frame_art_rotation":
        changes = {k: args[k] for k in ("enabled", "cadence", "fill_only",
                                        "slideshow_minutes") if k in args}
        if "collection" in args:
            changes["override"] = None if args["collection"] == "seasons" \
                else args["collection"]
        if changes:
            change_rotation(changes)
        if args.get("action") == "next":
            update_rotation(offset=rotation_state()["offset"] + 1)
            start_rotation_job(manual=True)
        return await asyncio.get_running_loop().run_in_executor(
            None, rotation_summary)
    raise TVError(f"unknown tool '{name}'")


async def handle_mcp(request):
    check_token(request)
    try:
        msg = await request.json()
    except Exception:
        return web.json_response(
            {"jsonrpc": "2.0", "id": None,
             "error": {"code": -32700, "message": "parse error"}}, status=400)
    if not isinstance(msg, dict) or not isinstance(msg.get("method"), str):
        return web.json_response(
            {"jsonrpc": "2.0", "id": None,
             "error": {"code": -32600, "message": "invalid request"}},
            status=400)
    method, mid = msg["method"], msg.get("id")
    if mid is None:  # a notification: nothing to answer
        return web.Response(status=202)
    if method == "initialize":
        asked = (msg.get("params") or {}).get("protocolVersion")
        result = {
            "protocolVersion": asked if asked in MCP_VERSIONS
            else MCP_VERSIONS[0],
            "capabilities": {"tools": {}},
            "serverInfo": {"name": "tv-remote", "version": "1.0.0"}}
    elif method == "ping":
        result = {}
    elif method == "tools/list":
        result = {"tools": MCP_TOOLS}
    elif method == "tools/call":
        params = msg.get("params") or {}
        name, args = params.get("name", ""), params.get("arguments") or {}
        try:
            data = await _mcp_call(name, args)
            log_call(name, args, "; ".join(data.get("problems") or []) or None)
            result = {"content": [{"type": "text",
                                   "text": json.dumps(data)}],
                      "structuredContent": data, "isError": False}
        except Exception as e:
            text = "The TV didn't respond — is it on?" if isinstance(
                e, asyncio.TimeoutError) else explain(e)
            log_call(name, args, text)
            result = {"content": [{"type": "text", "text": text[:300]}],
                      "isError": True}
    else:
        return web.json_response(
            {"jsonrpc": "2.0", "id": mid,
             "error": {"code": -32601,
                       "message": f"method not found: {method}"}})
    return web.json_response({"jsonrpc": "2.0", "id": mid, "result": result})


async def mcp_get(request):
    # Clients try this for a stream of events; 405 means there is none.
    raise web.HTTPMethodNotAllowed("GET", ["POST"])


def make_app() -> web.Application:
    app = web.Application(client_max_size=30 * 1024 * 1024,  # art uploads
                          middlewares=[own_page_only, log_posts])
    app.router.add_post("/mcp", handle_mcp)
    app.router.add_get("/mcp", mcp_get)
    app.router.add_get("/api/tvs", handle_tvs)
    app.router.add_post("/api/tvs/{id}/command", handle_command)
    app.router.add_get("/api/tvs/{id}/apps", handle_apps)
    app.router.add_get("/api/tvs/{id}/inputs", handle_inputs)
    app.router.add_post("/api/tvs/{id}/pair", handle_pair)
    app.router.add_post("/api/tvs/{id}/sleep", handle_sleep)
    app.router.add_post("/api/config", handle_config)
    app.router.add_get("/api/tvs/{id}/art", handle_art)
    app.router.add_get("/api/tvs/{id}/art/thumb/{content_id}",
                       handle_art_thumb)
    app.router.add_post("/api/tvs/{id}/art/select", handle_art_select)
    app.router.add_post("/api/tvs/{id}/art/upload", handle_art_upload)
    app.router.add_post("/api/tvs/{id}/art/delete", handle_art_delete)
    app.router.add_post("/api/tvs/{id}/art/settings", handle_art_settings)
    app.router.add_get("/api/activity", handle_activity)
    app.router.add_get("/api/scenes", handle_scenes)
    app.router.add_post("/api/scenes/{action:save|run|delete}",
                        handle_scene_post)
    app.router.add_get("/api/art/public", handle_public_art)
    app.router.add_get("/api/art/public/thumb/{slug}", handle_public_thumb)
    app.router.add_post("/api/tvs/{id}/art/fetch-public",
                        handle_fetch_public)
    app.router.add_get("/api/art/rotation", handle_rotation_get)
    app.router.add_post("/api/art/rotation", handle_rotation_post)
    app.router.add_post("/api/tvs/{id}/art/rotate-now", handle_rotate_now)
    async def start_rotation(app):
        restore_sleep()
        # Keep a reference, or Python may discard the running task.
        ROTATION_JOB["loop"] = asyncio.create_task(rotation_loop(app))
        ROTATION_JOB["log_loop"] = asyncio.create_task(activity_loop(app))

    async def save_log(app):
        ACTIVITY.save()
    app.on_startup.append(start_rotation)
    app.on_shutdown.append(save_log)
    app.router.add_get("/", lambda r: web.FileResponse(
        ROOT / "static" / "index.html",
        headers={"Cache-Control": "no-cache"}))  # updates show at once
    app.router.add_static("/", ROOT / "static")
    return app


if __name__ == "__main__":
    port = int(os.environ.get("TV_REMOTE_PORT", CONFIG.get("port", 8787)))
    print(f"TV Remote bridge on http://0.0.0.0:{port}  demo={DEMO}")
    for tv in TVS.values():
        print(f"  {tv.cfg['name']:<18} host={tv.host or '(not set)'} "
              f"paired={tv.paired()}")
    sys.stdout.flush()  # show the lines above in the journal right away
    # aiohttp's default is to wait 60 s for running requests when stopping.
    web.run_app(make_app(), host="0.0.0.0", port=port, print=None,
                shutdown_timeout=3)
    # Python would now wait for worker threads still talking to a TV or
    # downloading art, long enough for systemd to kill us. Don't wait.
    sys.stdout.flush()
    os._exit(0)
