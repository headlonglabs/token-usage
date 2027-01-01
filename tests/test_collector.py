import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parents[1]))
import collector as c


def total(days):
    return sum(sum(row.values()) for models in days.values() for row in models.values())


class CollectorTests(unittest.TestCase):
    def test_claude_counts_each_reply_once_and_includes_subagents(self):
        def line(key, count):
            return json.dumps({"type": "assistant", "timestamp": "2026-12-20T20:00:00Z",
                               "message": {"id": key, "model": "m", "usage": {"output_tokens": count}}})
        with tempfile.TemporaryDirectory() as folder:
            sub = Path(folder, "p", "s", "subagents")
            sub.mkdir(parents=True)
            Path(folder, "p", "s.jsonl").write_text("\n".join([line("a", 5)] * 3), encoding="utf-8")
            Path(sub, "x.jsonl").write_text(line("b", 7), encoding="utf-8")
            self.assertEqual(total(c.read_claude(Path(folder))), 12)

    def test_reads_paths_over_260_characters_and_skips_deleted_files(self):
        line = json.dumps({"type": "assistant", "timestamp": "2026-12-20T20:00:00Z",
                           "message": {"id": "a", "model": "m", "usage": {"output_tokens": 7}}})
        prefix = "\\\\?\\" if sys.platform == "win32" else ""
        with tempfile.TemporaryDirectory(dir=prefix + tempfile.gettempdir()) as folder:
            sub = Path(folder, "p" * 120, "s" * 120, "subagents")
            sub.mkdir(parents=True)
            Path(sub, "x.jsonl").write_text(line, encoding="utf-8")
            self.assertEqual(total(c.read_claude(Path(folder.removeprefix(prefix)))), 7)
            self.assertEqual(list(c.json_lines(Path(folder, "gone.jsonl"), "")), [])

    def test_codex_uses_increases_and_separates_cached_input(self):
        def event(inp, cached, out):
            usage = {"input_tokens": inp, "cached_input_tokens": cached, "output_tokens": out,
                     "total_tokens": inp + out}
            return json.dumps({"timestamp": "2026-12-20T20:00:00Z", "type": "event_msg", "payload": {
                "type": "token_count", "info": {"total_token_usage": usage}, "rate_limits": {
                    "primary": {"used_percent": 12.0, "window_minutes": 300, "resets_at": 1798750000}}}})
        with tempfile.TemporaryDirectory() as folder:
            day = Path(folder, "sessions", "2026", "12", "20")
            day.mkdir(parents=True)
            Path(day, "rollout.jsonl").write_text(
                "\n".join([event(100, 40, 10), event(100, 40, 10), event(250, 140, 30)]), encoding="utf-8")
            days, newest, readings = c.read_codex(Path(folder))
        row = next(iter(days.values()))["unknown"]
        self.assertEqual(row, {"input": 110, "cache_read": 140, "output": 30, "cache_write": 0})
        self.assertEqual(c.codex_limits(newest)["windows"][0]["label"], "5-hour")
        self.assertEqual(len(readings), 3)

    def test_rescan_never_lowers_a_day(self):
        saved = {}
        c.merge(saved, "claude", {"2026-12-01": {"m": {"output": 10}}})
        c.merge(saved, "claude", {"2026-12-01": {"m": {"output": 4}}})
        self.assertEqual(saved["2026-12-01"]["claude"]["m"]["output"], 10)
        c.merge(saved, "claude", {"2026-12-01": {"m": {"output": 12}}})
        self.assertEqual(saved["2026-12-01"]["claude"]["m"]["output"], 12)

    def test_claude_limits_text(self):
        now = datetime(2026, 12, 31, 17, tzinfo=timezone.utc)
        text = ("Current session: 5% used · 47m of 5h · resets Dec 31, 12:50pm (America/Los_Angeles)\n"
                "Current week (all models): 10% used · day 5 of 7 · resets Jan 2, 2027, 11am (America/Los_Angeles)")
        self.assertEqual(c.parse_claude_usage(text, now), [
            {"label": "5-hour", "used": 5, "resets": "2026-12-31T20:50:00+00:00"},
            {"label": "Weekly", "used": 10, "resets": "2027-01-02T19:00:00+00:00"}])

    # A week from Mon Dec 7, 11:00 AM local time.
    START = datetime(2026, 12, 7, 11).astimezone()

    def week(self, readings, calls=(), now=None):
        saved, resets = {}, (self.START + c.WEEK).isoformat()
        for day, hour, used in readings:
            at = datetime(2026, 12, day, hour).astimezone()
            c.record(saved, "t", {"checked": at.isoformat(), "windows": [
                {"label": "Weekly", "used": used, "resets": resets}]})
        points = saved["t"]["Weekly"]
        rows = c.week_by_day(points, calls, now or parse(points[-1]["at"]))
        return points, [(r["day"][-2:], r["used"], r["estimated"]) for r in rows]

    def test_week_measures_days_and_midnight_reading_closes_the_day(self):
        points, rows = self.week([(7, 12, 1), (7, 15, 2), (7, 20, 3), (8, 0, 5), (8, 9, 5), (8, 18, 9)],
                                 now=datetime(2026, 12, 9, 12).astimezone())
        self.assertEqual(rows, [("07", 5, False), ("08", 4, False)] + [(f"{d:02}", 0, False) for d in range(9, 14)])
        self.assertEqual(len(points), 4)  # The readings in the middle of Dec 7 are dropped.

    def test_week_shares_a_long_gap_by_token_use_and_marks_it(self):
        calls = [(datetime(2026, 12, 7, 13).astimezone(), 30), (datetime(2026, 12, 9, 8).astimezone(), 10),
                 (datetime(2026, 12, 9, 20).astimezone(), 500)]  # After the reading.
        _, rows = self.week([(9, 9, 8), (9, 12, 10)], calls)
        self.assertEqual(rows[:3], [("07", 6, True), ("08", 0, True), ("09", 4, True)])

    def test_week_survives_an_early_reset(self):
        _, rows = self.week([(7, 12, 10), (7, 13, 40), (7, 14, 2), (7, 15, 5)])
        self.assertEqual(rows[0], ("07", 45, False))

    def test_new_week_starts_from_zero(self):
        saved, new = {}, self.START + c.WEEK
        for at, used, resets in ((new - timedelta(hours=1), 60, new), (new + timedelta(hours=1), 2, new + c.WEEK)):
            c.record(saved, "t", {"checked": at.isoformat(), "windows": [
                {"label": "Weekly", "used": used, "resets": resets.isoformat()}]})
        rows = c.week_by_day(saved["t"]["Weekly"], [], new + timedelta(hours=1))
        self.assertEqual([(r["day"], r["used"]) for r in rows][:2], [("2026-12-14", 2), ("2026-12-15", 0)])

    def test_week_always_has_7_days_and_adds_the_reset_day_when_it_comes(self):
        _, rows = self.week([(7, 12, 1), (14, 9, 3)])
        self.assertEqual([r[0] for r in rows], ["07", "08", "09", "10", "11", "12", "13", "14"])
        unused = [{"at": self.START.isoformat(), "used": 0, "resets": None}]
        rows = c.week_by_day(unused, [], self.START)
        self.assertEqual([(r["day"][-2:], r["used"]) for r in rows], [(f"{d:02}", 0) for d in range(7, 14)])


parse = datetime.fromisoformat


if __name__ == "__main__":
    unittest.main()
