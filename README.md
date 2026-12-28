# TV Remote

**One phone remote for a Samsung Frame, an LG and an onn / Google TV box, with
free museum art for the Frame.**

It runs on a Raspberry Pi in your home and talks to the TVs directly. No
manufacturer apps or accounts.

<p align="center">
  <img src="docs/hero.png" width="900" alt="Three phone screens: the remote with app buttons, volume and direction pad; a gallery of landscape paintings; and the art rotation set to Sea and coast">
</p>

- **Everything on one screen:** power, apps, volume, playback, captions and a
  direction pad, for each TV
- **About 180 free paintings for the Frame,** from the Met and the Cleveland
  Museum of Art, formatted for its screen and rotated daily or by season
- **Your own photos and art sets** on the Frame, no Art Store subscription
- **Sleep timers,** typing from your phone, and "All TVs off"
- **Works with AI assistants** through a built-in MCP connector

## What the Frame gets

<p align="center">
  <img src="docs/art.jpg" width="900" alt="Six paintings by Van Gogh, Bierstadt, Chase and Homer, each cropped to fill a widescreen TV">
</p>

Each work is downloaded from the museum, formatted to 3840×2160 and sent to the
Frame. All are in the public domain.

## More screens

<p align="center">
  <img src="docs/more.png" width="900" alt="Three phone screens: the remote for an LG; the menu with sleep timer, channels and apps; and the Frame's Art tab">
</p>

<sub>Screenshots are from demo mode, with simulated TVs.</sub>

## Supported TVs

| TV | Used with | How it connects | Pairing |
|---|---|---|---|
| Samsung The Frame | 55" 2024 (QN55LS03D) | Tizen WebSocket (8002) + Art API | "Allow" prompt on the TV |
| LG webOS | C1 65" (webOS 6) | SSAP WebSocket (3001) | Prompt on the TV |
| onn / Google TV | onn. 4K Streaming Box | Android TV Remote v2 (6466/6467) | 6-character code |

Other models may work but haven't been tried. It is set up for one of each.

TVs only take these commands from inside your home network, so a small program
(`bridge.py`) runs there around the clock. Your phone opens
`http://<bridge-ip>:8787`.

## Try it without a TV

```sh
git clone https://github.com/J-Batchelor/tv-remote && cd tv-remote
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
TV_REMOTE_DEMO=1 .venv/bin/python bridge.py    # then open http://localhost:8787
```

## Run it

**Raspberry Pi (the intended host):** flash Raspberry Pi OS Lite 64-bit with
Raspberry Pi Imager (set hostname `tv-remote`, enable SSH, add your Wi-Fi in
the Imager settings), boot it — wired Ethernet preferred — then:

```sh
sudo apt install -y git
git clone https://github.com/J-Batchelor/tv-remote && cd tv-remote
./install-pi.sh            # venv, dependencies, systemd auto-start, TV discovery
./install-pi.sh --tailscale   # same, plus Tailscale for use away from home
```

To update an install made with `git clone`, run `./update.sh`. It keeps your
settings and pairings, and goes back to the previous version if the new one
doesn't start.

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

## Set up each TV (once, ~2 min each)

1. **Find IPs:** `python3 discover.py` on the same network, or check your
   router's device list. Give each TV a **DHCP reservation** so its IP never
   changes — this is the #1 cause of "remote stopped working."
2. **Enter IP + pair** in the UI's Setup panel with the TV on:
   - **onn box:** tap Pair, type the 6-character code the box shows.
     For TV power/volume over HDMI-CEC, enable CEC on both the box
     (Settings → Device Preferences → HDMI-CEC) and the TV it's plugged into.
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

## Away from home

Run [Tailscale](https://tailscale.com) on the bridge host and
`tailscale serve 8787` — the remote then works anywhere on your tailnet.
Set `"token"` in `config.json` if the
bridge is reachable beyond your LAN; the UI asks for it once. Never port-
forward the bridge to the internet: `data/` holds pairing keys that are
full control of the TVs.

A Cloudflare Tunnel works too, but only with a Cloudflare Access login in front
of the whole hostname that allows just your household. When that login runs
out, the page reloads and shows it again.

## Scenes and activity

Both are in the ⋮ menu. A **scene** turns on a TV, opens an app, sets the
volume, and can turn the other TVs off, in one tap. **Activity** lists what
your phone, an assistant, the art rotation and the sleep timer did, and when a
TV was seen to change. The Frame is checked once a minute for that. Text you
type is never recorded. The last 1000 entries are kept in
`data/activity.json`, on the bridge only.

## Assistants (MCP)

`POST /mcp` is an MCP server (streamable HTTP): TV status and commands, sleep
timer, scenes, all TVs off, finding and showing paintings, the art rotation and
brightness, the activity log, and `play_title`, which opens a film or episode in Stremio on the onn, or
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
GET  /api/activity                     what happened, newest first
GET  /api/scenes
POST /api/scenes/{save|run|delete}     {"name":"Movie night"}
POST /api/tvs/{id}/pair                {"code":"ABC123"}  (code only for onn)
POST /api/config                       {"id":"lg","host":"192.168.1.50","mac":"…"}
```

Commands: `power_on power_off power_toggle art_toggle art_on art_off
screen_off volume_up volume_down mute channel_up channel_down up down left
right ok back home menu exit info guide source captions play pause stop rewind
fast_forward digit_0…digit_9 app close_app input text`

## Security

By default anyone on your home network can use the remote. Set `"token"` in
`config.json` to require a password. `config.json` and `data/` hold addresses
and pairing keys, and are kept out of git.

## Credits

Art from the open collections of [The Metropolitan Museum of
Art](https://www.metmuseum.org/about-the-met/policies-and-documents/open-access)
and the [Cleveland Museum of Art](https://www.clevelandart.org/open-access).
Built on [aiohttp](https://github.com/aio-libs/aiohttp) and other open-source
libraries, listed in `requirements.txt`.

This is an independent hobby project, not affiliated with or endorsed by
Samsung, LG, onn, Google, Netflix, Stremio or either museum.
