"""Read the token logs that Claude Code, Codex and Antigravity save on this computer.

Nothing here writes to a tool's own files. Results go to data/history.json, which
outlives the logs (Claude Code deletes transcripts after about 30 days).
"""
import json
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HOME = Path.home()
HISTORY = Path(__file__).parent / "data" / "history.json"
KINDS = ("input", "cache_write", "cache_read", "output")


def local_day(when):
    return when.astimezone().strftime("%Y-%m-%d")


def parse_iso(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


class Days(defaultdict):
    """{local day: {model: tokens}}, plus each call's time and rough cost for the
    estimates in week_by_day()."""
    def __init__(self):
        super().__init__(lambda: defaultdict(lambda: dict.fromkeys(KINDS, 0)))
        self.calls = []


# What each kind of token costs next to plain input, roughly, at list prices.
WEIGHTS = {"input": 1, "cache_write": 1.25, "cache_read": .1, "output": 5}


def add(days, when, model, **tokens):
    row = days[local_day(when)][model]
    for kind, count in tokens.items():
        row[kind] += count
    days.calls.append((when, model, sum(WEIGHTS[k] * n for k, n in tokens.items())))


def log_files(folder):
    r"""Every .jsonl file under a folder. Windows can't open paths of 260 or more characters
    unless they start with \\?\, and subagent logs can be that long."""
    folder = os.path.abspath(folder)
    if os.name == "nt" and not folder.startswith("\\\\"):
        folder = "\\\\?\\" + folder
    return Path(folder).rglob("*.jsonl")


def json_lines(path, needle):
    try:
        handle = open(path, encoding="utf-8", errors="replace")
    except FileNotFoundError:
        return  # Deleted since the folder was listed.
    with handle:
        for line in handle:
            if needle in line:
                try:
                    yield json.loads(line)
                except ValueError:
                    pass  # A line still being written.


# ---------- Claude Code ----------

def read_claude(root=None):
    """One reply is saved as several lines that repeat the same usage, so count each
    message id once. rglob includes the subagents folders."""
    root = root or Path(os.environ.get("CLAUDE_CONFIG_DIR", HOME / ".claude")) / "projects"
    replies = {}
    for path in log_files(root):
        for entry in json_lines(path, '"usage"'):
            message = entry.get("message")
            if entry.get("type") != "assistant" or not isinstance(message, dict):
                continue
            usage = message.get("usage")
            if usage and message.get("model") != "<synthetic>":
                key = message.get("id") or entry.get("uuid")
                replies[key] = (entry["timestamp"], message.get("model") or "unknown", usage)
    days = Days()
    for stamp, model, usage in replies.values():
        add(days, parse_iso(stamp), model,
            input=usage.get("input_tokens") or 0,
            cache_write=usage.get("cache_creation_input_tokens") or 0,
            cache_read=usage.get("cache_read_input_tokens") or 0,
            output=usage.get("output_tokens") or 0)
    return days


# ---------- Codex ----------

def read_codex(root=None):
    """Each token_count event carries the session's running total, so add the increase
    since the event before it. Codex counts cached tokens inside input_tokens."""
    root = root or Path(os.environ.get("CODEX_HOME", HOME / ".codex"))
    days, newest, readings = Days(), None, []
    for folder in ("sessions", "archived_sessions"):
        for path in log_files(root / folder):
            model, before = "unknown", {}
            for entry in json_lines(path, '"payload"'):
                payload = entry.get("payload") or {}
                if entry.get("type") == "turn_context":
                    model = payload.get("model") or model
                if payload.get("type") != "token_count":
                    continue
                limits = payload.get("rate_limits")
                if limits and (newest is None or entry["timestamp"] > newest[0]):
                    newest = (entry["timestamp"], limits)
                if limits:
                    readings.append(codex_limits((entry["timestamp"], limits)))
                total = (payload.get("info") or {}).get("total_token_usage")
                if not total:
                    continue
                if total.get("total_tokens", 0) < before.get("total_tokens", 0):
                    before = {}
                step = {k: (total.get(k) or 0) - (before.get(k) or 0)
                        for k in ("input_tokens", "cached_input_tokens", "output_tokens")}
                before = total
                if any(step.values()):
                    add(days, parse_iso(entry["timestamp"]), model,
                        input=step["input_tokens"] - step["cached_input_tokens"],
                        cache_read=step["cached_input_tokens"],
                        output=step["output_tokens"])
    return days, newest, [r for r in readings if r]


def codex_limits(newest):
    if not newest:
        return None
    stamp, limits = newest
    windows = []
    for part in ("primary", "secondary"):
        window = limits.get(part)
        if not window or window.get("used_percent") is None:
            continue
        minutes = window.get("window_minutes") or 0
        label = {300: "5-hour", 10080: "Weekly"}.get(minutes, f"{minutes // 60}-hour")
        resets = window.get("resets_at")
        windows.append({"label": label, "used": window["used_percent"],
                        "resets": datetime.fromtimestamp(resets, timezone.utc).isoformat()
                        if resets else None})
    return {"checked": parse_iso(stamp).isoformat(), "windows": windows} if windows else None


# ---------- Antigravity ----------

def fields(data):
    """Decode one protobuf message into {field number: [values]}."""
    found, pos = defaultdict(list), 0

    def varint():
        nonlocal pos
        value = shift = 0
        while True:
            byte = data[pos]
            pos += 1
            value |= (byte & 127) << shift
            shift += 7
            if byte < 128:
                return value

    while pos < len(data):
        key = varint()
        kind = key & 7
        if kind == 0:
            value = varint()
        elif kind == 2:
            size = varint()
            value = data[pos:pos + size]
            pos += size
        elif kind in (1, 5):
            size = 8 if kind == 1 else 4
            value = data[pos:pos + size]
            pos += size
        else:
            raise ValueError("unexpected protobuf wire type")
        found[key >> 3].append(value)
    return found


def first_varint(data):
    value = shift = 0
    for byte in data:
        value |= (byte & 127) << shift
        shift += 7
        if byte < 128:
            break
    return value


def read_antigravity(root=None):
    """gen_metadata holds one row per model call. Field 1.4 is the usage (2 input,
    3 output including thinking, 4 cache write, 5 cache read), 1.19 the model, and 2
    the step numbers. The step's metadata has the time in field 1.1.
    Checked against `agy -p --output-format json`."""
    root = root or HOME / ".gemini"
    days, seen, unreadable = Days(), set(), 0
    for path in root.glob("antigravity*/conversations/*.db"):
        if path.stem in seen:
            continue
        seen.add(path.stem)
        db = sqlite3.connect(f"{path.as_uri()}?mode=ro", uri=True, timeout=5)
        try:
            steps = dict(db.execute("select idx, metadata from steps"))
            stamp = None
            for _, blob in db.execute("select idx, data from gen_metadata order by idx"):
                try:
                    row = fields(blob)
                    call = fields(row[1][0])
                    if not call.get(4):
                        continue  # The call failed or is still running.
                    usage = fields(call[4][0])
                    if row.get(2):  # A call that produced no step keeps the last call's time.
                        step = fields(steps[first_varint(row[2][0])])
                        stamp = fields(step[1][0])[1][0]
                    when = datetime.fromtimestamp(stamp, timezone.utc)
                except (KeyError, IndexError, ValueError, TypeError):
                    unreadable += 1
                    continue
                model = call[19][0].decode() if call.get(19) else "unknown"
                count = lambda n: usage[n][0] if usage.get(n) else 0
                add(days, when, model,
                    input=count(2), output=count(3), cache_write=count(4), cache_read=count(5))
        finally:
            db.close()
    return days, unreadable


# ---------- Limits ----------

def run(name, *args):
    exe = shutil.which(name)
    if not exe:
        raise RuntimeError(f"{name} is not installed")
    done = subprocess.run([exe, *args], capture_output=True, text=True, encoding="utf-8",
                          timeout=90, cwd=tempfile.gettempdir(), stdin=subprocess.DEVNULL,
                          creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    if done.returncode:
        raise RuntimeError(f"{name} exited with code {done.returncode}")
    return json.loads(done.stdout)


def parse_reset(text, zone, now):
    """'Dec 31, 12:50pm' or 'Jan 2, 2027, 11am', in the named time zone."""
    match = re.fullmatch(r"(?:(\w{3}) (\d+), )?(?:(\d{4}), )?(\d+)(?::(\d+))?(am|pm)", text)
    if not match:
        return None
    month, day, year, hour, minute, half = match.groups()
    here = now.astimezone(ZoneInfo(zone))
    when = here.replace(hour=int(hour) % 12 + (12 if half == "pm" else 0),
                        minute=int(minute or 0), second=0, microsecond=0)
    if month:
        when = when.replace(day=1).replace(
            year=int(year or here.year), month=datetime.strptime(month, "%b").month)
        when = when.replace(day=int(day))
        if not year and when < here - timedelta(days=180):
            when = when.replace(year=when.year + 1)
    elif when < here:
        when += timedelta(days=1)
    return when.astimezone(timezone.utc).isoformat()


def parse_claude_usage(text, now):
    windows = []
    for line in text.splitlines():
        match = re.match(r"Current (session|week)(?: \((.+?)\))?: (\d+)% used(.*)", line)
        if not match:
            continue
        span, scope, used, rest = match.groups()
        reset = re.search(r"resets (.+) \(([\w/+-]+)\)", rest)
        label = "5-hour" if span == "session" else "Weekly"
        if scope and scope != "all models":
            label += f", {scope}"
        windows.append({"label": label, "used": int(used),
                        "resets": parse_reset(*reset.groups(), now) if reset else None})
    return windows


def add_decimals(windows, config, since):
    """/usage prints whole percents. Claude Code also saves the reply, with one decimal,
    in its settings file. That isn't documented, so keep the whole number if it's gone."""
    try:
        cached = json.loads(config.read_text(encoding="utf-8"))["cachedUsageUtilization"]
        if cached["fetchedAtMs"] / 1000 < since.timestamp():
            return
        for window in windows:
            name = {"5-hour": "five_hour", "Weekly": "seven_day"}.get(window["label"])
            exact = (cached["utilization"].get(name) or {}).get("utilization_precise")
            if exact is not None and abs(exact - window["used"]) <= 1:
                window["used"] = exact
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass


def claude_limits():
    """/usage is answered locally: no model call, no tokens."""
    now = datetime.now(timezone.utc)
    reply = run("claude", "-p", "/usage", "--output-format", "json", "--no-session-persistence")
    windows = parse_claude_usage(reply.get("result") or "", now)
    if not windows:
        raise RuntimeError("Claude Code returned no limits")
    add_decimals(windows, Path(os.environ.get("CLAUDE_CONFIG_DIR", HOME)) / ".claude.json", now)
    return {"checked": now.isoformat(), "windows": windows}


def antigravity_limits():
    now = datetime.now(timezone.utc)
    groups = run("agy", "usage", "--json")["command"]["data"]["groups"]
    windows = []
    for group in groups:
        name = "Gemini" if group["name"].startswith("Gemini") else "Claude"
        for bucket in group["buckets"]:
            windows.append({
                "label": f"{name} {'weekly' if bucket['window'] == 'weekly' else '5-hour'}",
                "used": round((1 - bucket["remaining_fraction"]) * 100, 1),
                "resets": bucket.get("reset_time")})
    return {"checked": now.isoformat(), "windows": windows}


# ---------- Weekly limit by day ----------

WEEK = timedelta(days=7)
GRACE = timedelta(minutes=5)  # The midnight reading closes the day before.


def same_week(a, b):
    return bool(a and b) and abs(parse_iso(a) - parse_iso(b)) < timedelta(hours=1)


def record(saved, tool, reading):
    """Keep the first and last weekly reading of each local day and week."""
    for window in reading["windows"]:
        if "weekly" not in window["label"].lower():
            continue
        kept = saved.setdefault(tool, {}).setdefault(window["label"], [])
        point = {"at": reading["checked"], "used": window["used"], "resets": window["resets"]}
        if any(parse_iso(p["at"]) == parse_iso(point["at"]) for p in kept):
            continue
        kept.append(point)
        kept.sort(key=lambda p: parse_iso(p["at"]))
        group = lambda p: local_day(parse_iso(p["at"]) - GRACE)
        alike = lambda a, b: group(a) == group(b) and (
            same_week(a["resets"], b["resets"]) or a["resets"] == b["resets"])
        kept[:] = [p for i, p in enumerate(kept)
                   if not (0 < i < len(kept) - 1 and alike(kept[i - 1], p) and alike(p, kept[i + 1])
                           and kept[i - 1]["used"] <= p["used"] <= kept[i + 1]["used"])]


def day_parts(start, end):
    """Split a time span at local midnights."""
    while start < end:
        here = start.astimezone()
        midnight = datetime.combine(here.date() + timedelta(days=1), datetime.min.time()).astimezone()
        stop = min(end, midnight)
        yield local_day(start), start, stop
        start = stop


def week_by_day(points, calls, now):
    """How much of the current week's limit each local day used.

    A rise between two readings on one day is measured. A rise across several days is
    shared out by this computer's token use between those readings, and marked estimated.
    Returns 7 days, plus the reset day once it comes. Days after the last reading are
    0 and marked unread. A limit with no use yet starts its week today."""
    if not points:
        return []
    resets = parse_iso(points[-1]["resets"]) if points[-1]["resets"] else now + WEEK
    start = resets - WEEK
    used, estimated = defaultdict(float), set()
    before, level = start, 0
    for point in points:
        at = parse_iso(point["at"])
        if not same_week(point["resets"], points[-1]["resets"]) or at < start:
            continue
        # A fall of more than rounding means the provider reset the limit early.
        rise = point["used"] if point["used"] < level - 1 else max(0, point["used"] - level)
        parts = list(day_parts(before, max(before, at - GRACE))) or [(local_day(at - GRACE), before, at)]
        if len(parts) == 1:
            used[parts[0][0]] += rise
        else:
            shares = [sum(cost for when, cost in calls if a <= when < b) for _, a, b in parts]
            short_gap = at - before <= timedelta(hours=2)
            if short_gap or not sum(shares):
                shares = [(b - a).total_seconds() for _, a, b in parts]
            for (day, _, _), share in zip(parts, shares):
                used[day] += rise * share / sum(shares)
                if rise and not short_gap:
                    estimated.add(day)
        before, level = at, point["used"]
    last = local_day(before - GRACE)
    first = start.astimezone().date()
    shown = 8 if local_day(now) >= local_day(resets) else 7
    return [{"day": day, "used": round(used[day], 2), "estimated": day in estimated, "unread": day > last}
            for day in ((first + timedelta(days=n)).isoformat() for n in range(shown))]


# ---------- History ----------

def merge(saved, tool, days):
    """Take a rescan's number for a day and model only when it isn't lower."""
    for day, models in days.items():
        kept = saved.setdefault(day, {}).setdefault(tool, {})
        for model, row in models.items():
            if sum(row.values()) and sum(row.values()) >= sum(kept.get(model, {}).values()):
                kept[model] = dict(row)


def load():
    if HISTORY.exists():
        return json.loads(HISTORY.read_text(encoding="utf-8"))
    return {"days": {}, "limits": {}, "problems": {}, "scanned": None}


def save(history):
    HISTORY.parent.mkdir(exist_ok=True)
    temp = HISTORY.with_suffix(f".{os.getpid()}.tmp")  # The daily scan is its own process.
    temp.write_text(json.dumps(history, indent=1, sort_keys=True), encoding="utf-8")
    temp.replace(HISTORY)


def limit_calls(tool, label, days):
    """The calls that count toward one limit. Antigravity has one for Gemini models and
    one for the rest."""
    return [(when, cost) for when, model, cost in (days.calls if days else [])
            if tool != "antigravity" or
            model.lower().startswith("gemini") == label.startswith("Gemini")]


def refresh():
    history = load()
    problems = {}

    def attempt(tool, what, action):
        try:
            return action()
        except Exception as error:  # One tool's failure must not hide the others.
            problems.setdefault(tool, []).append(f"{what}: {error}")
            return None

    claude = attempt("claude", "Token logs", read_claude)
    merge(history["days"], "claude", claude or {})
    codex = attempt("codex", "Token logs", read_codex)
    merge(history["days"], "codex", codex[0] if codex else {})
    antigravity = attempt("antigravity", "Token logs", read_antigravity)
    if antigravity:
        merge(history["days"], "antigravity", antigravity[0])
        if antigravity[1]:
            problems.setdefault("antigravity", []).append(
                f"Token logs: {antigravity[1]} model calls could not be read")

    for tool, reader in (("claude", claude_limits), ("antigravity", antigravity_limits),
                         ("codex", lambda: codex_limits(codex[1]) if codex else None)):
        reading = attempt(tool, "Limits", reader)
        if reading:
            history["limits"][tool] = reading
            record(history.setdefault("weekly", {}), tool, reading)
    for reading in codex[2] if codex else []:
        record(history.setdefault("weekly", {}), "codex", reading)

    scans = {"claude": claude, "codex": codex and codex[0],
             "antigravity": antigravity and antigravity[0]}
    now = datetime.now(timezone.utc)
    history["week_days"] = {
        tool: {label: week_by_day(points, limit_calls(tool, label, scans[tool]), now)
               for label, points in labels.items()}
        for tool, labels in history.get("weekly", {}).items()}
    history["problems"] = problems
    history["scanned"] = datetime.now(timezone.utc).isoformat()
    save(history)
    return history


if __name__ == "__main__":
    result = refresh()
    for tool in ("claude", "codex", "antigravity"):
        total = sum(sum(row.values()) for day in result["days"].values()
                    for row in day.get(tool, {}).values())
        print(f"{tool:12} {total:>15,} tokens  limits: {result['limits'].get(tool)}")
    print("problems:", result["problems"] or "none")
