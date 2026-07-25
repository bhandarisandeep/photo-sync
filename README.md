# photo-sync

Batch-uploads local photos to a phone's FTP folder, in chunks sized to fit
the phone's free space, tracking what's already been sent so re-runs only
send new files.

## The workflow this is built for

1. Run `sync`. It clears the phone's target folder (after confirming with
   you), then uploads the next batch of not-yet-sent photos, filling up to
   ~90% of the phone's free space.
2. Disconnect the phone, let it back up that batch to Google Photos.
3. Come back and run `sync` again — it wipes the folder and sends the next
   batch. Repeat until `status` shows nothing pending.

Nothing is ever re-sent: a local index file remembers every photo that's
already been uploaded.

## Requirements

- Python 3.9+ (standard library only — nothing to `pip install`)
- An FTP server app running on the phone (already set up)
- Optional: [ADB](https://developer.android.com/tools/releases/platform-tools)
  (`adb`), so the script can read the phone's free space automatically. Without
  it, use `--manual` and type the number each run.

### Windows

- Install Python from [python.org](https://www.python.org/downloads/) (check
  "Add python.exe to PATH" during install).
- Optional, for ADB: download the "SDK Platform-Tools for Windows" zip from
  the link above, unzip it somewhere permanent (e.g.
  `C:\platform-tools`), and add that folder to your `PATH`.

### Mac

- `python3` is preinstalled (or `brew install python`).
- Optional, for ADB: `brew install android-platform-tools`.

### Phone (Pixel)

- Your FTP server app should already be running with a known host/IP, port,
  username, password, and upload folder — that's what goes in `config.json`.
- To use the automatic free-space check, enable USB debugging (Settings >
  About phone > tap "Build number" 7 times to unlock Developer Options, then
  Settings > System > Developer Options > USB debugging) and connect via
  cable, or pair over Wi-Fi (Developer Options > Wireless debugging), once
  per machine you run this from.

## Setup

```
git clone <your-repo-url>
cd photo-sync
cp config.example.json config.json
```

Edit `config.json`:
- `source_dirs`: folders to scan for photos on **this** machine (Windows and
  Mac paths will differ — that's expected, each machine keeps its own
  `config.json`).
- `ftp`: your phone's FTP host/port/username/password/remote_dir.
- `adb`: leave as-is if `adb` is on your `PATH`; otherwise set `path` to the
  full path to the `adb` binary, or ignore it and always use `--manual`.
- `storage.reserve_percent` / `safety_margin_mb`: how conservative to be
  when filling a batch (defaults: fill to 90%, minus a 200MB buffer).

`config.json` and the index file are gitignored — they're machine-specific
and contain your credentials, so they never get pushed.

## Usage

```
python photo_sync.py status          # see what's found / already sent / pending
python photo_sync.py sync            # clear phone folder, upload next batch (adb free-space check)
python photo_sync.py sync --manual   # same, but type free space in GB instead of using adb
python photo_sync.py sync --dry-run  # show what would be deleted/uploaded, change nothing
python photo_sync.py sync --yes      # skip the "really delete?" confirmation
python photo_sync.py reset-index     # forget upload history, start over
```

On Mac, use `python3` instead of `python` if that's how it's installed there.

## Using this on multiple machines

Clone the repo on each machine, then on each one:

```
cp config.example.json config.json
```

and fill in that machine's own `source_dirs` and FTP credentials. The index
file (`~/.photo_sync_index.json` by default) also lives per-machine in your
home directory, so each machine tracks its own upload history independently.

## Pushing this to GitHub (first time, from this Windows machine)

Git isn't installed on this machine yet:

1. Install [Git for Windows](https://git-scm.com/download/win) (defaults are
   fine), then open a new terminal so it's on `PATH`.
2. Create an empty repo on GitHub (no README/license, so it stays empty).
3. From this project folder:

```
git init
git add .
git commit -m "Initial commit"
git branch -M main
git remote add origin <your-repo-url>
git push -u origin main
```

On the Mac (or any other machine), just `git clone <your-repo-url>` and
follow the Setup section above.
