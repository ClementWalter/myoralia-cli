"""Noninteractive commands with JSON stdout and actionable stderr failures."""

import json
import logging
import sys

import click

from . import __version__, auth, parsing
from .client import SECTIONS, Client
from .documents_cli import documents
from .output import account_option, emit, json_option

log = logging.getLogger("myoralia")
CONTEXT = {"help_option_names": ["-h", "--help"]}


@click.group(
    context_settings=CONTEXT,
    invoke_without_command=True,
    epilog=(
        "\b\n"
        "Examples:\n"
        "  myoralia connect\n"
        "  myoralia whoami --json\n"
        "  myoralia auth-status --json\n"
        "  myoralia accounts list --json\n"
        "  myoralia documents list --json"
    ),
)
@click.version_option(__version__, prog_name="myoralia")
@click.pass_context
def cli(ctx):
    """Read your MyOralia account with Chrome's session, or the vault's on a machine without one."""
    if ctx.invoked_subcommand is None:
        click.echo(ctx.get_help())


@cli.command(
    epilog=(
        "\b\n"
        "Examples:\n"
        "  myoralia login --browser chrome\n"
        "  myoralia login --cookie-stdin < cookies.json\n"
        "  myoralia login --cdp-url http://localhost:9222 --json"
    ),
)
@click.option("--browser", type=click.Choice(["chrome"]), default="chrome", show_default=True)
@click.option(
    "--cookie-file",
    type=click.Path(exists=True, dir_okay=False),
    help="Chrome Cookies database for another profile.",
)
@click.option("--cookie-stdin", is_flag=True, help="Read a Chrome cookie JSON export from stdin.")
@click.option(
    "--cdp-url", envvar="MYORALIA_CDP_URL", help="Existing local Chrome DevTools endpoint."
)
@json_option
def login(browser, cookie_file, cookie_stdin, cdp_url, as_json):
    """Validate Chrome authentication before saving it locally."""
    if sum(bool(value) for value in (cookie_file, cookie_stdin, cdp_url)) > 1:
        raise click.UsageError("Choose only one of --cookie-file, --cookie-stdin, --cdp-url.")
    if cookie_stdin:
        if sys.stdin.isatty():
            raise click.UsageError("Pipe cookie JSON: myoralia login --cookie-stdin < cookies.json")
        try:
            cookies = auth.normalize_cookies(json.load(sys.stdin))
        except ValueError as exc:
            raise click.ClickException("Invalid cookie JSON on stdin.") from exc
    elif cdp_url:
        cookies = auth.cdp_cookies(cdp_url)
    else:
        log.info("Reading MyOralia cookies from Chrome…")
        cookies = auth.chrome_cookies(cookie_file)
    save_validated(cookies, as_json)


@cli.command(
    epilog="\b\nExamples:\n  myoralia connect\n  myoralia connect --json",
)
@json_option
def connect(as_json):
    """Import the MyOralia session of the signed-in Chrome, validate it, and save it.

    Sign in at https://myoralia.fr in Chrome first, and run it again after the
    website signs you out.
    """
    log.info("Reading MyOralia cookies from Chrome…")
    save_validated(auth.chrome_cookies(), as_json)


def save_validated(cookies, as_json):
    """Save cookies only once the live account accepts them; a failure keeps the old session."""
    with Client(cookies) as client:
        identity = client.whoami()
    auth.save_session(cookies, identity["name"])
    emit({"authenticated": True, **identity}, as_json)


@cli.command(epilog="\b\nExamples:\n  myoralia logout --json")
@json_option
def logout(as_json):
    """Remove local CLI credentials; the Chrome website and the vault copy stay."""
    auth.forget_local()
    emit({"authenticated": False, "scope": "local-cli"}, as_json)


@cli.command(epilog="\b\nExamples:\n  myoralia whoami\n  myoralia whoami --json")
@json_option
def whoami(as_json):
    """Verify the current session against MyOralia."""
    with Client() as client:
        emit(client.whoami(), as_json)


@cli.command(epilog="\b\nExamples:\n  myoralia doctor --json")
@json_option
def doctor(as_json):
    """Check local credential permissions and live authentication."""
    with Client() as client:
        data = client.whoami()
    # A session loaded from the vault has no working copy on this machine.
    path = auth.config_path()
    mode = path.stat().st_mode & 0o777 if path.exists() else None
    if mode is not None and mode & 0o077:
        raise click.ClickException(
            "Session file is readable by other users; rerun `myoralia connect`."
        )
    emit(
        {
            "ok": True,
            "session_permissions": oct(mode) if mode is not None else None,
            "account_count": len(data["accounts"]),
        },
        as_json,
    )


@cli.command(
    "auth-status", epilog="\b\nExamples:\n  myoralia auth-status\n  myoralia auth-status --json"
)
@json_option
def auth_status(as_json):
    """Where the saved session lives: vault, pending or local (no secrets, no network)."""
    meta = auth.status()
    if as_json:
        click.echo(json.dumps(meta))
    else:
        click.echo(
            f"{meta['source']}; pending={meta['pending']}; local={meta['local']}; "
            f"browser={meta['browser']}"
        )


@cli.command("auth-sync", epilog="\b\nExamples:\n  myoralia auth-sync")
def auth_sync():
    """Validate the session (refreshing it from Chrome when expired) and push it to the vault.

    Exits 3 while the vault write is still pending (e.g. 1Password was not unlocked).
    """
    config = fresh_session()
    meta = auth.sync_to_vault(config)
    if not meta:
        raise click.ClickException(
            "Vault broker `claudine-secret` unavailable; the local session is kept."
        )
    click.echo(json.dumps(meta))
    if meta.get("pending"):
        raise click.exceptions.Exit(3)


def fresh_session():
    """The working copy if MyOralia still accepts it, else Chrome's session, saved locally."""
    config = auth.local_config()
    if config:
        try:
            cookies = auth.normalize_cookies(config)
            with Client(cookies) as client:
                client.expected_identity = config.get("identity")
                client.whoami()
            return {**config, "cookies": cookies}
        except auth.SessionExpired:
            if not auth.browser_available():
                raise
    elif not auth.browser_available():
        raise click.ClickException("No MyOralia session on this machine. " + auth.reconnect_hint())
    log.info("Reading MyOralia cookies from Chrome…")
    cookies = auth.chrome_cookies()
    with Client(cookies) as client:
        client.expected_identity = config.get("identity")
        identity = client.whoami()["name"]
    config = {"cookies": cookies, "identity": identity}
    auth.pending_path().touch(mode=0o600)
    auth.write_local(config)
    return config


@cli.group(epilog="\b\nExamples:\n  myoralia accounts list --json")
def accounts():
    """Discover stable account IDs."""


@accounts.command(
    "list", epilog="\b\nExamples:\n  myoralia accounts list\n  myoralia accounts list --json"
)
@json_option
def accounts_list(as_json):
    """List properties available to the signed-in user."""
    with Client() as client:
        emit(client.accounts(), as_json)


@cli.command(
    "statement",
    epilog=(
        "\b\n"
        "Examples:\n"
        "  myoralia statement --json\n"
        "  myoralia statement --from 2026-01-01 --to 2026-06-30 --json"
    ),
)
@account_option
@click.option("--from", "date_from", type=click.DateTime(formats=["%Y-%m-%d"]))
@click.option("--to", "date_to", type=click.DateTime(formats=["%Y-%m-%d"]))
@json_option
def statement(account, date_from, date_to, as_json):
    """Read transactions and the website's balance, including future-dated entries.

    Date filters restrict transactions only; balance_label remains the website total.
    """
    if date_from and date_to and date_from > date_to:
        raise click.UsageError("--from must be on or before --to.")
    with Client() as client:
        data = parsing.statement(client.section("statement", account))
    data["transactions"] = [
        row
        for row in data["transactions"]
        if (not date_from or row["date"] >= date_from.date().isoformat())
        and (not date_to or row["date"] <= date_to.date().isoformat())
    ]
    emit(data, as_json)


cli.add_command(documents)


def section_command(name):
    @cli.command(
        name,
        help=f"Read the {name} section.",
        epilog=f"\b\nExamples:\n  myoralia {name}\n  myoralia {name} --account ACCOUNT_ID --json",
    )
    @account_option
    @json_option
    def read_section(account, as_json):
        with Client() as client:
            emit(parsing.content(client.section(name, account)), as_json)


for section in SECTIONS.keys() - {"documents", "useful-documents", "statement"}:
    section_command(section)


def main():
    logging.basicConfig(level=logging.INFO, format="%(message)s", stream=sys.stderr)
    try:
        cli()
    except OSError as exc:
        log.error("Local file operation failed: %s", exc.strerror)
        raise SystemExit(1) from exc


if __name__ == "__main__":
    main()
