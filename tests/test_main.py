from __future__ import annotations

from doculens_lite import __main__ as cli


def test_cli_factory_uses_selected_port(monkeypatch):
    captured = {}

    def fake_run(app, **kwargs):
        captured["app"] = app
        captured["kwargs"] = kwargs

    monkeypatch.delenv("DOCULENS_PORT", raising=False)
    monkeypatch.setattr(cli.uvicorn, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["doculens-lite", "--port", "10988"])

    cli.main()

    assert captured["kwargs"]["port"] == 10988
    assert captured["kwargs"]["host"] == "127.0.0.1"
    app = captured["app"]()
    try:
        assert app.state.settings.port == 10988
    finally:
        app.state.task_manager.shutdown()
