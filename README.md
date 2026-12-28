# USM eLearn Tracker

One dashboard for eLearn@USM, shared by your laptop and phone: announcements, notes and materials, submissions, and a timeline
of quizzes, tests, deadlines and online classes, plus events you add yourself.

This repository is only the program. It holds no personal data. Yours lives in a second, **private** repository called
`usm-elearn-tracker`, which also runs the refresh at 5:55 am and 5:55 pm every day, and every half hour from 7:55 am to
5:25 pm from Monday to Friday, Malaysia time. GitHub often starts these late, so an open page starts any refresh that is overdue.

## Setup

1. **This repository:** Settings → Pages → Deploy from a branch → `main`, folder `/docs`.
2. **`usm-elearn-tracker`:** Settings → Secrets and variables → Actions → New repository secret. Add `USM_EMAIL` and
   `USM_EMAIL_PASSWORD`.
3. **Key for your devices:** GitHub → Settings → Developer settings → Fine-grained tokens → Generate.
   Repository access: only `usm-elearn-tracker`. Permissions: **Contents** read and write, **Actions** read and write.
4. Open `https://<your GitHub name>.github.io/usm-elearn-page/`, paste the key, and press **Refresh now**.
5. Press **Connect a phone** and scan the code.

## Good to know

- Tests, quizzes and classes that a lecturer only mentions in a note title, on the course page or in an announcement are
  added to the timeline when they include a date. They are marked "found in", so check them.
- Posts come from lecturers only. A discussion forum is one row, not one row for every student's post.
- **Attendance** lists sessions as of the last refresh. If a lecturer opens one during class, press **Refresh now**.
- Tick a post or note to hide it. **Hidden** brings it back. A hidden item returns by itself when a lecturer adds something
  newer to it. Hidden items and ticked courses are the same on all your devices.
- **Mark as done** hides an overdue submission from the to-do list on all your devices. It does not submit anything to eLearn.
- The USM password is a GitHub encrypted secret. It is only sent to `login.usm.my`, and the devices' key cannot read it.
- After a rejected password the refresh pauses, so it cannot lock the USM account. Update the secret, then press
  **Refresh now**.
- On a phone, **Open eLearn pages in: Moodle app** avoids signing in again. Log in to the Moodle app once first.
- Lost a phone? Delete its key under Fine-grained tokens, then connect your other devices with a new one.

Tests: `pip install -r requirements.txt pytest`, then `PYTHONPATH=. pytest tests`.
