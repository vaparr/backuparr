"""Off-site copy with rclone."""
import time

from . import shell

RCLONE = "/usr/sbin/rclone"
OPTIONS = ["--exclude", "Live/**", "--onedrive-chunk-size", "70M", "--retries", "3", "--checkers", "16",
           "--transfers", "6", "--fast-list", "--copy-links"]


def upload(opts, report):
    cmd = [RCLONE, "sync", *OPTIONS]
    if not opts.user_script:
        cmd += ["-v", "--progress"]
    cmd += [str(opts.location), opts.remote]
    report.log(f"---- Starting Onedrive upload [{time.ctime()}] ----\n\n[RCLONE]: {' '.join(cmd)}")
    if shell.run(*cmd).returncode:
        report.error("[RCLONE]: rclone failed")
    report.log(f"\n---- Onedrive upload Complete [{time.ctime()}] ----\n")
