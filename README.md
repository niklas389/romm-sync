# romm-sync

Keeps game save folders in sync with a [RomM](https://romm.app/) server (5.5+),
across Linux desktops and SteamOS devices. Made for emulators and PC ports
that keep their saves in folders: Eglantine, Savage Wind, mkw-recomp, Recompia,
Project Dodo and anything else you point it at.

Before a game starts, romm-sync fetches the newest save from RomM. When the
game exits, it uploads the new one. You hook it into a game through Steam
launch options, and it behaves the same in Desktop Mode, Big Picture and
SteamOS Game Mode, whether you use a mouse, a keyboard or a controller.

> Status: tested against a mock of the RomM 5.5 API, not yet against a real
> server. Please report anything that behaves differently on yours.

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
  synced. romm-sync shows both saves, with when and on which device each was
  saved, and lets you choose:
  - keep this device's save
  - keep RomM's save
  - keep both: RomM's save is used here, and this device's save is stored on
    RomM as an extra save without a slot
  - decide later

  **Whatever gets replaced is backed up on this device first**, every time.
  When nobody can be asked (no screen, or a script), a setting decides; by
  default the newest save wins.
- **Around a game:** the save is synced before the game starts and again after
  it exits. When RomM cannot be reached, romm-sync waits a few seconds and
  tries again (a handheld that just woke up has no network yet), then starts
  the game with the save on this device and says so; the save syncs the next
  time. After the game the window stays out of sight for a quick save, and
  shows when saving takes longer or needs a decision. A game stopped from
  Steam still gets its save uploaded. No problem with RomM keeps a game from
  starting: at worst you are asked whether to play anyway.
- Eglantine saves sync across devices even though each Eglantine install has
  its own profile ID. Only the contents of the game's folder
  (`…/save/0000000000000000/<profile>/<title-id>/`) are synced. Eglantine's
  settings, keys and firmware are never touched.

## Install

Download `romm-sync-x86_64.AppImage` from the
[releases](https://github.com/niklas389/romm-sync/releases), or from the
artifacts of the latest build run until there is a release. Put it somewhere
permanent and make it executable:

```bash
mkdir -p ~/Applications && mv ~/Downloads/romm-sync-x86_64.AppImage ~/Applications/
```

```bash
chmod +x ~/Applications/romm-sync-x86_64.AppImage
```

The AppImage includes its own Python and Qt, so nothing gets installed on
SteamOS. It works the same on Arch.

### Updates

When the app opens, it looks for a newer release on GitHub. If there is one,
it shows what is new and asks; *Update and restart* downloads the new
AppImage, checks it against the SHA-256 published with the release, and
replaces the file in place. The path stays the same, so the Steam shortcut
and the games' launch options keep working. A download that does not match
is thrown away and nothing changes.

*Settings → Updates* chooses between stable releases only and stable releases
plus pre-releases (each device decides for itself), turns the check off, and
checks on demand. Games launched through Steam never check, so updates never
delay a game. Update both devices, so that they run the same version.

## First start (Desktop Mode)

1. Open the AppImage.
2. **Pair:** enter your RomM address and choose *Pair this device*. Open the
   link, or scan the QR code, on any device where you are signed in to RomM,
   and approve. This works with Authentik or any other sign-in. Alternatively,
   choose *Enter a pairing code* and use a code from a client token's **Pair**
   button in RomM.
3. **Add games:**
   - *Eglantine*: save folders are found automatically and matched to your
     RomM games by the title ID in the ROM file name. *Add all matched* adds
     them in one go.
   - *PC port*: Savage Wind, mkw-recomp, Recompia or Project Dodo. Pick the RomM game and
     check the folder.
   - *Other folder*: any game or emulator.
4. In *Settings → Steam library*, add your Eglantine game folder and choose
   **Update Steam library**.

Do this on each device. The mappings belong to each device, because the save
paths and Eglantine profile IDs differ.

| Port | Default save folder |
|---|---|
| Savage Wind | `$SAVAGEWIND_DATA_ROOT/save`, else `~/.local/share/savagewind/save` |
| mkw-recomp | `~/.local/share/mkw-recomp/profile` |
| Recompia | choose `save/` inside your Recompia game folder (Settings → Saves → Save folder). Its `save/account` identity syncs with it, so both devices share one account. |
| Project Dodo | `user/device_save` inside the game folder chosen in its launcher (read from `~/.local/share/ACNHRecomp/launcher.ini`), else `~/.local/share/ACNHRecomp/Game/user/device_save`. Its own backups and save profiles (`user/backups`, `user/profiles`) stay on the device. |

## Steam library

*Settings → Steam library → Update Steam library* adds romm-sync itself and
every synced game to Steam as non-Steam games, with artwork from RomM (cover,
background art, logo). Each game's shortcut syncs before and after you play.
Run it again after adding or removing games: it adds new games, updates
names, programs and launch options, and removes shortcuts of games you
removed. Steam only reads its library when it starts, so romm-sync asks, then
closes Steam, updates the library and starts Steam again (Desktop Mode only).

- **Shortcuts you made yourself** with romm-sync launch options are taken
  over. They keep their Steam ID, so play time, collections and controller
  settings stay. Other shortcuts are never touched.
- **Artwork you chose in Steam** is kept: romm-sync only replaces images it
  put there itself.
- **PC ports** run their own program: the one chosen on the game's page,
  else the newest matching AppImage in `~/Applications`, `~/.appimage`,
  `~/AppImages`, `~/.local/bin`, `~/Games` or `~/bin`, or in a folder directly
  inside one of them (so a new version of mkw-recomp is picked up at the next
  update), else for Recompia the program next to its save folder. Project Dodo's
  package is found through the menu entry its launcher's *Add to desktop*
  makes.
- **Project Dodo** starts with its player (`acnh`, or `acnh_compat` on a CPU
  without AVX2) and the game folder, not with its launcher. The launcher
  closes once the game is up, and the save would be uploaded then, before you
  have played, and not after. If you choose the launcher or
  `Start ACNHRecomp.sh` as the program, the player beside it is used. Open the
  launcher yourself to prepare the game the first time, and for its settings,
  updates and save profiles.
- **Eglantine games** run Eglantine with the game file (`-g <file>`). In
  *Eglantine program* choose the Eglantine AppImage (a file; it is found
  automatically in the folders above or as `eglantine` on the PATH). In
  *Switch game folders* add the folders that hold your `.nsp` / `.xci` files;
  the file whose name holds the game's title ID
  is used, the base game rather than its update or DLC.
- A game whose program or game file is missing is listed with the reason and
  left out until it is found.
- **Sync only:** a game you only keep in sync on a device, without playing it
  there (no game file, say), gets *Sync only* on its page. It gets no
  shortcut on that device, and a shortcut it had is removed at the next update.
- A paused game's shortcut still starts the game, without syncing. So does a
  removed game's shortcut until the next update removes it.

Command line: `steam-library [--check] [--yes]`; `set --eglantine PATH`,
`set --rom-dir DIR`, `set --program MAPPING=PATH`, `set --sync-only MAPPING`,
`set --shortcut MAPPING`.

### Hooking a game in by hand

On a game's page, **Copy** the Steam launch options and paste them into any
shortcut's **Properties → Launch Options**. They look like this:

```
/home/deck/Applications/romm-sync-x86_64.AppImage run <mapping-id> -- %command%
```

When you start the game, a "Getting your save ready" screen appears for a
moment, then the game starts. After you quit, "Saving your progress" uploads
the save. If RomM is unreachable, the game starts anyway and the save is
uploaded next time. If one shortcut starts Eglantine itself rather than a
specific game, use `run @eglantine -- %command%` to sync every Eglantine
mapping.

### The app in Game Mode

The Steam library update above also adds romm-sync itself, so you can open it
from Game Mode (`add-to-steam` adds only the app). After moving the AppImage,
update the library again; the old entry stays and can be removed in Steam.

In Game Mode the app opens full screen with large controls. Navigation:

| Control | Action |
|---|---|
| D-pad or left stick | move |
| A | select |
| B | back |
| Y | sync |
| LB / RB | switch tab |

Text fields use Steam's on-screen keyboard (Steam + X). Pairing is easiest
from Desktop Mode.

romm-sync reads the controller directly from `/dev/input`, because Game Mode
gives a program gamepad input, not keyboard input. On SteamOS the logged-in
user may read these devices. If the controller does nothing, check
*Settings → About*: it says whether a controller was found.

## Command line

Everything also works without the GUI. With no command, the AppImage opens
the app.

| Command | What it does |
|---|---|
| `login --server URL [--pair-code CODE]`, `logout` | pair this device, or forget its token |
| `status` | mappings, their folders and the last sync |
| `search TERM` | find a game's ROM id in RomM |
| `suggest [--apply]` | find Eglantine saves and match them to RomM games |
| `map add --rom ID (--preset NAME \| --emulator NAME --path DIR)` | add a mapping |
| `map list/remove/enable/disable` | manage mappings |
| `sync [ids…]` | sync now (all mappings by default; `@eglantine` selects by emulator) |
| `run ids… [--no-gui] -- command` | sync, run the game, sync again |
| `launch-options ID` | print the Steam launch options |
| `backups ID`, `restore ID [file]` | list or restore local backups |
| `set --policy newest\|local\|server` | how conflicts are settled when nobody can be asked |
| `set --updates stable\|prerelease` | which releases updates offer |
| `gui [--big]` | open the app (`--big`: full screen, large controls) |
| `steam-library [--check] [--yes]` | add, update and remove the games' Steam shortcuts (restarts Steam) |
| `add-to-steam [--yes]` | add only the app to Steam as a non-Steam game (restarts Steam) |
| `update [--check] [--pre]` | update the AppImage to the newest release (`--pre`: include pre-releases) |

## Files

Each device has its own files. Do not copy them between devices: they hold
that device's ID and paths.

| What | Where |
|---|---|
| Config and mappings | `~/.config/romm-sync/config.json` |
| Token (mode 600) | `~/.config/romm-sync/credentials.json` |
| Backups | `~/.local/share/romm-sync/backups/<mapping>/` |
| Log | `~/.local/state/romm-sync/romm-sync.log` |
| Cover cache | `~/.cache/romm-sync/covers/` |
| Launch wrapper copy (about 200 MB per version, removed after two days unused) | `~/.cache/romm-sync/runtime/` |
| Steam artwork | `~/.local/share/romm-sync/steam/`, copied into Steam's `userdata/<account>/config/grid/`; `artwork.json` records what romm-sync wrote there |
| Steam shortcuts backup | `userdata/<account>/config/shortcuts.vdf.romm-sync-backup`, written before each change |

## Known limitations

- **Quitting from Steam:** romm-sync passes Steam's stop signal on to the
  game and stays alive to upload. If Steam force-kills the whole process tree
  anyway, the upload is skipped. The save is then uploaded on the next launch
  or the next sync.
- **Beta server API:** RomM 5.5 is in beta, and its sync API may still change.
- **Time zones:** "newest" uses the file times inside the save, which zip
  stores in local time. Both devices should use the same time zone.

## Development

The sync engine and the command line need only Python 3.9 or newer and its
standard library. The GUI needs PySide6. To run from a checkout:

```bash
pip install "PySide6-Essentials>=6.6,<7" "qrcode>=7"
```

```bash
bin/romm-sync
```

To run the tests (the GUI tests are skipped without PySide6):

```bash
QT_QPA_PLATFORM=offscreen python3 -m unittest discover -s tests -t .
```

The tests run two simulated devices against `tests/mock_server.py`. Its sync
decisions follow RomM's `handler/sync/comparison.py`.

To build the AppImage (needs [uv](https://docs.astral.sh/uv/)):

```bash
packaging/build-appimage.sh dist
```

CI builds it on every push. Pushing a `v*` tag publishes a release with the
AppImage and its `.sha256`; the version is taken from the tag. A tag with a
suffix, such as `v0.2.0-beta.1`, is published as a pre-release.
