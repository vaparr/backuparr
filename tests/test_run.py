"""Whole runs of one container, with every outside command faked."""
import contextlib
import io
import os
import signal
from unittest import mock

from backuparr import __main__ as program
from backuparr import config, containers, remote, shell

from . import Base, FakeShell


class Run(Base):
    def go(self, fake, *flags, settings=""):
        (self.root / "a").mkdir(exist_ok=True)
        (self.root / config.CONFIG_NAME).write_text(settings)
        saved = {s: signal.getsignal(s) for s in program.SIGNALS}
        try:
            with mock.patch.object(shell, "run", fake), mock.patch.object(containers, "CACHE_APPDATA", self.root), \
                    mock.patch.object(containers, "USER_APPDATA", self.root), \
                    mock.patch.object(containers, "AUTOSTART", self.root / "none"), \
                    contextlib.redirect_stdout(io.StringIO()):
                return program.main(["-b", str(self.root), "-n", "A", *flags])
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
        fake = FakeShell()
        self.go(fake, "-s", "-o", "remote:x")
        self.assertEqual(fake.did(remote.RCLONE), [])
