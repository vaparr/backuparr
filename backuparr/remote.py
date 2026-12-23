"""Off-site copy with rclone. It mirrors the backup location, so deleted files are deleted there too."""
import time

from . import shell

RCLONE = "/usr/sbin/rclone"
# More than a normal night deletes (about one file per app). Stops a wiped backup location from wiping the remote: rclone
# fails once it has deleted this many.
MAX_DELETE = 100
OPTIONS = ["--exclude", "Live/**", "--onedrive-chunk-size", "70M", "--retries", "3", "--checkers", "16",
           "--transfers", "6", "--fast-list", "--copy-links", "--max-delete", str(MAX_DELETE)]


def upload(opts, report):
    cmd = [RCLONE, "sync", *OPTIONS]
    if not opts.user_script:
        cmd += ["-v", "--progress"]
    cmd += [str(opts.location), opts.remote]
    report.log(f"---- Starting Onedrive upload [{time.ctime()}] ----\n\n[RCLONE]: {' '.join(cmd)}")
    if shell.run(*cmd).returncode:
        report.error("[RCLONE]: rclone failed")
    report.log(f"\n---- Onedrive upload Complete [{time.ctime()}] ----\n")
