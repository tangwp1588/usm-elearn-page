import json
from datetime import datetime

import pytest

from fake_usm import D, EMAIL, PASSWORD, Fake
from tracker import dates, files, portal, run
from tracker.sync import MEETING, NOT_ON, about, course_labels, headline, kind_from_words, note_type, read, short_code, to_text


@pytest.fixture
def usm(monkeypatch):
    fake = Fake()
    fake.install(monkeypatch)
    monkeypatch.setenv("USM_EMAIL", EMAIL)
    monkeypatch.setenv("USM_PASSWORD", PASSWORD)
    monkeypatch.setattr(run, "WAITS", (0, 0))
    return fake


def data(folder):
    return json.loads((folder / "elearn.json").read_text("utf-8"))


def status(folder):
    return json.loads((folder / "status.json").read_text("utf-8"))


@pytest.mark.parametrize("relay", ["form", "js", "redirect"])
def test_sign_in(usm, relay):
    usm.relay = relay
    assert portal.sign_in(EMAIL, PASSWORD) == {"root": usm.root, "token": "tok1"}
    assert usm.sent_password_to == {"login.usm.my"}


def test_extra_step_is_explained(usm, tmp_path):
    usm.extra_step = True
    assert run.main(tmp_path) == 1
    assert "extra sign-in step" in status(tmp_path)["error"] and status(tmp_path)["paused"]


def test_sign_in_never_leaves_usm(usm):
    for url in ("https://usm.my.evil.com/", "http://login.usm.my/"):
        with pytest.raises(portal.LoginBlocked):
            portal.SignIn()._send("GET", url)


def test_refresh(usm, tmp_path):
    assert run.main(tmp_path) == 0
    d = data(tmp_path)
    assert status(tmp_path)["error"] == "" and d["problems"] == [] and d["file_key"] == "filekey1"
    work = {w["title"]: w for w in d["work"]}
    assert work["Assignment 1"]["status"] == "submitted" and work["Assignment 1"]["grade"].replace("\xa0", " ") == "85.00 / 100.00"
    assert work["Mini project proposal"]["status"] == "draft" and work["Mini project proposal"]["due"] == usm.now + 8 * D
    assert work["Group poster"]["status"] == "submitted"
    assert work["Quiz 1"]["status"] == "submitted" and work["Online Test 1"]["type"] == "test"
    events = {e["title"]: e for e in d["events"]}
    assert set(events) == {"Attendance lectures", "Online class: Week 8", "Test 1", "Peer review closes", "Mid-semester break"}
    assert events["Online class: Week 8"]["join"].startswith("https://usm.webex.com/meet/abc")
    assert events["Test 1"]["type"] == "test" and events["Mid-semester break"]["type"] == "event"
    assert d["posts"][0]["title"] == "Test 1 venue & seating" and d["notes"][0]["title"] == "Lecture 7: Root locus"


def test_only_lecturers_posts(usm, tmp_path):
    run.main(tmp_path)
    posts = data(tmp_path)["posts"]
    assert [(p["kind"], p["title"]) for p in posts] == [("post", "Test 1 venue & seating"), ("forum", "Discussion: sampling"),
                                                        ("post", "Lab groups for week 8")]
    forum = posts[1]
    assert forum["topics"] == 3 and forum["text"] == "Post one example." and forum["url"].endswith("/mod/forum/view.php?id=122")
    assert [(q["title"], q["reply_by"], q["text"]) for q in forum["posts"]] == [("Question 4", "Dr Kumar", ""), ("Marking scheme", "", "Out of 10.")]
    # A student's reply does not make a lecturer's post look newer, and no student text is kept.
    assert forum["posts"][1]["time"] == usm.now - 3 * D and "student text" not in json.dumps(posts) and "Wei Jie" not in json.dumps(posts)


def test_unknown_lecturers_still_shows_forums(usm, tmp_path):
    usm.broken = {"core_course_get_courses_by_field", "core_enrol_get_enrolled_users"}
    run.main(tmp_path)
    assert [(p["title"], len(p.get("posts", []))) for p in data(tmp_path)["posts"]][-1] == ("Discussion: sampling", 0)


def test_old_file_added_later_is_new(usm, tmp_path):
    run.main(tmp_path)
    usm.late_note = True
    for _ in range(2):
        run.main(tmp_path)
        assert data(tmp_path)["notes"][0]["title"] == "Old file added today"


def test_failed_part_keeps_old_data(usm, tmp_path):
    run.main(tmp_path)
    before = data(tmp_path)
    usm.broken = {"core_course_get_contents:12", "mod_assign_get_submission_status", "mod_forum_get_forums_by_courses",
                  "core_calendar_get_calendar_events", "mod_quiz_get_quizzes_by_courses"}
    run.main(tmp_path)
    after = data(tmp_path)
    for key in ("posts", "notes", "work", "events"):
        assert sorted(after[key], key=lambda i: i["id"]) == sorted(before[key], key=lambda i: i["id"]), key
    assert "Notes in EEE332" in after["problems"]


def test_wrong_password_is_tried_once_then_paused(usm, tmp_path, monkeypatch):
    run.main(tmp_path)
    before = data(tmp_path)
    monkeypatch.setenv("USM_PASSWORD", "old")
    monkeypatch.setattr(run, "last_slot", lambda now: now + 100)  # the next refresh time has come
    assert run.main(tmp_path, scheduled=True) == 1
    assert run.main(tmp_path, scheduled=True) == 0
    assert usm.bad_logins == 1 and data(tmp_path) == before and "Incorrect user ID" in status(tmp_path)["error"]
    monkeypatch.setenv("USM_PASSWORD", PASSWORD)
    assert run.main(tmp_path) == 0 and not status(tmp_path)["paused"]


def test_missing_secrets(usm, tmp_path, monkeypatch):
    monkeypatch.delenv("USM_PASSWORD")
    assert run.main(tmp_path) == 1 and "secrets are not set" in status(tmp_path)["error"] and not usm.calls


def test_new_academic_year(usm, tmp_path):
    run.main(tmp_path)
    usm.year = "2728"
    assert run.main(tmp_path) == 0 and data(tmp_path)["site"].endswith("sidang2728")


def test_offline_keeps_data(usm, tmp_path):
    run.main(tmp_path)
    before = data(tmp_path)
    usm.offline = True
    assert run.main(tmp_path) == 1
    assert data(tmp_path) == before and not status(tmp_path)["paused"]


def test_no_login_or_session_in_saved_files(usm, tmp_path):
    run.main(tmp_path)
    everything = "".join(p.read_text("utf-8") for p in tmp_path.iterdir())
    for secret in (EMAIL, PASSWORD, "tok1", "private1"):
        assert secret not in everything


def test_to_text():
    assert to_text("<p>Bring:</p><ul><li>ID</li><li>Pen</li></ul>") == "Bring:\n• ID\n• Pen"
    assert to_text('<p>Hi<br>there</p><style>x{}</style><a href="https://a.my/x">here</a>') == "Hi\nthere\nhere (https://a.my/x)"


@pytest.mark.parametrize("title, kind", [("Class test 2", "test"), ("No class this Friday", "event"), ("Kuiz 3", "quiz"),
                                         ("Final report submission", "event"), ("Zoom lecture", "class"), ("Test cancelled", "event")])
def test_kinds(title, kind):
    assert kind_from_words(title, "event") == kind


WRITTEN = int(datetime(2026, 12, 24, tzinfo=dates.MALAYSIA).timestamp())


@pytest.mark.parametrize("text, start, end", [
    ("Test 2, 31 December 2026 (Thursday), 11am - 12.30pm", "2026-12-31 11:00", "2026-12-31 12:30"),
    ("Quiz 3 on 5/1/2027 at 2-4pm", "2027-01-05 14:00", "2027-01-05 16:00"),
    ("Kuiz 4: 7hb Januari, 9.30 pagi", "2027-01-07 09:30", "2027-01-07 09:30"),
    ("Test on Jan 12, 2027 11 - 12.30pm", "2027-01-12 11:00", "2027-01-12 12:30"),
    ("Online class 28 Dec 20:30-22:00", "2026-12-28 20:30", "2026-12-28 22:00"),
    ("Exam 3rd January 12pm", "2027-01-03 12:00", "2027-01-03 12:00"),
])
def test_typed_dates(text, start, end):
    s, e, has_time = dates.find(text, WRITTEN)
    assert has_time and [datetime.fromtimestamp(t, dates.MALAYSIA).strftime("%Y-%m-%d %H:%M") for t in (s, e)] == [start, end]


def test_typed_date_without_time():
    s, _, has_time = dates.find("Test 1: Thursday 12.11.2026 DK1", WRITTEN)
    assert not has_time and s == int(datetime(2026, 11, 12, tzinfo=dates.MALAYSIA).timestamp())


@pytest.mark.parametrize("text", ["Test 2 chapters 3-4", "Quiz 31/31/2026", "Test marks 12.5/20", "Section 3.2.1 test", "Maybe a test at 3pm"])
def test_not_a_date(text):
    assert dates.find(text, WRITTEN) is None


def test_typed_events_reach_the_timeline(usm, tmp_path):
    day = datetime.fromtimestamp(usm.now + 6 * D, dates.MALAYSIA)
    usm.typed = f"Test 2, {day.day} {day:%B} {day.year}, 11am - 12.30pm"
    usm.label = f"<p>Welcome</p><p>Quiz 5: {day.day}/{day.month}/{day.year}</p>"
    run.main(tmp_path)
    found = {e["title"]: e for e in data(tmp_path)["events"] if e.get("found")}
    assert found[usm.typed]["type"] == "test" and found[usm.typed]["found"] == "a note" and len(found) == 2
    usm.broken = {"core_course_get_contents:11"}
    run.main(tmp_path)
    assert usm.typed in [e["title"] for e in data(tmp_path)["events"]]


def test_typed_event_already_on_calendar_is_not_repeated(usm, tmp_path):
    day = datetime.fromtimestamp(usm.now + 5 * D, dates.MALAYSIA)  # the calendar already has Test 1 that day
    usm.typed = f"Test 1: {day.day}.{day.month}.{day.year} DK1"
    run.main(tmp_path)
    assert not [e for e in data(tmp_path)["events"] if e.get("found")]


def test_attendance(usm, tmp_path):
    run.main(tmp_path)
    d = data(tmp_path)
    assert [(a["title"], (a["start"] - usm.now) // D if a["start"] else None) for a in d["attendance"]] == [
        ("Attendance lectures", 2), ("Attendance lectures", -1), ("Attendance lectures", -30), ("Attendance lab", None)]
    assert d["attendance"][0]["url"].endswith("/mod/attendance/view.php?id=61")
    assert len([e for e in d["events"] if e["title"] == "Attendance lectures"]) == 2  # older ones stay out of the timeline data
    usm.broken = {"core_calendar_get_calendar_events"}
    run.main(tmp_path)
    assert sorted(a["id"] for a in data(tmp_path)["attendance"]) == sorted(a["id"] for a in d["attendance"])


def test_same_code_is_two_courses():
    assert course_labels(["EEE320-261-000", "LSP301-261-000", "LSP301-261-000/groupUU", "LSP301-262-000"]) == [
        "EEE320", "LSP301", "LSP301 Group UU", "LSP301-262-000"]


def test_short_code():
    assert [short_code(c) for c in ("EEE332-261-000", "LSP301-261-000/groupUU", "Orientation")] == ["EEE332", "LSP301", "Orientation"]


def found(text, written=datetime(2026, 12, 20, tzinfo=dates.MALAYSIA).timestamp()):
    def clock(s):
        return datetime.fromtimestamp(s, dates.MALAYSIA).strftime("%d %b %H:%M")
    return [(h["kind"], h["title"], clock(h["start"]), clock(h["end"]), h["timed"], h["venue"])
            for h in dates.scan(text, written, lambda line: kind_from_words(line, None), NOT_ON)]


def test_dates_spread_over_lines():
    assert found("Attention!!!\nRetake for Quiz 1: EEE350\nDate: 17 December 2026 (Thursday)\nTime: 10:00 - 11:00 AM\nVenue: Seminar Room") == [
        ("quiz", "Retake for Quiz 1: EEE350", "17 Dec 10:00", "17 Dec 11:00", True, "Venue: Seminar Room")]
    assert found("Retake for Quiz 1\nDate: 17 December 2026\nTime: TBA\nVenue: TBA")[0][4] is False
    assert found("Online Lecture EEE 350\nThursday, 24 December 2026\n09:00 - 11:00\nhttps://x.webex.com/j.php?MTID=m1") == [
        ("class", "Online Lecture EEE 350", "24 Dec 09:00", "24 Dec 11:00", True, "")]


def test_weekly_class_plan():
    week = ("🏫 FACE-TO-FACE 📅 Monday, 21 December 2026 · 1400 to 1600\n📍 DK3\n❌ CANCELLED 📅 Tuesday, 22 December 2026 · 2000 to 2200 (online)\n"
            "There is no online class on Tuesday this week.\n💻 ONLINE 🔄 REPLACEMENT CLASS 📅 Wednesday, 23 December 2026 · 2000 to 2200\n📍 Webex\n"
            "📘 Topics:\n• Monday, 21 December: to be announced\n• Tuesday, 22 December: Chapter 23, slides 1 to 25")
    assert [f[:5] for f in found(week)] == [("event", "Class cancelled", "22 Dec 20:00", "22 Dec 22:00", True),
                                            ("class", "Replacement class", "23 Dec 20:00", "23 Dec 22:00", True)]
    assert found("Session 2026 - 2027 test on 5 January 2027")[0][4] is False


def test_videos_and_pictures():
    text, media = read('<p>TDM Part 1</p><div><video data-x="1"><a href="https://youtu.be/B6OFy3taIl4">B6OFy3taIl4</a></video></div>'
                       '<p>After</p><img src="https://e/s/pluginfile.php/1/plan.jpg" alt="plan"><iframe src="https://www.youtube.com/embed/Abzzlavlr9M?si=x"></iframe>')
    assert [(m["kind"], m["above"]) for m in media] == [("video", "TDM Part 1"), ("picture", "After"), ("video", "After")]
    assert text.split("\n")[0] == "TDM Part 1" and "B6OFy3taIl4\n" in text + "\n" and "After" in text


def test_text_broken_across_source_lines():
    assert to_text("<p>Test 2 is on 31\nDecember 2026</p>") == "Test 2 is on 31 December 2026"
    assert to_text("typed\nplainly") == "typed\nplainly"


@pytest.mark.parametrize("title, link, kind", [
    ("Lecture Note 5", False, "lecture"), ("EEE350 P1 Tutorial 1", False, "practice"), ("EEE350 FMS TUTORIAL1", False, "practice"),
    ("Chapter 23 - Examples", False, "practice"), ("LISTENING SAMPLE QUESTION", False, "practice"), ("Teaching Plan", False, "info"),
    ("Lab Demo Grouping 7Oct2026", False, "info"), ("AMPLITUDE MODULATION ASSIGNMENT INSTRUCTIONS", False, "info"), ("LATEST GROUP LIST", False, "info"),
    ("Chapter 19 - Internet Protocol (IP)", False, "lecture"), ("SPEAKING TEST SLOTS", True, "info"), ("Video: TDM Part 1", True, "media")])
def test_note_types(title, link, kind):
    assert note_type(title, link) == kind


def test_announcement_types():
    assert about("Week 3", "Dear all,\nQuiz 1 is next week in class") == "test"
    assert about("Announcements (ZAH)", "Dear Students,\nDemo for Open Ended lab had been conducted last week.") == "work"
    assert about("28 September - 4 October", "Lectures this week are cancelled; no lecture.") == "class"
    assert headline("30 November - 6 December", "Attention!!!\nRetake for Test 1: EEE350") == "Retake for Test 1: EEE350"
    assert headline("Week 13 - 21 December to 27 December", "x y z long") == "Week 13 - 21 December to 27 December"
    assert MEETING.search("https://usm-cmr.webex.com/usm-cmr/j.php?MTID=m7d4") and not MEETING.search("https://usm.webex.com/help")


def test_announcements_outside_forums(usm, tmp_path):
    usm.course_page = True
    run.main(tmp_path)
    d = data(tmp_path)
    rows = {p["id"]: p for p in d["posts"] if p["kind"] == "notice"}
    assert set(rows) == {"section:900", "note:70", "note:71", "intro:21"}
    assert rows["section:900"]["title"] == "Retake for Quiz 1" and rows["section:900"]["about"] == "test" and rows["section:900"]["time"] == 0
    assert rows["note:70"]["join"].startswith("https://meet.google.com/")
    notes = {n["id"]: n for n in d["notes"]}
    assert "note:70" not in notes and notes["note:72"]["type"] == "media" and notes["note:72"]["section"] == "21 December - 27 December"
    assert notes["video:section:900"]["section"] == "21 December - 27 December"
    assert notes["note:72"]["files"][0]["url"].startswith(usm.root + "/webservice/pluginfile.php/")
    assert [n["title"] for n in d["notes"] if n["kind"] == "video"].count("Part 1 video") == 1
    quiz = next(e for e in d["events"] if e.get("found") and e["title"] == "Retake for Quiz 1")
    assert quiz["type"] == "quiz" and not quiz["all_day"] and quiz["text"] == "Venue: Seminar Room"
    # Nothing is new until a lecturer changes the text.
    usm.now += 100
    run.main(tmp_path)
    assert next(p for p in data(tmp_path)["posts"] if p["id"] == "section:900")["time"] == 0
    usm.course_page = "changed"
    run.main(tmp_path)
    changed = next(p for p in data(tmp_path)["posts"] if p["id"] == "section:900")
    assert changed["time"] > 0 and data(tmp_path)["posts"][0]["id"] == "section:900"
    usm.broken.add("core_course_get_contents:11")
    run.main(tmp_path)
    assert next(p for p in data(tmp_path)["posts"] if p["id"] == "section:900")["time"] == changed["time"]


def test_replaced_slot_is_not_a_class():
    assert found("This slot is to replace the lecture slot on 29th of December 2026.") == []
    assert found("Replacement class on 29 December 2026, 8pm - 10pm")[0][:2] == ("class", "Replacement class")


def test_videos_there_before_are_not_new(usm, tmp_path):
    usm.course_page = True
    run.main(tmp_path)
    before = data(tmp_path)
    del before["format"]
    before["first_seen"]["note:72"] = usm.now
    (tmp_path / "elearn.json").write_text(json.dumps(before), "utf-8")
    run.main(tmp_path)
    video = next(n for n in data(tmp_path)["notes"] if n["id"] == "note:72")
    assert video["time"] == 0 and video["order"] > 0


NOW = datetime(2026, 12, 26, 12, tzinfo=dates.MALAYSIA).timestamp()


def in_file(text):
    def clock(s):
        return datetime.fromtimestamp(s, dates.MALAYSIA).strftime("%d %b %H:%M")
    return [(h["type"], h["title"], clock(h["start"]), clock(h["end"]), h["all_day"], h["week"]) for h in files.scan(text, NOW, lambda s: kind_from_words(s, None))]


def test_schedule_picture():
    text = ("Timeline for EEE332\n2026/2027\n13 23/12/2026 Wednesday 10-12 Test (Pulse Code Modulation) F2F\n14 28/12/2026 Monday 10-12 Lecture Online\n"
            "Lesson 2 - Time Division Multiplexing\n14 30/12/2026 Wednesday 10-12 Lecture\nLesson 3 - Frequency Division Online\nMultiplexing\n"
            "15 4/1/2027 Monday 10-12 Lecture F2F\nExam Revision\n16 11/1/2027 Monday 2-4 Test 2 F2F")
    assert in_file(text) == [("class", "Online lecture: Lesson 2 - Time Division Multiplexing", "28 Dec 10:00", "28 Dec 12:00", False, False),
                             ("class", "Online lecture: Lesson 3 - Frequency Division", "30 Dec 10:00", "30 Dec 12:00", False, False),
                             ("test", "Test 2", "11 Jan 14:00", "11 Jan 16:00", False, False)]


def test_course_plan_rows():
    assert in_file("14 | 28.12.2026 - 03.01.2027 | Topic 8 Speaking | Speaking Test (25%) (1.1.2027 New Year") == [
        ("test", "Speaking Test (25%)", "28 Dec 00:00", "03 Jan 23:59", True, True)]
    assert in_file("Project report submission: 8 January 2027, 5pm") == [("deadline", "Project report submission", "08 Jan 17:00", "08 Jan 17:00", False, False)]


@pytest.mark.parametrize("text", ["Test on 5 January", "Test 1 | 29 Oct 2026", "7 Jan 2027 Tutorial 6", "28.12.2026 - 03.01.2027 | Topic 8 Writing",
                                  "Groups 1-10 | 5/1/2027 | Lecture", "Copyright 5 January 2027 all rights reserved"])
def test_ordinary_lines_in_files(text):
    assert in_file(text) == []


def test_dates_inside_files(usm, tmp_path, monkeypatch):
    monkeypatch.setattr(files, "missing_tools", lambda: [])
    pictures = []
    monkeypatch.setattr(files, "_picture", lambda path: pictures.append(path) or [f"{usm.plan_day} Monday 10-12 Lecture Online"])
    usm.course_page = usm.plan = True
    run.main(tmp_path)
    d = data(tmp_path)
    found = {e["title"]: e for e in d["events"] if e["id"].startswith("file:")}
    assert set(found) == {"Test 3 (20%)", "Online lecture"} and d["problems"] == []
    assert found["Test 3 (20%)"]["found"] == "the file Course plan" and found["Online lecture"]["found"].startswith("a picture under ")
    assert all(host == "elearning.usm.my" for host in usm.file_hosts)
    # A file that has not changed is not opened again, and what it said is kept.
    usm.file_hosts.clear()
    reads = len(pictures)
    run.main(tmp_path)
    assert len(pictures) == reads and usm.file_hosts and {e["title"] for e in data(tmp_path)["events"] if e["id"].startswith("file:")} == set(found)
    usm.plan = "gone"
    run.main(tmp_path)
    assert {e["title"] for e in data(tmp_path)["events"] if e["id"].startswith("file:")} == set(found)


def test_missing_reader_is_reported(usm, tmp_path, monkeypatch):
    monkeypatch.setattr(files, "missing_tools", lambda: ["tesseract"])
    assert run.main(tmp_path) == 0 and data(tmp_path)["problems"] == ["Dates inside files and pictures"]


def test_refresh_times():
    def at(day, hour, minute):
        return datetime(2026, 12, day, hour, minute, tzinfo=dates.MALAYSIA).timestamp()
    assert len(run.WEEKDAYS) == 20
    for now, slot in (((28, 5, 54), (27, 17, 55)), ((28, 5, 55), (28, 5, 55)), ((28, 7, 54), (28, 5, 55)), ((28, 8, 30), (28, 8, 25)),
                      ((28, 17, 30), (28, 17, 25)), ((28, 23, 59), (28, 17, 55)),
                      # Saturday and Sunday
                      ((25, 16, 57), (25, 16, 55)), ((26, 9, 0), (26, 5, 55)), ((27, 17, 54), (27, 5, 55)), ((28, 7, 56), (28, 7, 55))):
        assert run.last_slot(at(*now)) == at(*slot)


def test_late_scheduled_run_is_skipped_when_fresh(usm, tmp_path, monkeypatch):
    assert run.main(tmp_path) == 0
    assert status(tmp_path)["at"] >= data(tmp_path)["finished_at"] >= data(tmp_path)["synced_at"]
    logins = usm.logins
    monkeypatch.setattr(run, "last_slot", lambda now: now - 100)
    assert run.main(tmp_path, scheduled=True) == 0 and usm.logins == logins
    assert run.main(tmp_path) == 0 and usm.logins == logins + 1  # Refresh now always runs
    monkeypatch.setattr(run, "last_slot", lambda now: now + 100)
    assert run.main(tmp_path, scheduled=True) == 0 and usm.logins == logins + 2
