"""Turns Moodle API replies into the lists the dashboard shows."""
import hashlib
import html
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

from . import dates, files
from .portal import ApiError, PortalOffline, TokenExpired

log = logging.getLogger("tracker")

DAY = 86400
NOTE_MODULES = {"resource", "folder", "url", "page", "book"}
CLASS_MODULES = {"bigbluebuttonbn", "zoom", "googlemeet", "webexactivity", "msteams", "jitsi", "teams", "attendance"}
TEST_WORDS = re.compile(r"\b(tests?|exams?|examination|mid[- ]?terms?|ujian|peperiksaan)\b", re.I)
QUIZ_WORDS = re.compile(r"\b(quiz(zes)?|kuiz)\b", re.I)
CLASS_WORDS = re.compile(r"\b(online class|class(?:es)?|lectures?|tutorials?|kelas|kuliah|webex|zoom|google meet|(ms|microsoft) teams)\b", re.I)
NOT_ON = re.compile(r"\b(no (online )?(class|lecture|tutorial|test|quiz)|cancel(l?ed)?|break|holiday|cuti|batal|tiada)\b", re.I)
WORK_WORDS = re.compile(r"\b(assignments?|(mini)?[- ]?projects?|submi(t|ssions?)|reports?|demo|tugasan|projek)\b", re.I)
# Lecturers also announce things in activities that are only a box of text.
TEXT_MODULES = {"page", "lesson", "feedback", "choice", "questionnaire", "survey"}
MEETING = re.compile(r"https?://[^\s<>()]*(?:webex\.com/(?:[^\s<>()]*(?:MTID|/join/)|meet/)|zoom\.us/|zoom\.com/|meet\.google|teams\.microsoft|teams\.live)[^\s<>()]*", re.I)
VIDEO = re.compile(r"youtube\.com/(?:watch|embed|live|shorts)|youtu\.be/|vimeo\.com/|embed\.ted\.com/|webex\.com/\S*(?:recording|[lr][ds]r\.php)|\.(?:mp4|m4v|webm|mov)(?:\?|$)", re.I)
PRACTICE = re.compile(r"\b(tutorial|exercise|example|sample|question|answer|solution|past (year|paper)|listening|latihan)s?\d*\b", re.I)
INFO = re.compile(r"\b(plans?|planning|schedule|briefing|guide(line)?s?|guidance|rubrics?|instructions?|group(s|ing| list)|name list|slots?|attendance|"
                  r"template|assignments?|(mini)?[- ]?projects?|portal|manual|user m\w+al|how to use|experiments?|IP sem|career sharing|syllabus|marks?|results?)\b", re.I)
WEEK_NAME = re.compile(r"^(general|topic \d+|\d{1,2} [a-z]+ - \d{1,2} [a-z]+)$", re.I)
GREETING = re.compile(r"^(dear\b.{0,30}|hi\b.{0,20}|attention\W*|week\W*\d+\W*|assalam.{0,40}|salam.{0,30})$", re.I)


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "td", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self, breaks):
        super().__init__(convert_charrefs=True)
        self.breaks = breaks  # a message typed without any formatting keeps its own line breaks
        self.out, self.skip, self.href, self.label = [], 0, None, ""
        self.video, self.media = 0, []  # {"kind", "url", "title"}

    def _media(self, kind, url, title=""):
        if url.startswith("http") and url not in [m["url"] for m in self.media]:
            before = [line.strip() for line in "".join(self.out).split("\n") if line.strip()]
            self.media.append({"kind": kind, "url": url, "title": title, "above": before[-1] if before else ""})
            if kind == "video" and "/pluginfile.php/" not in url:
                self.out.append(f"\n{url}\n")

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "video":
            self.video += 1
        elif tag in ("source", "iframe") and VIDEO.search(attrs.get("src") or ""):
            self._media("video", attrs["src"], attrs.get("title") or "")
        elif tag == "img" and "/pluginfile.php/" in (attrs.get("src") or ""):
            self._media("picture", attrs["src"], attrs.get("alt") or "")
        elif tag == "a":
            self.href, self.label = attrs.get("href"), ""
            if self.href and VIDEO.search(self.href):
                self._media("video", self.href)
                self.href = None
                self.video += 0.5  # its label is only the video's address again
        elif tag == "li":
            self.out.append("\n• ")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag == "video":
            self.video = 0
        elif tag == "a":
            # Keep a link's address when its label hides it ("click here").
            if self.href and self.href.startswith("http") and self.href.strip() != self.label.strip():
                self.out.append(f" ({self.href.strip()})")
            self.href = None
            self.video = int(self.video)
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip and not self.video:
            self.out.append(data if self.breaks else data.replace("\n", " "))
            self.label += data


def read(markup):
    """(text, media) of a piece of HTML."""
    markup = markup or ""
    p = _Text("<" not in markup)
    p.feed(markup)
    p.close()
    text = re.sub(r"[ \t\r\xa0]+", " ", "".join(p.out))
    text = re.sub(r"\n\s*\n\s*", "\n\n", re.sub(r" ?\n ?", "\n", text))
    return re.sub(r"\n+• ", "\n• ", text).strip(), p.media


def to_text(markup):
    return read(markup)[0]


def plain(name):
    return html.unescape(re.sub(r"<[^>]+>", "", name or "")).strip()


def short_code(name):
    """'EEE332-261-000' -> 'EEE332'"""
    m = re.match(r"[A-Z]{2,4}\d{3}[A-Z]?\b", name)
    return m.group(0) if m else name


def course_labels(shortnames):
    """Short codes, kept apart when two courses share one: 'LSP301' and 'LSP301 Group UU'."""
    labels = []
    for name in shortnames:
        label = short_code(name)
        if label in labels and "/" in name:
            label += " " + re.sub(r"^group[ _-]*", "Group ", name.split("/", 1)[1].strip(), flags=re.I)
        labels.append(name if label in labels else label)
    return labels


def kind_from_words(title, default):
    if NOT_ON.search(title):
        return default
    for kind, words in (("quiz", QUIZ_WORDS), ("test", TEST_WORDS), ("class", CLASS_WORDS)):
        if words.search(title):
            return kind
    return default


def about(title, text):
    """What an announcement is about, from the first line that says so."""
    for line in [title, *text.split("\n")]:
        for kind, words in (("test", QUIZ_WORDS), ("test", TEST_WORDS), ("class", CLASS_WORDS), ("class", dates.CLASS_LINE), ("work", WORK_WORDS)):
            if words.search(line):
                return kind
    return "other"


def note_type(title, link):
    if PRACTICE.search(title):
        return "practice"
    if INFO.search(title) and not (link and re.search(r"\bguide\b", title, re.I)):
        return "info"
    return "media" if link else "lecture"


def headline(name, text):
    """A week's own name says little, so use the first thing the lecturer wrote there."""
    if not WEEK_NAME.match(name):
        return name
    for line in text.split("\n"):
        line = dates.tidy(re.sub(r"\(?https?://\S+", "", line)).rstrip(" :")
        if len(line) > 5 and not GREETING.match(line):
            return line if len(line) <= 90 else line[:88].rsplit(" ", 1)[0] + "…"
    return name


def video_key(url):
    m = re.search(r"(?:v=|youtu\.be/|/embed/|/live/|/shorts/)([\w-]{11})(?:\W|$)", url)
    return m[1] if m else url.split("?")[0]


class Syncer:
    """One refresh. A part that fails keeps its previous data and is reported, not dropped."""

    def __init__(self, api, previous, now=None, read_before=None):
        self.api, self.prev, self.now = api, previous or {}, int(now or time.time())
        self.read_files = read_before or {}  # what was found in files at earlier refreshes
        self.failed, self.problems, self.found = set(), [], []
        self.briefs = []  # assignment question papers
        self.notices = []  # announcements written outside the forums
        self.registers, self.sessions = {}, []  # attendance activities, and their dated sessions

    def _try(self, src, label, fn):
        try:
            return fn()
        except (TokenExpired, PortalOffline):
            raise
        except (ApiError, KeyError, TypeError, ValueError, AttributeError) as e:
            log.warning("refresh: %s failed: %s %s", src, type(e).__name__, getattr(e, "code", e))
            self.failed.add(src)
            self.problems.append(label)
            return None

    def _keep_old(self, key, fresh):
        seen = {i["id"] for i in fresh}
        return fresh + [i for i in self.prev.get(key, []) if i.get("src") in self.failed and i["id"] not in seen
                        and (key != "posts" or "kind" in i)]

    def run(self):
        info = self.api.call("core_webservice_get_site_info")
        self.user_id = info["userid"]
        self.functions = {f["name"] for f in info.get("functions", [])}
        courses = [c for c in self.api.call("core_enrol_get_users_courses", userid=self.user_id) if not c.get("hidden")]
        # The main course first, so that it keeps the plain code and its groups get the longer one.
        courses.sort(key=lambda c: ("/" in c["shortname"], c["id"]))
        labels = course_labels([plain(c["shortname"]) for c in courses])
        self.courses = {c["id"]: {"id": c["id"], "code": label, "name": plain(c.get("displayname") or c["fullname"])}
                        for c, label in zip(courses, labels)}
        ids = list(self.courses)
        out = {"user": plain(info.get("fullname")), "site": self.api.root,
               # Opens this student's files and nothing else; the dashboard needs it for one-tap notes.
               "file_key": info.get("userprivateaccesskey") or "",
               "courses": list(self.courses.values()), "posts": [], "notes": [], "work": [], "events": [], "attendance": []}
        if ids:
            # Three at a time: quick, without hammering the university server.
            with ThreadPoolExecutor(3) as self.pool:
                posts = self._posts(ids)
                out["notes"] = self._keep_old("notes", self._notes(ids))
                out["posts"] = self._keep_old("posts", posts + self.notices)
                out["work"] = self._keep_old("work", self._assignments(ids) + self._quizzes(ids))
                self._dates_in_files(out)
                out["events"] = self._keep_old("events", self._with_found(self._calendar(ids), out["work"]))
                out["attendance"] = self._keep_old("attendance", self._attendance())
        self._stamp_new(out)
        out["problems"] = sorted(set(self.problems))
        out["synced_at"] = self.now
        return out

    def _stamp_new(self, out):
        """Remember when each item first appeared, so late-added old files still show up as new."""
        first_ever = not self.prev.get("synced_at") or self.prev.get("site") != self.api.root
        known = {} if first_ever else dict(self.prev.get("first_seen", {}))
        # Courses joined after the first refresh start with everything 'old', like the first refresh does.
        old_courses = {c["id"] for c in self.prev.get("courses", [])}
        for item in out["notes"]:
            # Videos and pictures were not collected before format 2, so what was there already is not new.
            just_supported = item["kind"] in ("video", "picture") and self.prev.get("format", 1) < 2
            if item["id"] not in known or just_supported:
                baseline = first_ever or item["course"] not in old_courses or just_supported
                known[item["id"]] = 0 if baseline else self.now
            item["found"] = known[item["id"]]
            item["time"] = max(item["time"], item["found"])
            week = item.pop("week", 0)
            item["order"] = item["time"] or (week if week <= self.now else 0) or item.get("order", 0)
        # Moodle gives no date for text on the course page, so remember when the text last changed.
        before, texts = self.prev.get("texts", {}) if not first_ever else {}, {}
        for item in out["posts"]:
            if item["kind"] != "notice":
                item["order"] = item["time"]
                continue
            mark = hashlib.sha256(" ".join(item["text"].split()).encode()).hexdigest()[:12]
            old = before.get(item["id"])
            baseline = first_ever or self.prev.get("format", 1) < 3 or item["course"] not in old_courses
            texts[item["id"]] = old if old and old[0] == mark and self.prev.get("format", 1) >= 3 else [mark, 0 if baseline else self.now]
            item["time"] = max(item["time"], texts[item["id"]][1])
            item["order"] = item["time"] or (item["week"] if item["week"] <= self.now else 0)
        out["texts"] = texts
        out["posts"].sort(key=lambda i: i["order"], reverse=True)
        out["notes"].sort(key=lambda i: i.get("order", i["time"]), reverse=True)
        out["format"] = 3
        out["first_seen"] = known

    # ------------------------------------------------------------ posts

    def _posts(self, ids):
        forums = self._try("forums", "Posts", lambda: self.api.call("mod_forum_get_forums_by_courses", courseids=ids))
        if forums is None:
            self.failed |= {i["src"] for i in self.prev.get("posts", []) if i["src"].startswith("forum:")}
            return []
        staff = self._lecturers(ids)

        def one(f):
            intro, media = read(f.get("intro"))
            intro = re.sub(r"^General news and announcements( \(https?://[^\s)]+\))?", "", intro).strip()
            if f.get("type") == "news" and len(intro) > 15:
                self._notice(f"intro:{f['id']}", f"forum:{f['id']}", f["course"], plain(f["name"]), intro, media, "",
                             f"{self.api.root}/mod/forum/view.php?id={f['cmid']}")

            def fetch():
                got = self.api.call("mod_forum_get_forum_discussions", forumid=f["id"], page=0, perpage=50)
                return self._forum(f, got["discussions"], staff.get(f["course"], set()))
            return self._try(f"forum:{f['id']}", f"Posts in {self._code(f['course'])}", fetch) or []
        return [p for batch in self.pool.map(one, forums) for p in batch]

    def _lecturers(self, ids):
        """{course id: ids of its lecturers}"""
        got = self._try("lecturers", "Lecturer list", lambda: self.api.call(
            "core_course_get_courses_by_field", field="ids", value=",".join(map(str, ids)))["courses"])
        staff = {c["id"]: {p["id"] for p in c.get("contacts") or []} for c in got or []}

        def by_role(cid):
            def fetch():
                people = self.api.call("core_enrol_get_enrolled_users", courseid=cid,
                                       options=[{"name": "userfields", "value": "id,roles"}])
                return {p["id"] for p in people if any("teacher" in r["shortname"] for r in p.get("roles") or [])}
            try:
                return cid, fetch()
            except (ApiError, KeyError, TypeError):
                return cid, set()  # some courses hide their participants; announcements still work
        staff.update(self.pool.map(by_role, [c for c in ids if not staff.get(c)]))
        log.info("refresh: lecturers known in %d of %d courses", sum(1 for c in ids if staff.get(c)), len(ids))
        return staff

    def _forum(self, forum, discussions, staff):
        """Announcements one by one; a discussion forum as a single row holding only what lecturers wrote."""
        official = forum.get("type") == "news"  # students cannot start topics there
        posts = [p for d in discussions if (p := self._post(forum, d, official, staff))]
        posts.sort(key=lambda p: p["time"], reverse=True)
        if official:
            return posts
        intro = to_text(forum.get("intro"))
        if not (posts or intro or discussions):
            return []
        return [{"id": f"forum:{forum['id']}", "src": f"forum:{forum['id']}", "kind": "forum", "course": forum["course"],
                 "title": plain(forum["name"]), "text": intro[:6000], "about": "other", "topics": forum.get("numdiscussions") or len(discussions),
                 "time": max([forum.get("timemodified") or 0] + [p["time"] for p in posts]), "posts": posts[:5],
                 "files": [], "url": f"{self.api.root}/mod/forum/view.php?id={forum['cmid']}"}]

    # ------------------------------------------------------------ dates typed into titles and posts

    def _look_for_date(self, text, written, item_id, src, course, url, where):
        """A test, quiz or class that a lecturer only wrote about, rather than adding it to eLearn's calendar."""
        for n, hit in enumerate(dates.scan(text, written or self.now, lambda line: kind_from_words(line, None), NOT_ON)):
            if hit["end"] >= self.now - 14 * DAY:
                join = MEETING.search(hit["after"])
                self.found.append({"id": f"found:{item_id}:{n}", "src": src, "type": hit["kind"], "title": hit["title"][:140],
                                   "course": course, "start": hit["start"], "end": hit["end"], "all_day": not hit["timed"],
                                   "text": hit["venue"], "join": join.group(0) if join else None, "url": url, "found": where})

    # ------------------------------------------------------------ announcements outside the forums

    def _notice(self, item_id, src, course, title, text, media, where, url, time=0, week=0):
        self._look_for_date(title + "\n" + text, time or min(week or self.now, self.now), item_id, src, course, url, "an announcement")
        meeting = MEETING.search(text)
        self.notices.append({"id": item_id, "src": src, "kind": "notice", "course": course, "title": title, "text": text[:6000],
                             "about": about(title, text), "author": "", "where": where if where != title else "", "time": time, "week": week,
                             "join": meeting.group(0) if meeting else None, "reply_by": "", "url": url,
                             "files": [{"name": "Picture: " + (m["title"] or "open"), "url": self._file(m["url"])} for m in media if m["kind"] == "picture"]})

    def _file(self, url):
        """The form of a file's address that opens with the student's file key."""
        return url.replace(self.api.root + "/pluginfile.php/", self.api.root + "/webservice/pluginfile.php/")

    def _week(self, name):
        """When a week section such as '21 December - 27 December' starts. The year is left out, so take the nearest."""
        found = dates.find(name, self.now)
        if not found:
            return 0
        start = found[0]
        return start - 365 * DAY if start > self.now + 183 * DAY else start

    def _with_found(self, events, work):
        """Add what was found, unless eLearn already lists the same kind of thing for that course and day."""
        def key(course, kind, start):  # LSP301 and its group courses share one plan
            return self._code(course).split()[0], kind, (start + 8 * 3600) // DAY
        listed = {key(e["course"], e["type"], e["start"]) for e in events}
        listed |= {key(w["course"], w["type"], t) for w in work for t in (w["opens"], w["due"]) if t}
        listed |= {key(w["course"], "deadline", w["due"]) for w in work if w["due"]}
        for f in sorted(self.found, key=lambda f: (f["all_day"], f["id"].startswith("file:"), -len(self._code(f["course"])), f["id"])):
            k = key(f["course"], f["type"], f["start"])
            if k not in listed:
                listed.add(k)
                events.append(f)
        return events

    def _dates_in_files(self, out):
        """Dates that only stand inside an uploaded file or a picture."""
        if missing := files.missing_tools():
            log.warning("not installed: %s", ", ".join(missing))
            self.problems.append("Dates inside files and pictures")
        listed = {}
        for item in [*out["notes"], *out["posts"], *self.briefs]:
            for f in item["files"]:
                picture = f["name"].startswith("Picture: ")
                listed.setdefault(f["url"].split("?")[0], {**f, "item": item, "where": f"a picture under {item['title']}" if picture else f"the file {item['title']}"})
        reader = files.Reader(self.api.root, out["file_key"], self.read_files, self.now, lambda line: kind_from_words(line, None))
        for f, name, hits in reader.run(list(listed.values())):
            for h in hits:
                if h["end"] >= self.now - 14 * DAY:
                    self.found.append({**h, "id": f"file:{name}:{h['type']}:{h['start']}", "src": f["item"]["src"], "course": f["item"]["course"],
                                       "text": "", "join": None, "url": f["item"]["url"], "found": f["where"]})
        self.read_files = reader.memory()

    def _code(self, course_id):
        return self.courses.get(course_id, {}).get("code", "a course")

    def _post(self, forum, d, official, staff):
        started = official or d.get("userid") in staff
        answered = d.get("numreplies", 0) > 0 and d.get("usermodified") in staff
        if not started and not answered:
            return None
        url = f"{self.api.root}/mod/forum/discuss.php?d={d['discussion']}"
        title, text = plain(d.get("name") or d["subject"]), to_text(d["message"])[:6000] if started else ""
        if started:
            self._look_for_date(title + "\n" + text, d["created"], f"post:{d['discussion']}", f"forum:{forum['id']}",
                                forum["course"], url, "a post")
        written = max(d["created"], d.get("modified") or 0) if started else 0
        return {"id": f"post:{d['discussion']}", "src": f"forum:{forum['id']}", "kind": "post", "course": forum["course"],
                "title": title, "text": text, "about": about(title, text), "author": plain(d.get("userfullname")) if started else "",
                "time": max(written, d["timemodified"]) if answered else written,
                "reply_by": plain(d.get("usermodifiedfullname")) if answered else "",
                "files": [{"name": a["filename"], "url": a["fileurl"]} for a in d.get("attachments") or []] if started else [],
                "url": url}

    # ------------------------------------------------------------ notes

    def _notes(self, ids):
        def one(cid):
            return self._try(f"contents:{cid}", f"Notes in {self._code(cid)}", lambda: self._course_notes(cid)) or []
        return [n for batch in self.pool.map(one, ids) for n in batch]

    def _course_notes(self, cid):
        src, home, notes, videos = f"contents:{cid}", f"{self.api.root}/course/view.php?id={cid}", [], []
        sections = self.api.call("core_course_get_contents", courseid=cid)
        # A subsection belongs to the week it sits in.
        inside = {m.get("instance"): plain(s.get("name")) for s in sections for m in s.get("modules", []) if m["modname"] == "subsection"}
        for section in sections:
            if section.get("uservisible") is False:
                continue
            name = plain(section.get("name"))
            parent = inside.get(section.get("itemid")) if section.get("component") == "mod_subsection" else None
            week = self._week(name) or self._week(parent or "")

            def note(item_id, title, kind, url, time=0, files=(), link=None, text="", type=None, into=notes):
                into.append({"id": item_id, "src": src, "course": cid, "title": title, "section": parent or name, "kind": kind, "time": time, "week": week,
                              "files": list(files), "external": link if link and link.startswith("http") else None, "url": url,
                              "type": type or note_type(title, kind in ("url", "video", "picture")), "text": text[:3000]})

            def keep_videos(item_id, media, title, url, text=""):
                if len(re.sub(r"https?://\S+", "", text).strip()) < 15:
                    text = ""  # only the video's address again
                for m in media:
                    m["title"] = "" if "video player" in m["title"].lower() else m["title"]
                for n, m in enumerate(m for m in media if m["kind"] == "video"):
                    own = "/pluginfile.php/" in m["url"]
                    label = title or dates.tidy(m["above"]).rstrip(":") or m["title"]
                    note(f"{item_id}:{n}" if n else item_id, label or f"Video from {parent or name}", "video", url,
                         link=None if own else m["url"], text=text, type="media", into=videos,
                         files=[{"name": "Watch", "url": self._file(m["url"]), "size": 0}] if own else [])

            text, media = read(section.get("summary"))
            url = f"{self.api.root}/course/section.php?id={section['id']}"
            keep_videos(f"video:section:{section['id']}", media, "", url)
            labels = {m["above"] for m in media if m["kind"] == "video"} | {m["url"] for m in media}
            said = "\n".join(line for line in text.split("\n") if line.strip() not in labels).strip()
            if len(said) > 15 or any(m["kind"] == "picture" for m in media):
                self._notice(f"section:{section['id']}", src, cid, headline(name, said), said, media, parent or name, url, week=week)

            for m in section.get("modules", []):
                if m.get("uservisible") is False:
                    continue
                kind, title, item_id = m["modname"], plain(m["name"]), f"note:{m['id']}"
                contents, url = m.get("contents") or [], m.get("url") or home
                times = max([t for c in contents for t in (c.get("timemodified"), c.get("timecreated")) if t], default=0)
                text, media = read(m.get("description"))
                link = next((c.get("fileurl") for c in contents if c.get("type") == "url"), None)
                if kind == "attendance":
                    self.registers[m.get("instance")] = {"id": m["id"], "course": cid, "title": title,
                                                         "url": m.get("url") or f"{self.api.root}/mod/attendance/view.php?id={m['id']}"}
                elif kind == "label":
                    title = "" if title.lower() in ("text and media area", "label") or title.endswith("...") and text else title
                    if any(x["kind"] == "video" for x in media):
                        keep_videos(item_id, media, title or next((x["title"] for x in media if x["title"] and "video player" not in x["title"].lower()), ""), url, text)
                    elif len(text) > 15:
                        self._notice(item_id, src, cid, title or headline("General", text), text, media, parent or name, url, week=week)
                    elif media:
                        note(item_id, title or f"Picture from {parent or name}", "picture", url, type="media",
                             files=[{"name": x["title"] or "Picture", "url": self._file(x["url"]), "size": 0} for x in media])
                elif len(text) > 15 and (kind in TEXT_MODULES or kind == "url" and MEETING.search(link or "")):
                    self._notice(item_id, src, cid, title, text, media, parent or name, url, time=times, week=week)
                elif kind in NOTE_MODULES:
                    self._look_for_date(title + "\n" + text, times, f"module:{m['id']}", src, cid, url, "a note")
                    files = [{"name": c["filename"], "url": c["fileurl"], "size": c.get("filesize") or 0,
                              "changed": c.get("timemodified") or 0} for c in contents
                             if c.get("type") == "file" and c.get("fileurl") and not c.get("isexternalfile")]
                    # Pages and books are meant to be read on eLearn.
                    note(item_id, title, kind, url, times, files if kind in ("resource", "folder") else [], link, text)
        listed = {video_key(n["external"]) for n in notes if n["kind"] == "url" and n["external"]}
        for video in videos:  # a video that is also in the course as a link is listed once
            key = video_key(video["external"] or video["files"][0]["url"])
            if key not in listed:
                listed.add(key)
                notes.append(video)
        return notes

    # ------------------------------------------------------------ submissions

    def _assignments(self, ids):
        reply = self._try("assign", "Assignments", lambda: self.api.call("mod_assign_get_assignments", courseids=ids))
        if reply is None:
            return []
        old = {w["id"]: w for w in self.prev.get("work", [])}

        def one(pair):
            cid, a = pair
            item = {"id": f"assign:{a['id']}", "src": "assign", "type": "assignment", "course": cid,
                    "title": plain(a["name"]), "opens": a.get("allowsubmissionsfromdate") or 0,
                    "due": a.get("duedate") or 0, "cutoff": a.get("cutoffdate") or 0,
                    "extension": 0, "status": "unknown", "graded": False, "grade": "", "submitted_at": 0,
                    "url": f"{self.api.root}/mod/assign/view.php?id={a['cmid']}"}
            papers = [*(a.get("introattachments") or []), *(a.get("introfiles") or [])]
            if papers:
                self.briefs.append({**item, "files": [{"name": p["filename"], "url": p["fileurl"], "changed": p.get("timemodified") or 0} for p in papers]})
            self._look_for_date(to_text(a.get("intro")), self.now, item["id"], "assign", cid, item["url"], "an assignment")
            if a.get("nosubmissions"):
                item["status"] = "offline"
            got = self._try(f"status:{a['id']}", f"Submission status of {item['title']}",
                            lambda: self._status(a["id"]))
            if got:
                if item["status"] == "offline":
                    got.pop("status")
                item.update(got)
            elif item["id"] in old:
                item.update({k: old[item["id"]][k] for k in ("status", "graded", "grade", "submitted_at", "extension")})
            item["due"] = max(item["due"], item["extension"])
            item["cutoff"] = max(item["cutoff"], item["extension"]) if item["cutoff"] else 0
            return item
        pairs = [(c["id"], a) for c in reply["courses"] for a in c["assignments"]]
        return list(self.pool.map(one, pairs))

    def _status(self, assign_id):
        r = self.api.call("mod_assign_get_submission_status", assignid=assign_id)
        last = r.get("lastattempt") or {}
        sub = last.get("teamsubmission") or last.get("submission") or {}
        status = {"submitted": "submitted", "draft": "draft"}.get(sub.get("status"), "todo")
        feedback = r.get("feedback") or {}
        return {"status": status, "submitted_at": sub.get("timemodified", 0) if status == "submitted" else 0,
                "graded": bool(last.get("graded")), "grade": plain(feedback.get("gradefordisplay")),
                "extension": last.get("extensionduedate") or 0}

    def _quizzes(self, ids):
        reply = self._try("quiz", "Quizzes", lambda: self.api.call("mod_quiz_get_quizzes_by_courses", courseids=ids))
        if reply is None:
            return []
        old = {w["id"]: w for w in self.prev.get("work", [])}
        # Renamed in Moodle 5.0.
        fn = next((f for f in ("mod_quiz_get_user_quiz_attempts", "mod_quiz_get_user_attempts") if f in self.functions),
                  "mod_quiz_get_user_attempts")

        def one(q):
            item = {"id": f"quiz:{q['id']}", "src": "quiz", "type": kind_from_words(plain(q["name"]), "quiz"),
                    "course": q["course"], "title": plain(q["name"]), "opens": q.get("timeopen") or 0,
                    "due": q.get("timeclose") or 0, "cutoff": q.get("timeclose") or 0,
                    "minutes": (q.get("timelimit") or 0) // 60, "status": "unknown", "graded": False, "grade": "",
                    "submitted_at": 0, "url": f"{self.api.root}/mod/quiz/view.php?id={q['coursemodule']}"}
            if item["type"] == "class":
                item["type"] = "quiz"

            def attempts():
                got = self.api.call(fn, quizid=q["id"], status="all")["attempts"]
                done = [a for a in got if a["state"] in ("finished", "submitted")]
                if done:
                    return {"status": "submitted", "submitted_at": max(a.get("timefinish") or 0 for a in done)}
                return {"status": "draft" if any(a["state"] in ("inprogress", "overdue") for a in got) else "todo"}
            got = self._try(f"attempts:{q['id']}", f"Attempts at {item['title']}", attempts)
            if got:
                item.update(got)
            elif item["id"] in old:
                item.update({k: old[item["id"]][k] for k in ("status", "submitted_at")})
            return item
        return list(self.pool.map(one, reply["quizzes"]))

    # ------------------------------------------------------------ calendar

    def _attendance(self):
        """Every attendance session, plus attendance pages that have no session yet."""
        rows = [{"id": s["id"].replace("event:", "attendance:"), "src": "calendar", "course": s["course"], "title": s["title"],
                 "start": s["start"], "end": s["end"], "url": s["url"]} for s in self.sessions]
        used = {s["register"] for s in self.sessions}
        # Without the calendar, only pages already known to have no session can be listed as such.
        before = {r["id"] for r in self.prev.get("attendance", [])}
        rows += [{"id": f"register:{r['id']}", "src": f"contents:{r['course']}", "course": r["course"], "title": r["title"],
                  "start": 0, "end": 0, "url": r["url"]} for n, r in self.registers.items()
                 if n not in used and ("calendar" not in self.failed or f"register:{r['id']}" in before)]
        return sorted(rows, key=lambda r: r["start"], reverse=True)

    def _calendar(self, ids):
        def fetch():
            events = {"courseids": ids}
            # Events set for one lab or tutorial group only come back when that group is asked for.
            groups = self._try("groups", "Group events", lambda: [
                g["id"] for g in self.api.call("core_group_get_course_user_groups", courseid=0,
                                               userid=self.user_id)["groups"]])
            if groups:
                events["groupids"] = groups
            return self.api.call("core_calendar_get_calendar_events", events=events,
                                 options={"userevents": True, "siteevents": True, "ignorehidden": True,
                                          "timestart": self.now - 200 * DAY, "timeend": self.now + 240 * DAY})["events"]
        out = []
        for e in self._try("calendar", "Calendar", fetch) or []:
            module, etype = e.get("modulename") or "", e.get("eventtype") or ""
            # Assignments and quizzes are already covered in more detail above.
            if module in ("assign", "quiz") or etype == "gradingdue":
                continue
            title = plain(e["name"])
            if module in CLASS_MODULES:
                kind = "class"
            elif module:
                kind = "deadline"
            else:
                kind = kind_from_words(title, "event")
            text = to_text(e.get("description"))
            link = MEETING.search(text)
            cid = e.get("courseid")
            event = {"id": f"event:{e['id']}", "src": "calendar", "type": kind, "title": title,
                        "course": cid if cid in self.courses else None, "start": e["timestart"],
                        "end": e["timestart"] + (e.get("timeduration") or 0), "text": text[:1500],
                        "join": link.group(0) if link else None,
                        "url": f"{self.api.root}/calendar/view.php?view=day&time={e['timestart']}"}
            if module == "attendance":
                register = self.registers.get(e.get("instance"))
                if register:
                    event["url"] = register["url"]  # the page where attendance is signed
                self.sessions.append({**event, "register": e.get("instance")})
            if event["end"] >= self.now - 14 * DAY:
                out.append(event)
        return out
