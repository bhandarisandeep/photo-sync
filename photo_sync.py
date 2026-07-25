#!/usr/bin/env python3
"""
photo_sync: batch-upload local photos to a phone's FTP folder,
tracking what's already been sent so re-runs only send new files.

Workflow per `sync` run:
  1. Figure out free space on the phone (ADB, or typed manually).
  2. Clear the phone's target FTP folder (after confirming with you).
  3. Scan local source folders for images not yet uploaded (per a local index).
  4. Upload files (oldest first) until the free-space budget is filled.
  5. Record what was uploaded so the next run picks up where this left off.
"""

import argparse
import ftplib
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

DEFAULT_CONFIG_NAME = "config.json"


def load_config(config_path: Path) -> dict:
    if not config_path.exists():
        sys.exit(
            f"Config file not found: {config_path}\n"
            f"Copy config.example.json to {config_path.name} and fill it in first."
        )
    with open(config_path, "r", encoding="utf-8") as f:
        config = json.load(f)
    config.setdefault("extensions", [])
    config["extensions"] = [e.lower() for e in config["extensions"]]
    return config


def index_path_from_config(config: dict) -> Path:
    return Path(os.path.expanduser(config.get("index_file", "~/.photo_sync_index.json")))


def load_index(index_file: Path) -> dict:
    if not index_file.exists():
        return {}
    with open(index_file, "r", encoding="utf-8") as f:
        return json.load(f)


def save_index(index_file: Path, index: dict) -> None:
    index_file.parent.mkdir(parents=True, exist_ok=True)
    tmp_file = index_file.with_suffix(index_file.suffix + ".tmp")
    with open(tmp_file, "w", encoding="utf-8") as f:
        json.dump(index, f, indent=2)
    tmp_file.replace(index_file)


def fingerprint(path: Path, size: int, mtime: float) -> str:
    raw = f"{path.resolve()}|{size}|{int(mtime)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def find_local_images(source_dirs, extensions):
    """Yield (Path, size, mtime, fingerprint) for every matching file."""
    ext_set = set(extensions)
    for source_dir in source_dirs:
        base = Path(os.path.expanduser(source_dir))
        if not base.exists():
            print(f"  warning: source dir does not exist, skipping: {base}", file=sys.stderr)
            continue
        for path in base.rglob("*"):
            if not path.is_file():
                continue
            if path.suffix.lower() not in ext_set:
                continue
            try:
                stat = path.stat()
            except OSError as e:
                print(f"  warning: cannot stat {path}: {e}", file=sys.stderr)
                continue
            fp = fingerprint(path, stat.st_size, stat.st_mtime)
            yield path, stat.st_size, stat.st_mtime, fp


def scan_and_diff(config, index):
    """Return (all_files, pending) where each item is (Path, size, mtime, fingerprint)."""
    all_files = list(find_local_images(config["source_dirs"], config["extensions"]))
    pending = [item for item in all_files if item[3] not in index]
    pending.sort(key=lambda item: item[2])  # oldest first
    return all_files, pending


def human_size(num_bytes: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(num_bytes) < 1024.0:
            return f"{num_bytes:.1f}{unit}"
        num_bytes /= 1024.0
    return f"{num_bytes:.1f}PB"


def get_free_bytes_via_adb(adb_config: dict):
    """Return free bytes on the phone via `adb shell df`, or None on any failure."""
    adb_path = adb_config.get("path", "adb")
    storage_path = adb_config.get("storage_path", "/sdcard")
    serial = adb_config.get("device_serial")

    cmd = [adb_path]
    if serial:
        cmd += ["-s", serial]
    cmd += ["shell", "df", storage_path]

    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
    except (OSError, subprocess.SubprocessError) as e:
        print(f"  adb unavailable ({e}), falling back to manual entry.", file=sys.stderr)
        return None

    if result.returncode != 0:
        print(f"  adb command failed: {result.stderr.strip()}", file=sys.stderr)
        return None

    lines = [line for line in result.stdout.splitlines() if line.strip()]
    if len(lines) < 2:
        print(f"  could not parse adb df output:\n{result.stdout}", file=sys.stderr)
        return None

    fields = lines[1].split()
    # Typical `df` line: Filesystem 1K-blocks Used Available Use% Mounted
    if len(fields) < 4:
        print(f"  unexpected adb df output:\n{result.stdout}", file=sys.stderr)
        return None

    try:
        available_kb = float(fields[3])
    except ValueError:
        print(f"  unexpected adb df output:\n{result.stdout}", file=sys.stderr)
        return None

    return available_kb * 1024


def prompt_manual_free_gb() -> float:
    while True:
        raw = input("Enter free space on phone in GB: ").strip()
        try:
            return float(raw) * 1024 ** 3
        except ValueError:
            print("Please enter a number, e.g. 12.5")


def compute_budget(free_bytes: float, storage_config: dict) -> float:
    reserve_percent = storage_config.get("reserve_percent", 10)
    safety_margin_mb = storage_config.get("safety_margin_mb", 200)
    usable = free_bytes * (1 - reserve_percent / 100)
    usable -= safety_margin_mb * 1024 ** 2
    return max(usable, 0)


def build_batch(pending, budget_bytes):
    batch = []
    total = 0
    for item in pending:
        _, size, _, _ = item
        if batch and total + size > budget_bytes:
            break
        batch.append(item)
        total += size
    return batch, total


def remote_name_for(path: Path, fp: str) -> str:
    return f"{fp[:8]}_{path.name}"


def ftp_connect(ftp_config: dict) -> ftplib.FTP:
    ftp = ftplib.FTP()
    ftp.connect(ftp_config["host"], ftp_config.get("port", 21), timeout=30)
    ftp.login(ftp_config.get("username", ""), ftp_config.get("password", ""))
    return ftp


def ftp_clear_remote_dir(ftp: ftplib.FTP, remote_dir: str, skip_confirm: bool, dry_run: bool):
    try:
        ftp.cwd(remote_dir)
    except ftplib.error_perm as e:
        sys.exit(f"Cannot open remote dir {remote_dir}: {e}")

    names = ftp.nlst()
    names = [n for n in names if n not in (".", "..")]

    if not names:
        print(f"Remote folder {remote_dir} is already empty.")
        return

    print(f"Remote folder {remote_dir} contains {len(names)} file(s):")
    for n in names[:20]:
        print(f"  {n}")
    if len(names) > 20:
        print(f"  ... and {len(names) - 20} more")

    if dry_run:
        print("[dry-run] would delete the above files.")
        return

    if not skip_confirm:
        answer = input(
            "Delete all of the above from the phone now? "
            "Only say yes if you've already backed this batch up. [y/N] "
        ).strip().lower()
        if answer != "y":
            sys.exit("Aborted: remote folder not cleared, sync stopped.")

    for n in names:
        try:
            ftp.delete(n)
        except ftplib.error_perm as e:
            print(f"  warning: could not delete {n}: {e}", file=sys.stderr)
    print(f"Cleared {len(names)} file(s) from {remote_dir}.")


def ftp_upload_batch(ftp: ftplib.FTP, batch, index, index_file, dry_run: bool):
    uploaded = []
    for path, size, mtime, fp in batch:
        remote_name = remote_name_for(path, fp)
        if dry_run:
            print(f"[dry-run] would upload {path} -> {remote_name} ({human_size(size)})")
            continue
        try:
            with open(path, "rb") as f:
                ftp.storbinary(f"STOR {remote_name}", f)
        except (ftplib.all_errors, OSError) as e:
            print(f"  warning: failed to upload {path}: {e}", file=sys.stderr)
            continue

        index[fp] = {
            "path": str(path),
            "size": size,
            "mtime": mtime,
            "remote_name": remote_name,
        }
        save_index(index_file, index)
        uploaded.append((path, size))
        print(f"  uploaded {path.name} ({human_size(size)})")

    return uploaded


def cmd_status(args, config):
    index_file = index_path_from_config(config)
    index = load_index(index_file)

    print("Scanning source folders...")
    all_files, pending = scan_and_diff(config, index)

    total_size = sum(item[1] for item in all_files)
    pending_size = sum(item[1] for item in pending)

    print()
    print(f"Local images found : {len(all_files)} ({human_size(total_size)})")
    print(f"Already uploaded   : {len(all_files) - len(pending)}")
    print(f"Pending            : {len(pending)} ({human_size(pending_size)})")
    print(f"Index file         : {index_file}")


def cmd_sync(args, config):
    index_file = index_path_from_config(config)
    index = load_index(index_file)

    print("Determining free space on phone...")
    free_bytes = None
    if not args.manual:
        free_bytes = get_free_bytes_via_adb(config.get("adb", {}))
    if free_bytes is None:
        free_bytes = prompt_manual_free_gb()
    else:
        print(f"  free space via adb: {human_size(free_bytes)}")

    budget_bytes = compute_budget(free_bytes, config.get("storage", {}))
    print(f"  batch budget: {human_size(budget_bytes)}")

    print("\nConnecting to phone FTP server...")
    ftp = ftp_connect(config["ftp"])
    try:
        ftp_clear_remote_dir(ftp, config["ftp"]["remote_dir"], args.yes, args.dry_run)

        print("\nScanning source folders...")
        all_files, pending = scan_and_diff(config, index)
        print(f"  {len(all_files)} local images found, {len(pending)} pending")

        batch, batch_size = build_batch(pending, budget_bytes)
        print(f"\nThis batch: {len(batch)} file(s), {human_size(batch_size)}")

        if not batch:
            print("Nothing to upload.")
            return

        print("\nUploading...")
        uploaded = ftp_upload_batch(ftp, batch, index, index_file, args.dry_run)
    finally:
        try:
            ftp.quit()
        except ftplib.all_errors:
            ftp.close()

    if args.dry_run:
        return

    remaining = len(pending) - len(uploaded)
    remaining_size = sum(item[1] for item in pending) - sum(s for _, s in uploaded)
    print(f"\nUploaded {len(uploaded)} file(s).")
    print(f"Remaining pending: {remaining} ({human_size(max(remaining_size, 0))})")


def cmd_reset_index(args, config):
    index_file = index_path_from_config(config)
    if not index_file.exists():
        print(f"No index file at {index_file}, nothing to reset.")
        return
    answer = input(f"Clear index at {index_file}? All files will be treated as new again. [y/N] ").strip().lower()
    if answer != "y":
        print("Aborted.")
        return
    save_index(index_file, {})
    print("Index cleared.")


def main():
    parser = argparse.ArgumentParser(description="Batch-sync local photos to a phone over FTP.")
    parser.add_argument(
        "--config",
        default=str(Path(__file__).parent / DEFAULT_CONFIG_NAME),
        help="Path to config.json (default: config.json next to this script)",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("status", help="Show local image counts vs. the upload index")

    sync_parser = subparsers.add_parser("sync", help="Clear the phone folder and upload the next batch")
    sync_parser.add_argument("--manual", action="store_true", help="Type in free space instead of using adb")
    sync_parser.add_argument("--yes", action="store_true", help="Skip the delete confirmation prompt")
    sync_parser.add_argument("--dry-run", action="store_true", help="Show what would happen, change nothing")

    subparsers.add_parser("reset-index", help="Clear the local upload index")

    args = parser.parse_args()
    config = load_config(Path(args.config))

    if args.command == "status":
        cmd_status(args, config)
    elif args.command == "sync":
        cmd_sync(args, config)
    elif args.command == "reset-index":
        cmd_reset_index(args, config)


if __name__ == "__main__":
    main()
