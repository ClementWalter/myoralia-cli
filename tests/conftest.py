"""Every test runs against a throwaway config dir, no vault broker and no Chrome."""

import pytest

from myoralia import auth


@pytest.fixture(autouse=True)
def hermetic_auth(tmp_path, monkeypatch):
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    # The real broker writes to 1Password and the real Chrome holds real cookies.
    monkeypatch.setattr(auth, "broker_helper", lambda: str(tmp_path / "no-broker"))
    monkeypatch.setattr(auth, "browser_available", lambda: False)
