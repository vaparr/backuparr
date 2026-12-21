from pathlib import Path
from unittest import mock

from backuparr import config, containers

from . import Base


class Containers(Base):
    def test_source(self):
        mounts = [{"Source": "/mnt/user"}, {"Source": "/mnt/cache/appdata/plex/Logs"}, {},
                  {"Source": "/mnt/cache/appdata/dumbpad"}]
        with mock.patch.object(containers, "CACHE_APPDATA", self.root):
            self.assertEqual(containers.pick_source("DumbPad", mounts), Path("/mnt/cache/appdata/dumbpad"))
            self.assertEqual(containers.pick_source("other", mounts), Path("/mnt/cache/appdata/plex"))
            self.assertIsNone(containers.pick_source("x", mounts[:1]))
            (self.root / "DumbPad").mkdir()
            self.assertEqual(containers.pick_source("DumbPad", mounts), Path("/mnt/user/appdata/DumbPad"))

    def test_source_is_the_whole_appdata_folder(self):
        for source in ("/mnt/user/appdata/litellm/config.yaml", "/mnt/user/appdata/litellm/a/b", "/mnt/user/appdata/litellm"):
            self.assertEqual(containers.pick_source("LiteLLM", [{"Source": source}]), Path("/mnt/user/appdata/litellm"))
        self.assertIsNone(containers.pick_source("x", [{"Source": "/mnt/user/appdata"}]))

    def test_order(self):
        prefs = self.root / "userprefs.cfg"
        with mock.patch.object(containers, "USERPREFS", prefs):
            self.assertEqual(containers.in_unraid_order(["abc", "plex"]), ["abc", "plex"])
            prefs.write_text('0="folder-x"\n1="plex"\n2="gone"\n3="abc"\n')
            self.assertEqual(containers.in_unraid_order(["abc", "new", "plex"]), ["plex", "abc", "new"])

    def test_groups(self):
        def groups(names, **depends_on):
            return containers.groups(names.split(), {n: depends_on.get(n, []) for n in names.split()})
        self.assertEqual(groups("a b c"), [["a"], ["b"], ["c"]])
        self.assertEqual(groups("ha x db", ha=["db"]), [["x"], ["db", "ha"]])
        self.assertEqual(groups("db x ha", ha=["db"]), [["x"], ["db", "ha"]])
        self.assertEqual(groups("web app db", web=["app"], app=["db"]), [["db", "app", "web"]])
        shared, = groups("a b db", a=["db"], b=["db"])  # b joins two that aren't linked yet when it comes last
        self.assertEqual((shared[0], sorted(shared)), ("db", ["a", "b", "db"]))
        for wrong in ({"a": ["bd"]}, {"a": ["a"]}, {"a": ["b"], "b": ["a"]}):
            with self.subTest(wrong), self.assertRaises(config.ConfigError):
                groups("a b", **wrong)
