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
ARMY = re.compile(r"(?<![\d/.-])([01]\d|2[0-3])([0-5]\d)\s*(?:hrs?|hours)?\s*(?:-|–|to|hingga)\s*([01]\d|2[0-3])([0-5]\d)(?![\d/.-])")  # 1400 to 1600
CLASS_LINE = re.compile(r"\b(face[- ]to[- ]face|f2f|online|replacement)\b", re.I)
CANCELLED = re.compile(r"\b(cancel(l?ed)?|batal|dibatalkan)\b", re.I)
WEEKDAY = r"(?:mon|tues?|wed(?:nes)?|thu(?:rs)?|fri|sat(?:ur)?|sun)(?:day)?|isnin|selasa|rabu|khamis|jumaat|sabtu|ahad"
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
    m = ARMY.search(text)
    if m:
        start, end = int(m[1]) * 60 + int(m[2]), int(m[3]) * 60 + int(m[4])
        if end - start >= 30:  # not a pair of years
            return start, end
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


def tidy(line):
    """The words of a line, without emoji and bullets."""
    line = re.sub(r"[\u2190-\u2bff\ufe0f\U0001f000-\U0001faff]", " ", line)
    return re.sub(r"\s+", " ", line).strip(" •*·|-")


def _bare(line):
    """What is left of a line once its date, time and weekday are taken out."""
    for pattern in (*DATES, RANGE, ARMY, SINGLE, DAY_CLOCK, re.compile(r"\b(" + WEEKDAY + r"|date|time|tarikh|masa|day|hari)\b", re.I)):
        line = pattern.sub(" ", line)
    return re.sub(r"[\W_]+", " ", line).strip()


def scan(text, written, kind_of, not_on):
    """Every dated test, quiz or class in a text. The date, time and venue may each be on a line of their own."""
    lines = [s.strip() for s in text.split("\n") if s.strip()]
    dated = [find(line, written) for line in lines]
    hits = []
    for n, line in enumerate(lines):
        if not dated[n]:
            continue
        start, end, timed = dated[n]
        kind, title, words = kind_of(line), tidy(line), _bare(line)
        off = CANCELLED.search(line)
        if not off and (not kind and not_on.search(line) or re.search(r"\breplaces?\b", line, re.I)):  # names the slot that no longer runs
            continue
        if off and (kind or CLASS_LINE.search(line) or len(words) < 25):
            kind, title = "event", title if re.search(r"\b(quiz|test|exam|kuiz|ujian)", line, re.I) else "Class cancelled"
        elif CLASS_LINE.search(line) and (not kind or kind == "class" and len(words) < 30):
            if re.search(r"\b(face[- ]to[- ]face|f2f)\b", line, re.I) and not re.search(r"replacement", line, re.I):
                continue  # the ordinary timetable
            kind, title = "class", "Replacement class" if re.search(r"replacement", line, re.I) else "Online class"
        elif not kind and len(words) < 12 and not line.startswith("•"):
            # "Date: 17 December 2026" under a heading such as "Retake for Quiz 1"
            for above in reversed(range(max(0, n - 2), n)):
                if dated[above] or not_on.search(lines[above]):
                    break
                if kind := kind_of(lines[above]):
                    title = tidy(lines[above])
                    break
        if not kind:
            continue
        rest = []
        for later in range(n + 1, min(n + 12, len(lines))):
            if dated[later]:
                break
            rest.append(lines[later])
        if not timed:
            for later in rest[:2]:
                clock = _times(later) if len(_bare(later)) < 12 else None
                if clock:
                    base = start
                    start, end, timed = base + clock[0] * 60, base + clock[1] * 60, True
                    break
        venue = next((tidy(s) for s in rest[:4] if "\U0001f4cd" in s or re.match(r"\W*(venue|tempat|lokasi)\b", s, re.I)), "")
        hits.append({"kind": kind, "title": title, "start": start, "end": end, "timed": timed, "venue": venue[:200], "after": "\n".join([line, *rest])})
    return hits


def clock(text):
    """Start and end in minutes after midnight, leaving out the dates."""
    for pattern in DATES:
        text = pattern.sub(" | ", text)
    return _times(text)


def every(text, written):
    """Midnight of each date in a line that gives its year, in the order written."""
    out = []
    for pattern in DATES:
        for m in pattern.finditer(text):
            day = find(m.group(0), written) if m["y"] else None
            if day:
                out.append((m.start(), day[0] - (day[0] + 8 * 3600) % 86400))
    return [day for _, day in sorted(out)]
