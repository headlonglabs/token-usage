import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import popup as p

NOW = datetime(2027, 1, 2, 17, 0, tzinfo=timezone.utc)


CHECKED = "2027-01-02T16:30:00Z"


def window(label, used, resets=None):
    return {"label": label, "used": used, "resets": resets}


class PopupTests(unittest.TestCase):
    def test_limits_are_paired_by_group_without_antigravitys_claude_limits(self):
        rows = p.rows({"limits": {
            "claude": {"checked": CHECKED, "windows": [window("5-hour", 75, "2027-01-02T19:30:00Z"), window("Weekly", 20, "2027-01-06T04:30:00Z")]},
            "antigravity": {"checked": CHECKED, "windows": [window("Gemini weekly", 8), window("Gemini 5-hour", 1), window("Claude weekly", 2)]}}}, NOW)
        self.assertEqual(rows, [
            # Read 2 of 5 hours in, and half way through the week.
            ("claude", "Claude Code", "", (75, p.WARN, "2h 30m left", 188, "188% at reset"), (20, p.GOOD, "3d 11h left", 40, "40% at reset")),
            ("codex", "Codex", "", None, None),
            ("antigravity", "Antigravity", "Gemini", (1, p.GOOD, "Not started", None, ""), (8, p.GOOD, "Not started", None, ""))])

    def test_no_projection_after_a_reset_at_the_limit_or_early(self):
        def read(used, resets):
            return p.reading(window("5-hour", used, resets), 5, NOW, NOW)[1:]
        self.assertEqual(read(95, "2027-01-02T08:15:00-08:00"), (p.OLD, "Reset 45m ago", None, ""))
        self.assertEqual(read(100, "2027-01-02T18:00:00Z"), (p.BAD, "1h 0m left", None, "Limit reached"))
        self.assertEqual(read(3, "2027-01-02T21:30:00Z"), (p.GOOD, "4h 30m left", None, "Too early to project"))


if __name__ == "__main__":
    unittest.main()