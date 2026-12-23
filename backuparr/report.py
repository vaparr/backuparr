"""Log output, errors, Unraid notifications and the result for Gatus."""
import os
import sys
import urllib.parse
import urllib.request

from . import shell

NOTIFY = "/usr/local/emhttp/webGui/scripts/notify"


class Aborted(BaseException):
    """Raised by a signal, or when the process that started us has died."""


class Report:
    def __init__(self, user_script=False):
        self.user_script = user_script
        self.errors = []
        self.gatus = {}  # url and token, set for a full run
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
        self.errors.append(message)
        self.notify("Backuparr Error", message, "alert")

    def notify(self, subject, text, level="normal"):
        self.log(f"{'[ERROR] ' if level == 'alert' else ''}{subject} - {text}", check=False)
        if self.user_script and os.path.exists(NOTIFY):
            shell.run(NOTIFY, "-e", "[Backuparr]", "-s", subject, "-d", text, "-i", level)

    def push_result(self, problem, seconds):
        """Tell Gatus how a full run went. Its heartbeat alerts when nothing arrives, so a failed push is only logged."""
        if not self.gatus:
            return
        # one line without backslashes: Gatus puts the text in a JSON alert and escapes only the quotes
        text = " ".join(problem.replace("\\", "/").split())[:300]
        query = {"success": "false" if problem else "true", "duration": f"{seconds}s", "error": text}
        request = urllib.request.Request(f"{self.gatus['url']}?{urllib.parse.urlencode(query)}", method="POST",
                                         headers={"Authorization": f"Bearer {self.gatus['token']}"})
        try:
            urllib.request.urlopen(request, timeout=10).close()
        except (OSError, ValueError) as e:
            self.log(f"[WARNING] [GATUS]: could not send the result: {e}", check=False)

    def announce_start(self):
        if os.path.exists(NOTIFY):
            shell.run(NOTIFY, "-s", "Backuparr", "-d", "Backup of appdata starting.")
