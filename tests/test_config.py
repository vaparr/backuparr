from backuparr import config

from . import Base


class Config(Base):
    def test_precedence(self):
        own = config.parse('[defaults]\nkeep_days = 5\n[apps.a]\nkeep_days = 9\n[apps.plex]\n', "t")
        presets = config.parse('[apps.plex]\nexclude = ["Cache"]\n[apps.b]\nbackup = false\n', "t")
        self.assertEqual(config.settings_for("x", own, presets).keep_days, 5)
        self.assertEqual(config.settings_for("x", own, presets, 14).keep_days, 14)
        self.assertEqual(config.settings_for("a", own, presets, 14).keep_days, 9)
        self.assertEqual(config.settings_for("plex", own, presets).exclude, [])
        self.assertFalse(config.settings_for("b", own, presets).backup)

    def test_mistakes_are_errors(self):
        for text in ("[apps.a]\nbakup = false", '[apps.a]\nbackup = "false"', "[apps.a]\nkeep_days = true",
                     '[apps.a]\nexclude = "x"', '[apps.a]\ndepends_on = "x"', "[apps.a]\ndepends_on = [1]", "[apps.a]\nkeep_days = -1", "[app.a]\nbackup = false", "[apps.a",
                     "[defaults]\nbackup = false", '[gatus]\nurl = "x"', "[flash]\nexclude = []", "flash = 1"):
            with self.subTest(text), self.assertRaises(config.ConfigError):
                config.parse(text, "t")

    def test_flash(self):
        own = config.parse("[defaults]\nkeep_weeks = 4\n[flash]\nkeep_days = 2\n", "t")
        flash = config.flash_settings(own, 14)
        self.assertEqual((flash.keep_days, flash.keep_weeks), (2, 4))

    def test_presets_file_is_valid(self):
        self.assertIn("plex", config.load(config.PRESETS)["apps"])
