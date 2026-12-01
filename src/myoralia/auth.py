"""MyOralia sessions: the signed-in Chrome's on a Mac, the vault's on a machine without one.

A session is ``{"cookies": [...], "identity": "<account holder>"}``. Its working
copy is ``~/.config/myoralia-cli/config.json`` (chmod 600, written atomically);
the ``claudine-secret auth`` broker mirrors it in the 1Password vault so any
machine can load it. Only ``myoralia auth-sync`` writes the vault (a Touch ID
prompt); every other save is local, and a ``config.pending`` marker sits next to
the working copy until auth-sync pushes it.
"""

import glob
import json
import logging
import os
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from urllib.parse import urlparse
from urllib.request import urlopen

import click
import websocket

log = logging.getLogger(__name__)

ORIGIN = "https://myoralia.fr"
CONNECTOR = "myoralia"
# How to get a session back, phrased for a terminal and for Claude Desktop,
# where `connect` is a tool. The keychain prompt is named because denying it
# looks exactly like being signed out.
RECONNECT = (
    "Sign in at https://myoralia.fr in Chrome, then run `myoralia connect` (the "
    "`connect` tool in Claude). If macOS asks to let `security` use the "
    '"Chrome Safe Storage" keychain item, click Always Allow.'
)
# A machine without Chrome (a Linux box) only loads what a Mac saved to the vault.
REMOTE_RECONNECT = (
    "This machine has no Chrome session to import. On the Mac, sign in at "
    "https://myoralia.fr in Chrome, then run `myoralia auth-sync` there; this "
    "machine then loads the session from the vault."
)
# Cookie stores browser_cookie3 reads, on macOS and on Linux.
CHROME_COOKIE_GLOBS = (
    "~/Library/Application Support/Google/Chrome/*/Cookies",
    "~/.config/google-chrome/*/Cookies",
    "~/.config/chromium/*/Cookies",
)


class SessionExpired(click.ClickException):
    """An expired provider session requires login before more downloads are attempted."""


def browser_available():
    """Whether this machine has a Chrome cookie store to import a session from."""
    return any(glob.glob(os.path.expanduser(pattern)) for pattern in CHROME_COOKIE_GLOBS)


def reconnect_hint():
    """The fix for a missing or expired session on this machine."""
    return RECONNECT if browser_available() else REMOTE_RECONNECT


def config_dir():
    root = Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config"))
    return root / "myoralia-cli"


def config_path():
    return config_dir() / "config.json"


def pending_path():
    return config_path().with_suffix(".pending")


def legacy_path():
    """The working copy's former name, migrated to ``config.json`` on first read."""
    return config_dir() / "session.json"


def normalize_cookies(value):
    """Preserve cookie scope while rejecting unrelated or expired browser credentials."""
    rows = value.get("cookies") if isinstance(value, dict) else value
    if not isinstance(rows, list):
        raise click.ClickException('Expected a Chrome cookie JSON array or {"cookies": [...]}.')
    result = []
    for row in rows:
        if not isinstance(row, dict):
            raise click.ClickException("Invalid cookie record.")
        domain = row.get("domain", "")
        if not isinstance(domain, str):
            raise click.ClickException("Cookie domain must be a string.")
        if domain.lstrip(".") != "myoralia.fr":
            continue
        if not all(isinstance(row.get(key), str) for key in ("name", "value", "path")):
            raise click.ClickException(
                "Cookies require string name, value, domain and path fields."
            )
        expires = row.get("expires", -1)
        if not isinstance(expires, (float, int)):
            raise click.ClickException("Cookie expiry must be a number.")
        if expires > 0 and expires <= time.time():
            continue
        result.append({key: row[key] for key in ("name", "value", "domain", "path")})
    if not any(row["name"] == "PHPSESSID" for row in result):
        raise SessionExpired("No live MyOralia session cookie. " + reconnect_hint())
    return result


def chrome_cookies(cookie_file=None):
    import browser_cookie3

    try:
        jar = browser_cookie3.chrome(cookie_file=cookie_file, domain_name="myoralia.fr")
    except Exception as exc:
        # Provider errors can contain local credential details.
        raise click.ClickException(
            "Could not read Chrome cookies. "
            + reconnect_hint()
            + " From a terminal, login --cdp-url or login --cookie-stdin also work."
        ) from exc
    return normalize_cookies(
        [
            {
                "name": c.name,
                "value": c.value,
                "domain": c.domain,
                "path": c.path,
                "expires": c.expires or -1,
            }
            for c in jar
        ]
    )


def cdp_cookies(endpoint):
    """Read only this site's cookies from an existing local Chrome DevTools connection."""
    parsed = urlparse(endpoint)
    if parsed.scheme != "http" or parsed.hostname not in {"localhost", "127.0.0.1", "::1"}:
        raise click.ClickException("--cdp-url must be a local http Chrome DevTools endpoint.")
    try:
        with urlopen(endpoint.rstrip("/") + "/json/list", timeout=10) as response:
            targets = json.load(response)
        target = next(
            t
            for t in targets
            if t.get("type") == "page" and urlparse(t.get("url", "")).hostname == "myoralia.fr"
        )
        address = target["webSocketDebuggerUrl"]
        if urlparse(address).hostname not in {"localhost", "127.0.0.1", "::1"}:
            raise ValueError("Non-local debugger")
        connection = websocket.create_connection(address, timeout=10, suppress_origin=True)
        try:
            connection.send(
                json.dumps(
                    {
                        "id": 1,
                        "method": "Network.getCookies",
                        "params": {"urls": [ORIGIN + "/", ORIGIN + "/extranet/"]},
                    }
                )
            )
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                reply = json.loads(connection.recv())
                if reply.get("id") == 1:
                    return normalize_cookies(reply.get("result", {}))
            raise TimeoutError
        finally:
            connection.close()
    except (OSError, ValueError, KeyError, StopIteration, websocket.WebSocketException) as exc:
        raise click.ClickException(
            "Cannot read MyOralia from Chrome DevTools. Open a signed-in MyOralia tab "
            "in the Chrome instance listening at --cdp-url."
        ) from exc


def broker_helper():
    """Path of the optional `claudine-secret` vault broker."""
    return shutil.which("claudine-secret") or str(Path.home() / ".local/bin/claudine-secret")


def auth_broker(operation, config=None):
    """Talk to the vault broker; the session travels on stdin, never in argv.

    Returns ``{}`` when the broker is missing, fails, or holds nothing.
    """
    args = [broker_helper(), "auth", operation, CONNECTOR]
    if operation == "status":
        args.append("--json")
    try:
        result = subprocess.run(
            args,
            input=json.dumps(config) if config is not None else None,
            capture_output=True,
            text=True,
            timeout=60,
        )
    except (OSError, subprocess.SubprocessError):
        return {}
    # Exit 3 is the broker's "pending / not available" answer, still with metadata.
    if result.returncode not in (0, 3) or not result.stdout.strip():
        return {}
    if operation == "load" and result.returncode != 0:
        return {}
    try:
        payload = json.loads(result.stdout)
    except ValueError:
        return {}
    return payload if isinstance(payload, dict) else {}


def local_config():
    """The working copy, migrating the former ``session.json`` name; ``{}`` when absent."""
    path, legacy = config_path(), legacy_path()
    if not path.exists() and legacy.exists():
        os.replace(legacy, path)
        # The migrated copy has never reached the vault.
        mark_pending()
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def read_config():
    """A local save not yet in the vault first, then the vault, then the working copy."""
    if pending_path().exists():
        data = local_config()
        if data:
            return data
    vault = auth_broker("load")
    if vault.get("cookies"):
        return vault
    return local_config()


def saved_session():
    """The saved session with validated cookies, or ``{}`` when none is usable."""
    data = read_config()
    try:
        data["cookies"] = normalize_cookies(data)
    except click.ClickException:
        return {}
    return data


def load_session():
    session = saved_session()
    if not session:
        raise click.ClickException("Not connected to MyOralia. " + reconnect_hint())
    return session


def write_local(config):
    """Atomic chmod-600 write of the working copy."""
    path = config_path()
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".auth-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as stream:
            json.dump(config, stream, ensure_ascii=False)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    finally:
        Path(temporary).unlink(missing_ok=True)
    legacy_path().unlink(missing_ok=True)


def sync_to_vault(config):
    """Push the session to the vault; returns the broker's metadata (``{}`` if unreachable).

    The pending marker is cleared only once the vault holds the session.
    """
    if not Path(broker_helper()).exists():
        # No vault on this machine: the working copy is the source.
        pending_path().unlink(missing_ok=True)
        return {}
    meta = auth_broker("save", config)
    if meta.get("source") == "vault" and not meta.get("pending"):
        pending_path().unlink(missing_ok=True)
    return meta


def mark_pending():
    """Flag the working copy as newer than the vault; without a broker it is the only copy."""
    if Path(broker_helper()).exists():
        pending_path().parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        pending_path().touch(mode=0o600)
    else:
        pending_path().unlink(missing_ok=True)


def save_session(cookies, identity):
    """Save the working copy only; `myoralia auth-sync` is the single vault writer."""
    # Marked first, so a crash mid-write never leaves a newer copy looking synced.
    mark_pending()
    write_local({"cookies": cookies, "identity": identity})
    if pending_path().exists():
        log.info(
            "MyOralia session saved locally; run `myoralia auth-sync` to store it in the vault."
        )


def forget_local():
    """Remove the working copy, its former name and the pending marker."""
    for path in (config_path(), legacy_path(), pending_path()):
        path.unlink(missing_ok=True)


def status():
    """Where the session lives, without secrets."""
    meta = auth_broker("status") or {
        "connector": CONNECTOR,
        "source": "local" if config_path().exists() or legacy_path().exists() else "none",
        "pending": False,
        "last_sync": None,
    }
    meta["local"] = config_path().exists() or legacy_path().exists()
    meta["browser"] = browser_available()
    if pending_path().exists():
        meta.update(source="pending", pending=True)
    return meta
