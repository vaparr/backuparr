"""Whole runs of one container, with every outside command faked."""
import contextlib
import io
import os
import signal
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest import mock

from backuparr import __main__ as program
from backuparr import config, containers, remote, shell

from . import Base, FakeShell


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
