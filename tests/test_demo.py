"""Slice C demo checks: assets exist, zero external resources, labels present.

Static checks only (stdlib unittest, no browser): the demo must be a
self-contained in-browser simulation with signals labelled in text, not
colour alone, and counters stated in words.
"""

import pathlib
import re
import unittest

ROOT = pathlib.Path(__file__).resolve().parent.parent
WEB_INDEX = ROOT / "web" / "index.html"
WEB_JS = ROOT / "web" / "railway.js"
ROOT_INDEX = ROOT / "index.html"


def read(path):
    return path.read_text(encoding="utf-8")


class DemoAssets(unittest.TestCase):
    def test_assets_exist(self):
        for path in (WEB_INDEX, WEB_JS, ROOT_INDEX):
            self.assertTrue(path.is_file(), f"missing {path.relative_to(ROOT)}")

    def test_root_redirects_to_web(self):
        html = read(ROOT_INDEX)
        self.assertIn("url=web/", html)
        self.assertIn('href="web/"', html)

    def test_page_loads_local_script(self):
        html = read(WEB_INDEX)
        self.assertIn('<script src="railway.js"></script>', html)

    def test_zero_external_resources(self):
        for path in (WEB_INDEX, WEB_JS, ROOT_INDEX):
            text = read(path)
            self.assertNotIn("http://", text, path.name)
            self.assertNotIn("https://", text, path.name)
            self.assertNotRegex(text, r'(?:src|href)\s*=\s*["\']//', path.name)
            # Every src/href must be a plain relative reference.
            for ref in re.findall(r'(?:src|href)\s*=\s*["\']([^"\']+)["\']', text):
                self.assertFalse(
                    ref.startswith(("/", "data:", "blob:")),
                    f"{path.name}: non-relative resource {ref!r}",
                )


class DemoLabels(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.html = read(WEB_INDEX)
        cls.js = read(WEB_JS)
        cls.both = cls.html + cls.js

    def test_honest_simulation_label(self):
        self.assertIn("in-browser simulation", self.html)
        self.assertIn("not live railway data", self.html)
        self.assertIn("Simulation only", self.html)

    def test_single_track_stretch_labelled(self):
        self.assertIn("SINGLE-TRACK STRETCH", self.js)
        self.assertIn("no passing loop", self.both)
        self.assertIn("single-track", self.html)

    def test_signals_have_text_labels_not_colour_alone(self):
        # Signal words are rendered next to the coloured dot, and the legend
        # spells out GO / STOP in words.
        self.assertIn("'GO'", self.js)
        self.assertIn("'STOP'", self.js)
        self.assertIn("signal-word", self.js)
        self.assertIn("<strong>GO</strong>", self.html)
        self.assertIn("<strong>STOP</strong>", self.html)
        self.assertIn("never colour alone", self.html)

    def test_train_classes_labelled(self):
        for word in ("EXPRESS", "LOCAL", "FREIGHT"):
            self.assertIn(word, self.js)
        for word in ("express train", "local train", "freight train"):
            self.assertIn(word, self.html)

    def test_policy_toggle_on_identical_demand(self):
        for policy in ("fifo", "priority", "railway"):
            self.assertIn(f'name="policy" value="{policy}"', self.html)
        self.assertIn("identical demand", self.html)
        self.assertIn("Identical demand", self.html)
        # One shared demand list in the engine, replayed per policy.
        self.assertIn("var DEMAND", self.js)
        self.assertIn("route locking", self.both)

    def test_counters_in_words(self):
        for phrase in (
            "trains completed",
            "mean delay",
            "deadlocks",
            "waiting at signals",
            "simulation clock",
        ):
            self.assertIn(phrase, self.both)
        for counter_id in ("c-completed", "c-delay", "c-deadlocks", "c-waiting", "c-clock"):
            self.assertIn(f'id="{counter_id}"', self.html)

    def test_deadlock_visible(self):
        self.assertIn("DEADLOCK", self.js)
        self.assertIn("DEADLOCKED", self.js)
        self.assertIn("nose-to-nose", self.js)
        self.assertIn('id="status-banner"', self.html)

    def test_loading_state(self):
        self.assertIn('id="loading"', self.html)
        self.assertIn("Loading simulation", self.html)
        self.assertIn("loading.hidden = true", self.js)

    def test_keyboard_and_reduced_motion(self):
        self.assertIn("prefers-reduced-motion", self.html)
        self.assertIn("prefers-reduced-motion", self.js)
        self.assertIn("Keyboard:", self.html)
        self.assertIn("keydown", self.js)
        self.assertIn('id="step-btn"', self.html)


if __name__ == "__main__":
    unittest.main()
