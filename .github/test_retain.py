import unittest
from unittest.mock import patch

from retain import plan, inspect_release


def release(n, preview=False, draft=False):
    return dict(id=n, tag_name=f"v0.1.0.{n}", prerelease=preview, draft=draft,
                target_commitish="a" * 40, assets=[{"name": f"ONTEK-Labs-0.1.0.{n}-win-x64-Setup.exe"},
                                                   {"name": "SHA256SUMS.txt"}])


class Retention(unittest.TestCase):
    def setUp(self):
        self.manifest = dict(version="0.1.0.10", publishLatest=True)
        self.latest = release(10)

    def test_numeric_order_and_drafts(self):
        keep, old = plan([release(8), release(11, draft=True), self.latest, release(9)],
                         self.latest, self.manifest)
        self.assertEqual(keep, [self.latest, release(9)])
        self.assertEqual(old, [release(8)])
        self.assertEqual(plan(keep, self.latest, self.manifest), (keep, []))

    def test_repeated_previews_keep_stable(self):
        self.manifest["publishLatest"] = False
        keep, old = plan([release(10, True), release(9, True), release(8)], release(8), self.manifest)
        self.assertEqual(keep, [release(8), release(10, True)])
        self.assertEqual(old, [release(9, True)])

    def test_refuse_inconsistent_state(self):
        for rows in ([self.latest], [self.latest, release(11)], [self.latest, self.latest],
                     [release(10, True), release(9)], [self.latest, dict(release(9), tag_name="other")]):
            with self.assertRaises(ValueError):
                plan(rows, self.latest, self.manifest)
        with self.assertRaises(ValueError):
            plan([self.latest, release(9)], release(9), self.manifest)

    def test_protect_changed_tags_and_extra_assets(self):
        with patch("retain.api", return_value={"object": {"type": "commit", "sha": "b" * 40}}):
            with self.assertRaises(ValueError):
                inspect_release(self.latest)
        self.latest["assets"].append({"name": "other.zip"})
        with self.assertRaises(ValueError):
            inspect_release(self.latest)


if __name__ == "__main__":
    unittest.main()
