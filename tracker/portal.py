"""Talks to eLearn@USM: signs in through login.usm.my, then uses Moodle's own app API."""
import base64
import hashlib
import logging
import re
import secrets
from html import unescape
from html.parser import HTMLParser
from urllib.parse import unquote, urljoin, urlsplit

import requests

log = logging.getLogger("tracker")

HOME = "https://elearning.usm.my/"
SITE_HOST = "elearning.usm.my"
LOGIN_HOST = "login.usm.my"
SCHEME = "moodlemobile"
TIMEOUT = 40
BROWSER_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/143.0.0.0 Safari/537.36")


class PortalOffline(Exception):
    """Could not reach eLearn, or it is down. Safe to retry."""


class WrongPassword(Exception):
    """USM rejected the email or password. Never retried automatically."""


class LoginBlocked(Exception):
    """Sign-in needs a person (extra step, expired password, changed page)."""


class TokenExpired(Exception):
    pass


class ApiError(Exception):
    def __init__(self, code, message):
        super().__init__(message or code)
        self.code = code


# ---------------------------------------------------------------- page parsing

class _Page(HTMLParser):
    """Collects forms, meta refresh, and the ADFS error text."""

    def __init__(self, html):
        super().__init__(convert_charrefs=True)
        self.forms, self.refresh, self.error = [], None, ""
        self._form, self._in_error = None, False
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        a = {k: v or "" for k, v in attrs}
        if tag == "form":
            self._form = {"id": a.get("id", ""), "action": a.get("action", ""), "fields": {}, "visible": 0}
            self.forms.append(self._form)
        elif tag == "input" and self._form is not None and a.get("name"):
            kind = a.get("type", "text").lower()
            if kind in ("submit", "button", "image"):
                return
            if kind != "hidden":
                self._form["visible"] += 1
            if kind in ("checkbox", "radio") and "checked" not in a:
                return
            self._form["fields"][a["name"]] = a.get("value", "")
        elif tag == "meta" and a.get("http-equiv", "").lower() == "refresh":
            m = re.search(r"url\s*=\s*['\"]?([^'\"]+)", a.get("content", ""), re.I)
            self.refresh = m.group(1).strip() if m else None
        if a.get("id") == "errorText":
            self._in_error = True

    def handle_endtag(self, tag):
        if tag == "form":
            self._form = None
        if self._in_error and tag in ("span", "div", "label"):
            self._in_error = False

    def handle_data(self, data):
        if self._in_error:
            self.error += data


def _where(url):
    """URL without its query string, which can carry sign-in secrets."""
    p = urlsplit(url)
    return f"{p.scheme}://{p.hostname}{p.path}"


def _check_usm(url):
    p = urlsplit(url)
    host = p.hostname or ""
    if p.scheme != "https" or not (host == "usm.my" or host.endswith(".usm.my")):
        raise LoginBlocked(f"Sign-in tried to leave USM's secure site ({_where(url)}), so it was stopped.")


# --------------------------------------------------------------------- sign-in

class SignIn:
    def __init__(self):
        self.s = requests.Session()
        self.s.headers["User-Agent"] = BROWSER_UA

    def _send(self, method, url, data=None):
        """One request, following redirects by hand so none can leave usm.my."""
        for _ in range(15):
            _check_usm(url)
            try:
                r = self.s.request(method, url, data=data, timeout=TIMEOUT, allow_redirects=False)
            except requests.RequestException as e:
                raise PortalOffline(f"Could not reach {urlsplit(url).hostname}") from e
            log.info("sign-in: %s %s -> %s", method, _where(url), r.status_code)
            if r.status_code >= 500:
                raise PortalOffline(f"{urlsplit(url).hostname} is having problems (error {r.status_code})")
            target = r.headers.get("Location")
            if not (300 <= r.status_code < 400 and target):
                return r, None
            if target.startswith(SCHEME + "://"):
                return r, target
            url = urljoin(url, target)
            if r.status_code not in (307, 308):
                method, data = "GET", None
        raise LoginBlocked("USM's sign-in kept redirecting without finishing.")

    def run(self, root, email, password):
        """Returns {root, token}."""
        r, _ = self._send("GET", root + "/login/index.php")
        m = re.search(r'href="(https://' + re.escape(LOGIN_HOST) + r'/adfs/[^"]+)"', r.text)
        if not m:
            raise LoginBlocked("The 'USM Identity' button was not found on eLearn's login page. The page may have changed.")
        r, _ = self._send("GET", unescape(m.group(1)))

        form = next((f for f in _Page(r.text).forms if f["id"] == "loginForm"), None)
        if not form or "UserName" not in form["fields"] or "Password" not in form["fields"]:
            raise LoginBlocked("USM's sign-in page looks different from usual.")
        action = urljoin(r.url, form["action"])
        target = urlsplit(action)
        if target.hostname != LOGIN_HOST or target.scheme != "https":
            raise LoginBlocked("USM's sign-in form points somewhere unexpected, so your password was not sent.")
        fields = dict(form["fields"], UserName=email, Password=password)
        r, _ = self._send("POST", action, fields)
        self._finish_sso(r)
        return self._token(root)

    def _finish_sso(self, r):
        """Pass the signed ticket from login.usm.my back to eLearn, as a browser would."""
        for _ in range(8):
            page = _Page(r.text)
            on_login_host = urlsplit(r.url).hostname == LOGIN_HOST
            ticket = next((f for f in page.forms if "wresult" in f["fields"] or "SAMLResponse" in f["fields"]), None)
            # Relay pages are tiny; a full Moodle page also has hidden forms that must not be submitted.
            relay = not on_login_host and len(r.text) < 8000 and re.search(r"\.submit\s*\(", r.text)
            auto = ticket or (relay and next((f for f in page.forms if f["fields"] and not f["visible"]), None))
            if auto:
                r, _ = self._send("POST", urljoin(r.url, unescape(auto["action"])), auto["fields"])
                continue
            if on_login_host:
                log.info("sign-in: stopped on %s, forms=%s", _where(r.url),
                         [(f["id"], sorted(f["fields"])) for f in page.forms])
                if any(f["id"] == "loginForm" and "Password" in f["fields"] for f in page.forms):
                    raise WrongPassword(page.error.strip() or "USM did not accept that email and password.")
                if "updatepassword" in r.url.lower():
                    raise LoginBlocked("USM says your password has expired. Change it on login.usm.my, then sign in here again.")
                raise LoginBlocked("USM asked for an extra sign-in step that this tracker cannot do for you.")
            jump = page.refresh
            if not jump and len(r.text) < 5000:  # a bare "window.location = ..." page
                m = re.search(r"location(?:\.href)?\s*(?:=|\.replace\()\s*['\"]([^'\"]+)", r.text)
                jump = m.group(1) if m else None
            if not jump:
                return
            r, _ = self._send("GET", urljoin(r.url, jump))

    def _token(self, root):
        passport = secrets.token_hex(12)
        r, app_link = self._send("GET", f"{root}/admin/tool/mobile/launch.php?service=moodle_mobile_app"
                                        f"&passport={passport}&urlscheme={SCHEME}")
        if not app_link:
            m = re.search(SCHEME + r"://token=[A-Za-z0-9+/=%]+", r.text)
            app_link = m.group(0) if m else None
        if not app_link:
            log.info("sign-in: no token, ended on %s", _where(r.url))
            raise LoginBlocked("USM accepted your password, but eLearn did not open your account.")
        raw = unquote(app_link.split("token=", 1)[1])
        parts = base64.b64decode(raw + "=" * (-len(raw) % 4)).decode().split(":::")
        if len(parts) < 2 or parts[0] != hashlib.md5((root + passport).encode()).hexdigest():
            raise LoginBlocked("eLearn's sign-in reply did not match this request, so it was ignored.")
        log.info("sign-in: ok")
        return {"root": root, "token": parts[1]}


def current_root():
    """eLearn moves every year (sidang2627, sidang2728...). The front page points to the live one."""
    try:
        r = requests.get(HOME, timeout=TIMEOUT, headers={"User-Agent": BROWSER_UA})
    except requests.RequestException as e:
        raise PortalOffline("Could not reach eLearn. Check your internet connection.") from e
    if r.status_code >= 500:
        raise PortalOffline(f"eLearn is having problems (error {r.status_code})")
    m = re.match(r"https://" + re.escape(SITE_HOST) + r"/sidang\d{4}(?=/|$)", r.url)
    if not m:
        raise PortalOffline("eLearn's front page did not lead to this year's site.")
    return m.group(0)


def sign_in(email, password, root=None):
    return SignIn().run(root or current_root(), email, password)


# ------------------------------------------------------------------------- API

def flatten(value, prefix=""):
    """Moodle's REST format: {'a': [1]} -> {'a[0]': 1}."""
    out = {}
    items = value.items() if isinstance(value, dict) else enumerate(value)
    for k, v in items:
        key = f"{prefix}[{k}]" if prefix else str(k)
        if isinstance(v, (dict, list, tuple)):
            out.update(flatten(v, key))
        else:
            out[key] = int(v) if isinstance(v, bool) else v
    return out


class Api:
    def __init__(self, auth):
        self.root, self.token = auth["root"], auth["token"]

    def call(self, function, **params):
        data = {"wstoken": self.token, "wsfunction": function, "moodlewsrestformat": "json",
                "moodlewssettingfilter": "true", "moodlewssettingfileurl": "true", **flatten(params)}
        try:
            r = requests.post(self.root + "/webservice/rest/server.php", data=data,
                              timeout=TIMEOUT, headers={"User-Agent": BROWSER_UA})
            body = r.json()
        except requests.exceptions.JSONDecodeError as e:
            raise PortalOffline("eLearn sent an unreadable reply. It may be under maintenance.") from e
        except requests.RequestException as e:
            raise PortalOffline("Could not reach eLearn. Check your internet connection.") from e
        if isinstance(body, dict) and "errorcode" in body and ("exception" in body or "error" in body):
            if body["errorcode"] == "invalidtoken":
                raise TokenExpired()
            raise ApiError(body["errorcode"], body.get("message") or body.get("error"))
        return body
