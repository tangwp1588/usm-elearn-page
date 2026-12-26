"""A stand-in for login.usm.my and eLearn, at the network layer, so the real code runs unchanged."""
import base64
import hashlib
import io
import json
import time
import zipfile
from urllib.parse import parse_qs, parse_qsl, urlsplit

import requests

EMAIL, PASSWORD = "student@student.usm.my", "right & <pass>"
H, D = 3600, 86400


class Fake:
    def __init__(self, now=None):
        self.now = int(now or time.time())
        self.year, self.offline, self.broken = "2627", False, set()
        self.token, self.logins, self.bad_logins, self.sent_password_to = "tok1", 0, 0, set()
        self.extra_step, self.calls, self.late_note = False, [], False
        self.relay = "form"
        self.plan, self.file_hosts = False, []
        self.typed, self.label, self.course_page = "Tutorial 9", "", False

    @property
    def plan_day(self):
        return time.strftime("%d/%m/%Y", time.gmtime(self.now + 6 * D + 8 * H))

    @property
    def root(self):
        return f"https://elearning.usm.my/sidang{self.year}"

    def install(self, monkeypatch=None):
        fake = self

        def send(adapter, request, **kw):
            return fake.respond(request)
        if monkeypatch:
            monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
        else:
            requests.adapters.HTTPAdapter.send = send

    def respond(self, req):
        if self.offline:
            raise requests.ConnectionError("offline")
        url = urlsplit(req.url)
        body = req.body.decode() if isinstance(req.body, bytes) else req.body or ""
        form = dict(parse_qsl(body, keep_blank_values=True))
        if "Password" in form:
            self.sent_password_to.add(url.hostname)
        status, headers, content = self.route(req, url, form)
        r = requests.Response()
        r.status_code, r.url, r.request = status, req.url, req
        r.headers.update({"Content-Type": "text/html; charset=utf-8", **headers})
        r.encoding = "utf-8"
        r.raw = io.BytesIO(content if isinstance(content, bytes) else content.encode())
        r.raw.read1 = r.raw.read
        cookie = headers.get("Set-Cookie")
        if cookie:
            from http.client import HTTPMessage
            msg = HTTPMessage()
            msg["Set-Cookie"] = cookie
            r.raw._original_response = type("R", (), {"msg": msg})()
        if hasattr(r.raw, "read"):
            inner = r.raw
            r.raw = type("Raw", (), {"read": lambda s, n=-1, decode_content=False: inner.read(n), "close": lambda s: None,
                                     "release_conn": lambda s: None,
                                     "_original_response": getattr(inner, "_original_response", None)})()
        # requests' own Session reads cookies from the raw response
        if cookie:
            requests.cookies.extract_cookies_to_jar(r.cookies, req, r.raw)
        return r

    def route(self, req, url, form):
        cookies = req.headers.get("Cookie", "")
        base = urlsplit(self.root).path
        if url.hostname == "login.usm.my":
            action = "/adfs/ls/?wa=wsignin1.0&client-request-id=1"
            page = ('<form id="loginForm" method="post" action="%s"><span id="errorText">%s</span>'
                    '<input name="UserName" type="email" value=""><input name="Password" type="password">'
                    '<input type="checkbox" name="Kmsi" value="true">'
                    '<input type="hidden" name="AuthMethod" value="FormsAuthentication"></form>'
                    '<form id="options" action="https://login.usm.my:443/adfs/ls/"><input type="hidden" name="AuthMethod"></form>')
            if req.method == "GET":
                return 200, {}, page % (action, "")
            assert form["AuthMethod"] == "FormsAuthentication" and "Kmsi" not in form
            if (form["UserName"], form["Password"]) != (EMAIL, PASSWORD):
                self.bad_logins += 1
                return 200, {}, page % (action, "Incorrect user ID or password. Type the correct user ID and password, and try again.")
            if self.extra_step:
                return 200, {}, '<form id="otp"><input name="Code" type="text"></form>'
            self.logins += 1
            return 200, {}, ('<html><body><form method="POST" name="hiddenform" action="https://elearning.usm.my:443/">'
                             '<input type="hidden" name="wa" value="wsignin1.0" /><input type="hidden" name="wresult" '
                             'value="&lt;t:Signed&gt;ticket&lt;/t:Signed&gt;" /><input type="hidden" name="wctx" value="x" />'
                             '</form><script>window.setTimeout("document.forms[0].submit()", 0);</script></body></html>')
        if url.path == "/" and req.method == "POST":
            assert form["wresult"] == "<t:Signed>ticket</t:Signed>"
            to = base + "/auth/usm/index.php"
            if self.relay == "form":
                return 200, {}, (f'<form action="{to}" method="post"><input type="hidden" name="key" value="k"></form>'
                                 '<script>document.forms[0].submit()</script>')
            if self.relay == "js":
                return 200, {}, f'<script>window.location.href = "{to}?key=k";</script>'
            return 302, {"Location": to + "?key=k"}, ""
        if url.path == "/":
            return 303, {"Location": self.root + "/"}, ""
        if url.path == base + "/auth/usm/index.php":
            assert "k" in (form.get("key"), dict(parse_qsl(url.query)).get("key"))
            return 303, {"Location": self.root + "/my/", "Set-Cookie": "MoodleSession=good; path=/; secure"}, ""
        if url.path == base + "/my/":
            # A full Moodle page with a hidden form that must never be auto-submitted.
            return 200, {}, '<form id="logout" action="/logout"><input type="hidden" name="sesskey" value="1"></form>' \
                            '<script>x.submit()</script>' + " " * 20000
        if url.path == base + "/login/index.php":
            return 200, {}, ('<a href="https://login.usm.my/adfs/ls/?wa=wsignin1.0&amp;wtrealm=urn">x</a>'
                             '<form id="guestlogin"><input type="hidden" name="username" value="guest"></form>')
        if url.path == base + "/admin/tool/mobile/launch.php":
            if "MoodleSession=good" not in cookies:
                return 303, {"Location": self.root + "/login/index.php"}, ""
            q = dict(parse_qsl(url.query))
            site = hashlib.md5((self.root + q["passport"]).encode()).hexdigest()
            packed = base64.b64encode(f"{site}:::{self.token}:::private1".encode()).decode()
            return 302, {"Location": f"moodlemobile://token={packed}"}, ""
        if url.path.startswith(base + "/tokenpluginfile.php/filekey1/"):
            self.file_hosts.append(url.hostname)
            if self.plan and self.plan != "gone" and url.path.endswith("plan.docx"):
                out = io.BytesIO()
                with zipfile.ZipFile(out, "w") as z:
                    day = time.strftime("%d.%m.%Y", time.gmtime(self.now + 9 * D))
                    row = "".join(f"<w:tc><w:p><w:t>{c}</w:t></w:p></w:tc>" for c in ("9", day, "Test 3 (20%)"))
                    z.writestr("word/document.xml", "<w:p><w:t>" + "course plan words " * 40 + f"</w:t></w:p><w:tbl><w:tr>{row}</w:tr></w:tbl>")
                return 200, {}, out.getvalue()
            if self.plan and url.path.endswith("timeline.jpg"):
                return 200, {}, b"picture"
            return 404, {}, "no"
        if url.path == base + "/webservice/rest/server.php":
            return 200, {"Content-Type": "application/json"}, json.dumps(self.api(form, req))
        return 404, {}, "no"

    def api(self, form, req):
        fn = form["wsfunction"]
        self.calls.append(fn)
        if form["wstoken"] != self.token:
            return {"exception": "e", "errorcode": "invalidtoken", "message": "Invalid token"}
        if fn in self.broken or f"{fn}:{form.get('courseid', '')}" in self.broken:
            return {"exception": "e", "errorcode": "nopermissions", "message": "No"}
        return getattr(self, fn)(form)

    # ---- data

    def core_webservice_get_site_info(self, f):
        return {"userid": 7, "fullname": "Sample Student", "userprivateaccesskey": "filekey1", "functions": [{"name": "mod_quiz_get_user_attempts"}]}

    def core_enrol_get_users_courses(self, f):
        assert f["userid"] == "7"
        return [{"id": 11, "shortname": "EEE350", "fullname": "Control Systems", "displayname": "Control Systems"},
                {"id": 12, "shortname": "EEE332", "fullname": "Signals &amp; Communication", "displayname": "Signals &amp; Communication"},
                {"id": 13, "shortname": "EEE320", "fullname": "Microprocessor II", "displayname": "Microprocessor II"}]

    def mod_forum_get_forums_by_courses(self, f):
        assert f["courseids[0]"] == "11"
        return [{"id": 21, "course": 11, "cmid": 121, "name": "Announcements", "type": "news",
                 "intro": "<p>General news and announcements</p><p>Join our Telegram group: https://t.me/x</p>" if self.course_page else "News", "timemodified": 1},
                {"id": 22, "course": 12, "cmid": 122, "name": "Discussion: sampling", "type": "general", "numdiscussions": 3,
                 "intro": "<p>Post one example.</p>", "timemodified": self.now - 10 * D},
                {"id": 23, "course": 13, "cmid": 123, "name": "Empty forum", "type": "general", "numdiscussions": 0, "intro": "", "timemodified": 5}]

    def core_course_get_courses_by_field(self, f):
        assert f["field"] == "ids" and f["value"] == "11,12,13"
        return {"courses": [{"id": 11, "contacts": [{"id": 501, "fullname": "Dr Aminah"}]}, {"id": 12, "contacts": []}, {"id": 13}]}

    def core_enrol_get_enrolled_users(self, f):
        assert f["options[0][value]"] == "id,roles"
        return [{"id": 502, "roles": [{"shortname": "editingteacher"}]}, {"id": 7, "roles": [{"shortname": "student"}]}] if f["courseid"] == "12" else []

    def mod_forum_get_forum_discussions(self, f):
        n = self.now
        if f["forumid"] == "21":
            return {"discussions": [
                {"id": 1, "discussion": 31, "name": "Test 1 venue &amp; seating", "subject": "x", "created": n - 5 * H, "timemodified": n - 5 * H,
                 "message": '<p>Test 1 is in <b>DK1</b>.</p><script>alert(1)</script><p>Map <a href="https://example.org/map">here</a></p>'
                            '<ul><li>Bring ID</li><li>No phones</li></ul>', "userfullname": "Dr Aminah", "usermodifiedfullname": "Dr Aminah", "numreplies": 0,
                 "attachments": [{"filename": "seating plan.pdf", "fileurl": self.root + "/webservice/pluginfile.php/5/mod_forum/a/seating.pdf"}]},
                {"id": 2, "discussion": 32, "name": "Lab groups for week 8", "subject": "x", "created": n - 6 * D, "timemodified": n - 6 * D,
                 "message": "<p>See the list on the lab door.</p>", "userfullname": "Dr Aminah", "usermodifiedfullname": "Dr Aminah", "numreplies": 0}]}
        if f["forumid"] == "23":
            return {"discussions": []}
        return {"discussions": [{"id": 4, "discussion": 34, "name": "My example", "subject": "x", "userid": 8, "usermodified": 9, "created": n - H,
                                 "timemodified": n - H, "message": "student text", "userfullname": "Wei Jie", "usermodifiedfullname": "Siti", "numreplies": 1},
                                {"id": 5, "discussion": 35, "name": "Marking scheme", "subject": "x", "userid": 502, "usermodified": 8, "created": n - 3 * D,
                                 "timemodified": n - H, "message": "<p>Out of 10.</p>", "userfullname": "Dr Kumar", "usermodifiedfullname": "Wei Jie", "numreplies": 1},
                                {"id": 3, "discussion": 33, "userid": 8, "usermodified": 502, "name": "<img src=x onerror=alert(1)> Question 4", "subject": "x", "created": n - 9 * D,
                                 "timemodified": n - D, "message": "<p>How do we start?</p>", "userfullname": "Wei Jie",
                                 "usermodifiedfullname": "Dr Kumar", "numreplies": 2}]}

    def core_course_get_contents(self, f):
        n, cid = self.now, int(f["courseid"])
        def file(name, t):
            return {"type": "file", "filename": name, "fileurl": f"{self.root}/webservice/pluginfile.php/{cid}/mod/c/{name}?forcedownload=1",
                    "filesize": 1000, "timecreated": t, "timemodified": t}
        mods = {11: [{"id": 41, "modname": "resource", "name": "Lecture 7: Root locus", "contents": [file("L7.pdf", n - D)]},
                     {"id": 42, "modname": "folder", "name": "Tutorial 3", "contents": [file("T3.pdf", n - 4 * D), file("T3 answers.docx", n - 3 * D)]},
                     {"id": 50, "modname": "page", "name": self.typed, "contents": []},
                     {"id": 51, "modname": "label", "name": "x", "description": self.label},
                     {"id": 61, "modname": "attendance", "instance": 71, "name": "Attendance lectures"},
                     {"id": 62, "modname": "attendance", "instance": 72, "name": "Attendance lab"},
                     {"id": 43, "modname": "forum", "name": "Announcements"}, {"id": 44, "modname": "resource", "name": "Hidden", "uservisible": False}],
                12: [{"id": 45, "modname": "url", "name": "Recorded lecture", "contents": [
                    {"type": "url", "filename": "x", "fileurl": "https://example.org/v", "timecreated": None, "timemodified": n - 2 * D}]},
                     {"id": 46, "modname": "page", "name": "Fourier table", "contents": [file("index.html", n - 20 * D)]}],
                13: [{"id": 47, "modname": "resource", "name": "8051 datasheet", "contents": [file("8051.pdf", n - 30 * D)]}]}[cid]
        if self.late_note and cid == 13:
            mods.append({"id": 48, "modname": "resource", "name": "Old file added today", "contents": [file("old.pdf", n - 400 * D)]})
        summary = ""
        if self.plan and cid == 13:
            mods.append({"id": 49, "modname": "resource", "name": "Course plan", "contents": [file("plan.docx", n - 9 * D)]})
        if self.course_page and cid == 11:
            day = time.gmtime(n + 4 * D + 8 * H)
            summary = (f"<p>Attention!!!</p><p>Retake for Quiz 1</p><p>Date: {time.strftime('%d %B %Y', day)}</p><p>Time: 10:00 - 11:00 AM</p><p>Venue: Seminar Room</p>"
                       + ("<p>Bring a calculator</p>" if self.course_page == "changed" else "")
                       + '<p>Part 1 video</p><video><a href="https://youtu.be/B6OFy3taIl4">B6OFy3taIl4</a></video>'
                       + (f'<img src="{self.root}/webservice/pluginfile.php/9/course/section/9/timeline.jpg" alt="plan">' if self.plan else ""))
            mods += [{"id": 70, "modname": "page", "name": "Online class today", "description": "<p>Dear students,</p><p>Join https://meet.google.com/abc-defg-hij at 11am</p>",
                      "contents": [file("index.html", n - 3 * D)]},
                     {"id": 71, "modname": "lesson", "name": "Group formation", "description": "<p>Please register your group members this week.</p>"},
                     {"id": 72, "modname": "label", "name": "Lecture 2 recording", "description":
                      f'<p>Tuesday, 2000 to 2200 (online)</p><video><source src="{self.root}/pluginfile.php/9/mod_label/intro/L2.mp4"></video>'}]
        for m in mods:
            m.setdefault("url", f"{self.root}/mod/{m['modname']}/view.php?id={m['id']}")
        return [{"id": 900 if cid == 11 else cid, "name": "Week 7" if not summary else "21 December - 27 December", "summary": summary, "modules": mods},
                {"id": 1000 + cid, "name": "28 December - 3 January", "summary": "", "modules": []}]

    def mod_assign_get_assignments(self, f):
        n = self.now
        def a(i, name, due, cut=0, **k):
            return {"id": i, "cmid": 100 + i, "name": name, "duedate": due, "cutoffdate": cut, "allowsubmissionsfromdate": 0, "nosubmissions": 0, **k}
        return {"courses": [{"id": 11, "assignments": [a(1, "Assignment 2: PID tuning", n + 20 * H), a(2, "Assignment 1", n - 15 * D)]},
                            {"id": 12, "assignments": [a(3, "Lab report 3", n - 2 * D), a(4, "Lab report 2", n - 20 * D, n - 18 * D)]},
                            {"id": 13, "assignments": [a(5, "Mini project proposal", n + 6 * D), a(6, "Group poster", 0)]}], "warnings": []}

    def mod_assign_get_submission_status(self, f):
        i, n = int(f["assignid"]), self.now
        base = {"graded": False, "extensionduedate": 0, "submission": {"status": "new", "timemodified": n}}
        if i == 2:
            return {"lastattempt": {**base, "graded": True, "submission": {"status": "submitted", "timemodified": n - 16 * D}},
                    "feedback": {"gradefordisplay": "85.00&nbsp;/&nbsp;100.00"}}
        if i == 5:
            return {"lastattempt": {**base, "submission": {"status": "draft", "timemodified": n - D}, "extensionduedate": n + 8 * D}}
        if i == 6:
            return {"lastattempt": {**base, "teamsubmission": {"status": "submitted", "timemodified": n - D}}}
        return {"lastattempt": base}

    def mod_quiz_get_quizzes_by_courses(self, f):
        n = self.now
        return {"quizzes": [
            {"id": 1, "course": 12, "coursemodule": 201, "name": "Quiz 2: Sampling", "timeopen": n + 3 * D, "timeclose": n + 3 * D + H, "timelimit": 1800},
            {"id": 2, "course": 11, "coursemodule": 202, "name": "Quiz 1", "timeopen": n - 9 * D, "timeclose": n - 8 * D, "timelimit": 0},
            {"id": 3, "course": 13, "coursemodule": 203, "name": "Online Test 1", "timeopen": n - D, "timeclose": n + 2 * D, "timelimit": 3600}]}

    def mod_quiz_get_user_attempts(self, f):
        assert f["status"] == "all"
        return {"attempts": [{"state": "finished", "timefinish": self.now - 8 * D - H}] if f["quizid"] == "2" else []}

    def core_group_get_course_user_groups(self, f):
        return {"groups": [{"id": 91}]}

    def core_calendar_get_calendar_events(self, f):
        assert f["events[groupids][0]"] == "91" and f["events[courseids][0]"] == "11"
        n = self.now
        def e(i, name, start, length, course, module=None, etype="course", text="", instance=0):
            return {"instance": instance, "id": i, "name": name, "timestart": start, "timeduration": length, "courseid": course, "modulename": module, "eventtype": etype, "description": text}
        return {"events": [e(1, "Assignment 2: PID tuning is due", n + 20 * H, 0, 11, "assign", "due"),
                           e(2, "Online class: Week 8", n + D + 2 * H, 2 * H, 12, None, "course", "<p>Join https://usm.webex.com/meet/abc.</p>"),
                           e(6, "Attendance lectures", n - 30 * D, H, 11, "attendance", "attendance", "", 71),
                           e(7, "Attendance lectures", n - 600, H, 11, "attendance", "attendance", "", 71),
                           e(8, "Attendance lectures", n + 2 * D, H, 11, "attendance", "attendance", "", 71),
                           e(9, "Old talk", n - 30 * D, H, 11),
                           e(3, "Test 1", n + 5 * D, H, 11), e(4, "Peer review closes", n + 9 * D, 0, 13, "workshop", "close"),
                           e(5, "Mid-semester break", n + 11 * D, 0, 1, None, "site")], "warnings": []}
