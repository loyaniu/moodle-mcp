"""moodle-mcp-login: get a Moodle web service token through the Moodle app's login flow.

Some Moodle sites, such as SSO/OIDC-only ones, offer no tokens on /user/managetoken.php,
and sending a password to /login/token.php can lock the account. The Moodle mobile app
instead opens /admin/tool/mobile/launch.php, lets you sign in through the site's normal
login page (SSO included), and receives moodlemobile://token=<base64 of
"signature:::token:::privatetoken">. This command does the same, in one of two ways:

  default  Prints the launch URL. You sign in in your own browser and paste the
           moodlemobile://token=... link back. Works with any login, MFA included.
  --sso    Signs in from here: fills in the site's login form with a username and a
           password typed at the prompt, the way a browser would. The password is
           used once and never saved.

The token is checked with core_webservice_get_site_info and saved with mode 600 to
MOODLE_TOKEN_FILE (default ~/.config/moodle-mcp/token.json). The private token, which
can open a web session, is not saved.
"""

import argparse
import base64
import binascii
import getpass
import hashlib
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import random
import re
import sys
import tempfile
import time
from urllib.parse import unquote, urlencode, urljoin, urlsplit

import requests

from .moodle import DEFAULT_TOKEN_FILE, TOKEN_FILE_ENV
from .utils import getenv

SERVICE = "moodle_mobile_app"
URL_SCHEME = "moodlemobile"
# The Moodle app's own user agent; some sites only offer app login to it.
USER_AGENT = ("Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 "
              "(KHTML, like Gecko) Mobile/15E148 MoodleMobile 5.1.1 (51100)")
MAX_REDIRECTS = 20
MAX_PAGES = 12
TIMEOUT = 20
# In page source the link may be JSON-escaped, with every "/" written as "\/".
TOKEN_LINK = re.compile(r"moodlemobile:(?:\\?/){2}token=((?:[A-Za-z0-9+=_-]|\\?/|%[0-9A-Fa-f]{2})+)")
ERROR_CLASSES = re.compile(
    r'<(\w+)[^>]*class="[^"]*\b(?:validation-summary-errors|field-validation-error|alert-danger|'
    r'text-danger|error|errormessage|loginerrors)\b[^"]*"[^>]*>(.*?)</\1>', re.S | re.I)
LOOPBACK = {"localhost", "127.0.0.1", "::1"}


class LoginError(RuntimeError):
    pass


class LoginRejected(LoginError):
    """The SSO turned the credentials down (wrong password, CAPTCHA...): do not retry them."""


# --------------------------------------------------------------------------- helpers


def site_root(url: str) -> str:
    """https://moodle.example.edu/webservice/rest/server.php -> https://moodle.example.edu"""
    url = url.strip()
    url = re.sub(r"/webservice/rest/server\.php.*$", "", url).rstrip("/")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"} or not parts.netloc:
        raise LoginError(f"Not a Moodle site URL: {url!r}")
    if parts.scheme != "https" and parts.hostname not in LOOPBACK:
        raise LoginError("The Moodle site must use https")
    return url


def launch_url(site: str, passport: str) -> str:
    query = urlencode({"service": SERVICE, "passport": passport, "urlscheme": URL_SCHEME})
    return f"{site}/admin/tool/mobile/launch.php?{query}"


def parse_token_link(text: str) -> tuple[str, str]:
    """Return (signature, token) from a moodlemobile://token=... link or its base64 part."""
    text = unquote(text.strip()).strip("'\"")
    match = TOKEN_LINK.search(text)
    encoded = (match.group(1) if match else text).replace("\\/", "/").strip()
    if not re.fullmatch(r"[A-Za-z0-9+/=_-]+", encoded):
        raise LoginError("That does not look like a moodlemobile://token=... link")
    encoded += "=" * (-len(encoded) % 4)
    try:
        decoded = base64.b64decode(encoded.replace("-", "+").replace("_", "/"), validate=True).decode("ascii")
    except (binascii.Error, UnicodeDecodeError):
        raise LoginError("Could not decode the token link") from None
    parts = decoded.split(":::")
    if len(parts) < 2 or not re.fullmatch(r"[A-Za-z0-9]+", parts[1]):
        raise LoginError("The token link has an unexpected format")
    return parts[0], parts[1]


def signature_matches(site: str, passport: str, signature: str) -> bool:
    """Moodle signs the link with md5(wwwroot . passport)."""
    return hashlib.md5((site + passport).encode()).hexdigest() == signature


def verify_token(site: str, token: str, session: requests.Session | None = None) -> dict:
    http = session or requests
    try:
        rsp = http.post(f"{site}/webservice/rest/server.php",
                        params={"wsfunction": "core_webservice_get_site_info", "moodlewsrestformat": "json"},
                        data={"wstoken": token}, timeout=TIMEOUT, allow_redirects=False)
    except requests.RequestException as e:
        raise LoginError(f"Could not reach Moodle to check the token ({type(e).__name__})") from None
    if rsp.status_code != 200:
        raise LoginError(f"Moodle answered HTTP {rsp.status_code} when checking the token")
    try:
        info = rsp.json()
    except ValueError:
        raise LoginError("Moodle did not return JSON when checking the token") from None
    if not isinstance(info, dict) or "errorcode" in info or "userid" not in info:
        message = info.get("message", "unknown error") if isinstance(info, dict) else "unexpected reply"
        raise LoginError(f"Moodle rejected the token: {message}")
    return info


def save_token(path: Path, site: str, token: str, info: dict) -> None:
    path = Path(path).expanduser()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    record = {"site": site, "token": token, "userid": info.get("userid"),
              "username": info.get("username"), "fullname": info.get("fullname"),
              "sitename": info.get("sitename"), "obtained_at": int(time.time())}
    fd, temporary = tempfile.mkstemp(dir=path.parent, prefix=".token-")
    try:
        if hasattr(os, "fchmod"):  # mkstemp already limits the file to its owner on Windows
            os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            json.dump(record, handle, ensure_ascii=False, indent=2)
            handle.write("\n")
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


# --------------------------------------------------------------------------- SSO browser emulation


class _Forms(HTMLParser):
    """Collect forms, their fields and in-page launch links, like a browser would see them."""

    def __init__(self):
        super().__init__()
        self.forms: list[dict] = []
        self.links: list[str] = []
        self._current: dict | None = None

    def handle_starttag(self, tag, attrs):
        attrs = {k: (v or "") for k, v in attrs}
        if tag == "form":
            self._current = {"action": attrs.get("action", ""), "method": (attrs.get("method") or "get").upper(),
                             "fields": []}
            self.forms.append(self._current)
        elif tag == "a" and "/admin/tool/mobile/launch.php" in attrs.get("href", ""):
            self.links.append(attrs["href"])
        elif self._current is not None and tag in {"input", "button", "select", "textarea"}:
            kind = attrs.get("type", "submit" if tag == "button" else "text").lower()
            self._current["fields"].append({"tag": tag, "name": attrs.get("name", ""), "id": attrs.get("id", ""),
                                            "type": kind, "value": attrs.get("value", ""),
                                            "checked": "checked" in attrs})

    def handle_endtag(self, tag):
        if tag == "form":
            self._current = None


def _form_data(form: dict, overrides: dict[str, str]) -> dict[str, str]:
    data: dict[str, str] = {}
    submit_added = False
    for field in form["fields"]:
        name, kind = field["name"], field["type"]
        if not name or kind in {"file", "reset", "button", "image"}:
            continue
        if kind == "submit":
            if not submit_added:  # pressing Enter sends the first submit button
                data[name] = field["value"]
                submit_added = True
            continue
        if kind in {"checkbox", "radio"} and not field["checked"]:
            continue
        data.setdefault(name, field["value"])
    data.update(overrides)
    return data


def _is_password(field: dict) -> bool:
    """A password box, also one whose type="password" is only added later by a script
    (NTUST's SSO page ships <input name="Password"> with no type)."""
    if field["type"] == "password":
        return True
    named = re.search(r"passw(or)?d|^pwd$", field["name"], re.I) or re.search(r"passw(or)?d", field["id"], re.I)
    return bool(field["tag"] == "input" and field["type"] == "text" and named)


def _login_fields(form: dict) -> tuple[str, str]:
    password = next(f["name"] for f in form["fields"] if _is_password(f) and f["name"])
    candidates = [f["name"] for f in form["fields"]
                  if f["name"] and f["tag"] == "input" and f["type"] in {"text", "email", "tel", "number"}
                  and not _is_password(f) and not re.search(r"captcha", f["name"], re.I)]
    preferred = [n for n in candidates if re.search(r"user|account|login|email|mail|id", n, re.I)]
    if not (preferred or candidates):
        raise LoginError("The login form has no username field")
    return (preferred or candidates)[0], password


def _describe_forms(forms: list[dict]) -> str:
    """Form shapes for error messages: methods, action paths and field names/types, no values."""
    return "; ".join(
        f"{f['method']} {urlsplit(f['action']).path or '(same page)'} ["
        + ", ".join(f"{x['name'] or x['tag']}:{x['type']}" for x in f["fields"]) + "]"
        for f in forms)


def _page_error(html: str) -> str | None:
    for _, inner in ERROR_CLASSES.findall(html):
        text = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", inner)).strip()
        if text:
            return text[:200]
    return None


def _allowed(url: str) -> bool:
    parts = urlsplit(url)
    return parts.scheme == "https" or (parts.scheme == "http" and parts.hostname in LOOPBACK)


class _Browser:
    def __init__(self, session: requests.Session | None = None):
        self.session = session or requests.Session()
        self.session.headers.update({
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-TW,zh;q=0.9,en-US;q=0.8,en;q=0.7",
        })

    def go(self, method: str, url: str, data: dict | None = None):
        """Follow redirects by hand; stop at the moodlemobile:// link if one comes."""
        for _ in range(MAX_REDIRECTS):
            if not _allowed(url):
                raise LoginError(f"Refusing to continue over plain http to {urlsplit(url).hostname}")
            try:
                rsp = self.session.request(method, url, data=data, timeout=TIMEOUT, allow_redirects=False)
            except requests.RequestException as e:
                raise LoginError(f"Network error during login ({type(e).__name__})") from None
            location = rsp.headers.get("Location")
            if rsp.status_code not in {301, 302, 303, 307, 308} or not location:
                return rsp, None
            if location.lower().startswith(URL_SCHEME + "://"):
                return rsp, location
            target = urljoin(url, location)
            if rsp.status_code in {307, 308} and data is not None:
                # These keep the form; never resend it, password included, to another host.
                if urlsplit(target).netloc != urlsplit(url).netloc:
                    raise LoginError("The login page tried to resend the form to another site")
            else:
                method, data = "GET", None
            url = target
        raise LoginError("Too many redirects during login")


def sso_login(site: str, passport: str, ask_username, ask_password, session=None, say=print) -> str:
    """Walk the app login like a browser and return the moodlemobile://token=... link."""
    browser = _Browser(session)
    rsp, link = browser.go("GET", launch_url(site, passport))
    sent_credentials = False
    for _ in range(MAX_PAGES):
        if link:
            return link
        match = TOKEN_LINK.search(rsp.text)
        if match:
            return match.group(0)
        page = _Forms()
        page.feed(rsp.text)
        login = next((f for f in page.forms if any(_is_password(x) for x in f["fields"])), None)
        bridges = [f for f in page.forms if f["method"] == "POST" and f["fields"]
                   and all(x["type"] in {"hidden", "submit"} for x in f["fields"])]
        # Prefer the form that posts back to Moodle over any other hidden-only form.
        bridges.sort(key=lambda f: urlsplit(urljoin(rsp.url, f["action"])).netloc != urlsplit(site).netloc)
        bridge = bridges[0] if bridges else None
        if login:
            if sent_credentials:
                raise LoginRejected("Login was rejected: " + (_page_error(rsp.text)
                                 or "check the username and password (or the site wants a CAPTCHA)"))
            action = urljoin(rsp.url, login["action"] or rsp.url)
            if not action.startswith("https://") and urlsplit(action).hostname not in LOOPBACK:
                raise LoginError("The login form does not use https; not sending a password")
            say(f"Login page: {urlsplit(action).scheme}://{urlsplit(action).netloc}")
            user_field, password_field = _login_fields(login)
            username = ask_username()
            password = ask_password()
            data = _form_data(login, {user_field: username, password_field: password})
            del password
            rsp, link = browser.go(login["method"], action, data)
            del data
            sent_credentials = True
        elif bridge:  # an auto-submitting form, e.g. the OIDC form_post back to Moodle
            rsp, link = browser.go("POST", urljoin(rsp.url, bridge["action"] or rsp.url), _form_data(bridge, {}))
        elif page.links:  # a "continue to the app" confirmation page
            rsp, link = browser.go("GET", urljoin(rsp.url, page.links[0]))
        else:
            where = urlsplit(rsp.url)
            raise LoginError(f"Unexpected page at {where.netloc}{where.path} (HTTP {rsp.status_code}); "
                             f"forms seen: {_describe_forms(page.forms) or 'none'}. "
                             "Try the browser method instead")
    raise LoginError("Login did not finish; try the browser method instead")


def new_passport() -> str:
    return f"{random.SystemRandom().random() * 1000:.6f}"


def login_with_password(site: str, username: str, password: str, path: Path) -> tuple[str, dict]:
    """Sign in through the SSO without prompting, then verify and save the token."""
    passport = new_passport()
    link = sso_login(site, passport, lambda: username, lambda: password, say=lambda *_: None)
    signature, token = parse_token_link(link)
    info = verify_token(site, token)
    save_token(path, site, token, info)
    return token, info


# --------------------------------------------------------------------------- CLI


def browser_instructions(url: str) -> str:
    return f"""\
1. In Chrome or Edge, open a new tab and press F12 to open the developer tools, then
   choose the Console tab. Keep it open.
2. Paste this link into that tab's address bar and sign in as usual:

   {url}

3. When sign-in finishes the page stays blank or says it cannot open the app. That is
   expected. The Console shows "Failed to launch 'moodlemobile://token=...'".
4. Copy that message (or just the moodlemobile://token=... part) and paste it below.
   It is as good as a password: do not share it.
"""


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="moodle-mcp-login", description=__doc__.split("\n\n")[0])
    parser.add_argument("--site", help="Moodle site URL (default: from MOODLE_URL)")
    parser.add_argument("--token-file", help=f"where to save the token (default: ${TOKEN_FILE_ENV} or "
                                             f"{DEFAULT_TOKEN_FILE})")
    parser.add_argument("--sso", action="store_true",
                        help="sign in from here with a username and password instead of a browser")
    args = parser.parse_args(argv)

    try:
        source = args.site or getenv("MOODLE_URL")
        if not source:
            raise LoginError("Pass --site https://your-moodle or set MOODLE_URL")
        site = site_root(source)
        target = Path(args.token_file or getenv(TOKEN_FILE_ENV) or DEFAULT_TOKEN_FILE).expanduser()
        passport = new_passport()
        if args.sso:
            link = sso_login(site, passport, lambda: input("Username: ").strip(),
                             lambda: getpass.getpass("Password (hidden): "))
        else:
            print(browser_instructions(launch_url(site, passport)))
            link = getpass.getpass("moodlemobile://token=... link (hidden): ")
        signature, token = parse_token_link(link)
        if not signature_matches(site, passport, signature):
            print("Note: this link came from a different login attempt or site address; "
                  "checking the token with Moodle anyway.", file=sys.stderr)
        info = verify_token(site, token)
        save_token(target, site, token, info)
    except LoginError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1
    except (KeyboardInterrupt, EOFError):
        print("\nCancelled.", file=sys.stderr)
        return 130

    print(f"Saved a token for {info.get('fullname')} ({info.get('username')}) "
          f"on {info.get('sitename')} to {target}")
    if str(target) != str(Path(getenv(TOKEN_FILE_ENV) or DEFAULT_TOKEN_FILE).expanduser()):
        print(f"Point moodle-mcp at it with {TOKEN_FILE_ENV}={target}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
