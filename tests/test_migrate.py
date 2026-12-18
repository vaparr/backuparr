import os
import time

from backuparr import config, migrate
from backuparr.__main__ import load_config

from . import Base


class Migrate(Base):
    def apps(self):
        return config.parse(migrate.convert(self.root)[0], "t")["apps"]

    def test_every_kind_of_setting(self):
        self.old_conf("my-app", '#TIMEOUT=30\nBACKUP="false"\nEXCLUDES=(cache/ tmp/\n  old/\n)\n')
        self.old_conf("qbittorrent", 'TIMEOUT=0\nFORCESTART="true"\n')
        self.old_conf("plex", "EXCLUDES=(Plex?Media?Server/Cache '*.db-20*' \"with space\")\nARCHIVE_DAYS=0\n")
        self.old_conf("empty", "#TIMEOUT=30\n#EXCLUDES=(data/metadata cache/ '*.tmp')\n")
        self.old_conf("my.app", "EXCLUDES='one'\n")
        self.assertEqual(self.apps(), {
            "my-app": {"backup": False, "exclude": ["cache/", "tmp/", "old/"]},
            "qbittorrent": {"stop_timeout": 0, "force_start": True},
            "plex": {"keep_days": 0, "exclude": ["Plex?Media?Server/Cache", "*.db-20*", "with space"]},
            "my.app": {"exclude": ["one"]}})

    def test_globs_are_not_expanded(self):
        (self.root / "x.tmp").touch()
        self.old_conf("a", "EXCLUDES=(*.tmp)\n")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.root)
        self.assertEqual(self.apps()["a"]["exclude"], ["*.tmp"])

    def test_own_comments_kept_and_unknown_settings_reported(self):
        self.old_conf("kometa", "#Per Docker Excludes\n# overlays/ is regenerated\n#ARCHIVE_DAYS=1\n"
                                "EXCLUDES=(overlays/)\nNUM_DAILY=9\n")
        text, notes = migrate.convert(self.root)
        self.assertIn("# overlays/ is regenerated\n[apps.kometa]", text)
        self.assertNotIn("Per Docker", text)
        self.assertIn("NUM_DAILY", notes[0])

    def test_unreadable_file_is_an_error(self):
        for text in ("EXCLUDES=(x\n", "TIMEOUT=soon\n"):
            self.old_conf("a", text)
            with self.subTest(text), self.assertRaises(config.ConfigError):
                migrate.create(self.root, False, self.report)
        self.assertFalse((self.root / config.CONFIG_NAME).exists())

    def test_created_once_then_old_files_ignored(self):
        self.old_conf("a", "TIMEOUT=5\n")
        load_config(self.opts("-d"), self.report)
        self.assertFalse((self.root / config.CONFIG_NAME).exists())
        load_config(self.opts(), self.report)
        self.old_conf("a", "TIMEOUT=7\n")
        future = time.time() + 60
        os.utime(self.root / "Docker/a/a-backup.conf", (future, future))
        self.assertEqual(load_config(self.opts(), self.report)["apps"]["a"]["stop_timeout"], 5)
        self.assertIn("a-backup.conf", self.report.lines[-1])

    def test_fresh_install(self):
        self.assertEqual(migrate.create(self.root / "new", False, self.report), {"defaults": {}, "apps": {}})
