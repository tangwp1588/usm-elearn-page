"""Turns Moodle API replies into the lists the dashboard shows."""
import html
import logging
import re
import time
from concurrent.futures import ThreadPoolExecutor
from html.parser import HTMLParser

from . import dates
from .portal import ApiError, PortalOffline, TokenExpired

log = logging.getLogger("tracker")

DAY = 86400
NOTE_MODULES = {"resource", "folder", "url", "page", "book"}
CLASS_MODULES = {"bigbluebuttonbn", "zoom", "googlemeet", "webexactivity", "msteams", "jitsi", "teams", "attendance"}
TEST_WORDS = re.compile(r"\b(tests?|exams?|examination|mid[- ]?terms?|ujian|peperiksaan)\b", re.I)
QUIZ_WORDS = re.compile(r"\b(quiz(zes)?|kuiz)\b", re.I)
CLASS_WORDS = re.compile(r"\b(online class|class|lecture|tutorial|kelas|kuliah|webex|zoom|google meet|(ms|microsoft) teams)\b", re.I)
NOT_ON = re.compile(r"\b(no (online )?(class|lecture|tutorial|test|quiz)|cancel(l?ed)?|break|holiday|cuti|batal|tiada)\b", re.I)


class _Text(HTMLParser):
    BLOCK = {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.out, self.skip, self.href, self.label = [], 0, None, ""

    def handle_starttag(self, tag, attrs):
        if tag in ("script", "style"):
            self.skip += 1
        elif tag == "a":
            self.href, self.label = dict(attrs).get("href"), ""
        elif tag == "li":
            self.out.append("\n• ")
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_endtag(self, tag):
        if tag in ("script", "style"):
            self.skip = max(0, self.skip - 1)
        elif tag == "a":
            # Keep a link's address when its label hides it ("click here").
            if self.href and self.href.startswith("http") and self.href.strip() != self.label.strip():
                self.out.append(f" ({self.href.strip()})")
            self.href = None
        elif tag in self.BLOCK:
            self.out.append("\n")

    def handle_data(self, data):
        if not self.skip:
            self.out.append(data)
            self.label += data


def to_text(markup):
    p = _Text()
    p.feed(markup or "")
    p.close()
    text = re.sub(r"[ \t\r\xa0]+", " ", "".join(p.out))
    text = re.sub(r"\n\s*\n\s*", "\n\n", re.sub(r" ?\n ?", "\n", text))
    return re.sub(r"\n+• ", "\n• ", text).strip()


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


class Syncer:
    """One refresh. A part that fails keeps its previous data and is reported, not dropped."""

    def __init__(self, api, previous, now=None):
        self.api, self.prev, self.now = api, previous or {}, int(now or time.time())
        self.failed, self.problems, self.found = set(), [], []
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
                out["posts"] = self._keep_old("posts", self._posts(ids))
                out["notes"] = self._keep_old("notes", self._notes(ids))
                out["work"] = self._keep_old("work", self._assignments(ids) + self._quizzes(ids))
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
            if item["id"] not in known:
                baseline = first_ever or item["course"] not in old_courses
                known[item["id"]] = 0 if baseline else self.now
            item["found"] = known[item["id"]]
            item["time"] = max(item["time"], item["found"])
        for key in ("posts", "notes"):
            out[key].sort(key=lambda i: i["time"], reverse=True)
        out["first_seen"] = known

    # ------------------------------------------------------------ posts

    def _posts(self, ids):
        forums = self._try("forums", "Posts", lambda: self.api.call("mod_forum_get_forums_by_courses", courseids=ids))
        if forums is None:
            self.failed |= {i["src"] for i in self.prev.get("posts", [])}
            return []
        staff = self._lecturers(ids)

        def one(f):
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
                 "title": plain(forum["name"]), "text": intro[:6000], "topics": forum.get("numdiscussions") or len(discussions),
                 "time": max([forum.get("timemodified") or 0] + [p["time"] for p in posts]), "posts": posts[:5],
                 "files": [], "url": f"{self.api.root}/mod/forum/view.php?id={forum['cmid']}"}]

    # ------------------------------------------------------------ dates typed into titles and posts

    def _look_for_date(self, text, written, item_id, src, course, url, where):
        """A test, quiz or class that a lecturer only wrote about, rather than adding it to eLearn's calendar."""
        for n, line in enumerate(text.split("\n")):
            kind = kind_from_words(line, None)
            when = kind and dates.find(line, written or self.now)
            if when and when[1] >= self.now - 14 * DAY:
                self.found.append({"id": f"found:{item_id}:{n}", "src": src, "type": kind, "title": line.strip()[:140],
                                   "course": course, "start": when[0], "end": when[1], "all_day": not when[2],
                                   "text": "", "join": None, "url": url, "found": where})

    def _with_found(self, events, work):
        """Add what was found, unless eLearn already lists the same kind of thing for that course and day."""
        def key(course, kind, start):
            return course, kind, (start + 8 * 3600) // DAY
        listed = {key(e["course"], e["type"], e["start"]) for e in events}
        listed |= {key(w["course"], w["type"], t) for w in work for t in (w["opens"], w["due"]) if t}
        for f in sorted(self.found, key=lambda f: (f["all_day"], f["id"])):
            k = key(f["course"], f["type"], f["start"])
            if k not in listed:
                listed.add(k)
                events.append(f)
        return events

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
                "title": title, "text": text, "author": plain(d.get("userfullname")) if started else "",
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
        notes = []
        for section in self.api.call("core_course_get_contents", courseid=cid):
            for m in section.get("modules", []):
                if m.get("uservisible") is False:
                    continue
                contents = m.get("contents") or []
                times = [t for c in contents for t in (c.get("timemodified"), c.get("timecreated")) if t]
                if m["modname"] in NOTE_MODULES or m["modname"] == "label":
                    label = m["modname"] == "label"
                    self._look_for_date(to_text(m.get("description")) if label else plain(m["name"]), max(times, default=0),
                                        f"module:{m['id']}", f"contents:{cid}", cid,
                                        m.get("url") or f"{self.api.root}/course/view.php?id={cid}",
                                        "the course page" if label else "a note title")
                if m["modname"] == "attendance":
                    self.registers[m.get("instance")] = {"id": m["id"], "course": cid, "title": plain(m["name"]),
                                                         "url": m.get("url") or f"{self.api.root}/mod/attendance/view.php?id={m['id']}"}
                if m["modname"] not in NOTE_MODULES:
                    continue
                files = [{"name": c["filename"], "url": c["fileurl"], "size": c.get("filesize") or 0}
                         for c in contents if c.get("type") == "file" and c.get("fileurl")
                         and not c.get("isexternalfile")]
                if m["modname"] not in ("resource", "folder"):
                    files = []  # pages and books are meant to be read on eLearn
                link = next((c.get("fileurl") for c in contents if c.get("type") == "url"), None)
                notes.append({"id": f"note:{m['id']}", "src": f"contents:{cid}", "course": cid,
                              "title": plain(m["name"]), "section": plain(section.get("name")), "kind": m["modname"],
                              "time": max(times, default=0), "files": files,
                              "external": link if link and link.startswith("http") else None,
                              "url": m.get("url") or f"{self.api.root}/course/view.php?id={cid}"})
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
            link = re.search(r"https?://[^\s<>()]*(?:webex|zoom|meet\.google|teams\.microsoft|teams\.live)[^\s<>()]*", text)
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
