import pytest


@pytest.fixture(autouse=True)
def _isolated_spend_ledger(tmp_path, monkeypatch):
    """Never let tests write fake Anthropic spend into the real ~/.paca_spend.json."""
    monkeypatch.setenv("PACA_SPEND_FILE", str(tmp_path / "paca_spend.json"))
