"""Get a Moodle web service token through the browser (SSO supported)."""

from __future__ import annotations

import base64
import contextlib
import json
import os
import re
import secrets
import subprocess
import sys
import time
import venv
from importlib.util import find_spec
from pathlib import Path
from typing import Any
from urllib.parse import urlencode, urlparse
from urllib.request import Request, urlopen

URL_SCHEME = "mmtest"
LOGIN_TIMEOUT_SECONDS = 300
REEXEC_ENV = "MOODLE_TOKEN_REEXEC"

HELPER_DIR = Path.home() / ".moodle-token-helper"
VENV_DIR = HELPER_DIR / "venv"
VENV_PYTHON = VENV_DIR / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


class MoodleTokenError(Exception):
    """Raised when no valid Moodle token could be obtained."""


def ensure_playwright() -> None:
    """Install Playwright in a dedicated venv and rerun the script there if needed."""
    if find_spec("playwright"):
        return
    if os.environ.get(REEXEC_ENV):
        raise ImportError(f"Playwright not found in {VENV_DIR}")

    print("First run: installing the browser tool (one time only)...", flush=True)
    if not VENV_PYTHON.exists():
        venv.create(VENV_DIR, with_pip=True)
    subprocess.check_call(
        [str(VENV_PYTHON), "-m", "pip", "install", "-q"]
        + ["--disable-pip-version-check", "playwright"]
    )
    command = [str(VENV_PYTHON), str(Path(__file__).resolve()), *sys.argv[1:]]
    sys.exit(subprocess.call(command, env={**os.environ, REEXEC_ENV: "1"}))


def normalize_site_url(raw: str) -> str:
    """Reduce any page of a Moodle site to the root URL of the site."""
    raw = raw.strip()
    url = urlparse(raw if "://" in raw else f"https://{raw}")
    if not url.netloc:
        raise MoodleTokenError(f"Invalid Moodle URL: {raw!r}")
    path = re.sub(
        r"/(?:[^/]*\.php|login|my|course|user|admin|mod|calendar|grade)\b.*$",
        "",
        url.path,
    )
    return f"{url.scheme}://{url.netloc}{path.rstrip('/')}"


def launch_browser(playwright: Any) -> Any:
    """Launch Chrome or Edge if installed, else Chromium (downloaded once)."""
    for channel in ("chrome", "msedge"):
        with contextlib.suppress(Exception):
            return playwright.chromium.launch(channel=channel, headless=False)
    print("Downloading Chromium (one time only, ~150 MB)...", flush=True)
    subprocess.check_call([sys.executable, "-m", "playwright", "install", "chromium"])
    return playwright.chromium.launch(headless=False)


def decode_token(location: str) -> str:
    """Extract the token from ``mmtest://token=<base64(siteid:::token[:::private])>``."""
    try:
        payload = location.split("token=", 1)[1]
        payload += "=" * (-len(payload) % 4)
        return base64.b64decode(payload).decode().split(":::")[1]
    except (IndexError, ValueError):
        raise MoodleTokenError("Unexpected Moodle response: no token found.") from None


def get_token(site_url: str) -> str:
    """Open a browser, let the user sign in, and return the token Moodle issues."""
    from playwright.sync_api import sync_playwright  # type: ignore

    launch_url = f"{site_url}/admin/tool/mobile/launch.php?" + urlencode(
        {
            "service": "moodle_mobile_app",
            "passport": secrets.token_hex(8),
            "urlscheme": URL_SCHEME,
        }
    )
    with sync_playwright() as p:
        browser = launch_browser(p)
        context = browser.new_context()
        page = context.new_page()
        print("A browser window opens: sign in as usual, it closes by itself.")
        with contextlib.suppress(Exception):
            page.goto(launch_url, wait_until="commit")

        # While the user signs in, query launch.php with the browser session
        # without following the redirect: once signed in, the "Location"
        # header holds the token.
        deadline = time.monotonic() + LOGIN_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            try:
                page.wait_for_timeout(2500)
            except Exception:
                raise MoodleTokenError(
                    "Browser window closed before sign-in."
                ) from None
            response = context.request.get(
                launch_url, max_redirects=0, fail_on_status_code=False
            )
            location = response.headers.get("location", "")
            if location.startswith(f"{URL_SCHEME}://"):
                return decode_token(location)
    raise MoodleTokenError(f"No sign-in after {LOGIN_TIMEOUT_SECONDS} seconds.")


def check_token(site_url: str, token: str) -> dict:
    """Call ``core_webservice_get_site_info`` and return the site information."""
    data = urlencode(
        {
            "wstoken": token,
            "wsfunction": "core_webservice_get_site_info",
            "moodlewsrestformat": "json",
        }
    ).encode()
    request = Request(f"{site_url}/webservice/rest/server.php", data=data)
    try:
        with urlopen(request, timeout=30) as response:
            info = json.load(response)
    except (OSError, ValueError) as e:
        # Exceptions can carry the URL, so only report their type.
        raise MoodleTokenError(
            f"Network request failed ({type(e).__name__})."
        ) from None
    if isinstance(info, dict) and "errorcode" in info:
        raise MoodleTokenError(
            f"Moodle API error [{info['errorcode']}]: {info.get('message', '')}"
        )
    return info


def build_mcp_config(site_url: str, token: str) -> dict:
    """Build the ``mcpServers`` block to add to an MCP client."""
    return {
        "mcpServers": {
            "moodle-mcp": {
                "command": "uvx",
                "args": ["moodle-mcp"],
                "env": {
                    "MOODLE_URL": f"{site_url}/webservice/rest/server.php",
                    "MOODLE_TOKEN": token,
                },
            }
        }
    }


def main() -> None:
    ensure_playwright()
    raw_url = (
        sys.argv[1]
        if len(sys.argv) > 1
        else input("Your Moodle URL (e.g. https://moodle.example.com): ")
    )
    site_url = normalize_site_url(raw_url)

    token = get_token(site_url)
    info = check_token(site_url, token)
    print(f"Signed in as {info.get('fullname', '?')} on {info.get('sitename', '?')}.\n")
    print("MCP config to add to your client (see the README):\n")
    print(json.dumps(build_mcp_config(site_url, token), indent=2, ensure_ascii=False))
    print("\nThis block contains your token: do not share it.")


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit("\nInterrupted.")
    except Exception as e:
        sys.exit(f"Error: {e}")
