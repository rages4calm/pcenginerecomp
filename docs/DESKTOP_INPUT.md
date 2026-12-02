# Desktop input profiles

Desktop consumers share host-side keyboard and SDL-standard gamepad bindings.
They can select an optional JSON profile through `--input-profile FILE` or
`DesktopOptions::input_profile`. Ports do not need their own SDL input loop.
The launcher remains consumer-owned. The headless runner has no physical input.

```json
{
  "format": "pce-desktop-input-1",
  "schema": 1,
  "slots": [
    {
      "port": 0,
      "keyboard": {
        "i": ["Z"], "ii": ["X"],
        "select": ["Left Shift", "Right Shift"], "run": ["Return"],
        "up": ["Up", "Keypad 8"], "right": ["Right", "Keypad 6"],
        "down": ["Down", "Keypad 2"], "left": ["Left", "Keypad 4"],
        "iii": ["A"], "iv": ["S"], "v": ["D"], "vi": ["F"]
      },
      "gamepad": {"index": 0, "deadzone": 16000}
    },
    {"port": 1, "gamepad": {"index": 1, "deadzone": 12000}}
  ]
}
```

The file is ASCII JSON, at most 16 KiB. Its strings may use ASCII Unicode
escapes. Integers are exact unsigned decimal values. Unknown fields,
duplicate keys/ports, malformed values and conflicting bindings are refused
before the host opens a window or graphics device. An explicit profile starts
with every slot unbound. Omitted slots, keyboard maps and gamepads stay disabled.
An empty `slots` array deliberately disables all guest desktop input.

The twelve action names, in guest-mask bit order, are `i`, `ii`, `select`, `run`,
`up`, `right`, `down`, `left`, `iii`, `iv`, `v`, `vi`. A keyboard action accepts
zero to four SDL scancode names. A physical key can belong to only one action
and player slot. Escape, Space and F11 remain host quit, pause and fullscreen
commands and cannot be rebound to guest actions. Enter/Return remains guest
Run except while a host display confirmation explicitly consumes it.

Gamepad `index` is required and is within 0..15. It selects an ordinal among
the currently connected SDL-recognized gamepads, sorted by their SDL instance
IDs. This is a process-local device choice, not a permanent USB identity.
Existing connected assignments are retained across hotplug events; a device
already owned by another player is never stolen. If an ordinal is missing
or already assigned, that slot remains without a controller. Disconnecting
and reconnecting hardware can change the ordinal for future assignments.
Profiles should be checked with the actual connected devices before play.

Optional gamepad `buttons` maps actions to SDL-standard names such as `south`,
`east`, `back`, `start`, `dpup`, `dpright`, `dpdown`, `dpleft`, `west`, `north`,
`leftshoulder` and `rightshoulder`. A present buttons map replaces every default
button binding, and cannot assign the same button twice. Without this field,
the names above map to the twelve actions in the order shown. The left stick
always supplies guest directions. Its deadzone is 0..32767, default 16000;
movement strictly outside the threshold sets a direction. The profile does
not change the guest joypad's two/six-button or multitap protocol. Multiple
guest ports require the consumer's existing multitap option.

Without a profile, the original keyboard aliases and first available gamepad
remain on slot 0, with a deadzone of 16000. Simultaneous opposing directions
retain their original guest masks; no new cancellation policy is imposed.

`DesktopHost::buttons(slot)` returns a host mask for slots 0..4, while the
argument-free call still returns slot 0. Held keys/gamepads and two-frame tap
pulses combine per slot. Redraw/readback do not age taps. Focus loss, pause
and device removal clear pending input, and checkpoint quiescence examines
all slots. `reset_input()` clears keyboard state and all pending taps without
touching guest state. A held physical gamepad is sampled afresh on the next
poll. Bindings are host configuration and are not serialized into guest
checkpoints. They load once at host construction; editing a file does not
silently change a running session.

The interface was independently implemented using Dungeon Explorer PC's
per-player binding workflow as a design reference.
[Project credit](https://github.com/gorigamia/dungeon-explorer-pc)

Authored tests use SDL's dummy/software renderer and virtual gamepads. They
check default compatibility, parser refusals, independent five-slot input,
custom deadzones, tap lifetime, focus/reset behavior and controller ownership
after disconnect. They do not establish compatibility with every physical pad.

## Hotkeys (#148)

Hotkeys are opt-in. A profile declares them in an optional `hotkeys` object:

```json
"hotkeys": {
  "keyboard": {"quick_save": ["F5"], "quick_load": ["F9"], "fast_forward": ["Tab"], "screenshot": ["F12"]},
  "gamepad": {"index": 0, "modifier": "back", "quick_save": "rightshoulder",
              "quick_load": "leftshoulder", "fast_forward": "righttrigger", "screenshot": "north"}
}
```

**Keyboard.** Hotkey keys share one namespace with guest keys, so a key is
either a hotkey or a guest binding, never both. Escape, Space and F11 stay
reserved, except that `menu` may use Escape (the menu then offers Quit).

**Gamepad.** A gamepad hotkey is a combination: hold the modifier, then press
the action's button or trigger. This follows RondoRecomp's controller model,
and the implementation is our own. The rules:

- The combination's second button never reaches the guest while the modifier
  is held.
- The modifier's own guest action, Select when Back is bound to it, reaches the
  guest only as a tap on a clean release, meaning one with no combination used.
- Order matters: pressing the action button first and then the modifier does
  nothing.
- Triggers act as buttons with hysteresis: pressed past half travel, released
  below a quarter.
- The gamepad must be one a player slot uses: `hotkeys.gamepad.index` must equal
  the `gamepad.index` of some slot.

Key names are SDL scancode names, such as `"Left Shift"`, `"Tab"` or `"F5"`.
Abbreviations like `"LShift"` are refused.

**Actions.**
- `fast_forward` runs while held, at `--fast-forward-speed` times real time
  (2–16, default 4). Audio is muted and its queue cleared, then resumes in step.
- `quick_save` and `quick_load` use one slot in `--quick-state-dir`.
- `screenshot` writes a new PNG of the presented frame to `--screenshot-dir`.
- `mark` records a playtest mark in `--marks-dir` without pausing (see below).
- `menu` opens and closes the in-game settings menu (#172). While it is open the
  guest and audio pause with no catch-up afterwards, and all input drives the
  menu: arrows or the d-pad choose, left/right change a value, Enter, Space or
  A confirm, and Escape, Backspace, B or Start go back. Keys and buttons still
  held when it closes reach the guest only after release. See
  [the in-game menu](PORT_RENDER_LAYERS.md#in-game-menu).

Declaring `quick_save` or `quick_load` without a quick-state directory, or
`screenshot` without a screenshot directory, is refused at start-up. In a
consumer `presentation` the directories and speed are `quick_state_dir`,
`screenshot_dir` and `fast_forward_speed`.

**Playtest marks and the residual log (#197).** These are for a long play
session that looks for problems: the player presses `mark` wherever something
looks wrong, and the session keeps a record of the code that still runs in the
interpreter. Both are opt-in. Neither pauses play or changes the guest.

- **`--marks-dir DIR`.** Each mark writes three things:
  - `mark-N.pcec`, numbered and never overwritten. A later session continues
    the numbering.
  - `mark-N.png`, a screenshot (desktop builds only).
  - One line in `marks.jsonl` with mark, frame, ticks, PC, all eight MPRs, Unix
    time, the file names, and `wram`.

  `--mark-watch ADDR` names WRAM bytes for `wram`, such as an area id or HP:
  repeatable, up to 16, physical `1F0000`-`1F1FFF`. The window shows
  `MARKED N` for two seconds.

  A mark uses the quick-state encoding and identity. Copied over `quick.pcec`,
  it loads with `quick_load` in the same build and recipe.
- **`--residual-log PATH`.** The host records executed identities. It writes
  the ones that ran in the interpreter as a `pce-code-capture-2` file, about
  every 30 seconds and at exit. Native hits are omitted (written as 0), and
  `retired_instructions` is the interpreted total, so the file validates like
  any extended capture. Compose it with `compose-history --history-version 2`
  (or 3), as extended captures require. Each write replaces the previous file
  only once it is complete, so a crash or forced kill keeps at most 30 seconds'
  less. It can run beside `--code-capture`, which still writes its full file at
  exit.

In a consumer `presentation`, use `marks_dir`, `mark_watch` (a list of
addresses) and `residual_log`.

**Quick state.** The quick-state slot is a checkpoint, under its own identity
context. It loads only in the same build and launch recipe, never as a
developer checkpoint, and not across cheat sets.
- It is not bound to the BRAM seed, because a load keeps the current BRAM: BRAM
  is the memory card, not the console. A quick save made in one play session
  therefore loads in the next, and the session's BRAM export never goes back
  in time.
- Saving writes a new file and then replaces the slot, so an interrupted save
  never damages the slot.
- A load is performed between dispatch calls. Keys and buttons held through it
  reach the guest only after release.
- A development `step_frames` pending across a load counts its remaining frames
  from the restored frame. Status reports `step_target`, and `DevClient.advance`
  follows it.
- A run that quick-loads reports `qualification_evidence: false`.
- Refused actions are reported in `host_actions.last_error` and are never fatal.
- Quick state excludes input scripts, captures, traces, firmware verification,
  the reference tier and offline diagnostics.

The development command `{"cmd":"hotkey","action":"quick_save"}` (or
`quick_load`, `screenshot`) queues the same action as its key. `menu` opens or
closes the menu, and `menu_up`, `menu_down`, `menu_left`, `menu_right`,
`menu_confirm` and `menu_back` press its keys (they reply with `menu_open` and
`selected`); status shows `host.desktop.menu`. Status shows
`host_actions` counts.

