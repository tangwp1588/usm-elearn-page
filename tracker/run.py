"""One refresh, started by GitHub Actions: python -m tracker.run <data folder>

Reads USM_EMAIL and USM_PASSWORD from the environment (GitHub's encrypted secrets) and writes
elearn.json (what the dashboard shows), status.json (how the last refresh went) and read-files.json (dates found inside
uploaded files, so that each file is opened only once).
"""
import json
import logging
import os
import sys
import time
from pathlib import Path

from . import portal
from .portal import Api, ApiError, LoginBlocked, PortalOffline, TokenExpired, WrongPassword
from .sync import Syncer

log = logging.getLogger("tracker")
# Refresh times in Malaysia, in minutes after midnight: 5:55 and 17:55 every day, and from Monday to Friday
# also every half hour from 7:55 to 17:25.
# The same list is in docs/app.js and, in UTC, in the workflow of the private repository.
DAILY, WEEKDAYS = [5 * 60 + 55, 17 * 60 + 55], range(7 * 60 + 55, 17 * 60 + 30, 30)
WAITS = (60, 180)  # eLearn is sometimes briefly down; three tries in all


def last_slot(now):
    """The latest refresh time that has passed."""
    today = (int(now) + 8 * 3600) // 86400  # days since Thursday 1 January 1970
    return max(t for t in (d * 86400 - 8 * 3600 + m * 60 for d in (today - 1, today)
                           for m in [*DAILY, *(WEEKDAYS if (d + 3) % 7 < 5 else [])]) if t <= now)


def read(path):
    try:
        return json.loads(path.read_text("utf-8"))
    except (FileNotFoundError, ValueError):
        return {}


def write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, separators=(",", ":")), "utf-8")


def refresh(email, password, previous, read_before):
    """(what the dashboard shows, what was found inside files)"""
    for wait in (*WAITS, None):
        try:
            auth = portal.sign_in(email, password)
            syncer = Syncer(Api(auth), previous, read_before=read_before)
            return syncer.run(), syncer.read_files
        except PortalOffline as e:
            if wait is None:
                raise
            log.warning("%s Trying again in %s s.", e, wait)
            time.sleep(wait)


def main(folder, scheduled=False):
    folder = Path(folder)
    status = read(folder / "status.json")
    if scheduled and status.get("paused"):
        # Repeating a rejected password could lock the student's USM account.
        log.info("Paused until someone presses Refresh now: %s", status.get("error"))
        return 0
    if scheduled and not status.get("error") and status.get("at", 0) >= last_slot(time.time()):
        # GitHub often starts scheduled runs late; by then the page may have refreshed already.
        log.info("Already refreshed since the last refresh time.")
        return 0
    email, password = os.environ.get("USM_EMAIL", "").strip(), os.environ.get("USM_PASSWORD", "")
    error, paused = "", False
    try:
        if not email or not password:
            raise LoginBlocked("The USM_EMAIL and USM_EMAIL_PASSWORD secrets are not set on GitHub yet.")
        fresh, files = refresh(email, password, read(folder / "elearn.json"), read(folder / "read-files.json"))
        fresh["finished_at"] = int(time.time())
        write(folder / "elearn.json", fresh)
        write(folder / "read-files.json", files)
    except WrongPassword as e:
        error, paused = f"USM did not accept the saved login: {e}", True
    except LoginBlocked as e:
        error, paused = str(e), True
    except (PortalOffline, ApiError) as e:
        error = str(e)
    except TokenExpired:
        error = "eLearn refused the session it had just given out."
    except Exception as e:
        log.exception("refresh failed")
        error = f"Something went wrong during the refresh ({type(e).__name__})."
    write(folder / "status.json", {"error": error, "paused": paused, "at": int(time.time())})
    log.info(error or "Refreshed.")
    return 1 if error else 0


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    sys.exit(main(sys.argv[1], scheduled=os.environ.get("EVENT") == "schedule"))
