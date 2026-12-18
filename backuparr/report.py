"""Log output, error count and Unraid notifications."""
import os
import sys

from . import shell

NOTIFY = "/usr/local/emhttp/webGui/scripts/notify"


class Aborted(BaseException):
    """Raised by a signal, or when the process that started us has died."""


class Report:
    def __init__(self, user_script=False):
        self.user_script = user_script
        self.errors = 0
        self.parent = os.getppid()

    def log(self, message="", check=True):
        try:
            print(message, flush=True)
        except OSError:  # whoever was reading is gone; keep going, a container may need starting
            sys.stdout = open(os.devnull, "w")
        if check and os.getppid() != self.parent:
            raise Aborted("the process that started backuparr has died")

    def warn(self, message):
        self.log(f"[WARNING] {message}")

    def error(self, message):
        self.errors += 1
        self.notify("Backuparr Error", message, "alert")

    def notify(self, subject, text, level="normal"):
        self.log(f"{'[ERROR] ' if level == 'alert' else ''}{subject} - {text}", check=False)
        if self.user_script and os.path.exists(NOTIFY):
            shell.run(NOTIFY, "-e", "[Backuparr]", "-s", subject, "-d", text, "-i", level)

    def announce_start(self):
        if os.path.exists(NOTIFY):
            shell.run(NOTIFY, "-s", "Backuparr", "-d", "Backup of appdata starting.")
