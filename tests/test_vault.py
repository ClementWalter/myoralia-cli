"""The vault contract: where a session is loaded from, saved to, and how sync is reported."""

import json
import sys
from types import SimpleNamespace

import pytest
from click.testing import CliRunner

from myoralia import auth
from myoralia.cli import cli
from myoralia.client import Client

AUTHENTICATED = (
    b'<header id="page-header">Bienvenue Example User <button>Compte</button>'
    b'<a href="../index.php?logout=1">Logout</a></header>'
)
LOGIN_PAGE = b'<form><input type="password" name="pass"></form>'


def session(value):
    return {
        "cookies": [{"name": "PHPSESSID", "value": value, "domain": "myoralia.fr", "path": "/"}],
        "identity": "Example User",
    }


class StubBroker:
    """An executable `claudine-secret` that records its argv and stdin and replies as told."""

    def __init__(self, directory):
        self.directory = directory
        self.path = directory / "claudine-secret"
        self.path.write_text(
            f"#!{sys.executable}\n"
            "import json, pathlib, sys\n"
            "here = pathlib.Path(__file__).parent\n"
            "(here / 'argv.json').write_text(json.dumps(sys.argv[1:]))\n"
            "with open(here / 'operations.log', 'a') as log:\n"
            "    log.write(sys.argv[2] + '\\n')\n"
            "(here / 'stdin.txt').write_text(sys.stdin.read())\n"
            "replies = json.loads((here / 'replies.json').read_text())\n"
            "reply = replies.get(sys.argv[2], {'code': 3, 'body': {}})\n"
            "sys.stdout.write(json.dumps(reply['body']))\n"
            "sys.exit(reply['code'])\n"
        )
        self.path.chmod(0o700)
        self.replies = {}
        self.write()

    def reply(self, operation, body, code=0):
        self.replies[operation] = {"code": code, "body": body}
        self.write()

    def write(self):
        (self.directory / "replies.json").write_text(json.dumps(self.replies))

    @property
    def argv(self):
        return json.loads((self.directory / "argv.json").read_text())

    @property
    def operations(self):
        log = self.directory / "operations.log"
        return log.read_text().split() if log.exists() else []

    @property
    def stdin(self):
        return (self.directory / "stdin.txt").read_text()


@pytest.fixture
def broker(tmp_path, monkeypatch):
    directory = tmp_path / "broker"
    directory.mkdir()
    stub = StubBroker(directory)
    monkeypatch.setattr(auth, "broker_helper", lambda: str(stub.path))
    return stub


@pytest.fixture
def vault_saves(broker):
    broker.reply("save", {"connector": "myoralia", "source": "vault", "pending": False})
    return broker


@pytest.fixture
def vault_write_pending(broker):
    broker.reply("save", {"connector": "myoralia", "source": "pending", "pending": True}, code=3)
    return broker


def write_local(config):
    auth.config_path().parent.mkdir(parents=True, exist_ok=True)
    auth.config_path().write_text(json.dumps(config))


# -- loading ------------------------------------------------------------------ #
def test_vault_session_is_loaded(broker):
    broker.reply("load", session("from-vault"))
    assert auth.read_config()["cookies"][0]["value"] == "from-vault"


def test_vault_wins_over_a_synced_working_copy(broker):
    broker.reply("load", session("from-vault"))
    write_local(session("local"))
    assert auth.read_config()["cookies"][0]["value"] == "from-vault"


def test_pending_working_copy_wins_over_the_vault(broker):
    broker.reply("load", session("from-vault"))
    write_local(session("local"))
    auth.pending_path().touch()
    assert auth.read_config()["cookies"][0]["value"] == "local"


def test_working_copy_is_used_when_the_vault_is_empty(broker):
    write_local(session("local"))
    assert auth.read_config()["cookies"][0]["value"] == "local"


def test_working_copy_is_used_without_a_broker():
    write_local(session("local"))
    assert auth.read_config()["cookies"][0]["value"] == "local"


def test_load_does_not_send_a_session(broker):
    auth.read_config()
    assert broker.stdin == ""


def test_former_session_file_is_migrated():
    auth.config_dir().mkdir(parents=True)
    auth.legacy_path().write_text(json.dumps(session("legacy")))
    auth.read_config()
    assert json.loads(auth.config_path().read_text())["cookies"][0]["value"] == "legacy"


def test_migrated_session_is_pending_for_the_vault(broker):
    auth.config_dir().mkdir(parents=True)
    auth.legacy_path().write_text(json.dumps(session("legacy")))
    auth.read_config()
    assert auth.pending_path().exists()


def test_migrated_session_without_a_broker_is_not_pending():
    auth.config_dir().mkdir(parents=True)
    auth.legacy_path().write_text(json.dumps(session("legacy")))
    auth.read_config()
    assert not auth.pending_path().exists()


def test_migration_never_writes_the_vault(vault_saves):
    auth.config_dir().mkdir(parents=True)
    auth.legacy_path().write_text(json.dumps(session("legacy")))
    auth.read_config()
    assert "save" not in vault_saves.operations


# -- saving: local only, auth-sync is the single vault writer ----------------- #
def test_save_never_writes_the_vault(vault_saves):
    auth.save_session(session("x")["cookies"], "Example User")
    assert vault_saves.operations == []


def test_save_with_a_broker_stays_pending(vault_saves):
    auth.save_session(session("x")["cookies"], "Example User")
    assert auth.pending_path().exists()


def test_save_without_a_broker_is_not_pending():
    auth.save_session(session("x")["cookies"], "Example User")
    assert not auth.pending_path().exists()


def test_save_writes_an_owner_only_working_copy(vault_saves):
    auth.save_session(session("x")["cookies"], "Example User")
    assert auth.config_path().stat().st_mode & 0o777 == 0o600


# -- auth-status / auth-sync -------------------------------------------------- #
def test_auth_status_reports_a_pending_save():
    write_local(session("x"))
    auth.pending_path().touch()
    result = CliRunner().invoke(cli, ["auth-status", "--json"])
    assert json.loads(result.stdout)["source"] == "pending"


def test_auth_status_never_prints_cookies():
    write_local(session("secret-value"))
    assert "secret-value" not in CliRunner().invoke(cli, ["auth-status", "--json"]).output


def test_auth_status_relays_the_broker(broker):
    broker.reply("status", {"connector": "myoralia", "source": "vault", "pending": False})
    result = CliRunner().invoke(cli, ["auth-status", "--json"])
    assert json.loads(result.stdout)["source"] == "vault"


@pytest.fixture
def live_working_copy(monkeypatch):
    """A saved session MyOralia still accepts."""
    write_local(session("valid"))
    auth.pending_path().touch()
    monkeypatch.setattr(
        Client,
        "request",
        lambda self, url, method="GET": SimpleNamespace(content=AUTHENTICATED, headers={}),
    )


def test_auth_sync_sends_the_session_on_stdin(live_working_copy, vault_saves):
    CliRunner().invoke(cli, ["auth-sync"])
    assert json.loads(vault_saves.stdin)["cookies"][0]["value"] == "valid"


def test_auth_sync_keeps_the_session_out_of_argv(live_working_copy, vault_saves):
    CliRunner().invoke(cli, ["auth-sync"])
    assert "valid" not in " ".join(vault_saves.argv)


def test_auth_sync_names_the_connector(live_working_copy, vault_saves):
    CliRunner().invoke(cli, ["auth-sync"])
    assert vault_saves.argv == ["auth", "save", "myoralia"]


def test_auth_sync_reaching_the_vault_exits_zero(live_working_copy, vault_saves):
    assert CliRunner().invoke(cli, ["auth-sync"]).exit_code == 0


def test_auth_sync_reaching_the_vault_clears_pending(live_working_copy, vault_saves):
    CliRunner().invoke(cli, ["auth-sync"])
    assert not auth.pending_path().exists()


def test_auth_sync_still_pending_exits_three(live_working_copy, vault_write_pending):
    assert CliRunner().invoke(cli, ["auth-sync"]).exit_code == 3


def test_auth_sync_without_a_broker_fails(live_working_copy):
    assert "unavailable" in CliRunner().invoke(cli, ["auth-sync"]).output


def test_auth_sync_without_any_session_names_the_fix(vault_saves):
    assert "sign in at https://myoralia.fr" in CliRunner().invoke(cli, ["auth-sync"]).output


@pytest.fixture
def signed_in_chrome(monkeypatch):
    """A Mac whose Chrome holds a fresh session; MyOralia accepts only that one."""
    monkeypatch.setattr(auth, "browser_available", lambda: True)
    monkeypatch.setattr(
        auth, "chrome_cookies", lambda cookie_file=None: session("fresh")["cookies"]
    )

    def request(self, url, method="GET"):
        fresh = self.session.cookies.get("PHPSESSID") == "fresh"
        return SimpleNamespace(content=AUTHENTICATED if fresh else LOGIN_PAGE, headers={})

    monkeypatch.setattr(Client, "request", request)


def test_auth_sync_refreshes_an_expired_session_from_chrome(signed_in_chrome, vault_saves):
    write_local(session("expired"))
    CliRunner().invoke(cli, ["auth-sync"])
    assert json.loads(vault_saves.stdin)["cookies"][0]["value"] == "fresh"


# -- session resolution ------------------------------------------------------- #
def test_expired_saved_session_is_replaced_by_chrome(signed_in_chrome):
    write_local(session("expired"))
    with Client() as client:
        client.accounts()
    assert auth.read_config()["cookies"][0]["value"] == "fresh"


def test_chrome_refresh_never_writes_the_vault(signed_in_chrome, vault_saves):
    write_local(session("expired"))
    with Client() as client:
        client.accounts()
    assert "save" not in vault_saves.operations


def test_chrome_refresh_leaves_the_session_pending(signed_in_chrome, vault_saves):
    write_local(session("expired"))
    with Client() as client:
        client.accounts()
    assert auth.pending_path().exists()


def test_connect_never_writes_the_vault(signed_in_chrome, vault_saves):
    CliRunner().invoke(cli, ["connect"])
    assert "save" not in vault_saves.operations


def test_no_saved_session_imports_chrome(signed_in_chrome):
    with Client() as client:
        client.accounts()
    assert auth.read_config()["cookies"][0]["value"] == "fresh"


def test_valid_saved_session_is_not_rewritten(live_working_copy):
    before = auth.config_path().read_bytes()
    with Client() as client:
        client.accounts()
    assert auth.config_path().read_bytes() == before


def test_expired_session_without_chrome_names_auth_sync(monkeypatch):
    write_local(session("expired"))
    monkeypatch.setattr(
        Client,
        "request",
        lambda self, url, method="GET": SimpleNamespace(content=LOGIN_PAGE, headers={}),
    )
    with pytest.raises(auth.SessionExpired, match="myoralia auth-sync"):
        with Client() as client:
            client.accounts()


def test_unrecognized_page_names_its_title(live_working_copy, monkeypatch):
    monkeypatch.setattr(
        Client,
        "request",
        lambda self, url, method="GET": SimpleNamespace(
            content=b"<title>Maintenance</title>", headers={}
        ),
    )
    result = CliRunner().invoke(cli, ["accounts", "list"])
    assert "Maintenance" in result.output
