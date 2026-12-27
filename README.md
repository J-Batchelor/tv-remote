# TV Remote — onn + Samsung Frame + LG C1

One phone-first remote for all three, over their local-network protocols.
No cloud accounts, no SmartThings/ThinQ/Google Home in the middle.

| TV | Model | Protocol | Pairing |
|---|---|---|---|
| Master Bedroom TV 2 | onn. 4K Streaming Box | Android TV Remote v2 (TLS 6466/6467) | 6-char code on screen |
| The Frame 55" | QN55LS03DAFXZA | Tizen WebSocket (8002) + Art API | "Allow" prompt on TV |
| LG C1 65" | OLED65C1PUB, webOS 6 | SSAP WebSocket (3001) | Pairing prompt on TV |

## Why a bridge?

All three only accept remote commands from the home LAN, so a small always-on
program on your network (`bridge.py`) serves the UI and talks to the TVs.
Your phone just opens `http://<bridge-ip>:8787` — add it to the home screen
and it behaves like an app. The same API is what Muse can call later
(e.g. over Tailscale) to control the TVs for you.

## Run it

**Raspberry Pi (the intended host):** flash Raspberry Pi OS Lite 64-bit with
Raspberry Pi Imager (set hostname `tv-remote`, enable SSH, add your Wi-Fi in
the Imager settings), boot it — wired Ethernet preferred — then:

```sh
unzip tv-remote.zip && cd tv-remote
./install-pi.sh            # venv, dependencies, systemd auto-start, TV discovery
./install-pi.sh --tailscale   # same, plus Tailscale for away/Muse access
```

It prints the phone URL (`http://<pi-ip>:8787`) and the TVs it found.
Any Pi from a 3B+ up is plenty; it sips power and the service restarts
itself after reboots or power blips.

Any other always-on box works too:

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
cp config.example.json config.json   # or skip: use the UI's Setup panel
.venv/bin/python bridge.py
```

Or Docker (Linux host; host networking is required for Wake-on-LAN):

```sh
cp config.example.json config.json
docker compose up -d
```

Preview the UI with simulated TVs: `TV_REMOTE_DEMO=1 python bridge.py`

## Set up each TV (once, ~2 min each)

1. **Find IPs:** `python3 discover.py` on the same network, or check your
   router's device list. Give each TV a **DHCP reservation** so its IP never
   changes — this is the #1 cause of "remote stopped working."
2. **Enter IP + pair** in the UI's Setup panel with the TV on:
   - **onn box:** tap Pair, type the 6-character code the box shows.
     For TV power/volume over HDMI-CEC, enable CEC on both the box
     (Settings → Device Preferences → HDMI-CEC) and the bedroom TV.
   - **Frame:** pair while it's in TV mode, not Art Mode; press **Allow**.
     Enable Settings → General → Network → Expert Settings →
     *Power On with Mobile* so it can wake.
   - **LG C1:** accept the pairing prompt. Enable Settings → General →
     Devices → TV Management → *Mobile TV On* so it can wake.
     The bridge learns its MAC automatically during pairing.
3. MAC addresses (for power-on) are in each TV's network settings, or your
   router's list. Wired Ethernet wakes far more reliably than Wi-Fi.

## What the remote does

Everything you use daily fits on one phone screen: power, four apps (Stremio,
Netflix, YouTube, Prime Video), volume, playback with captions, and a round direction
pad. The ⋮ button holds the rest: sleep timer, channel, all apps, and Setup.
The Frame gets a second tab for art. On an iPhone, use Share → Add to Home
Screen to open it like an app.

- Per-TV status (on / Art Mode / standby / off), volume, current app
- D-pad with hold-to-repeat, Back/Home/Menu, volume, play/pause
- **Frame Art Mode panel:** browse all artwork on the TV with thumbnails
  (defaults to *My photos* — no Art Store subscription needed), tap to
  display, **upload your own JPG/PNG photos from your phone** with a matte
  choice (shadowbox, none/full-bleed, modern warm/apricot/black, flexible),
  art brightness slider, and a slideshow rotation (3 min – daily) over
  your photos. Off is a true long-press power-off (short press would only
  enter Art Mode)
- **Free public-domain art:** about 180 works from the Met and the Cleveland
  Museum of Art, in ten collections (Impressionists, Japanese prints, Sea &
  coast…) and four seasons, with Christmas art in December. A switch keeps to
  paintings that fill the screen, with no mat. The
  bridge downloads each one, formats it to the Frame's 3840×2160 (full-bleed
  crop for landscapes, a muted mat for the rest — or force either), caches it on
  the Pi, and uploads it. `python3 artfetch.py` pre-fetches everything
- **Your own art sets:** put a zip or folder of pictures in `data/my-art/` and
  it becomes a collection you can browse and rotate. Zips needn't be unpacked.
  Big sets go to the Frame 24 at a time
- **Delete photos** from the Frame's gallery. Deleted collection pieces are
  left out of the rotation until you tap them again
- **Art rotation:** follows the seasons or stays with one collection, either a new
  piece each day or the Frame's own slideshow. Runs in the background, reuses
  what is already on the Frame, and never interrupts what you're watching.
  "Next piece" skips ahead
- **LG:** Screen on/off (audio keeps playing), typed text into search boxes,
  real installed-app list and input list from the TV
- **onn:** app shortcuts, typed text, CEC power/volume
- **Sleep timer:** 30, 60 or 90 minutes per TV. It leaves the Frame alone if it
  is showing art. Restarting the bridge cancels it
- **Close app** (Frame and LG) for one that is stuck. The onn has no such command
- "All TVs off"

Known limits: Samsung accepts no typed text over this API (on-screen
keyboard only). App lists for the Frame/LG come from the TV itself, so they
only load while that TV is on.

## Away from home / letting Muse drive

Run [Tailscale](https://tailscale.com) on the bridge host and
`tailscale serve 8787` — the remote then works anywhere on your tailnet,
and Muse can reach the same API. Set `"token"` in `config.json` if the
bridge is reachable beyond your LAN; the UI asks for it once. Never port-
forward the bridge to the internet: `data/` holds pairing keys that are
full control of the TVs.

A Cloudflare Tunnel works too, but only with a Cloudflare Access login in front
of the whole hostname that allows just your household. When that login runs
out, the page reloads and shows it again.

## Assistants (MCP)

`POST /mcp` is an MCP server (streamable HTTP): TV status and commands, Frame
art, and `play_title`, which opens a film or episode in Stremio on the onn, or
a Netflix title on the onn or Frame (experimental on the Frame). If the app on
the onn was closed, it picks the highlighted profile on the way. It has the
same protection as the rest: the login in front of the hostname, and
`"token"` if set, sent as `Authorization: Bearer …`. Never exempt `/mcp` from
the login without setting a token.

## API

```
GET  /api/tvs                          status for all three
POST /api/tvs/{onn|frame|lg}/command   {"command":"volume_up"}
                                       {"command":"app","value":"<app id>"}
                                       {"command":"text","value":"dune part two"}
GET  /api/tvs/{id}/apps                installed apps (Frame/LG live from TV)
GET  /api/tvs/{id}/inputs
POST /api/tvs/{id}/pair                {"code":"ABC123"}  (code only for onn)
POST /api/config                       {"id":"lg","host":"192.168.1.50","mac":"…"}
```

Commands: `power_on power_off power_toggle art_toggle art_on art_off
screen_off volume_up volume_down mute channel_up channel_down up down left
right ok back home menu exit info guide source captions play pause stop rewind
fast_forward digit_0…digit_9 app close_app input text`
