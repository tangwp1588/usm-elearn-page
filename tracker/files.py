"""Reads the files and pictures lecturers upload, to find dates that are written nowhere else.

pdftotext, pdftoppm (poppler) and tesseract do the reading. A file is opened once; what was found in it is kept.
"""
import hashlib
import html
import logging
import os
import re
import shutil
import subprocess
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests

from . import dates

log = logging.getLogger("tracker")

VERSION = 1  # raise it when the rules change, and every file is read again
PICTURES = {"jpg", "jpeg", "png", "gif", "webp", "bmp"}
READABLE = PICTURES | {"pdf", "docx", "pptx"}
MOST_BYTES, SECONDS, AHEAD = 40_000_000, 300, 240 * 86400
DEADLINE = re.compile(r"\b(due|deadline|submission|submit|demo|presentation|hand in|hantar|pembentangan)\b", re.I)
ONLINE = re.compile(r"\b(online|webex|zoom|google meet|teams|replacement|dalam talian|ganti)\b", re.I)


def _run(*command, seconds=60):
    return subprocess.run(command, capture_output=True, timeout=seconds, check=True,
                          env={**os.environ, "OMP_THREAD_LIMIT": "1"}).stdout.decode("utf-8", "replace")


def _picture(path):
    # Two ways of separating ink from paper: the second one also reads text on coloured rows.
    return [_run("tesseract", str(path), "-", "--psm", "6", "-c", f"thresholding_method={n}") for n in (2, 0)]


def _office(path, folder):
    with zipfile.ZipFile(path) as z:
        names = z.namelist()
        if sum(i.file_size for i in z.infolist()) > 10 * MOST_BYTES:
            return [], []
        parts = [z.read(n).decode("utf-8", "replace") for n in names if re.fullmatch(r"word/document\.xml|ppt/slides/slide\d+\.xml", n)]
        pictures = []
        for n in [n for n in names if re.match(r"(word|ppt)/media/", n) and n.rsplit(".", 1)[-1].lower() in PICTURES][:12]:
            pictures.append(folder / f"inside{len(pictures)}.{n.rsplit('.', 1)[-1].lower()}")
            pictures[-1].write_bytes(z.read(n))

    def words(xml):
        return " ".join(html.unescape(re.sub(r"<[^>]+>", "", re.sub(r"</(?:w|a):p>|<(?:w|a):br/>", " ", xml))).split())
    lines = []
    for xml in parts:
        rows = re.compile(r"<(w|a):tr[ >].*?</\1:tr>", re.S)
        for row in rows.finditer(xml):  # a table row stays on one line, with its cells apart
            lines.append(" | ".join(words(c[1]) for c in re.findall(r"<(w|a):tc[ >](.*?)</\1:tc>", row[0], re.S)))
        lines += [words(p) for p in re.split(r"</(?:w|a):p>", rows.sub("", xml))]
    return ["\n".join(filter(None, lines))], pictures


def text_of(path):
    """Every reading of a file; a picture is read in two ways."""
    kind, folder = path.suffix[1:].lower(), path.parent
    if kind in PICTURES:
        return _picture(path)
    if kind == "pdf":
        texts, pictures = [_run("pdftotext", "-layout", str(path), "-")], None
    else:
        texts, pictures = _office(path, folder)
    if len(re.findall(r"\w{3,}", " ".join(texts))) < 60:  # a scan, or slides saved as pictures
        if pictures is None:
            _run("pdftoppm", "-r", "150", "-gray", "-png", "-l", "6", str(path), str(folder / "page"))
            pictures = sorted(folder.glob("page*.png"))
        for p in pictures:
            texts += _picture(p)
    return texts


def _hour_range(line):
    """'Monday 10-12' in a timetable, as minutes. Teaching hours are 8 am to 7 pm."""
    m = re.search(r"(?:" + dates.WEEKDAY + r"|time|masa|\|)\W{0,6}(\d{1,2})(?:[:.](\d\d))?\s*(?:-|–|—|to)\s*(\d{1,2})(?:[:.](\d\d))?(?![\d/.])", line, re.I)
    if not m:
        return None
    start, end = (int(h) + (12 if int(h) < 8 else 0) for h in (m[1], m[3]))
    if not (8 <= start <= 21 and start < end <= 23 and end - start <= 4):
        return None
    return start * 60 + int(m[2] or 0), end * 60 + int(m[4] or 0)


def _title(line):
    for pattern in (*dates.DATES, dates.RANGE, dates.ARMY, dates.SINGLE, re.compile(r"\b(" + dates.WEEKDAY + r")\b\W*", re.I),
                    re.compile(r"(?<![\w.])\d{1,2}\s*[-–—]\s*\d{1,2}(?![\w.])"), re.compile(r"\b(f2f|oF|online)\b\W*$", re.I)):
        line = pattern.sub(" ", line)
    line = re.sub(r"\(\s*[^)%]*$", "", line)  # a bracket whose other half was a date
    return re.sub(r"^[\W_]*(\d{1,2}\s+)?[\W_]*", "", re.sub(r"\(\s*\)", "", dates.tidy(re.sub(r"\s*([:,|])(\s*[:,|])+", r"\1", line)))).strip(" -–—|:,•")


def scan(text, now, kind_of):
    """Dated tests, quizzes, deadlines and online classes. The ordinary timetable is left out."""
    lines = [s.strip() for s in text.split("\n") if s.strip()]
    found = [dates.every(s, now) for s in lines]  # only dates that give their year
    hits = []
    for n, line in enumerate(lines):
        days = found[n]
        if not days or not now - 86400 < days[0] < now + AHEAD:
            continue
        week = len(days) > 1 and 0 < days[1] - days[0] <= 7 * 86400
        below = []
        for later in lines[n + 1:n + 3]:
            if dates.every(later, now):
                break
            below.append(later)
        kind = title = None
        cells = [c.strip() for c in line.split(" | ")]
        for cell in [*cells, *(below[:1] if len(_title(line)) < 4 else [])]:
            what = kind_of(cell)
            if what in ("quiz", "test"):
                kind, title = what, _title(cell)
            elif not kind and DEADLINE.search(cell) and not dates.CANCELLED.search(cell):
                kind, title = "deadline", _title(cell)
            if kind in ("quiz", "test"):
                break
        if not kind and not week and kind_of(line) == "class" and ONLINE.search(" ".join([line, *below])):
            about = next((dates.tidy(ONLINE.sub("", b)) for b in below if len(ONLINE.sub("", b)) > 6), "")
            kind, title = "class", "Online " + (_title(line) or "class").lower() + (f": {about}" if about else "")
        if not kind:
            continue
        clock = None if week else dates.clock(line) or _hour_range(line)
        start, end = clock or (0, 23 * 60 + 59)
        last = days[1] if week else days[0]
        hits.append({"type": kind, "title": re.sub(r"\s+", " ", title or kind.capitalize())[:140], "start": days[0] + start * 60, "end": last + end * 60,
                     "all_day": not clock, "week": bool(week)})
    return hits


def merge(readings):
    """One list from several readings of the same file, keeping the fuller version of each hit."""
    best = {}
    for hit in (h for hits in readings for h in hits):
        key = (hit["type"], (hit["start"] + 8 * 3600) // 86400)
        old = best.get(key)
        if not old or (old["all_day"], -len(old["title"])) > (hit["all_day"], -len(hit["title"])):
            best[key] = hit
    return sorted(best.values(), key=lambda h: h["start"])


def missing_tools():
    return [t for t in ("pdftotext", "pdftoppm", "tesseract") if not shutil.which(t)]


class Reader:
    def __init__(self, root, file_key, kept, now, kind_of):
        self.root, self.key, self.now, self.kind_of = root, file_key, now, kind_of
        self.kept = kept.get("files", {}) if kept.get("version") == VERSION else {}
        self.until, self.unread = time.monotonic() + SECONDS, 0

    def _fetch(self, url, path):
        mark = self.root + "/webservice/pluginfile.php/"
        if not url.startswith(mark):  # the key goes nowhere but eLearn's own files
            raise ValueError("not an eLearn file")
        url = url.replace(mark, f"{self.root}/tokenpluginfile.php/{self.key}/")
        with requests.get(url, timeout=60, stream=True, allow_redirects=False) as r:
            if r.status_code != 200:
                raise ValueError(f"error {r.status_code}")
            size, digest = 0, hashlib.sha256()
            with path.open("wb") as out:
                for chunk in r.iter_content(1 << 16):
                    size += len(chunk)
                    if size > MOST_BYTES:
                        raise ValueError("too large")
                    digest.update(chunk)
                    out.write(chunk)
        return digest.hexdigest()[:20]

    def _read(self, file):
        address = file["url"].split("?")[0]
        name = hashlib.sha256(address.encode()).hexdigest()[:20]
        stamp = file.get("changed") or 0
        old = self.kept.get(name)
        if old and stamp and old["changed"] == stamp:
            return name, old
        if time.monotonic() > self.until:
            self.unread += 1
            return name, old
        try:
            with tempfile.TemporaryDirectory() as folder:
                path = Path(folder) / ("file." + address.rsplit(".", 1)[-1].lower())
                content = self._fetch(address, path)
                if old and old["content"] == content:
                    return name, {**old, "changed": stamp}
                hits = merge([scan(t, self.now, self.kind_of) for t in text_of(path)])
            return name, {"changed": stamp, "content": content, "hits": hits}
        except (requests.RequestException, subprocess.SubprocessError, OSError, ValueError, KeyError, zipfile.BadZipFile) as e:
            log.warning("could not read a .%s file: %s", address.rsplit(".", 1)[-1][:5], type(e).__name__)
            self.unread += 1
            return name, old

    def run(self, files):
        """files: [{"url", "changed", ...}]. Returns [(file, name, hits)] and remembers the results."""
        files = [f for f in files if f["url"].split("?")[0].rsplit(".", 1)[-1].lower() in READABLE] if self.key else []
        with ThreadPoolExecutor(3) as pool:
            results = list(pool.map(self._read, files))
        self.kept = {name: r for name, r in results if r}
        log.info("files: %d read or known, %d not read this time", len(self.kept), self.unread)
        return [(f, name, r["hits"]) for f, (name, r) in zip(files, results) if r]

    def memory(self):
        return {"version": VERSION, "files": self.kept}
