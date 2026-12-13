import pytest

from maxbot.__main__ import main


def test_entrypoint_does_not_print_secrets(monkeypatch, capsys):
    monkeypatch.setenv("MAX_BOT_TOKEN", "super-secret-token")
    monkeypatch.setenv("MAX_WEBHOOK_SECRET", "hook-secret")
    monkeypatch.setenv("BOT_MODE", "polling")
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    monkeypatch.setattr("maxbot.__main__.run_bot", lambda settings, database: None)
    assert main() == 0
    output = capsys.readouterr().out
    assert "super-secret-token" not in output
    assert "hook-secret" not in output
    assert "режим polling" in output


def test_site_mode_does_not_open_local_database(monkeypatch):
    monkeypatch.setenv("MAX_BOT_TOKEN", "token")
    monkeypatch.setenv("APPEALS_ROOT", "D:\\kostroma-appeals")
    monkeypatch.setenv("DATABASE_URL", "postgresql+psycopg://bad:bad@127.0.0.1:1/none")
    monkeypatch.setenv("BOT_MODE", "polling")

    def explode(*args, **kwargs):
        raise AssertionError("локальная база не нужна")

    monkeypatch.setattr("maxbot.__main__.Database", explode)
    monkeypatch.setattr("maxbot.__main__.run_bot", lambda settings, database: None)
    assert main() == 0


def test_entrypoint_without_token_exits_cleanly(monkeypatch, capsys):
    monkeypatch.setenv("MAX_BOT_TOKEN", " ")
    monkeypatch.setenv("DATABASE_URL", "sqlite://")
    assert main() == 0
    output = capsys.readouterr().out
    assert "MAX_BOT_TOKEN не задан" in output
