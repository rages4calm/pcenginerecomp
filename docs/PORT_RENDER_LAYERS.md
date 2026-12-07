# Immutable scene layers for port rendering

`pce/port_render.hpp` supplies host-only scene composition and tilemap sampling.
These original implementations use the useful interfaces in
[RondoRecomp](https://github.com/gminustwo/RondoRecomp/blob/a4f254542e3e85244c229e3e12643f85ee9e162b/runtime/pce/video.h)
as a reference. No upstream implementation or game data is included.

Ports supply immutable scene data and qualify an original-size reconstruction
against completed guest RGB before enhancing it. The helpers perform no guest
memory reads, device clocks, collision checks, interrupts or state writes.
ABI 29 and checkpoint encodings are unchanged.

## Composition and masks

`compose_port_layers(PortLayerInput)` accepts complete BG/sprite index planes,
or empty planes for backdrop/no sprites. BG indices are zero or 1..255 with a
nonzero low color nibble. Sprite indices are zero or 257..511 with a nonzero low
nibble. The port first resolves sprite ordering into one candidate per pixel.
A zero/one priority flag accompanies every sprite-plane pixel; behind-BG sprites
remain visible through transparent BG zero.

Supply one complete 512-color GRB9 palette, or one palette per row. Controls are
empty for standard RGB, one VCE control byte, or one per row. The explicit
backdrop index defaults to zero; a caller can select 256 for a known burst scene.
The helper does not infer display mode or recover palette history.

The returned `PortLayerFrame` owns its buffers:

| Field | Contents |
| --- | --- |
| `image` | Composited RGB. |
| `sprite_visible` | One byte per pixel: candidate sprite visibility. |
| `background` | BG alone, including the selected backdrop. |
| `behind_background` | Candidate sprite RGB where opaque BG hides it; BG otherwise. |

These buffers support scenery lighting that preserves actors, or revealing a
known underlay while moving scenery. Hardware sprite limits, collisions and
gameplay visibility remain unchanged.

## Wider tilemaps

`sample_port_tilemap(PortTilemapView, PortViewport)` returns BG indices from an
explicit host tilemap. Cells choose a decoded 8×8 four-bit tile, palette and
optional X/Y mirroring. Mirroring is a host enhancement, not a claim that PCE BG
hardware flips tiles. Inputs are decoded host data, not packed BAT or live VRAM.

Signed X/Y origins and optional per-output-row scroll offsets support wider
views and raster bands. Offsets are added to the origin, not substituted for it.
Choose wrap or clip explicitly; negative origins use mathematical wrapping.
An optional half-open output clip rectangle limits sampling; other pixels receive
the supplied outside index. Ports own room limits, streaming, actors and cameras.

Outputs are bounded to 8,192 pixels per axis and 16 million total pixels. Maps
are bounded to 1,024 cells per axis/one million cells; up to 65,536 complete 8×8
tiles are allowed. Invalid shapes, indices and colors fail explicitly. All source
spans must remain immutable for the call.

## Wider sprite planes

`sample_port_sprites(PortSpriteView)` decodes sprites for any viewport,
including one wider or taller than the guest screen. The port supplies the SATB
(256 words) and VRAM (32,768 words) it captured, an output size, and the screen
coordinate of the output's top-left pixel, which can be negative. SATB X 32 is
screen column 0 and SATB Y 64 is display line 0.

The decode is the hardware's, as `render_snapshot` uses it:

- sizes, CGX/CGY pattern masks, flips, and MWR's two-bit pattern mode;
- the first nontransparent sprite in SATB order owns a pixel, even when it is
  behind the background.

On the guest screen's own viewport, the output equals `render_snapshot`'s
sprites; randomized tests check that.

Two options are for wide views:

- **`line_limit`** counts sprite cells per line in SATB order, as the hardware
  does: a 32-wide sprite takes two, and one at the boundary keeps only its first
  half. 16 reproduces the hardware; 0 lifts the limit, so sprites the hardware
  would drop stay visible. `limited_rows` lists the output rows where the limit
  dropped a cell.
- **`wrap_x`** draws each sprite again 1,024 pixels to the left. SATB X is ten
  bits, so a sprite parked at the far right of X space appears left of the
  screen, where a wide view can show it.

The result's `sprites` and `front` feed `PortLayerInput::sprites` and
`sprite_front` directly. Pattern addresses past `$7FFF` are open bus on the
hardware; here they read as transparent. Ports still own which frame's SATB and
VRAM they capture. The helper never reads a live Bus.

## Frame-latched video state

A port renderer often has to draw tiles and sprites that are not in the guest
frame, and their graphics live only in VRAM and the VCE. `DesktopFrameInput::
video_state()` returns a read-only `FrameVideoState` for the frame being
presented, holding what the VDC and VCE displayed:

| Field | Contents |
| --- | --- |
| `vram` | All 32,768 VRAM words as the frame's first displayed line began |
| `palette`, `vce_control` | The 512 VCE GRB entries and the control byte at that line's first dot |
| `vdc_registers` | All 20 VDC registers as the first displayed line began (MWR, CR, timing, ...) |
| `satb` | The VDC's internal sprite table as the first displayed line saw it: the sprites this frame showed |
| `line_scroll_x`, `line_scroll_y`, `line_displayed` | The BXR/BYR each displayed line actually rendered with |
| `vram_changes_displayed` | VRAM words changed (CPU or DMA) from the first displayed line through the end of the last |
| `color_changes_displayed` | Palette entries or VCE control changed over the same lines |

Everything is latched at the first displayed line because by completion the
frame's VBlank has already happened: the game's VBlank handler has written the
next frame's palette and tile uploads, and the end-of-frame SATB DMA holds the
next frame's sprite table. A completion copy is one frame ahead, which shows as
colour remaps on alternating frames in any game that animates its palette.
A frame with no displayed line keeps the completion values.

The per-line scroll comes from the scanline renderer's own latches, so raster
splits that rewrite BXR/BYR mid-frame appear line by line. VRAM and the palette
have no per-line copy. Instead, the two change counts say whether the latched
state is what every line used: zero means it is exact, and a non-zero count
means the game changed VRAM or colours mid-display, so a renderer that needs
exactness should return `false` and publish the guest frame. A write that
stores the value already there is not a change. Other register writes during
display (besides scroll) are not counted.

The desktop host latches this state only when a port view is selected. It is host
diagnostic state, not guest state. Checkpoints are byte-identical with or without
it, and after a restore `video_state()` is `nullptr` until the next complete
frame. A renderer should then return `false` to publish the guest frame.

The same state is available over paused TCP for development checks, for example
to score a renderer model in Python against captured guest frames before
compiling it. `capture_video_state` (`on` 0 or 1) turns the latch on in any host,
with or without a port view. `read_video_state` returns `sequence`,
`vce_control`, `vdc_registers`, `vram_changes_displayed` and
`color_changes_displayed`, plus lowercase-hex blobs: `vram`, `palette`,
`satb`, `line_scroll_x` and `line_scroll_y` (16-bit words, little-endian), and
`line_displayed` (one byte per row). Until a frame completes with capture on it
refuses with an explicit "no latched frame" error. Both commands require a
quiescent pause. `scripts/dev_client.py` decodes the reply with
`read_video_state()` into bytes and word lists.

### Publish and fallback counters

With a port view, TCP `status` and the final report carry `port_renderer`:
`view`, `published` and `fallback` counts, plus `last_width`, `last_height` and
`last_published`. Counts are per completed guest frame, and redraws of the same
frame are not counted, so `fallback / (published + fallback)` is the real
fallback rate of a play session.

## Reconstruction, timing and checkpoints

Use [PresentationHistory](PRESENTATION_HISTORY.md) to compare the original-size
reconstruction before selecting an enhanced frame. Supply guest sequence/ticks,
scene identity, presentation epoch, view and drawable geometry. Preserve guest
fallback on mismatch. Effects should use guest sequence/ticks, so paused redraws
and resizing do not advance their animation.

Guest output retains composite RGB and line indices, not complete separate-layer
history. Current RAM/VRAM cannot establish what earlier dots looked like. Per-row
palettes only describe row-stable data; mid-line writes need a more precise source
or fallback. Consumer snapshots/temporal buffers must be invalidated or rebuilt
after checkpoint epoch changes. No helper metadata is added to guest checkpoints.

The [authored CMake example](../examples/render-layers/README.md) programs real
BG/SATB, checks exact original RGB, then demonstrates wider sampling, masks and
underlays. Its wider repeated pattern is authored extrapolation, not recovered
offscreen game data. It uses CMake `PORT_RENDERER`.

## Renderers in descriptor builds

Consumer descriptors and preparation recipes declare a renderer like a title
adapter, as a closed source directory:

```toml
# preparation recipe
[port_renderer]
source = "renderer/render.cpp"
headers = ["renderer/view.hpp"]
```

Preparation copies the files into the consumer's `port-renderer/` and writes the
hash-bound descriptor form (`source = {path, sha256}` plus contiguous `h000...`
header bindings). Verification requires that directory to contain exactly the
bound source and headers. `project.build` compiles the renderer only into desktop
builds (`PORT_RENDERER`); headless packages keep the binding but cannot present a
port view. At launch, `presentation={"port_view": "16:9"}` (or `guest`, `4:3`,
`21:9`, `auto`) adds `--port-view` and is refused without a desktop build and a
declared renderer.

## Renderer settings

A renderer can declare settings the player chooses at launch, such as an
optional HD layer or its strength. Declare them beside the source, in the
recipe or the descriptor:

```toml
[port_renderer]
source = "renderer/render.cpp"
files = ["hd_pack"]                       # up to 16 owner-supplied files

[port_renderer.settings]                  # up to 32 integer settings
hd = { min = 0, max = 1, default = 1 }
dedither = { min = 0, max = 100, default = 0 }
```

Names are 1–32 characters of `a-z`, `0-9` and `_`, starting with a letter.
Preparation copies the declaration into the descriptor, and verification
refuses a malformed one (a default outside its range, a duplicate name).

At launch, `presentation={"port_view": "16:9", "port_settings": {"hd": 1},
"port_files": {"hd_pack": path}}` is checked against the declaration. Unknown
names, out-of-range values and missing files are refused, as is either key
without a port view. Every declared setting is passed, with its default when
not chosen, as `--port-setting NAME=INTEGER`; each chosen file as
`--port-file NAME=PATH`. The host refuses malformed or duplicate arguments,
files that do not exist, and settings without a port view.

The renderer reads them from its input:

```cpp
const bool hd = input.setting("hd").value_or(1);   // nullopt: host run directly
if (const std::string* pack = input.file("hd_pack")) { /* load once, cache */ }
```

`setting` returns `nullopt` and `file` returns `nullptr` when the host was
started without them, for example run by hand rather than through
`prepare_launch`. Use the declared default then. Files are not read by the
toolkit; a renderer that cannot load one should keep working without it.

Settings are host-only. They never reach guest state, checkpoints or build
identity, so changing one needs no rebuild. TCP `status` and the final report
list them under `port_renderer` as `settings` (name to value) and `files`
(names only; the paths are the owner's and are not reported).

The [widescreen example](../examples/widescreen/README.md) hides its HUD with
`--port-setting hud=0`.

## Display-paced presents

By default the host presents once per completed guest frame (about 59.83 Hz).
On a 75 Hz display that repeats about 15 frames a second, so motion is uneven.
`--present-rate display` (`presentation={"port_view": "16:9", "present_rate":
"display"}`) presents once per display refresh with VSync, while the guest
keeps its own clock exactly as before: guest cadence, audio and checkpoints
are unchanged.

The display runs **one guest frame behind**. At each refresh the host takes
the guest time that refresh will be shown at, finds the newest completed frame
at or before it (`current`) and the frame before that (`previous`), and calls
the port's optional between-frames renderer:

```cpp
bool between(const pce::DesktopFrameInput& previous, const pce::DesktopFrameInput& current,
             double phase, pce::VideoFrame& output);
static pce::RegisterDesktopBetween register_between(&between);  // namespace scope, once
```

`phase` in [0,1) is how far display time has moved from `previous` towards
`current`. Both inputs are snapshots taken as each frame completed: the guest
RGB, the frame's latched video state, and RAM. `peek()` reads RAM from the
snapshot (the next frame is already emulating) and ROM live. Return `false` to
present `previous`'s image, the one render_desktop_frame made for it, which is
what the display time shows without interpolation. A port that registers no
renderer gets even VSync presents of those images, still one frame behind.

The renderer should interpolate only what it can prove: for example the camera
offset it already reconstructs, or sprites matched slot by slot between the
two SATs. Pairs are offered only for consecutive frames of one presentation
epoch, so restores, memory writes and cheats never interpolate across a jump.
Interpolated images are host-only, like every port view.

The schedule: a present is due 2 ms plus the renderer's lead before each
predicted vblank. The lead is a running average of the between-frames
renderer's time plus a quarter, capped at half a refresh, so the present call
itself still comes before the vblank and waits for it. That wait re-learns the
vblank time. A present that arrives late does not block and leaves the
schedule alone. The host checks for a due present while waiting for a frame's
deadline and about every millisecond of guest time while emulating. Display
mode requires a known refresh rate (24 to 1000 Hz) and refuses
`--unthrottled on`.

Everything runs on one thread, so the work per second has to fit: about 60 ×
(emulating a frame + render_desktop_frame) plus about 75 × (between + upload)
at 75 Hz. When it does not, **the guest keeps its clock first** (#162). A
present runs only if the guest, after it, would be at most 4 ms behind wall
time (the pacer catches that up); otherwise that refresh keeps showing the
previous image. The host learns a present's cost as a running average of
render, upload and the present call. The first sample is capped at one
refresh and later ones at twice the estimate, and every refresh it holds back
shrinks the estimate by an eighth, so a one-off slow present (a renderer
loading its assets) cannot stop presents for good (#165). A refresh with nothing new (the image on
screen is already the right one) is not presented at all, since the display
repeats it by itself.

Measured on a 74.97 Hz display with the widescreen example and an artificial
load, per guest frame / per between call:

| Load | Before #162 | After |
| --- | --- | --- |
| none | 60 fps, 75 presents/s | same |
| 2 ms / 8 ms | 60 fps, 35 interpolated/s | 60 fps, 60 interpolated/s |
| 8 ms / 8 ms | **45 fps**, 16 interpolated/s | 60 fps, 30 interpolated/s |

A full-size upload is a real share of that cost: about 3 ms for 1704×960 RGB
with the GPU renderer, against under 0.5 ms for the present itself. A renderer
that interpolates at guest size and lets the display scale pays far less.

TCP `status` (under `host.desktop`) and the final report carry `display`:
`present_rate`, `vsync`, `refresh_hz`, `guest_frames`, `presents`, and
`interpolated` / `latest` / `repeated` presents (between images, a frame's image
shown for the first time, the same image again), plus `between_renderer` and
`present_max_ns`. `presents / guest_frames` is presents per guest frame.
`missed` counts refreshes that got neither a present nor a skip (the host was
busy past a due time): refreshes elapsed while running, minus those handled.
`presents + repeated` can exceed the refresh rate: a present that returns before
its vblank lets a second one queue the next refresh's image early, which keeps
every refresh fed (forcing one present per refresh measured 75 -> 64 presents
and 0 -> 8 missed a second). Read `missed` as a lower bound: it is 0 whenever
every refresh got an image. Where the time goes, as totals in nanoseconds: `frame_render_ns`
(render_desktop_frame), `between_ns` (the between-frames renderer), `upload_ns`
(uploading and drawing each presented image) and `present_ns` (the present call,
mostly the VSync wait). `lead_ns` is the schedule's current render lead,
`cost_ns` the running cost of one plain present (upload, drawing and the
present call), and `deferred` counts refreshes whose due present was held back
because the guest could not afford even a plain present and that refresh got no
present at all. `repeated` now counts refreshes skipped because nothing new was
ready.

An in-between image is priced separately (#207): a refresh that can afford a
plain present but not the between-frames renderer on top shows the guest
frame's own image instead, and counts in `between_declined`. One combined
estimate used to let in-between presents, about three times a plain one,
price out whole refreshes, so a guest a few milliseconds behind dropped guest
frames from the screen (presents fell below guest frames at 75 Hz). Each
declined refresh shrinks the in-between estimate by 1/8, so interpolation is
tried again within a few refreshes. On Windows `power_throttling_opt_out` and
`mmcss_games` report the scheduling described in
[DESKTOP.md](DESKTOP.md).

Measured on Windows with a 74.97 Hz display and the
[widescreen example](../examples/widescreen/README.md), whose renderer moves the
player and camera between frames: 74.2 to 74.8 presents per second against
about 60 guest frames, 296 of 298 presents interpolated with a visible window,
and no pacing rebases.

## In-game menu

With a `menu` hotkey in the input profile ([DESKTOP_INPUT.md](DESKTOP_INPUT.md)),
the player can open a settings menu during play (#172). The host owns the
mechanics: pausing (guest and audio, no catch-up), input, applying changes and
saving them. Nothing in it touches guest state, checkpoints or identities.

**Items.** A renderer's declared settings appear first, with optional fields
that only affect the menu:

```toml
[port_renderer.settings.hd]
min = 0
max = 1
default = 1
label = "HD frame & HUD"      # up to 48 characters; default: the name
section = "Display"           # up to 32; sections appear in declaration order
choices = ["Off", "On"]       # one label (up to 24) per reachable value
step = 1                      # left/right and confirm move by this; must divide max - min
help = "4x frame and status bar art"   # up to 160
apply = "live"                # or "next_launch"
```

A `live` change reaches the next `render_desktop_frame` and between call through
`input.setting()`, and the paused image is redrawn with it at once. A
`next_launch` change is only saved: use it for anything that must not change
mid-session, such as title-adapter boosts (a consumer launcher maps the saved
value to its own option). The host then adds:
- **Video:** Widescreen (Off, 4:3, 16:9, 21:9, fit window; live, in port
  renderer builds), Fullscreen (live) and Shader (next launch);
- **System:** Resume, Quick save, Quick load and Screenshot (when their
  directories are set) and Quit to desktop.

**Saving.** `presentation={"menu_settings": PATH}` (`--menu-settings PATH`)
names a file the host rewrites atomically after every change:

```json
{"schema":1,"port_settings":{"hd":1,"exp_boost":2},
 "presentation":{"port_view":"16:9","fullscreen":false,"shader":"sharp"}}
```

It holds every declared setting and the host's Video choices. A launcher reads
it at the next start and passes the values as `port_settings` and
`presentation`. The file is never read by the host.

**Drawing.** By default the host draws a plain overlay over the paused image:
an integer-scaled 8-pixel font, a slate panel with a 55% scrim, the selected
row in red, "(next launch)" beside changed next-launch values, and the selected
item's help. A port can draw the whole menu in its own style instead:

```cpp
bool draw_menu(const pce::DesktopMenuView& view, pce::VideoFrame& output);
static pce::RegisterDesktopMenu register_menu(&draw_menu);
```

The view holds `background` (the paused image the port renders with its
current settings), `drawable` (display pixels, for choosing a crisp text
scale), `refresh` (increments on every redraw, about 60 a second, for a
blinking cursor), `title`, `items` (every item, the host's included:
`kind`, `id`, `section`, `label`, `help`, `choices`, `min`, `max`, `value`,
`value_text()`, `next_launch`, `changed_since_open`), `selected`, and `input`:
the device the player last used on the menu (`keyboard`, `xbox`,
`playstation`, `nintendo` or `gamepad`, from SDL's gamepad type) for button
prompts. On Nintendo layouts confirm (south) is labelled B. Return `false` to
fall back to the host's overlay, whose prompts follow the same device.
