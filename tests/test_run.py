"""Whole runs of one container, with every outside command faked."""
import contextlib
import io
import os
import signal
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from backuparr import __main__ as program
from backuparr import config, containers, remote, shell

from . import Base, FakeGroup, FakeShell


class Run(Base):
    def go(self, fake, *flags, settings="", only=("-n", "A")):
        (self.root / "a").mkdir(exist_ok=True)
        (self.root / config.CONFIG_NAME).write_text(settings)
        saved = {s: signal.getsignal(s) for s in program.SIGNALS}
        try:
            with mock.patch.object(shell, "run", fake), mock.patch.object(containers, "CACHE_APPDATA", self.root), \
                    mock.patch.object(containers, "USER_APPDATA", self.root), \
                    mock.patch.object(containers, "AUTOSTART", self.root / "none"), \
                    mock.patch.object(program.backup, "backup_flash"), \
                    contextlib.redirect_stdout(io.StringIO()):
                return program.main(["-b", str(self.root), *only, *flags])
        finally:
            for s, handler in saved.items():
                signal.signal(s, handler)

    def test_normal_run(self):
        fake = FakeShell()
        self.assertEqual(self.go(fake), 0)
        first, second = fake.did("rsync")
        self.assertIn("*.db", first)
        self.assertNotIn("--delete", first)
        self.assertNotIn("*.db", second)
        self.assertIn("--delete-excluded", second)
        self.assertEqual(len(fake.did("docker", "stop")), 1)
        self.assertTrue(fake.running)

    def test_bad_config_touches_nothing(self):
        fake = FakeShell()
        self.assertEqual(self.go(fake, settings="[apps.a]\nbakup = false"), 255)
        self.assertEqual(fake.calls, [])

    def test_stopped_container_stays_stopped_unless_forced(self):
        fake = FakeShell(running=False)
        self.go(fake)
        self.assertFalse(fake.running)
        self.go(fake, settings="[apps.a]\nforce_start = true")
        self.assertTrue(fake.running)

    def test_timeout_0_and_backup_false(self):
        fake = FakeShell()
        self.go(fake, settings="[apps.a]\nstop_timeout = 0")
        self.assertEqual((len(fake.did("rsync")), fake.did("docker", "stop")), (1, []))
        fake = FakeShell()
        self.go(fake, settings="[apps.a]\nbackup = false")
        self.assertEqual(fake.did("rsync"), [])
        self.assertTrue((self.root / "Docker/a/a-dockerconfig.json").exists())

    def test_pre_backup_runs_first_and_its_failure_counts(self):
        settings = '[apps.a]\npre_backup = "make-dump"'
        fake = FakeShell()
        self.assertEqual(self.go(fake, settings=settings), 0)
        dump = fake.calls.index(["bash", "-o", "pipefail", "-c", "make-dump"])
        self.assertLess(dump, fake.calls.index(fake.did("rsync")[0]))
        self.assertLess(dump, fake.calls.index(fake.did("docker", "stop")[0]))

        class Failing(FakeShell):
            def __call__(self, *cmd, **kwargs):
                done = super().__call__(*cmd, **kwargs)
                if cmd[0] == "bash":
                    done.returncode = 3
                return done
        fake = Failing()
        self.assertEqual(self.go(fake, settings=settings), 1)
        self.assertEqual(len(fake.did("rsync")), 2)
        self.assertTrue(fake.running)
        fake = FakeShell()
        self.go(fake, "-d", settings=settings)
        self.assertEqual(fake.did("bash"), [])

    def test_pre_backup_fails_when_any_part_of_a_pipe_fails(self):
        class RealBash(FakeShell):
            def __call__(self, *cmd, **kwargs):
                if cmd[0] == "bash":
                    return subprocess.run(cmd, capture_output=True, text=True)
                return super().__call__(*cmd, **kwargs)
        self.assertEqual(self.go(RealBash(), settings='[apps.a]\npre_backup = "true | cat"'), 0)
        self.assertEqual(self.go(RealBash(), settings='[apps.a]\npre_backup = "false | cat"'), 1)

    def test_dry_run_changes_nothing(self):
        fake = FakeShell()
        self.assertEqual(self.go(fake, "-d", "-a", "-i", "-o", "remote:x"), 0)
        self.assertTrue(all("--dry-run" in c for c in fake.did("rsync")))
        self.assertEqual(fake.did("docker", "stop") + fake.did(remote.RCLONE), [])
        self.assertFalse((self.root / "Docker").exists())

    def test_rsync_failure_is_reported_and_container_started(self):
        fake = FakeShell(rsync=23)
        self.assertEqual(self.go(fake), 1)
        self.assertTrue(fake.running)
        self.assertEqual(self.go(FakeShell(rsync=24)), 0)

    def test_signal_while_stopped_starts_the_container(self):
        fake = FakeShell()

        def rsync(cmd):
            if "--delete" in cmd:
                self.assertFalse(fake.running)
                os.kill(os.getpid(), signal.SIGTERM)
            return 0
        fake.rsync = rsync
        self.assertEqual(self.go(fake), 255)
        self.assertTrue(fake.running)

    def group(self, fake, *flags, settings="", only=()):
        for name in fake.states:
            (self.root / name).mkdir(exist_ok=True)
        return self.go(fake, *flags, settings='[apps.app]\ndepends_on = ["db"]\n' + settings, only=only)

    def test_group_is_stopped_together(self):
        whole = ["copy db", "copy app", "stop app", "stop db", "final db", "start db", "final app", "start app"]
        for only in ((), ("-n", "app"), ("-n", "db")):
            fake = FakeGroup("app", "db")
            self.assertEqual(self.group(fake, only=only), 0)
            self.assertEqual(fake.story(), whole)

    def test_group_members_that_differ(self):
        fake = FakeGroup("app", "db")
        self.group(fake, settings="backup = false")  # still can't run without its database
        self.assertEqual(fake.story(), ["copy db", "stop app", "stop db", "final db", "start db", "start app"])
        fake = FakeGroup("app", "db")
        self.group(fake, settings="stop_timeout = 0")
        self.assertEqual(fake.story(), ["copy db", "stop db", "final db", "start db", "final app"])
        fake = FakeGroup("app", "db")
        self.group(fake, settings="[apps.db]\nbackup = false")
        self.assertEqual(fake.story(), ["copy app", "stop app", "final app", "start app"])
        fake = FakeGroup("app", "db")
        fake.states["app"] = False
        self.group(fake)
        self.assertEqual(fake.states, {"app": False, "db": True})

    def test_group_is_started_after_a_signal_and_a_failure(self):
        def interrupted(cmd):
            if "--delete" in cmd:
                self.assertEqual(set(fake.states.values()), {False})
                os.kill(os.getpid(), signal.SIGTERM)
            return 0
        fake = FakeGroup("app", "db", rsync=interrupted)
        self.assertEqual(self.group(fake), 255)
        self.assertEqual(fake.story()[-2:], ["start db", "start app"])
        fake = FakeGroup("app", "db", rsync=23)
        self.assertEqual(self.group(fake), 1)
        self.assertEqual(set(fake.states.values()), {True})
        fake = FakeGroup("app", "db", broken=("db",))
        self.assertEqual(self.group(fake), 1)
        self.assertEqual(fake.states, {"app": True, "db": False})

    def test_app_that_fails_keeps_its_database_running(self):
        class BrokenInspect(FakeGroup):
            def __call__(self, *cmd, **kwargs):
                if cmd[:2] == ("docker", "inspect") and cmd[-1] == "app":
                    raise subprocess.CalledProcessError(1, cmd)
                return super().__call__(*cmd, **kwargs)
        fake = BrokenInspect("app", "db")
        self.assertEqual(self.group(fake), 1)
        self.assertEqual(fake.story(), ["final db"])
        self.assertEqual(fake.states, {"app": True, "db": True})

    def test_app_that_fails_keeps_the_whole_chain_under_it_running(self):
        class BrokenInspect(FakeGroup):
            def __call__(self, *cmd, **kwargs):
                if cmd[:2] == ("docker", "inspect") and cmd[-1] == "web":
                    raise subprocess.CalledProcessError(1, cmd)
                return super().__call__(*cmd, **kwargs)
        fake = BrokenInspect("web", "api", "sql")
        for name in fake.states:
            (self.root / name).mkdir(exist_ok=True)
        settings = '[apps.web]\ndepends_on = ["api"]\n[apps.api]\ndepends_on = ["sql"]\n'
        self.assertEqual(self.go(fake, settings=settings, only=()), 1)
        self.assertEqual(fake.story(), ["final sql", "final api"])
        self.assertEqual(set(fake.states.values()), {True})

    def test_app_and_database_in_one_folder_are_stopped_together(self):
        """The database has no folder of its own: it keeps its files in the app's (appdata/app/db)."""
        shared = self.root / "appdata/app"
        shared.mkdir(parents=True)
        fake = FakeGroup("app", "db", mounts={"app": [f"{shared}/config"], "db": [f"{shared}/db"]})
        self.assertEqual(self.go(fake, settings='[apps.app]\ndepends_on = ["db"]\n', only=()), 0)
        self.assertEqual(fake.story(),
                         ["copy db", "copy app", "stop app", "stop db", "final db", "start db", "final app", "start app"])

    def test_wrong_depends_on_touches_nothing(self):
        fake = FakeGroup("app", "other")
        self.assertEqual(self.group(fake), 255)
        self.assertEqual(fake.story(), [])

    def test_upload(self):
        fake = FakeShell()
        self.go(fake, "-u", "-o", "remote:x")
        self.assertEqual(fake.did(remote.RCLONE)[0][-2:], [str(self.root), "remote:x"])
        self.assertIn("--max-delete", fake.did(remote.RCLONE)[0])
        fake = FakeShell()
        self.go(fake, "-s", "-o", "remote:x")
        self.assertEqual(fake.did(remote.RCLONE), [])

    def test_gatus_hears_about_full_runs_only(self):
        heard = []

        class Gatus(BaseHTTPRequestHandler):
            def do_POST(self):
                heard.append((self.path, self.headers["Authorization"]))
                self.send_response(200)
                self.end_headers()

            def log_message(self, *args):
                pass
        server = HTTPServer(("127.0.0.1", 0), Gatus)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        settings = f'[gatus]\nurl = "http://127.0.0.1:{server.server_port}/push"\ntoken = "t"'
        self.go(FakeShell(), settings=settings)
        self.go(FakeShell(), "-d", settings=settings, only=())
        self.assertEqual(heard, [])
        self.assertEqual(self.go(FakeShell(), settings=settings, only=()), 0)
        self.assertEqual(self.go(FakeShell(rsync=23), settings=settings, only=()), 1)
        self.assertIn("success=true", heard[0][0])
        self.assertEqual(heard[0][1], "Bearer t")
        self.assertIn("success=false", heard[1][0])
        self.assertIn("RSYNC", heard[1][0])

    def test_gatus_down_doesnt_fail_the_run(self):
        settings = '[gatus]\nurl = "http://127.0.0.1:1/push"\ntoken = "t"'
        self.assertEqual(self.go(FakeShell(), settings=settings, only=()), 0)
