import subprocess

from backuparr import archives

from . import Base, set_age


class Archives(Base):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "Docker" / "a"
        self.live = self.folder / "Live"
        self.folder.mkdir(parents=True)

    def archive(self, opts):
        archives.archive("a", self.folder, 3, opts, self.report)

    def test_skips_unchanged_and_keeps_the_newest(self):
        self.live.mkdir()
        (self.live / "f").write_text("1")
        opts = self.opts("-a", "-i")
        self.archive(opts)
        made = self.folder / "Archive" / f"a-{opts.today}.tgz"
        self.assertIn("./f", subprocess.check_output(["tar", "-tzf", made], text=True).split())
        expired = self.aged(self.folder / "Archive" / "a-2020-01-01.tgz", 20)
        set_age(made, 10)
        opts.today = "2099-01-01"
        self.archive(opts)
        self.assertTrue(made.exists())
        self.assertFalse(expired.exists())
        (self.live / "f").write_text("22")
        self.archive(opts)
        self.assertEqual([p.name for p in (self.folder / "Archive").glob("*.tgz")], ["a-2099-01-01.tgz"])

    def test_failed_tar_leaves_no_archive(self):
        self.archive(self.opts("-a"))  # there is no Live folder
        self.assertEqual(list((self.folder / "Archive").iterdir()), [])
        self.assertEqual(self.report.errors, 1)

    def test_expiry_matches_find_mtime(self):
        kept, gone = self.aged(self.root / "14.zip", 14), self.aged(self.root / "15.zip", 15)
        archives.expire(self.root, "*.zip", 14)
        self.assertEqual((kept.exists(), gone.exists()), (True, False))

    def test_cleanup_removed(self):
        docker = self.root / "Docker"
        for name in ("a", "old", "recent"):
            self.aged(docker / name / "x.json", 40)
        self.aged(docker / "recent" / "Archive" / "r.tgz", 5)
        self.aged(docker / "old" / "Live" / "deep" / "f", 1)  # files this deep don't count
        for path in docker.rglob("*"):
            if path.is_dir():
                set_age(path, 40)

        def left():
            return sorted(p.name for p in docker.iterdir())
        archives.cleanup_removed([], 30, self.opts(), self.report)
        archives.cleanup_removed(["a"], 30, self.opts("-d"), self.report)
        self.assertEqual(left(), ["a", "old", "recent"])
        archives.cleanup_removed(["a"], 30, self.opts(), self.report)
        self.assertEqual(left(), ["a", "recent"])
