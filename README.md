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
- **179 free paintings for the Frame,** from the Met and the Cleveland Museum
  of Art, with a new one each day if you like. 99 of them fill the whole screen
- **Your own photos and art sets** on the Frame, no Art Store subscription
- **Scenes:** one tap turns on a TV, opens an app and sets the volume
- **Activity log:** what was done, when, and by whom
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
  <img src="docs/more.png" width="900" alt="Three phone screens: the menu with scenes and sleep timer; the activity log; and the Frame's Art tab">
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

The installer prints the address to open on your phone
(`http://<pi-ip>:8787`) and the TVs it found. The remote starts by itself after
a reboot or power cut.

To update later, run `./update.sh`. It keeps your settings and pairings, and
goes back to the previous version if the new one doesn't start.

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
   router's device list. If it looks in the wrong place, give it the first
   three numbers of your network: `python3 discover.py 192.168.1`. Give each TV a **DHCP reservation** so its IP never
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

The main screen has power, four apps (Stremio, Netflix, YouTube, Prime Video),
volume, playback, captions and a direction pad. The ⋮ button holds the rest.
On an iPhone, use Share → Add to Home Screen to open it like an app.

**In the ⋮ menu**

- **Scenes** turn on a TV, open an app, set the volume, and can turn the other
  TVs off. One can also put art on the Frame
- **Sleep timer:** 30, 60 or 90 minutes per TV, or any custom length from
  1 to 720 minutes. It leaves the Frame alone if it is showing art, and it
  survives restarting the bridge
- **All TVs off** also turns off a Frame that is showing art. (The assistants'
  version leaves it on.)
- **Activity** lists what your phone, an assistant, the art rotation and the
  sleep timer did, and when a TV was seen to change. The Frame is checked once
  a minute for that. Text you type is never recorded. The last 1000 entries
  stay on the bridge, in `data/activity.json`
- Channels, all apps, Close app, and Setup

**Art on the Frame**

- **Paintings** come in ten collections (Impressionists, Japanese prints, Sea &
  coast…) and four seasons. By default you see only those that fill the
  screen. Turn off "Only art that fills the screen" for all 179; the rest get a
  muted mat. This matters most for sets with few wide works: Japanese prints
  goes from 2 to 12
- **Rotation** follows the seasons, with Christmas art in December, or stays
  with one collection: a new piece each day, or the Frame's own slideshow. It
  never interrupts what you're watching
- **Your photos:** upload JPG or PNG from your phone, choose a mat, show them as
  a slideshow, or delete them
- **Your own art sets:** put a zip or folder of pictures in `data/my-art/` and
  it becomes a collection. Big sets go to the Frame 24 at a time

**What differs per TV**

| | Frame | LG | onn |
|---|---|---|---|
| Volume number, exact volume | ✓ | ✓ | only up and down |
| Mute | ✓ | ✓ | switches, state unknown |
| Typing from your phone | – | ✓ | ✓ |
| Close app | main apps | ✓ | – |
| Picture off, sound on | – | ✓ | – |

App lists for the Frame and LG come from the TV, so they load only while it is
on.

## Security

- **There is no password by default:** anyone on your home network can use the
  remote. Set `"token"` in `config.json` to require one; the page asks for it
  once.
- **Never port-forward the bridge to the internet.** `data/` holds pairing keys
  that give full control of the TVs. It and `config.json` are kept out of git.

**To use it away from home,** pick one:

- [Tailscale](https://tailscale.com) on the bridge host, then
  `tailscale serve 8787`. The remote works on all your Tailscale devices.
- A Cloudflare Tunnel, but only with a Cloudflare Access login in front of the
  whole hostname that allows just your household. When that login runs out,
  the page reloads and shows it again.

## Assistants (MCP)

AI assistants that support MCP can connect to `http://<bridge-ip>:8787/mcp`, or
the same path on your own hostname.

| Ask for | Tools |
|---|---|
| "Are any TVs on?" | `tv_status` |
| "Set the living room to 15" | `tv_command`, `tv_apps` |
| "Play Home Alone in the bedroom" | `play_title` |
| "Turn off the bedroom in 45 minutes" | `sleep_timer`, `all_tvs_off` |
| "Start movie night" | `scenes`, `save_scene` |
| "Show a snowy Monet" | `find_art`, `show_art`, `frame_art`, `frame_art_select` |
| "Switch to Christmas art", "Dim the art" | `frame_art_rotation`, `frame_art_brightness` |
| "What happened last night?" | `activity_log` |

`play_title` opens films and episodes in Stremio on the onn, and Netflix titles
on the onn or, experimentally, the Frame. If the app was closed on the onn, it
picks the highlighted profile on the way.

Assistants can't pair TVs, change Setup, or upload or delete art.

`/mcp` has the same protection as the rest: the login in front of your
hostname, and the token if set, sent as `Authorization: Bearer …`. Never exempt
it from the login without setting a token.

## API

```
GET  /api/tvs                          status of every TV
POST /api/tvs/{onn|frame|lg}/command   {"command":"volume_up"}
                                       {"command":"app_name","value":"Netflix"}
                                       {"command":"volume_set","value":15}
                                       {"command":"text","value":"dune part two"}
POST /api/tvs/{id}/sleep               {"minutes":30}  (0 cancels)
GET  /api/tvs/{id}/apps
GET  /api/tvs/{id}/inputs
POST /api/tvs/{id}/pair                {"code":"ABC123"}  (code only for onn)
POST /api/config                       {"id":"lg","host":"192.168.1.50","mac":"…"}

GET  /api/scenes
POST /api/scenes/save                  {"name":"Movie night","tv":"lg","app":"Netflix",
                                        "volume":12,"others_off":true}
POST /api/scenes/{run|delete}          {"name":"Movie night"}
GET  /api/activity                     newest first

GET  /api/art/public                   the paintings and collections
GET  /api/art/rotation
POST /api/art/rotation                 {"enabled":true,"cadence":"daily","override":"sea"}
GET  /api/tvs/frame/art                what is on the Frame
POST /api/tvs/frame/art/fetch-public   {"slug":"great-wave"}  (shows a painting)
POST /api/tvs/frame/art/select         {"id":"MY_F0001"}
POST /api/tvs/frame/art/settings       {"brightness":5}
POST /api/tvs/frame/art/rotate-now     {}  (next piece)
POST /api/tvs/frame/art/upload         a form with "photo" and "matte"
POST /api/tvs/frame/art/delete         {"ids":["MY_F0001"]}
```

Commands: `power_on power_off power_toggle art_toggle art_on art_off
screen_off volume_up volume_down volume_set mute mute_on mute_off channel_up
channel_down up down left right ok back home menu exit info guide source
captions play pause play_pause stop rewind fast_forward digit_0…digit_9
app_name app close_app input text`. Not every TV has them all.

## License

[MIT](LICENSE). The paintings aren't part of the code; they come from the
museums' open collections.

## Credits

Art from the open collections of [The Metropolitan Museum of
Art](https://www.metmuseum.org/about-the-met/policies-and-documents/open-access)
and the [Cleveland Museum of Art](https://www.clevelandart.org/open-access).
Built on [aiohttp](https://github.com/aio-libs/aiohttp) and other open-source
libraries, listed in `requirements.txt`.

This is an independent hobby project, not affiliated with or endorsed by
Samsung, LG, onn, Google, Netflix, Stremio or either museum.
