import datetime
import subprocess

from backuparr import archives
from backuparr.config import Settings

from . import Base, set_age


class Archives(Base):
    def setUp(self):
        super().setUp()
        self.folder = self.root / "Docker" / "a"
        self.live = self.folder / "Live"
        self.folder.mkdir(parents=True)

    def archive(self, opts):
        archives.archive("a", self.folder, Settings(), opts, self.report)

    def test_skips_unchanged_and_keeps_the_newest(self):
        self.live.mkdir()
        (self.live / "f").write_text("1")
        opts = self.opts("-a", "-i")
        self.archive(opts)
        made = self.folder / "Archive" / f"a-{opts.today}.tgz"
        self.assertIn("./f", subprocess.check_output(["tar", "-tzf", made], text=True).split())
        expired = self.aged(self.folder / "Archive" / "a-2020-01-01.tgz", 0)
        opts.today = datetime.date(2099, 1, 1)
        self.archive(opts)
        self.assertTrue(made.exists())
        self.assertFalse(expired.exists())
        (self.live / "f").write_text("22")
        self.archive(opts)
        # yesterday's version is still the old archive, however long ago it was made
        self.assertEqual({p.name for p in (self.folder / "Archive").glob("*.tgz")}, {made.name, "a-2099-01-01.tgz"})
        opts.today = datetime.date(2099, 1, 5)
        self.archive(opts)
        self.assertEqual([p.name for p in (self.folder / "Archive").glob("*.tgz")], ["a-2099-01-01.tgz"])

    def test_failed_tar_leaves_no_archive(self):
        self.archive(self.opts("-a"))  # there is no Live folder
        self.assertEqual(list((self.folder / "Archive").iterdir()), [])
        self.assertEqual(len(self.report.errors), 1)

    def test_tiers_over_a_year_of_nights(self):
        keep = Settings(keep_days=7, keep_weeks=4, keep_months=6)
        day = datetime.date(2026, 1, 1)
        while day <= datetime.date(2026, 12, 18):
            (self.root / f"PRIME-v7.4.1-boot-backup-{day:%Y%m%d}-0440.zip").touch()
            archives.prune(self.root, "*.zip", keep, day)
            day += datetime.timedelta(days=1)
        self.assertEqual(sorted(str(archives.date_of(p)) for p in self.root.glob("*.zip")), [
            "2026-06-30", "2026-07-31", "2026-08-31", "2026-09-30", "2026-10-31", "2026-11-22", "2026-11-29",
            "2026-11-30", "2026-12-06", *(f"2026-12-{d}" for d in range(11, 19))])

    def test_prune_leaves_future_dates_alone(self):
        (self.root / "a-2099-01-01.tgz").touch()
        archives.prune(self.root, "*.tgz", Settings(), datetime.date(2026, 1, 1))
        self.assertTrue((self.root / "a-2099-01-01.tgz").exists())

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
