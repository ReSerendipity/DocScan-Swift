from __future__ import annotations

from docscan_swift import __main__ as cli


def test_cli_factory_uses_selected_port(monkeypatch):
    captured = {}

    def fake_run(app, **kwargs):
        captured["app"] = app
        captured["kwargs"] = kwargs

    monkeypatch.delenv("DOCSCAN_PORT", raising=False)
    monkeypatch.setattr(cli.uvicorn, "run", fake_run)
    monkeypatch.setattr("sys.argv", ["docscan-swift", "--port", "10988"])

    cli.main()

    assert captured["kwargs"]["port"] == 10988
    assert captured["kwargs"]["host"] == "127.0.0.1"
    app = captured["app"]()
    try:
        assert app.state.settings.port == 10988
    finally:
        app.state.task_manager.shutdown()
