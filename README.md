# romm-sync

Keeps game save folders in sync with a [RomM](https://romm.app/) server (5.5+),
across Linux desktops and SteamOS devices. Made for emulators and PC ports
that keep their saves in folders: Eglantine, Savage Wind, mkw-recomp, Recompia
and anything else you point it at.

Before a game starts, romm-sync fetches the newest save from RomM. When the
game exits, it uploads the new one. It is meant to be used through Steam
launch options, so it works the same in Desktop Mode and in Game Mode.

> Status: phase 1, the sync engine and command line. The GUI (sign-in,
> mappings, a syncing screen and a conflict dialog that work with a controller)
> comes next. It has been tested against a mock of the RomM API, not yet
> against a real server.

## How it works

- A **mapping** links one RomM game and one **slot** to a local save folder.
  RomM pairs saves on (game, slot). Each emulator or port gets its own slot,
  so Breath of the Wild can have an `eglantine` save and a separate
  `savage-wind` save, and neither overwrites the other.
- The save folder travels as a zip of its contents. The hash is RomM's own zip
  hash, so the server can tell identical saves apart from changed ones.
- RomM's sync protocol (`/api/sync/negotiate`) decides whether to upload,
  download or report a conflict. It uses what each device last synced, so
  differences between the devices' clocks do not matter.
- **Conflicts** happen when both devices changed the save since they last
  synced. The choices are:
  - keep this device's copy
  - take the server's copy
  - both: take the server's copy, and store this device's copy on RomM as an
    extra save without a slot
  - skip

  In a terminal romm-sync asks. When nobody can be asked, the newest save
  wins. **Whatever gets replaced is backed up locally first**, every time.
- Eglantine saves sync across devices even though each Eglantine install has
  its own profile ID. Only the contents of the game's folder
  (`…/save/0000000000000000/<profile>/<title-id>/`) are synced. Eglantine's
  settings, keys and firmware are never touched.

## Requirements

- Python 3.9 or newer. SteamOS and Arch ship it, and only the standard
  library is used.
- RomM 5.5 or newer, because this uses the device sync API. OIDC sign-in such
  as Authentik works: you approve the device in the RomM web UI.

## Setup

```bash
git clone https://github.com/niklas389/romm-sync ~/romm-sync
```

```bash
~/romm-sync/bin/romm-sync login --server https://romm.example.com
```

The second command prints a link and a code. Open the link anywhere you are
signed in to RomM and approve the device. Alternatively, use a client token's
**Pair** button in RomM and pass the code with `--pair-code 12345678`.

### Map your games

Eglantine saves are found automatically and matched to RomM games by the
title ID in the ROM file name:

```bash
~/romm-sync/bin/romm-sync suggest
```

```bash
~/romm-sync/bin/romm-sync suggest --apply
```

For the PC ports, use the built-in presets (find the ROM id with `search`):

```bash
~/romm-sync/bin/romm-sync search "Breath of the Wild"
```

```bash
~/romm-sync/bin/romm-sync map add --preset savage-wind --rom 123
```

| Preset | Default save folder |
|---|---|
| `savage-wind` | `$SAVAGEWIND_DATA_ROOT/save`, else `~/.local/share/savagewind/save` |
| `mkw-recomp` | `~/.local/share/mkw-recomp/profile` |
| `recompia` | none: pass `--path` (the `save/` folder inside your Recompia game folder) |

You can map any other folder too:

```bash
~/romm-sync/bin/romm-sync map add --rom 123 --emulator myport --path ~/.local/share/myport/saves
```

### Hook it into Steam

In the game's Steam shortcut, go to Properties, then Launch Options, and paste
the line from:

```bash
~/romm-sync/bin/romm-sync launch-options <mapping-id>
```

It looks like `/home/deck/romm-sync/bin/romm-sync run <mapping-id> -- %command%`.
If one shortcut starts Eglantine itself rather than a specific game, use
`run @eglantine -- %command%`. That syncs every Eglantine mapping.

## Commands

| Command | What it does |
|---|---|
| `login`, `logout` | pair this device, or forget its token |
| `status` | mappings, their folders and the last sync |
| `search TERM` | find a game's ROM id in RomM |
| `suggest [--apply]` | find Eglantine saves and match them to RomM games |
| `map add/list/remove/enable/disable` | manage mappings |
| `sync [ids…]` | sync now (all mappings by default; `@eglantine` selects by emulator) |
| `run ids… -- command` | sync, run the game, sync again |
| `backups ID`, `restore ID [file]` | list or restore local backups |
| `set --policy newest\|local\|server\|ask` | how conflicts are settled when nobody can be asked |

## Files

Each device has its own files. Do not copy them between devices: they hold
that device's ID and paths.

| What | Where |
|---|---|
| Config and mappings | `~/.config/romm-sync/config.json` |
| Token (mode 600) | `~/.config/romm-sync/credentials.json` |
| Backups | `~/.local/share/romm-sync/backups/<mapping>/` |
| Log | `~/.local/state/romm-sync/romm-sync.log` |

## Known limitations

- **Quitting from Steam:** if Steam force-kills the whole process tree
  instead of letting the game exit, the upload is skipped. The save is
  uploaded on the next launch or the next `sync`.
- **Beta server API:** RomM 5.5 is in beta, and its sync API may still change.
- **Time zones:** "newest" uses the file times inside the save, which zip
  stores in local time. Both devices should use the same time zone.

## Development

```bash
python3 -m unittest discover -s tests -t .
```

The tests run two simulated devices against `tests/mock_server.py`. Its sync
decisions follow RomM's `handler/sync/comparison.py`.
