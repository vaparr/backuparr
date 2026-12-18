"""Run on Linux: python3 -m unittest test_backuparr -v   (docker, rsync and notify are faked; bash and tar are real)"""
import os
import signal
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import backuparr as b

NONE = {"defaults": {}, "apps": {}}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def conf(self, name, text):
        folder = self.root / "Docker" / name
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{name}-backup.conf").write_text(text)

    def app(self, *flags):
        app = b.Backuparr(b.parse_args(["-b", str(self.root), *flags]))
        app.lines = []
        app.log = lambda message="", check=True: app.lines.append(str(message))
        return app


class Config(Base):
    def test_precedence(self):
        config = b.parse_config('[defaults]\nkeep_days = 5\n[apps.a]\nkeep_days = 9\n[apps.plex]\n', "t")
        presets = b.parse_config('[apps.plex]\nexclude = ["Cache"]\n[apps.b]\nbackup = false\n', "t")
        self.assertEqual(b.settings_for("x", config, presets).keep_days, 5)
        self.assertEqual(b.settings_for("x", config, presets, 14).keep_days, 14)
        self.assertEqual(b.settings_for("a", config, presets, 14).keep_days, 9)
        self.assertEqual(b.settings_for("plex", config, presets).exclude, [])
        self.assertFalse(b.settings_for("b", config, presets).backup)

    def test_mistakes_are_errors(self):
        for text in ("[apps.a]\nbakup = false", '[apps.a]\nbackup = "false"', "[apps.a]\nkeep_days = true",
                     '[apps.a]\nexclude = "x"', "[apps.a]\nkeep_days = -1", "[app.a]\nbackup = false", "[apps.a",
                     "[defaults]\nbackup = false"):
            with self.subTest(text), self.assertRaises(b.ConfigError):
                b.parse_config(text, "t")

    def test_bad_config_touches_nothing(self):
        (self.root / b.CONFIG_NAME).write_text("[apps.a]\nbakup = false")
        app = self.app()
        with mock.patch.object(b, "run") as run:
            self.assertEqual(app.execute(), 255)
        run.assert_not_called()

    def test_presets_file_is_valid(self):
        b.parse_config((b.HERE / "presets.toml").read_text(), "presets")


class Migration(Base):
    def migrated(self):
        text, notes = b.migrate(self.root)
        return b.parse_config(text, "t")["apps"], text, notes

    def test_every_kind_of_setting(self):
        self.conf("my-app", '#TIMEOUT=30\nBACKUP="false"\nEXCLUDES=(cache/ tmp/\n  old/\n)\n')
        self.conf("qbittorrent", 'TIMEOUT=0\nFORCESTART="true"\n')
        self.conf("plex", "EXCLUDES=(Plex?Media?Server/Cache '*.db-20*' \"with space\")\nARCHIVE_DAYS=0\n")
        self.conf("empty", "#TIMEOUT=30\n#EXCLUDES=(data/metadata cache/ '*.tmp')\n")
        self.conf("my.app", "EXCLUDES='one'\n")
        self.assertEqual(self.migrated()[0], {
            "my-app": {"backup": False, "exclude": ["cache/", "tmp/", "old/"]},
            "qbittorrent": {"stop_timeout": 0, "force_start": True},
            "plex": {"keep_days": 0, "exclude": ["Plex?Media?Server/Cache", "*.db-20*", "with space"]},
            "my.app": {"exclude": ["one"]}})

    def test_globs_are_not_expanded(self):
        (self.root / "x.tmp").touch()
        self.conf("a", "EXCLUDES=(*.tmp)\n")
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        os.chdir(self.root)
        self.assertEqual(self.migrated()[0]["a"]["exclude"], ["*.tmp"])

    def test_own_comments_kept_and_unknown_settings_reported(self):
        self.conf("kometa", "#Per Docker Excludes\n# overlays/ is regenerated\n#ARCHIVE_DAYS=1\n"
                            "EXCLUDES=(overlays/)\nNUM_DAILY=9\n")
        _, text, notes = self.migrated()
        self.assertIn("# overlays/ is regenerated\n[apps.kometa]", text)
        self.assertNotIn("Per Docker", text)
        self.assertIn("NUM_DAILY", notes[0])

    def test_broken_file_stops_the_run_and_writes_nothing(self):
        self.conf("a", "EXCLUDES=(x\n")
        self.assertEqual(self.app().execute(), 255)
        self.assertFalse((self.root / b.CONFIG_NAME).exists())

    def test_created_once_then_old_files_ignored(self):
        self.conf("a", "TIMEOUT=5\n")
        log = []
        b.load_config(self.root, True, log.append)
        self.assertFalse((self.root / b.CONFIG_NAME).exists())
        b.load_config(self.root, False, log.append)
        self.conf("a", "TIMEOUT=7\n")
        future = time.time() + 60
        os.utime(self.root / "Docker/a/a-backup.conf", (future, future))
        self.assertEqual(b.load_config(self.root, False, log.append)["apps"]["a"]["stop_timeout"], 5)
        self.assertIn("a-backup.conf", log[-1])

    def test_fresh_install(self):
        self.assertEqual(b.load_config(self.root / "new", False, print), NONE)


class Choices(Base):
    def test_source(self):
        mounts = [{"Source": "/mnt/user"}, {"Source": "/mnt/cache/appdata/plex/Logs"}, {},
                  {"Source": "/mnt/cache/appdata/dumbpad"}]
        with mock.patch.object(b, "CACHE_APPDATA", self.root):
            self.assertEqual(b.pick_source("DumbPad", mounts), Path("/mnt/cache/appdata/dumbpad"))
            self.assertEqual(b.pick_source("other", mounts), Path("/mnt/cache/appdata/plex/Logs"))
            self.assertIsNone(b.pick_source("x", mounts[:1]))
            (self.root / "DumbPad").mkdir()
            self.assertEqual(b.pick_source("DumbPad", mounts), Path("/mnt/user/appdata/DumbPad"))

    def test_order(self):
        prefs = '0="folder-x"\n1="plex"\n2="gone"\n3="abc"\n'
        self.assertEqual(b.in_unraid_order(["abc", "new", "plex"], prefs), ["plex", "abc", "new"])


class Files(Base):
    def aged(self, path, days):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("x")
        then = time.time() - days * b.DAY - 60
        os.utime(path, (then, then))
        return path

    def test_archive_skips_unchanged_and_keeps_the_newest(self):
        folder = self.root / "Docker" / "a"
        (folder / "Live").mkdir(parents=True)
        (folder / "Live" / "f").write_text("1")
        app = self.app("-a", "-i")
        app.archive("a", folder, 3)
        made = folder / "Archive" / f"a-{app.today}.tgz"
        self.assertIn("./f", subprocess.check_output(["tar", "-tzf", made], text=True).split())
        expired = self.aged(folder / "Archive" / "a-2020-01-01.tgz", 20)
        self.aged(made, 10)
        app.today = "2099-01-01"
        app.archive("a", folder, 3)
        self.assertTrue(made.exists())
        self.assertFalse(expired.exists())
        (folder / "Live" / "f").write_text("22")
        app.archive("a", folder, 3)
        self.assertEqual([p.name for p in (folder / "Archive").glob("*.tgz")], ["a-2099-01-01.tgz"])

    def test_failed_tar_leaves_no_archive(self):
        folder = self.root / "Docker" / "a"
        folder.mkdir(parents=True)
        app = self.app("-a")
        app.archive("a", folder, 3)
        self.assertEqual(list((folder / "Archive").iterdir()), [])
        self.assertEqual(app.errors, 1)

    def test_expiry_matches_find_mtime(self):
        self.assertFalse(b.older_than(self.aged(self.root / "a", 14), 14))
        self.assertTrue(b.older_than(self.aged(self.root / "b", 15), 14))

    def test_cleanup_removed(self):
        for name in ("kept", "old", "recent"):
            self.aged(self.root / "Docker" / name / "x.json", 40)
        self.aged(self.root / "Docker" / "recent" / "Archive" / "r.tgz", 5)
        self.aged(self.root / "Docker" / "old" / "Live" / "deep" / "f", 1)  # too deep to count, as before
        for path in (self.root / "Docker").rglob("*"):
            if path.is_dir():
                os.utime(path, (time.time() - 40 * b.DAY,) * 2)
        left = lambda: sorted(p.name for p in (self.root / "Docker").iterdir())
        self.app("-r", "30").cleanup_removed([])
        self.app("-r", "30", "-d").cleanup_removed(["kept"])
        self.assertEqual(left(), ["kept", "old", "recent"])
        self.app("-r", "30").cleanup_removed(["kept"])
        self.assertEqual(left(), ["kept", "recent"])


class FakeDocker:
    """Stands in for backuparr.run; records commands and tracks which container is running."""

    def __init__(self, running=True, rsync=0):
        self.running, self.rsync, self.calls = running, rsync, []

    def __call__(self, *cmd, **kwargs):
        cmd = [str(c) for c in cmd]
        self.calls.append(cmd)
        text, rc = "", 0
        if cmd[:2] == ["docker", "ps"]:
            text = "a\n"
        elif cmd[:2] == ["docker", "inspect"]:
            text = '[{"Mounts": [], "State": {"Running": %s}}]' % str(self.running).lower()
        elif cmd[:3] == ["docker", "container", "inspect"]:
            text = str(self.running).lower()
        elif cmd[:2] == ["docker", "stop"]:
            self.running = False
        elif cmd[:2] == ["docker", "start"]:
            self.running = True
        elif cmd[0] == "rsync":
            rc = self.rsync(cmd) if callable(self.rsync) else self.rsync
        return subprocess.CompletedProcess(cmd, rc, text, "")

    def did(self, *start):
        return [c for c in self.calls if c[:len(start)] == list(start)]


class Run(Base):
    def go(self, docker, *flags, config=""):
        (self.root / "a").mkdir(exist_ok=True)
        (self.root / b.CONFIG_NAME).write_text(config)
        app = self.app("-n", "A", *flags)
        with mock.patch.object(b, "run", docker), mock.patch.object(b, "CACHE_APPDATA", self.root), \
                mock.patch.object(b, "USER_APPDATA", self.root), mock.patch.object(b, "AUTOSTART", self.root / "none"):
            saved = {s: signal.getsignal(s) for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT)}
            try:
                return app.execute()
            finally:
                for s, handler in saved.items():
                    signal.signal(s, handler)

    def test_normal_run(self):
        docker = FakeDocker()
        self.assertEqual(self.go(docker), 0)
        first, second = docker.did("rsync")
        self.assertIn("*.db", first)
        self.assertNotIn("--delete", first)
        self.assertNotIn("*.db", second)
        self.assertIn("--delete-excluded", second)
        self.assertEqual(len(docker.did("docker", "stop")), 1)
        self.assertTrue(docker.running)

    def test_stopped_container_stays_stopped_unless_forced(self):
        docker = FakeDocker(running=False)
        self.go(docker)
        self.assertFalse(docker.running)
        self.go(docker, config="[apps.a]\nforce_start = true")
        self.assertTrue(docker.running)

    def test_timeout_0_and_backup_false(self):
        docker = FakeDocker()
        self.go(docker, config="[apps.a]\nstop_timeout = 0")
        self.assertEqual((len(docker.did("rsync")), docker.did("docker", "stop")), (1, []))
        docker = FakeDocker()
        self.go(docker, config="[apps.a]\nbackup = false")
        self.assertEqual(docker.did("rsync"), [])
        self.assertTrue((self.root / "Docker/a/a-dockerconfig.json").exists())

    def test_dry_run_changes_nothing(self):
        docker = FakeDocker()
        self.assertEqual(self.go(docker, "-d", "-a", "-i", "-o", "remote:x"), 0)
        self.assertTrue(all("--dry-run" in c for c in docker.did("rsync")))
        self.assertEqual(docker.did("docker", "stop") + docker.did(b.RCLONE), [])
        self.assertFalse((self.root / "Docker").exists())

    def test_rsync_failure_is_reported_and_container_started(self):
        docker = FakeDocker(rsync=23)
        self.assertEqual(self.go(docker), 1)
        self.assertTrue(docker.running)
        self.assertEqual(self.go(FakeDocker(rsync=24)), 0)

    def test_signal_while_stopped_starts_the_container(self):
        docker = FakeDocker()

        def rsync(cmd):
            if "--delete" in cmd:
                self.assertFalse(docker.running)
                os.kill(os.getpid(), signal.SIGTERM)
            return 0
        docker.rsync = rsync
        self.assertEqual(self.go(docker), 255)
        self.assertTrue(docker.running)

    def test_upload(self):
        docker = FakeDocker()
        self.go(docker, "-u", "-o", "remote:x")
        self.assertEqual(docker.did(b.RCLONE)[0][-2:], [str(self.root), "remote:x"])
        docker = FakeDocker()
        self.go(docker, "-s", "-o", "remote:x")
        self.assertEqual(docker.did(b.RCLONE), [])


if __name__ == "__main__":
    unittest.main()
