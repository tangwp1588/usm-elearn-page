"""Finds a date and time in what lecturers type, e.g. "Test 2, 31 December 2026 (Thursday), 11am - 12.30pm"."""
import re
from datetime import datetime, timedelta, timezone

MALAYSIA = timezone(timedelta(hours=8))
MONTHS = {name: n for n, names in enumerate((
    "jan january januari", "feb february februari", "mar march mac", "apr april", "may mei", "jun june", "jul july julai",
    "aug august ogos", "sep sept september", "oct october okt oktober", "nov november", "dec december dis disember"), 1)
    for name in names.split()}
_MONTH = "(?P<m>" + "|".join(sorted(MONTHS, key=len, reverse=True)) + ")"
DATES = [re.compile(p, re.I) for p in (
    r"\b(?P<d>\d{1,2})(?:st|nd|rd|th|hb)?[\s-]*(?:of\s+)?" + _MONTH + r"\b\.?,?[\s-]*(?P<y>20\d\d)?\b",
    r"\b" + _MONTH + r"\.?\s+(?P<d>\d{1,2})(?:st|nd|rd|th)?\b(?!\s*[:.]\d\d)(?:,?\s*(?P<y>20\d\d)\b)?",
    r"(?<![\d./-])(?P<d>\d{1,2})(?P<sep>[/.-])(?P<m>\d{1,2})(?P=sep)(?P<y>20\d\d|\d\d)(?![\d/-])")]
_CLOCK = r"(\d{1,2})(?:[:.](\d\d))?\s*"
_HALF = r"(a\.?m\b\.?|p\.?m\b\.?|pagi\b|petang\b|malam\b|noon\b)"
RANGE = re.compile(r"\b" + _CLOCK + _HALF + r"?\s*(?:-|–|—|to|until|hingga)\s*" + _CLOCK + _HALF, re.I)
SINGLE = re.compile(r"\b" + _CLOCK + _HALF, re.I)
DAY_CLOCK = re.compile(r"\b([01]?\d|2[0-3]):([0-5]\d)\b(?:\s*(?:-|–|to|hingga)\s*([01]?\d|2[0-3]):([0-5]\d)\b)?")


def _minutes(hour, minute, half):
    hour, minute = int(hour), int(minute or 0)
    if not 1 <= hour <= 12 or minute > 59:
        return None
    morning = half.lower()[0] == "a" or half.lower() == "pagi"
    return (hour % 12 + (0 if morning else 12)) * 60 + minute


def _times(text):
    """(start, end) in minutes after midnight, or None."""
    m = RANGE.search(text)
    if m:
        h1, m1, half1, h2, m2, half2 = m.groups()
        end = _minutes(h2, m2, half2)
        start = _minutes(h1, m1, half1 or half2)
        if start is not None and end is not None:
            if not half1 and start > end:  # "11 - 12.30pm" starts in the morning
                start -= 720
            if start >= 0:
                return start, end if end > start else start
    m = SINGLE.search(text)
    if m and (start := _minutes(*m.groups())) is not None:
        return start, start
    m = DAY_CLOCK.search(text)
    if m:
        start = int(m[1]) * 60 + int(m[2])
        end = int(m[3]) * 60 + int(m[4]) if m[3] else start
        return start, max(start, end)
    return None


def find(text, written):
    """(start, end, has_time) as epoch seconds, or None. `written` helps when the year is left out."""
    for pattern in DATES:
        for m in pattern.finditer(text):
            month = MONTHS.get(m["m"].lower()) or (int(m["m"]) if m["m"].isdigit() else 0)
            ref = datetime.fromtimestamp(written, MALAYSIA)
            year = int(m["y"]) + (2000 if len(m["y"]) == 2 else 0) if m["y"] else ref.year
            try:
                day = datetime(year, month, int(m["d"]), tzinfo=MALAYSIA)
                if not m["y"] and day < ref - timedelta(days=60):
                    day = day.replace(year=year + 1)
            except ValueError:
                continue
            times = _times(text[:m.start()] + " | " + text[m.end():])
            start, end = times or (0, 23 * 60 + 59)
            base = int(day.timestamp())
            return base + start * 60, base + end * 60, times is not None
    return None
