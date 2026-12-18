from pathlib import Path
from unittest import mock

from backuparr import containers

from . import Base


class Containers(Base):
    def test_source(self):
        mounts = [{"Source": "/mnt/user"}, {"Source": "/mnt/cache/appdata/plex/Logs"}, {},
                  {"Source": "/mnt/cache/appdata/dumbpad"}]
        with mock.patch.object(containers, "CACHE_APPDATA", self.root):
            self.assertEqual(containers.pick_source("DumbPad", mounts), Path("/mnt/cache/appdata/dumbpad"))
            self.assertEqual(containers.pick_source("other", mounts), Path("/mnt/cache/appdata/plex/Logs"))
            self.assertIsNone(containers.pick_source("x", mounts[:1]))
            (self.root / "DumbPad").mkdir()
            self.assertEqual(containers.pick_source("DumbPad", mounts), Path("/mnt/user/appdata/DumbPad"))

    def test_order(self):
        prefs = self.root / "userprefs.cfg"
        with mock.patch.object(containers, "USERPREFS", prefs):
            self.assertEqual(containers.in_unraid_order(["abc", "plex"]), ["abc", "plex"])
            prefs.write_text('0="folder-x"\n1="plex"\n2="gone"\n3="abc"\n')
            self.assertEqual(containers.in_unraid_order(["abc", "new", "plex"]), ["plex", "abc", "new"])
