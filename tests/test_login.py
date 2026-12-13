"""moodle-mcp-login against a fake Moodle site and a fake SSO on two loopback hosts.

The fake mirrors the Moodle app login: launch.php -> Moodle login -> SSO authorize ->
SSO login form (antiforgery cookie + hidden fields) -> OIDC form_post back to Moodle ->
launch.php -> moodlemobile://token=base64(md5(wwwroot . passport):::token:::privatetoken).
"""

import base64
import hashlib
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import secrets
import stat
import threading
from urllib.parse import parse_qs, quote, urlencode, urlsplit

import pytest

from moodle_mcp import login, moodle

TOKEN = "0123456789abcdef0123456789abcdef"
PRIVATE = "privatetokenvalue"


class Fake:
    def __init__(self):
        self.moodle = self.sso = None
        self.sessions: dict[str, dict] = {}  # Moodle sessions
        self.codes: dict[str, str] = {}
        self.sso_posts: list[dict] = []
        self.moodle_login_posts = 0
        self.redirect_mode = False  # Android-style 303 to moodlemobile:// instead of the iOS page
        self.page_style = "generic"  # or "ntust": the real NTUST SSO form, Password without a type

    @property
    def site(self):
        return f"http://127.0.0.1:{self.moodle.server_port}"

    @property
    def sso_base(self):
        return f"http://localhost:{self.sso.server_port}"


def handler(fake: Fake, role: str):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def cookies(self):
            jar = SimpleCookie(self.headers.get("Cookie", ""))
            return {k: v.value for k, v in jar.items()}

        def form(self):
            length = int(self.headers.get("Content-Length") or 0)
            return {k: v[0] for k, v in parse_qs(self.rfile.read(length).decode(), keep_blank_values=True).items()}

        def send(self, status, body="", headers=None, ctype="text/html; charset=utf-8"):
            data = body.encode()
            self.send_response(status)
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            (self.moodle_get if role == "moodle" else self.sso_get)()

        def do_POST(self):
            (self.moodle_post if role == "moodle" else self.sso_post)()

        # ---- Moodle
        def moodle_get(self):
            url = urlsplit(self.path)
            query = {k: v[0] for k, v in parse_qs(url.query).items()}
            sid = self.cookies().get("MoodleSession")
            session = fake.sessions.get(sid)
            if url.path == "/admin/tool/mobile/launch.php":
                if session and session.get("user"):
                    signature = hashlib.md5((fake.site + query["passport"]).encode()).hexdigest()
                    link = "moodlemobile://token=" + base64.b64encode(
                        f"{signature}:::{TOKEN}:::{PRIVATE}".encode()).decode()
                    if fake.redirect_mode:
                        return self.send(303, headers={"Location": link})
                    escaped = json.dumps({"launchurl": link}).replace("/", "\\/")
                    return self.send(200, f"<html><script>require(['tool_mobile/autologin'], "
                                          f"function(a){{a.init({escaped});}});</script></html>")
                sid = secrets.token_hex(8)
                fake.sessions[sid] = {"wantsurl": self.path}
                return self.send(303, headers={"Location": "/login/index.php",
                                               "Set-Cookie": f"MoodleSession={sid}; Path=/; HttpOnly"})
            if url.path == "/login/index.php":
                state = secrets.token_hex(8)
                session["state"] = state
                authorize = f"{fake.sso_base}/connect/authorize?" + urlencode(
                    {"client_id": "moodle", "redirect_uri": fake.site + "/auth/oidc/", "state": state})
                return self.send(303, headers={"Location": authorize})
            self.send(404, "not found")

        def moodle_post(self):
            url = urlsplit(self.path)
            form = self.form()
            if url.path == "/auth/oidc/":
                sid = self.cookies().get("MoodleSession")
                session = fake.sessions.get(sid)
                if not session or form.get("state") != session.get("state") or form.get("code") not in fake.codes:
                    return self.send(400, "bad oidc callback")
                session["user"] = fake.codes.pop(form["code"])
                return self.send(303, headers={"Location": session["wantsurl"]})
            if url.path == "/webservice/rest/server.php":
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                assert "wstoken" not in query, "token must not be in the URL"
                if form.get("wstoken") != TOKEN:
                    body = {"exception": "moodle_exception", "errorcode": "invalidtoken", "message": "Invalid token"}
                else:
                    body = {"sitename": "Fake Moodle", "username": "b11300000", "fullname": "Test Student",
                            "userid": 42}
                return self.send(200, json.dumps(body), ctype="application/json")
            if url.path == "/login/index.php":
                fake.moodle_login_posts += 1
            self.send(404, "not found")

        # ---- SSO
        def login_page(self, return_url, error=""):
            if fake.page_style == "ntust":
                return self.ntust_login_page(return_url, error)
            anti = secrets.token_hex(8)
            fields = "".join(f'<input type="hidden" name="{n}" value="">' for n in
                             ["captcha", "cf-turnstile-response", "h-captcha-response", "g-recaptcha-response"])
            message = (f'<div class="validation-summary-errors"><ul><li>{error}</li></ul></div>' if error else "")
            body = f"""<html><body>{message}
              <form method="get" action="/lang"><input type="hidden" name="c" value="en"></form>
              <form method="post" action="/Account/Login">
                <input type="hidden" name="__RequestVerificationToken" value="{anti}">
                <input type="text" name="Username" value="">
                <input type="password" name="Password">
                <input type="checkbox" name="RememberLogin" value="true">
                {fields}
                <input type="hidden" name="ClientId" value="moodle">
                <input type="hidden" name="ReturnUrl" value="{return_url}">
                <input type="hidden" name="Uri" value="">
                <button type="submit" name="button" value="login">登入</button>
                <button type="submit" name="button" value="cancel">取消</button>
              </form></body></html>"""
            self.send(200, body, headers={"Set-Cookie": f"Antiforgery={anti}; Path=/; HttpOnly"})

        def ntust_login_page(self, return_url, error=""):
            # Same fields, types and order as https://ssoam2.ntust.edu.tw/account/login (Dec 2026):
            # the Password input has no type attribute; a script adds type="password" later.
            anti = secrets.token_hex(8)
            message = f'<div class="text-danger validation-summary-errors">{error}</div>' if error else ""
            body = f"""<html><body><button>中文</button><button>English</button>{message}
              <form id="loginForm" action="/" method="post">
                <input name="__RequestVerificationToken" type="hidden" value="{anti}" />
                <input id="Username" name="Username" type="text" />
                <input id="Password" name="Password" />
                <div style="display:none"><input id="captcha" name="captcha" type="text" /></div>
                <div class="cf-turnstile"><input id="cf-turnstile-response" name="cf-turnstile-response" type="hidden" /></div>
                <div class="h-captcha"><input name="h-captcha-response" type="hidden" /></div>
                <input id="g-recaptcha-response" name="g-recaptcha-response" type="hidden" />
                <button id="loginButton" type="submit">登入</button>
                <input name="ClientId" type="hidden" />
                <input id="ReturnUrl" name="ReturnUrl" type="hidden" value="{return_url}" />
                <input id="Uri" name="Uri" type="hidden" />
              </form>
              <script>document.getElementById("Password").type = "password";</script></body></html>"""
            self.send(200, body, headers={"Set-Cookie": f"Antiforgery={anti}; Path=/; HttpOnly"})

        def sso_get(self):
            url = urlsplit(self.path)
            if url.path == "/connect/authorize":
                return self.send(302, headers={"Location": "/account/login?ReturnUrl=" + quote(self.path, safe="")})
            if url.path.lower() == "/account/login":
                return self.login_page(parse_qs(url.query)["ReturnUrl"][0])
            if url.path == "/connect/authorize/callback":
                query = {k: v[0] for k, v in parse_qs(url.query).items()}
                if self.cookies().get("SsoAuth") != "ok":
                    return self.send(403, "not signed in")
                code = secrets.token_hex(8)
                fake.codes[code] = "b11300000"
                return self.send(200, f"""<html><body onload="document.forms[0].submit()">
                  <form method="post" action="{query['redirect_uri']}">
                    <input type="hidden" name="code" value="{code}">
                    <input type="hidden" name="state" value="{query['state']}">
                    <input type="hidden" name="iss" value="{fake.sso_base}">
                    <noscript><button type="submit">Continue</button></noscript>
                  </form></body></html>""")
            self.send(404, "not found")

        def sso_post(self):
            if urlsplit(self.path).path not in {"/", "/Account/Login"}:
                return self.send(404, "not found")
            form = self.form()
            fake.sso_posts.append(form)
            if form.get("__RequestVerificationToken") != self.cookies().get("Antiforgery"):
                return self.send(400, "antiforgery")
            if form.get("Username") != "b11300000" or form.get("Password") != "correct horse":
                return self.login_page(form.get("ReturnUrl", ""), "帳號或密碼錯誤")
            callback = form["ReturnUrl"].replace("/connect/authorize", "/connect/authorize/callback", 1)
            self.send(302, headers={"Location": callback, "Set-Cookie": "SsoAuth=ok; Path=/"})

    return Handler


@pytest.fixture
def fake():
    state = Fake()
    state.moodle = ThreadingHTTPServer(("127.0.0.1", 0), handler(state, "moodle"))
    state.sso = ThreadingHTTPServer(("127.0.0.1", 0), handler(state, "sso"))
    threads = [threading.Thread(target=s.serve_forever, daemon=True) for s in (state.moodle, state.sso)]
    for thread in threads:
        thread.start()
    yield state
    for server in (state.moodle, state.sso):
        server.shutdown()
        server.server_close()


def sso(fake, password="correct horse", passport="123.456"):
    return login.sso_login(fake.site, passport, lambda: "b11300000", lambda: password, say=lambda *_: None)


@pytest.mark.parametrize("redirect_mode", [False, True])
def test_sso_login_returns_a_signed_token(fake, redirect_mode):
    fake.redirect_mode = redirect_mode
    signature, token = login.parse_token_link(sso(fake))
    assert token == TOKEN
    assert login.signature_matches(fake.site, "123.456", signature)
    sent = fake.sso_posts[0]
    assert sent["button"] == "login" and "RememberLogin" not in sent and sent["ClientId"] == "moodle"
    assert fake.moodle_login_posts == 0  # never posts a password to Moodle itself


def test_sso_login_with_the_real_ntust_login_form(fake):
    fake.page_style = "ntust"
    _, token = login.parse_token_link(sso(fake))
    assert token == TOKEN
    sent = fake.sso_posts[0]
    assert set(sent) == {"__RequestVerificationToken", "Username", "Password", "captcha", "cf-turnstile-response",
                         "h-captcha-response", "g-recaptcha-response", "ClientId", "ReturnUrl", "Uri"}
    assert sent["Username"] == "b11300000" and sent["Password"] == "correct horse" and sent["captcha"] == ""


def test_ntust_wrong_password_is_reported(fake):
    fake.page_style = "ntust"
    with pytest.raises(login.LoginRejected, match="帳號或密碼錯誤"):
        sso(fake, password="wrong")
    assert len(fake.sso_posts) == 1


def test_unexpected_pages_describe_their_forms_without_values():
    page = login._Forms()
    page.feed('<form method="post" action="/x?secret=1"><input name="a" value="v1"><input name="b" type="hidden" value="v2"></form>')
    described = login._describe_forms(page.forms)
    assert described == "POST /x [a:text, b:hidden]"
    assert "v1" not in described and "secret" not in described


def test_wrong_password_is_reported_once_without_retrying(fake):
    with pytest.raises(login.LoginError, match="帳號或密碼錯誤"):
        sso(fake, password="wrong")
    assert len(fake.sso_posts) == 1


def test_main_sso_saves_a_private_token_file(fake, tmp_path, monkeypatch):
    target = tmp_path / "conf" / "token.json"
    monkeypatch.setattr("builtins.input", lambda prompt="": "b11300000")
    monkeypatch.setattr(login.getpass, "getpass", lambda prompt="": "correct horse")
    assert login.main(["--site", fake.site + "/webservice/rest/server.php", "--token-file", str(target), "--sso"]) == 0
    saved = json.loads(target.read_text())
    assert saved["token"] == TOKEN and saved["userid"] == 42 and saved["site"] == fake.site
    assert PRIVATE not in target.read_text()
    assert stat.S_IMODE(os.stat(target).st_mode) == 0o600


def test_main_browser_mode_accepts_the_pasted_console_message(fake, tmp_path, monkeypatch, capsys):
    class FixedRandom:
        def random(self):
            return 0.5
    monkeypatch.setattr(login.random, "SystemRandom", FixedRandom)
    link = sso(fake, passport="500.000000")
    message = f"Failed to launch '{link}' because the scheme does not have a registered handler."
    monkeypatch.setattr(login.getpass, "getpass", lambda prompt="": message)
    target = tmp_path / "token.json"
    assert login.main(["--site", fake.site, "--token-file", str(target)]) == 0
    out = capsys.readouterr()
    assert "launch.php?service=moodle_mobile_app&passport=500.000000&urlscheme=moodlemobile" in out.out
    assert "different login attempt" not in out.err
    assert json.loads(target.read_text())["token"] == TOKEN


def test_rejected_tokens_are_not_saved(fake, tmp_path, monkeypatch):
    bad = "moodlemobile://token=" + base64.b64encode(b"sig:::ffffffffffffffffffffffffffffffff:::p").decode()
    monkeypatch.setattr(login.getpass, "getpass", lambda prompt="": bad)
    target = tmp_path / "token.json"
    assert login.main(["--site", fake.site, "--token-file", str(target)]) == 1
    assert not target.exists()


def test_parse_token_link_variants():
    raw = base64.b64encode(f"abc:::{TOKEN}:::{PRIVATE}".encode()).decode()
    link = f"moodlemobile://token={raw}"
    for text in [link, raw, f"'{link}'", link.replace("=", "%3D"), link.replace("/", "\\/")]:
        assert login.parse_token_link(text) == ("abc", TOKEN)
    for text in ["", "hello world", "moodlemobile://token=" + base64.b64encode(b"no separators").decode()]:
        with pytest.raises(login.LoginError):
            login.parse_token_link(text)


def test_site_root_requires_https_off_loopback():
    assert login.site_root("https://moodle.example.edu/webservice/rest/server.php") == "https://moodle.example.edu"
    assert login.site_root("https://moodle.example.edu/moodle/") == "https://moodle.example.edu/moodle"
    with pytest.raises(login.LoginError):
        login.site_root("http://moodle.example.edu")


def test_get_token_prefers_env_then_rereads_the_file(tmp_path, monkeypatch):
    path = tmp_path / "token.json"
    monkeypatch.setenv(moodle.TOKEN_FILE_ENV, str(path))
    monkeypatch.delenv("MOODLE_TOKEN", raising=False)
    monkeypatch.setattr(moodle, "_token_cache", None)
    with pytest.raises(moodle.MoodleAPIError, match="moodle-mcp-login"):
        moodle.get_token()
    path.write_text(json.dumps({"token": "first"}))
    assert moodle.get_token() == "first"
    path.write_text(json.dumps({"token": "second"}))
    os.utime(path, (1, 1))
    assert moodle.get_token() == "second"
    monkeypatch.setenv("MOODLE_TOKEN", "from-env")
    assert moodle.get_token() == "from-env"


def test_rest_calls_post_the_token_and_explain_expiry(monkeypatch):
    calls = []

    class Response:
        status_code = 200

        def __init__(self, body):
            self.body = body

        def json(self):
            return self.body

    def post(url, params=None, data=None, **kwargs):
        calls.append((params, data, kwargs))
        return Response({"errorcode": "invalidtoken", "message": "Invalid token - token not found"})

    monkeypatch.setattr(moodle, "get_token", lambda: "secret-token")
    monkeypatch.setattr(moodle.requests, "post", post)
    with pytest.raises(moodle.MoodleAPIError, match="moodle-mcp-login"):
        moodle.get_moodle_api_data(moodle.APIFunction.core_webservice_get_site_info)
    params, data, kwargs = calls[0]
    assert "wstoken" not in params and data["wstoken"] == "secret-token"
    assert kwargs["allow_redirects"] is False


# --------------------------------------------------------------------------- automatic sign-in

from moodle_mcp import autologin  # noqa: E402


@pytest.fixture
def auto(fake, tmp_path, monkeypatch):
    token_path = tmp_path / "state" / "token.json"
    monkeypatch.setenv(autologin.USERNAME_ENV, "b11300000")
    monkeypatch.setenv(autologin.PASSWORD_ENV, "correct horse")
    monkeypatch.setenv(moodle.TOKEN_FILE_ENV, str(token_path))
    monkeypatch.setenv("MOODLE_TOKEN", "ignored-when-auto-login-is-on")
    monkeypatch.setattr(moodle, "MOODLE_URL", fake.site + "/webservice/rest/server.php")
    monkeypatch.setattr(moodle, "_token_cache", None)
    autologin._reset()
    yield token_path
    autologin._reset()


def site_info():
    return moodle.get_moodle_api_data(moodle.APIFunction.core_webservice_get_site_info)


def write_token(path, token):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"token": token}))
    os.utime(path, (time_counter(), time_counter()))


_tick = [1_000_000]


def time_counter():
    _tick[0] += 10
    return _tick[0]


def test_auto_login_when_there_is_no_token_yet(fake, auto):
    assert site_info()["userid"] == 42
    assert json.loads(auto.read_text())["token"] == TOKEN
    assert len(fake.sso_posts) == 1


def test_auto_login_replaces_an_expired_token(fake, auto):
    write_token(auto, "expired-token")
    assert site_info()["userid"] == 42
    assert json.loads(auto.read_text())["token"] == TOKEN
    assert site_info()["userid"] == 42  # the new token keeps working, no second sign-in
    assert len(fake.sso_posts) == 1


def test_concurrent_calls_share_one_sign_in(fake, auto):
    write_token(auto, "expired-token")
    barrier, results, errors = threading.Barrier(6), [], []

    def call():
        barrier.wait()
        try:
            results.append(site_info()["userid"])
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=call) for _ in range(6)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert errors == [] and results == [42] * 6
    assert len(fake.sso_posts) == 1


def test_rejected_password_is_never_retried_even_after_a_restart(fake, auto, monkeypatch):
    monkeypatch.setenv(autologin.PASSWORD_ENV, "wrong")
    for _ in range(3):
        with pytest.raises(moodle.MoodleAPIError, match="rejected") as caught:
            site_info()
        assert caught.value.error_code == "login_rejected"
    autologin._reset()  # like a service restart
    with pytest.raises(moodle.MoodleAPIError, match="not retried"):
        site_info()
    assert len(fake.sso_posts) == 1
    assert "wrong" not in auto.with_name(autologin.STATE_FILE).read_text()

    monkeypatch.setenv(autologin.PASSWORD_ENV, "correct horse")  # fixed password: tried again
    assert site_info()["userid"] == 42
    assert len(fake.sso_posts) == 2
    assert not auto.with_name(autologin.STATE_FILE).exists()


def test_other_failures_wait_before_the_next_try(auto, monkeypatch):
    calls, clock = [], [5000.0]
    monkeypatch.setattr(autologin.time, "monotonic", lambda: clock[0])

    def failing(*args):
        calls.append(args[1])
        raise login.LoginError("Network error during login (ConnectionError)")

    monkeypatch.setattr(login, "login_with_password", failing)
    for _ in range(3):
        with pytest.raises(moodle.MoodleAPIError, match="Network error"):
            site_info()
    assert len(calls) == 1
    clock[0] += autologin.RETRY_AFTER + 1
    with pytest.raises(moodle.MoodleAPIError):
        site_info()
    assert len(calls) == 2


def test_a_token_that_still_fails_does_not_cause_a_sign_in_loop(auto, monkeypatch):
    calls = []
    write_token(auto, "expired-token")

    def still_bad(*args):
        calls.append(1)
        return "still-bad-token", {"username": "b11300000"}

    monkeypatch.setattr(login, "login_with_password", still_bad)
    with pytest.raises(moodle.MoodleAPIError, match="invalid or has expired"):
        site_info()
    with pytest.raises(moodle.MoodleAPIError, match="mobile web service") as caught:
        site_info()
    assert caught.value.error_code == "login_too_soon"
    assert len(calls) == 1
