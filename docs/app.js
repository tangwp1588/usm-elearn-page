"use strict";
{
const $ = id => document.getElementById(id);
const DAY = 86400;
const KIND = {quiz: "Quiz", test: "Test", assignment: "Assignment", class: "Class", deadline: "Deadline", event: "Event"};
const NOTE = {resource: "File", folder: "Folder", url: "Link", page: "Page", book: "Book", video: "Video", picture: "Picture"};
const ABOUT = {all: "All", test: "Tests", class: "Classes", work: "Assignments", other: "Other"};
const MATERIAL = {lecture: "Lecture notes", practice: "Practice", info: "Briefs and info", media: "Videos and links"};
const shown = {posts: "all", notes: "lecture"};
let state = null, last = "", tab = "todo", editing = null;
const limits = {work: 8, attendance: 5};
const opened = new Set();

// Everything from eLearn is added as text, never as HTML.
function h(tag, props, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k in el && k !== "list") el[k] = v;
    else el.setAttribute(k, v);
  }
  el.append(...kids.flat(3).filter(k => k != null && k !== false && k !== ""));
  return el;
}
const link = (href, text) => /^(https?|moodlemobile):\/\//.test(href)
  ? h("a", href.startsWith("http") ? {href, target: "_blank", rel: "noopener noreferrer"} : {href}, text) : h("span", null, text);
// Files open with a key that only works for this student's own files, so no eLearn login is needed.
function fileUrl(url) {
  const [path] = url.split("?"), key = state.data.file_key, mark = "/webservice/pluginfile.php/";
  return path.replace(mark, key && path.startsWith(state.data.site + mark) ? `/tokenpluginfile.php/${key}/` : "/pluginfile.php/");
}
// On a phone, the official Moodle app stays signed in, so pages can open there.
const inApp = () => localStorage.getItem("openIn") === "app";
const page = url => inApp() && url.startsWith(state.data.site + "/")
  ? `moodlemobile://${state.data.site}?redirect=${encodeURIComponent(url)}` : url;
function linkify(text) {
  return text.split(/(https?:\/\/[^\s<>()"]+[^\s<>()".,;:!?])/).map((part, i) => i % 2 ? link(part, part) : part);
}

const fmt = o => new Intl.DateTimeFormat("en-GB", o);
const F = {time: fmt({hour: "numeric", minute: "2-digit", hour12: true}), wd: fmt({weekday: "short"}), wdl: fmt({weekday: "long"}),
  dm: fmt({day: "numeric", month: "short"}), dmy: fmt({day: "numeric", month: "short", year: "numeric"})};
const at = s => new Date(s * 1000);
const now = () => Date.now() / 1000;
const time = s => F.time.format(at(s));
const dayStart = s => { const d = at(s); d.setHours(0, 0, 0, 0); return d.getTime() / 1000; };
const dayGap = s => Math.round((dayStart(s) - dayStart(now())) / DAY);
const date = s => (at(s).getFullYear() === new Date().getFullYear() ? F.dm : F.dmy).format(at(s));
const dayName = s => ({"-1": "yesterday", 0: "today", 1: "tomorrow"})[dayGap(s)] || `${F.wd.format(at(s))} ${date(s)}`;
const when = s => `${dayName(s)}, ${time(s)}`;
// A 12:00 am deadline is easy to misread by a whole day.
const midnight = s => at(s).getHours() + at(s).getMinutes() === 0 ? ` (${F.wdl.format(at(s - 60))} night)` : "";
function left(s) {
  const m = Math.round((s - now()) / 60);
  if (m < 60) return `in ${Math.max(m, 1)} min`;
  if (m < 48 * 60) return `in ${Math.round(m / 60)} h`;
  return `in ${dayGap(s)} days`;
}

const code = i => i.course == null || i.course === "" ? "" :
  typeof i.course === "string" ? i.course : ((state.data.courses || []).find(c => c.id === i.course) || {}).code || "";
// Unticked courses are what is saved, so a new course shows up without being asked for.
const chosen = i => !code(i) || !state.off.includes(code(i));

const doneKey = w => `${state.data.site}|${w.id}`;
function progress(w) {
  if (w.status !== "submitted" && !w.graded && state.done.includes(doneKey(w))) return {tab: "done", cls: "good", text: "Marked done"};
  const over = w.cutoff && w.cutoff < now(), late = w.due && w.due < now();
  if (w.status === "submitted") return {tab: "done", cls: "good", text: w.graded ? "Graded" : w.type === "assignment" ? "Submitted" : "Done"};
  if (w.graded) return {tab: "done", cls: "good", text: "Graded"};
  if (w.status === "offline") return late ? {tab: "done", cls: "", text: "Not submitted online"} : {tab: "todo", cls: "", text: "Not submitted online"};
  if (w.status === "unknown") return {tab: over ? "missed" : "todo", cls: "", text: "Could not check"};
  if (over) return {tab: "missed", cls: "bad", text: "Missed"};
  if (late) return {tab: "todo", cls: "bad", text: "Overdue"};
  if (w.status === "draft") return {tab: "todo", cls: "wait", text: w.type === "assignment" ? "Draft, not submitted" : "In progress"};
  if (w.opens > now()) return {tab: "todo", cls: "", text: "Not open yet"};
  return {tab: "todo", cls: "wait", text: w.type === "assignment" ? "Not submitted" : "Not attempted"};
}

let dismissed = [], showDismissed = false;
const asFound = e => ({id: `${e.id.replace(/:\d+$/, "")}@${e.start}`, time: e.start});
function upcoming() {
  const out = [], t = now();
  for (const w of state.data.work || []) {
    const quiz = w.type !== "assignment", done = progress(w).tab === "done" && w.status !== "offline";
    // A short quiz window matters when it opens; anything longer matters when it closes.
    const sitting = quiz && w.opens > t && (!w.due || w.due - w.opens <= DAY);
    const start = sitting ? w.opens : w.due;
    if (!start || Math.max(start, w.due) < t) continue;
    let detail = sitting ? (w.due ? `${time(w.opens)}, closes ${time(w.due)}` : `opens ${time(w.opens)}`)
      : `${quiz ? "closes" : "due"} ${time(w.due)}${midnight(w.due)}`;
    if (w.minutes) detail += `, ${w.minutes} min`;
    out.push({...w, start, end: Math.max(start, w.due), detail, done, tag: done ? progress(w).text : "", href: page(w.url)});
  }
  // What you added yourself wins over the same thing found in a text or file.
  const same = e => `${code(e).split(" ")[0]}|${e.type}|${dayStart(e.start)}`, own = new Set(state.mine.map(same)), gone = new Set(state.hidden);
  dismissed = [];
  for (const e of [...(state.data.events || []), ...state.mine]) {
    if (e.end < t) continue;
    const mine = e.id.startsWith("mine:");
    if (e.found && !e.week && own.has(same(e))) continue;
    if (e.found && chosen(e) && gone.has(hideKey(asFound(e)))) { dismissed.push(e); if (!showDismissed) continue; }
    if (e.week) { out.push({...e, detail: `some time from ${dayName(e.start)} to ${dayName(e.end)}`, href: page(e.url)}); continue; }
    if (e.all_day) { out.push({...e, mine, detail: "time not given", href: mine ? null : page(e.url)}); continue; }
    out.push({...e, mine, detail: time(e.start) + (e.end > e.start ? ` to ${dayStart(e.end) === dayStart(e.start) ? time(e.end) : when(e.end)}` : "")
      + (e.end === e.start && ["assignment", "deadline"].includes(e.type) ? midnight(e.start) : ""), href: mine ? null : page(e.url)});
  }
  return out.filter(chosen).sort((a, b) => a.start - b.start);
}

function timelineItem(i) {
  const act = i.mine && [
    h("button", {onclick: () => toggleDone(i)}, i.done ? "Not done" : "Mark done"),
    h("button", {onclick: () => editEvent(i)}, "Edit")];
  const off = i.found && dismissed.some(d => d.id === i.id);
  const live = i.start <= now();
  return h("div", {className: `item ${i.type}${i.done ? " done" : ""}`},
    h("p", {className: "title"}, i.href ? link(i.href, i.title) : i.title),
    h("p", {className: "meta"}, h("span", {className: "kind"}, KIND[i.type] || "Event"), code(i) && ` · ${code(i)}`, ` · ${i.detail} · `,
      i.tag || h("span", {className: !i.done && i.start - now() < DAY ? "soon" : ""}, i.week && live ? "this week" : i.all_day ? dayGap(i.start) === 0 ? "today" : dayGap(i.start) === 1 ? "tomorrow" : left(i.start) : live ? "now" : left(i.start)),
      i.mine && " · added by you", i.found && ` · found in ${i.found}, so check it`),
    i.text && h("p", {className: "text"}, linkify(i.text.length > 400 ? i.text.slice(0, 400) + "…" : i.text)),
    (act || i.join || i.found) && h("div", {className: "links"}, i.join && link(i.join, "Join class"), act || [],
      i.found && h("button", {onclick: () => hide(asFound(i), !off)}, off ? "Show again" : "Not for me")));
}

function drawTimeline() {
  const items = upcoming(), groups = new Map();
  for (const i of items) {
    const d = Math.max(dayStart(i.start), dayStart(now()));
    groups.set(d, [...(groups.get(d) || []), i]);
  }
  const late = (state.data.work || []).filter(w => chosen(w) && progress(w).text === "Overdue").length;
  $("timeline").replaceChildren(
    ...(late ? [h("button", {className: "late", onclick: () => { tab = "todo"; draw(); $("work").scrollIntoView({block: "center"}); }},
      `${late} overdue ${late > 1 ? "submissions are" : "submission is"} still open`)] : []),
    ...[...groups].map(([d, list]) => h("div", {className: "group", id: "d" + d},
      h("h3", null, dayGap(d) === 0 ? "Today" : dayGap(d) === 1 ? "Tomorrow" : F.wdl.format(at(d)), h("span", null, date(d))),
      h("div", null, list.map(timelineItem)))),
    ...(items.length ? [] : [h("p", {className: "empty"}, "Nothing coming up. Use Add event for a quiz or test your lecturer only mentioned in class.")]),
    ...(dismissed.length ? [h("button", {className: "quiet", id: "dismissed", onclick: () => { showDismissed = !showDismissed; draw(); }},
      showDismissed ? "Hide what is not for me" : `Not for me (${dismissed.length})`)] : []));

  $("strip").replaceChildren(...Array.from({length: 14}, (_, n) => {
    const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() + n);
    const s = d.getTime() / 1000, list = groups.get(s) || [], open = list.filter(i => !i.done && !i.week), names = open.map(i => i.title).join(", ");
    return h("button", {className: `day${n ? "" : " today"}${list.length ? "" : " none"}`, disabled: !list.length, title: names,
      "aria-label": `${F.wdl.format(d)} ${F.dm.format(d)}: ${names || "nothing due"}`, onclick: () => $("d" + s).scrollIntoView({block: "start"})},
      h("small", null, F.wd.format(d)), h("b", null, String(d.getDate())),
      open.slice(0, 2).map(i => h("span", {className: `chip ${i.type}`}, code(i) || KIND[i.type])), open.length > 2 && h("small", null, `+${open.length - 2}`));
  }));
}

function drawWork() {
  const all = (state.data.work || []).filter(chosen).map(w => ({w, p: progress(w)}));
  const tabs = {todo: "To do", done: "Done", missed: "Missed"};
  $("tabs").replaceChildren(...Object.entries(tabs).map(([k, label]) => h("button", {"aria-pressed": String(tab === k),
    onclick: () => { tab = k; limits.work = 8; draw(); }}, `${label} ${all.filter(x => x.p.tab === k).length}`)));
  const rows = all.filter(x => x.p.tab === tab).sort((a, b) => tab === "todo" ? (a.w.due || 1e12) - (b.w.due || 1e12)
    : (b.w.submitted_at || b.w.due) - (a.w.submitted_at || a.w.due));
  list("work", rows, ({w, p}) => h("div", {className: "row"},
    h("div", {className: "split"}, h("p", {className: "title"}, link(page(w.url), w.title)), h("span", {className: `state ${p.cls}`}, p.text)),
    h("p", {className: "meta"}, [code(w), w.type !== "assignment" && KIND[w.type],
      w.submitted_at ? `submitted ${when(w.submitted_at)}` : w.opens > now() ? `opens ${when(w.opens)}` : null,
      !w.submitted_at && (w.due ? `${w.type === "assignment" ? "due" : "closes"} ${when(w.due)}${midnight(w.due)}` : "no due date"), w.grade && `grade ${w.grade}`].filter(Boolean).join(" · ")),
    ["Overdue", "Missed", "Marked done"].includes(p.text) && h("div", {className: "links"},
      h("button", {onclick: () => markDone(w, p.text !== "Marked done")}, p.text === "Marked done" ? "Undo" : "Mark as done"))),
    {todo: "Nothing left to submit.", done: "Nothing done yet.", missed: "Nothing missed."}[tab]);
}

function list(id, rows, draw1, empty) {
  $(id).replaceChildren(...rows.slice(0, limits[id]).map(draw1), ...(rows.length ? [] : [h("p", {className: "empty"}, empty)]),
    ...(rows.length > limits[id] ? [h("button", {className: "more", onclick: () => { limits[id] += 15; draw(); }}, `Show more (${rows.length - limits[id]})`)] : []));
}
// The time is part of the mark, so a hidden forum or note comes back when a lecturer adds something newer.
const hideKey = i => `${state.data.site}|${i.id}|${i.time}`;
const showHidden = {posts: false, notes: false};
async function hide(i, on) {
  const same = `${state.data.site}|${i.id}|`, key = hideKey(i);
  try { await change("hidden", list => [...list.filter(k => k.startsWith(state.data.site + "|") && !k.startsWith(same)), ...(on ? [key] : [])]); }
  catch (e) { notice(e.message); }
}
function tickable(id, rows) {
  const marks = new Set(state.hidden), hidden = rows.filter(i => marks.has(hideKey(i)));
  if (!hidden.length) showHidden[id] = false;
  const old = showHidden[id];
  $(id + "Hidden").hidden = !hidden.length;
  $(id + "Hidden").textContent = old ? "Back to latest" : `Hidden (${hidden.length})`;
  return {old, rows: old ? hidden : rows.filter(i => !marks.has(hideKey(i))), none: hidden.length ? "All hidden." : "",
    row: (i, kids) => h("div", {className: "row tick"}, h("label", {title: old ? "Untick to show again" : "Tick to hide"},
      h("input", {type: "checkbox", checked: old, "aria-label": `Hide ${i.title}`, onchange: ev => hide(i, ev.target.checked)})), h("div", null, kids))};
}
// New for two days, or until you open it on any device. A later change by the lecturer makes it new again.
const isFresh = i => i.time > now() - 2 * DAY && !state.seen.includes(hideKey(i));
const isNew = i => isFresh(i) && h("span", {className: "new"}, "New");
async function view(items) {
  const keys = items.filter(isFresh).map(hideKey);
  if (!keys.length) return;
  // Marks older than the two days have no use, so they are dropped.
  const recent = k => k.startsWith(state.data.site + "|") && Number(k.slice(k.lastIndexOf("|") + 1)) > now() - 3 * DAY;
  try { await change("seen", list => [...list.filter(k => recent(k) && !keys.includes(k)), ...keys]); } catch { /* offline: it stays new */ }
}
// After the browser has followed the link, because marking redraws the page.
function opens(i, el) {
  for (const type of ["click", "auxclick"]) el.addEventListener(type, () => setTimeout(() => view([i])));
  return el;
}
function fold(i, id, label, ...kids) {
  return h("details", {open: opened.has(id)}, h("summary", {id: "read-" + id, onclick: ev => {
    const opening = !ev.currentTarget.parentElement.open;
    opened[opening ? "add" : "delete"](id);
    if (opening) setTimeout(() => view([i]));
  }}, label), kids);
}
function tabsFor(id, labels, rows, typeOf) {
  const all = Object.keys(labels)[0] === "all", of = k => k === "all" ? rows : rows.filter(i => typeOf(i) === k);
  if (!of(shown[id]).length && rows.length) shown[id] = Object.keys(labels).find(k => of(k).length);
  $(id + "Tabs").replaceChildren(...Object.entries(labels).filter(([k]) => of(k).length).map(([k, label]) =>
    h("button", {id: `${id}-${k}`, "aria-pressed": String(shown[id] === k), onclick: () => { shown[id] = k; draw(); }}, `${label} ${of(k).length}`,
      !(all && k === "all") && of(k).some(isFresh) && h("span", {className: "dot", role: "img", "aria-label": "has new items"}))));
  return of(shown[id]);
}
const files = (i, top = i) => i.files.map(f => opens(top, link(fileUrl(f.url), f.name)));

const postText = (p, label, top = p) => p.text && fold(top, p.id, label, h("p", {className: "text"}, linkify(p.text)));
const byline = p => p.reply_by ? `reply from ${p.reply_by}` : p.author;
function drawPosts() {
  const t = tickable("posts", (state.data.posts || []).filter(p => p.kind && chosen(p)));
  $("postsTabs").hidden = t.old || !t.rows.length;
  $("postsRead").hidden = t.old || !t.rows.some(isFresh);
  $("postsRead").onclick = () => view(t.rows);
  const rows = t.old ? t.rows : tabsFor("posts", ABOUT, t.rows, p => p.about || "other");
  byCourse("posts", t, rows, p => [
    h("p", {className: "title"}, opens(p, link(page(p.url), p.title)), isNew(p)),
    h("p", {className: "meta"}, [p.kind === "forum" ? `Discussion forum, ${p.topics} topic${p.topics === 1 ? "" : "s"}` : byline(p), p.where,
      p.time ? when(p.time) : null].filter(Boolean).join(" · ")),
    postText(p, p.kind === "forum" ? "Read instructions" : "Read announcement"),
    (p.join || p.files.length > 0) && h("div", {className: "links"}, p.join && opens(p, link(p.join, "Class link")), files(p)),
    (p.posts || []).map(q => h("div", {className: "reply"}, h("p", null, opens(p, link(page(q.url), q.title))),
      h("p", {className: "meta"}, `${byline(q)} · ${when(q.time)}`), postText(q, "Read post", p),
      q.files.length > 0 && h("div", {className: "links"}, files(q, p))))], "No announcements from your lecturers yet.");
}

function drawNotes() {
  const t = tickable("notes", (state.data.notes || []).filter(chosen));
  $("notesTabs").hidden = t.old || !t.rows.length;
  $("notesRead").hidden = t.old || !t.rows.some(isFresh);
  $("notesRead").onclick = () => view(t.rows);
  const rows = t.old ? t.rows : tabsFor("notes", MATERIAL, t.rows, n => n.type || "lecture");
  byCourse("notes", t, rows, n => [
    h("p", {className: "title"}, opens(n, link(n.files.length === 1 ? fileUrl(n.files[0].url) : n.external || page(n.url), n.title)), isNew(n)),
    h("p", {className: "meta"}, [NOTE[n.kind], n.section, n.time ? when(n.time) : null].filter(Boolean).join(" · ")),
    n.files.length > 1 && fold(n, n.id, `${n.files.length} files`, h("div", {className: "links"}, files(n))),
    n.text && n.type !== "lecture" && fold(n, n.id + ":text", "Read description", h("p", {className: "text"}, linkify(n.text)))], "No notes in your courses yet.");
}

// One expandable group for each course. The groups you open or close are remembered on this device.
let groupsOpen = {};
try { groupsOpen = JSON.parse(localStorage.getItem("groups")) || {}; } catch { /* start fresh */ }
const autoOpen = new Set(); // groups opened for you stay open after you read what was new in them
function byCourse(id, t, rows, draw1, empty) {
  const groups = new Map();
  for (const i of rows) groups.set(code(i), [...(groups.get(code(i)) || []), i]);
  const fresh = [...groups].filter(([, rows]) => rows.some(isFresh)).map(([c]) => c);
  $(id).replaceChildren(...[...groups].map(([c, rows], n) => {
    const mine = id === "notes" ? c : `${id} ${c}`, key = `${id} ${shown[id]} ${c}`;
    if (!t.old && (fresh.length ? fresh.includes(c) : n === 0)) autoOpen.add(key);
    const isOpen = t.old || (groupsOpen[mine] ?? autoOpen.has(key));
    const most = limits[key] || 5, news = rows.filter(isFresh).length;
    return h("details", {className: "subject", open: isOpen},
      h("summary", {id: `group-${id}-${c}`, onclick: ev => {
        groupsOpen[mine] = !ev.currentTarget.parentElement.open;
        try { localStorage.setItem("groups", JSON.stringify(groupsOpen)); } catch { /* not remembered */ }
      }}, h("span", {className: "name"}, h("b", null, c), " ", courseName(c)), news > 0 && h("span", {className: "new"}, `${news} new`),
        h("span", {className: "count"}, String(rows.length))),
      rows.slice(0, most).map(i => t.row(i, draw1(i))),
      rows.length > most && h("button", {className: "more", onclick: () => { limits[key] = most + 15; groupsOpen[mine] = true; draw(); }}, `Show more (${rows.length - most})`));
  }), ...(t.rows.length ? [] : [h("p", {className: "empty"}, t.none || empty)]));
}

function drawAttendance() {
  const t = now(), rank = a => !a.start ? 3 : a.end < t ? 2 : a.start <= t ? 0 : 1;
  const rows = (state.data.attendance || []).filter(chosen).sort((a, b) => rank(a) - rank(b) || (rank(a) === 1 ? a.start - b.start : b.start - a.start));
  list("attendance", rows, a => {
    const r = rank(a);
    return h("div", {className: "row"},
      h("div", {className: "split"}, h("p", {className: "title"}, link(page(a.url), a.title)),
        r < 2 && h("span", {className: `state ${r ? "wait" : "bad"}`}, r ? left(a.start) : "Open now")),
      h("p", {className: "meta"}, [code(a), a.start ? `${dayName(a.start)}, ${time(a.start)}${a.end > a.start ? ` to ${time(a.end)}` : ""}` : "no session listed"].filter(Boolean).join(" · ")));
  }, "No attendance posted in your courses yet.");
}
function draw() {
  const d = state.data, focused = document.activeElement && document.activeElement.id;
  const codes = courseCodes(), on = codes.filter(c => !state.off.includes(c));
  $("courseSummary").textContent = !on.length ? "none" : on.length === codes.length ? `all ${codes.length}` : on.length < 4 ? on.join(", ") : `${on.length} of ${codes.length}`;
  $("courses").replaceChildren(...codes.map(c => h("label", null,
    h("input", {type: "checkbox", id: "course-" + c, checked: on.includes(c), onchange: ev => setCourses([c], ev.target.checked)}),
    h("span", null, h("b", null, c), " ", courseName(c)))),
    h("div", {className: "links"}, h("button", {id: "allCourses", disabled: on.length === codes.length, onclick: () => setCourses(codes, true)}, "Tick all"),
      h("button", {id: "clearCourses", disabled: !on.length, onclick: () => setCourses(codes, false)}, "Untick all")));
  $("noCourses").hidden = !codes.length || on.length > 0;
  $("status").textContent = running ? "Refreshing from eLearn. This takes a minute or two."
    : `${d.synced_at ? `Updated ${when(d.finished_at || d.synced_at)}` : "Not updated yet"}. Next refresh ${dayName(nextRefresh())}, around ${time(nextRefresh())}.`;
  $("refresh").disabled = running;
  const s = state.status, parts = d.problems || [];
  notice(offline ? "No connection. Showing the last copy saved on this device."
    : running ? "" : s.error ? s.error + (s.paused ? " Automatic refresh is paused. Fix the login on GitHub, then press Refresh now." : "")
    : parts.length ? `eLearn did not return everything, so older information is shown for: ${parts.slice(0, 4).join(", ")}${parts.length > 4 ? ` and ${parts.length - 4} more` : ""}.` : "");
  $("who").textContent = d.user ? `eLearn account: ${d.user}` : "";
  $("openIn").value = inApp() ? "app" : "browser";
  drawTimeline(); drawWork(); drawAttendance(); drawPosts(); drawNotes();
  if (focused && $(focused) && document.activeElement !== $(focused)) $(focused).focus({preventScroll: true});
}
// "EEE378 ELEKTRONIK DIGIT II (DIGITAL ELECTRONICS II)" -> "Digital Electronics II"
function courseName(c) {
  const full = ((state.data.courses || []).find(x => x.code === c) || {}).name || "", inside = full.match(/\(([^)]+)\)/);
  const name = inside ? inside[1] : full.replace(c, "").trim();
  return name !== name.toUpperCase() ? name : name.toLowerCase().replace(/[a-z]+/g, w => /^(i{1,3}|iv|vi{0,3})$/.test(w) ? w.toUpperCase()
    : /^(and|of|the|for|in|to|dan)$/.test(w) ? w : w[0].toUpperCase() + w.slice(1));
}
const courseCodes = () => [...new Set([...(state.data.courses || []).map(c => c.code), ...state.mine.map(e => e.course)].filter(Boolean))].sort();
async function setCourses(codes, show) {
  try { await change("off", list => [...list.filter(c => !codes.includes(c)), ...(show ? [] : codes)]); } catch (e) { notice(e.message); }
}
function notice(text) { $("notice").textContent = text; $("notice").hidden = !text; }
// Refresh times in Malaysia, in minutes after midnight: 5:55 and 17:55 every day, and from Monday to Friday also
// every half hour from 7:55 to 17:25. Same as tracker/run.py.
const WEEKEND = [355, 1075], WEEKDAY = [355, ...Array.from({length: 20}, (_, n) => 475 + 30 * n), 1075];
function slots() {
  const today = Math.floor((now() + 28800) / DAY); // days since Thursday 1 January 1970
  return [today - 1, today, today + 1].flatMap(d => ((d + 3) % 7 < 5 ? WEEKDAY : WEEKEND).map(m => d * DAY - 28800 + m * 60));
}
const nextRefresh = () => slots().find(t => t > now());
const lastSlot = () => slots().filter(t => t <= now()).pop();

// ---- your data, in your own private GitHub repository

const OWNER = location.hostname.endsWith(".github.io") ? location.hostname.split(".")[0] : "local";
const REPO = `https://api.github.com/repos/${OWNER}/usm-elearn-tracker`;
let token = localStorage.getItem("token"), offline = false, running = false, timer = 0;

class Refused extends Error {}
async function github(path, {method = "GET", body, raw, missing} = {}) {
  let r;
  // GitHub gives a file's plain and detailed forms the same tag, so a browser that remembers one can hand it back
  // for the other. Only the plain form may be remembered.
  try {
    r = await fetch(REPO + path, {method, body: body && JSON.stringify(body), cache: raw ? "no-cache" : "no-store",
      headers: {Authorization: `Bearer ${token}`, Accept: raw ? "application/vnd.github.raw+json" : "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}});
  } catch { throw new Error("No connection, so nothing was saved. Try again when you are online."); }
  if (r.status === 404 && missing !== undefined) return missing;
  if (r.status === 401) throw new Refused("GitHub no longer accepts this device's key. It may have expired. Make a new one and connect again.");
  if (r.status === 403 || r.status === 404) throw new Refused(`This key cannot open ${OWNER}/usm-elearn-tracker. Check the repository and permissions you gave it.`);
  if (!r.ok) throw Object.assign(new Error(`GitHub had a problem (error ${r.status}). Try again in a moment.`), {status: r.status});
  return r.status === 204 ? null : r.json();
}
const events = list => (Array.isArray(list) ? list : []).filter(e => e && typeof e.id === "string" && typeof e.title === "string"
  && Number.isFinite(e.start) && Number.isFinite(e.end) && KIND[e.type]);
const decode = s => new TextDecoder().decode(Uint8Array.from(atob(s.replace(/\s/g, "")), c => c.charCodeAt(0)));
const encode = s => btoa(Array.from(new TextEncoder().encode(s), b => String.fromCharCode(b)).join(""));

// Change your own events on top of the newest copy, so the phone and laptop never overwrite each other.
const strings = list => (Array.isArray(list) ? list : []).filter(k => typeof k === "string");
const FILES = {mine: ["my-events", events], done: ["done", strings], hidden: ["hidden", strings], off: ["courses-off", strings], seen: ["seen", strings]};
let queue = Promise.resolve(), writes = 0, saving = 0, confirmed = {};
const batches = {};
const applied = (value, edits) => edits.reduce((v, edit) => edit(v), value);
// Shows a change at once, then saves it. Quick taps are saved together, one save at a time.
function change(what, edit) {
  state[what] = edit(state[what]); draw();
  if (batches[what]) { batches[what].edits.push(edit); return batches[what].job; }
  const batch = batches[what] = {edits: [edit]}, [name, clean] = FILES[what], path = `/contents/${name}.json`;
  saving++;
  batch.job = queue.then(async () => {
    let sealed = false;
    try {
      for (let n = 0; ; n++) {
        const file = await github(path, {missing: null});
        if (file && typeof file.content !== "string") throw new Error("GitHub sent an incomplete reply, so nothing was saved. Reload the page and try again.");
        if (!sealed) { sealed = true; batches[what] = null; } // later taps start the next save
        const next = applied(file ? clean(JSON.parse(decode(file.content))) : [], batch.edits);
        try {
          await github(path, {method: "PUT", body: {message: `Update ${name}`, sha: file ? file.sha : undefined, content: encode(JSON.stringify(next, null, 1))}});
          confirmed[what] = next; break;
        } catch (e) { if (![409, 422].includes(e.status) || n > 3) throw e; }
      }
    } finally {
      if (!sealed) batches[what] = null;
      writes++; saving--; last = ""; // so the next load is compared with nothing older
      // Saved, or put back as it was; either way keep taps that are still waiting.
      state[what] = applied(confirmed[what], batches[what] ? batches[what].edits : []);
      if (!saving) keep();
      draw();
    }
  });
  queue = batch.job.catch(() => {});
  return batch.job;
}
const keep = () => { try { localStorage.setItem("copy", JSON.stringify(state)); } catch { /* storage full: only offline viewing is lost */ } };

async function load() {
  if (!token || saving) return;
  try {
    // The repository itself first: a private repository a key cannot see looks the same as a missing file.
    if (!state) await github("");
    const before = writes;
    const names = Object.keys(FILES);
    const [data, status, ...own] = await Promise.all(["elearn", "status", ...names.map(k => FILES[k][0])].map(f =>
      github(`/contents/${f}.json`, {raw: true, missing: {}})));
    if (saving || writes !== before) return; // something was saved meanwhile, so this copy is already old
    const mineNow = Object.fromEntries(names.map((k, i) => [k, FILES[k][1](own[i])]));
    const fresh = {data, status, ...mineNow}, text = JSON.stringify(fresh) + Math.floor(now() / 60) + running;
    offline = false;
    if (text === last) return;
    last = text; state = fresh; confirmed = mineNow; keep(); show();
  } catch (e) {
    if (e instanceof Refused) return connect(e.message);
    offline = true; last = "";
    if (state) draw(); else connect(e.message);
  }
}
function show() { $("welcome").hidden = true; $("app").hidden = false; draw(); openInbox(); }
function connect(message) {
  $("welcome").hidden = false; $("app").hidden = true;
  $("connectError").textContent = message || ""; $("connectError").hidden = !message;
}

// Follow a refresh on GitHub until it ends.
const latestRun = async () => (await github("/actions/workflows/refresh.yml/runs?per_page=1")).workflow_runs[0];
async function watch(before, since) {
  clearTimeout(timer);
  try {
    const run = await latestRun();
    if (run && run.id !== before && run.status === "completed" || Date.now() - since > 16 * 60e3) { running = false; last = ""; return load(); }
  } catch { /* keep waiting; the page still works */ }
  timer = setTimeout(() => watch(before, since), 6000);
}

async function startRefresh() {
  const run = await latestRun();
  // One that is already under way, started by GitHub or your other device, is followed instead.
  const going = run && run.status !== "completed";
  if (!going) await github("/actions/workflows/refresh.yml/dispatches", {method: "POST", body: {ref: "main"}});
  running = true; draw(); clearTimeout(timer);
  timer = setTimeout(() => watch(going || !run ? 0 : run.id, Date.now()), 6000);
}
// GitHub's own timer can be hours late. If a refresh time has passed without one, an open page starts it.
async function catchUp() {
  if (!token || !state || offline || running || saving || document.hidden || state.status.paused) return;
  const slot = lastSlot();
  if ((state.status.at || 0) >= slot || localStorage.getItem("tried") === String(slot)) return;
  localStorage.setItem("tried", String(slot)); // once for each refresh time, even if it fails
  try { await startRefresh(); } catch { /* Refresh now still works and shows the reason */ }
}

async function markDone(w, done) {
  const key = doneKey(w);
  // Marks from earlier academic years are dropped, because eLearn starts again each year.
  try { await change("done", list => [...list.filter(k => k !== key && k.startsWith(state.data.site + "|")), ...(done ? [key] : [])]); }
  catch (e) { notice(e.message); }
}
async function toggleDone(i) {
  try { await change("mine", list => list.map(e => e.id === i.id ? {...e, done: !i.done} : e)); } catch (e) { notice(e.message); }
}

function editEvent(e) {
  editing = e || null;
  $("eventHeading").textContent = e ? "Edit event" : "Add event";
  $("eventForm").reset(); $("eventError").hidden = true; $("eventDelete").hidden = !e;
  const codes = courseCodes(), shown = codes.filter(c => !state.off.includes(c));
  $("evCourse").replaceChildren(h("option", {value: ""}, "No course"), ...codes.map(c => h("option", {value: c}, c)));
  $("evCourse").value = e ? e.course : shown.length === 1 ? shown[0] : "";
  if (e) {
    const d = at(e.start), p = n => String(n).padStart(2, "0");
    document.querySelector(`input[name=type][value=${e.type}]`).checked = true;
    $("evTitle").value = e.title; $("evText").value = e.text; $("evMinutes").value = e.all_day ? "" : (e.end - e.start) / 60 || "";
    $("evDate").value = `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`; $("evTime").value = e.all_day ? "" : `${p(d.getHours())}:${p(d.getMinutes())}`;
  }
  $("eventDialog").showModal(); $("evTitle").focus();
}

$("eventForm").addEventListener("submit", async ev => {
  ev.preventDefault();
  const allDay = !$("evTime").value, minutes = allDay ? 1439 : Number($("evMinutes").value) || 0;
  const start = Math.floor(new Date(`${$("evDate").value}T${$("evTime").value || "00:00"}`).getTime() / 1000);
  $("eventSave").disabled = true; $("eventError").hidden = true;
  try {
    if (!$("evTitle").value.trim()) throw new Error("Give it a title.");
    if (start + minutes * 60 < now()) throw new Error("That time has already passed. Check the date.");
    const e = {id: editing ? editing.id : "mine:" + crypto.randomUUID(), type: document.querySelector("input[name=type]:checked").value,
      title: $("evTitle").value.trim(), course: $("evCourse").value, start, end: start + minutes * 60, text: $("evText").value.trim(), done: editing ? editing.done : false, all_day: allDay};
    await change("mine", list => [...list.filter(x => x.id !== e.id), e]);
    $("eventDialog").close();
    if (!chosen(e)) notice(`Saved. ${e.course} is not ticked, so this event is not shown.`);
  } catch (e) { eventError(e); }
  $("eventSave").disabled = false;
});
// ---- events sent here by the message reader: a link ending in #add=..., shown first and saved only if you agree

let inbox = [];
function readInbox(packed) {
  const pad = n => String(n).padStart(2, "0"), courses = courseCodes();
  return JSON.parse(decode(packed.replace(/-/g, "+").replace(/_/g, "/"))).slice(0, 30).map(e => {
    const [, y, m, d] = /^(\d{4})-(\d\d)-(\d\d)$/.exec(e.date), clock = /^([01]\d|2[0-3]):([0-5]\d)$/.test(e.time || "") ? e.time : "";
    const day = new Date(y, m - 1, d, ...(clock ? clock.split(":") : [0, 0]).map(Number)), start = day.getTime() / 1000;
    if (`${day.getFullYear()}-${pad(day.getMonth() + 1)}-${pad(day.getDate())}` !== e.date || !String(e.title || "").trim()) return null;
    const minutes = clock ? Math.min(Math.max(Number(e.minutes) || 0, 0), 10080) : 1439;
    return {id: "mine:" + crypto.randomUUID(), type: ["quiz", "test", "assignment", "class", "event"].includes(e.type) ? e.type : "event",
      title: String(e.title).trim().slice(0, 200), course: courses.includes(e.course) ? e.course : "", start, end: start + minutes * 60,
      text: String(e.text || "").trim().slice(0, 2000), done: false, all_day: !clock};
  }).filter(Boolean);
}
function openInbox() {
  const packed = sessionStorage.getItem("inbox");
  if (!packed || !state || !token) return;
  sessionStorage.removeItem("inbox");
  try { inbox = readInbox(packed); } catch { inbox = []; }
  if (!inbox.length) return notice("That link had no events the tracker could read.");
  const day = e => `${code(e)}|${dayStart(e.start)}`, listed = new Map([...(state.data.events || []), ...state.mine, ...(state.data.work || []).filter(w => w.due).map(w => ({...w, start: w.due}))]
    .filter(e => !e.found).map(e => [day(e), e.title]));
  $("inbox").replaceChildren(...inbox.map((e, n) => {
    const past = e.end < now(), known = listed.get(day(e));
    return h("label", null, h("input", {type: "checkbox", value: String(n), checked: !past && !known, disabled: past, onchange: countInbox}),
      h("span", null, h("b", null, e.title), h("span", {className: "meta"}, h("br"), [KIND[e.type], code(e) || "no course", F.wdl.format(at(e.start)) + " " + F.dmy.format(at(e.start)),
        e.all_day ? "time not given" : time(e.start) + (e.end > e.start ? ` to ${time(e.end)}` : "")].join(" · "), e.text && h("br"), e.text),
      past ? h("span", {className: "soon"}, h("br"), "Already over") : known && h("span", {className: "soon"}, h("br"), `Already on that day: ${known}`)));
  }));
  $("inboxError").hidden = true; countInbox(); $("inboxDialog").showModal();
}
const ticked = () => [...$("inbox").querySelectorAll("input:checked")].map(i => inbox[i.value]);
function countInbox() { const n = ticked().length; $("inboxSave").textContent = `Add ${n || ""} event${n === 1 ? "" : "s"}`.replace("  ", " "); $("inboxSave").disabled = !n; }
$("inboxForm").addEventListener("submit", async ev => {
  ev.preventDefault();
  const picked = ticked(), ids = picked.map(e => e.id);
  $("inboxSave").disabled = true;
  try { await change("mine", list => [...list.filter(x => !ids.includes(x.id)), ...picked]); $("inboxDialog").close(); }
  catch (e) { $("inboxError").textContent = e.message; $("inboxError").hidden = false; }
  $("inboxSave").disabled = false;
});
$("inboxCancel").addEventListener("click", () => $("inboxDialog").close());
function eventError(e) { $("eventError").textContent = e.message; $("eventError").hidden = false; }
$("eventDelete").addEventListener("click", async () => {
  if (!confirm(`Delete "${editing.title}"?`)) return;
  const id = editing.id;
  try { await change("mine", list => list.filter(x => x.id !== id)); $("eventDialog").close(); } catch (e) { eventError(e); }
});
$("eventCancel").addEventListener("click", () => $("eventDialog").close());
$("add").addEventListener("click", () => editEvent());
for (const id of ["posts", "notes"]) $(id + "Hidden").addEventListener("click", () => { showHidden[id] = !showHidden[id]; draw(); });
$("openIn").addEventListener("change", () => { localStorage.setItem("openIn", $("openIn").value); draw(); });
$("refresh").addEventListener("click", async () => {
  try {
    $("refresh").disabled = true;
    await startRefresh();
  } catch (e) { notice(e.message); $("refresh").disabled = false; }
});

// ---- connecting devices

$("connectForm").addEventListener("submit", ev => {
  ev.preventDefault();
  // Accept either the key itself or the whole link from another device.
  token = $("key").value.trim().replace(/^.*#key=/, ""); $("key").value = "";
  localStorage.setItem("token", token); state = null; last = ""; tick();
});
$("phone").addEventListener("click", () => {
  const url = `${location.origin}${location.pathname}#key=${token}`, qr = qrcode(0, "M");
  qr.addData(url); qr.make();
  const n = qr.getModuleCount(), c = $("qr"), g = c.getContext("2d"), s = 6;
  c.width = c.height = (n + 8) * s; g.fillStyle = "#fff"; g.fillRect(0, 0, c.width, c.height); g.fillStyle = "#000";
  for (let y = 0; y < n; y++) for (let x = 0; x < n; x++) if (qr.isDark(y, x)) g.fillRect((x + 4) * s, (y + 4) * s, s, s);
  $("copyKey").textContent = "Copy link instead"; $("phoneDialog").showModal();
});
$("copyKey").addEventListener("click", async () => {
  try { await navigator.clipboard.writeText(`${location.origin}${location.pathname}#key=${token}`); $("copyKey").textContent = "Copied"; }
  catch { $("copyKey").textContent = "Could not copy"; }
});
$("phoneClose").addEventListener("click", () => $("phoneDialog").close());
$("disconnect").addEventListener("click", () => {
  if (!confirm("Disconnect this device? Your data and your other devices are not affected.")) return;
  localStorage.clear(); token = null; state = null; last = ""; connect();
});

function readHash() {
  const link0 = location.hash.match(/^#(key|add)=([\w-]+)$/);
  if (link0 && link0[1] === "key") { token = link0[2]; localStorage.setItem("token", token); }
  if (link0 && link0[1] === "add") sessionStorage.setItem("inbox", link0[2]);
  if (location.hash) history.replaceState(null, "", location.pathname);
}
readHash();
addEventListener("hashchange", () => { readHash(); openInbox(); });
$("homeHint").hidden = !navigator.standalone;
$("repoName").textContent = `${OWNER}/usm-elearn-tracker`;
if (token) {
  try { state = JSON.parse(localStorage.getItem("copy")); } catch { state = null; }
  if (state) {
    for (const k in FILES) state[k] = confirmed[k] = state[k] || [];
    show();
  }
} else connect();
const tick = () => document.hidden || load().then(catchUp);
tick();
setInterval(tick, 60000);
document.addEventListener("visibilitychange", tick);
if ("serviceWorker" in navigator) navigator.serviceWorker.register("sw.js");
}
