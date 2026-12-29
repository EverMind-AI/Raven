"""Keep the Rune native launcher and the Python CLI sign-in contract in sync."""

from pathlib import Path

from typer.main import get_command

from raven.cli import serve_commands

REPO = Path(__file__).resolve().parents[1]


def test_rune_uses_the_cli_single_use_link() -> None:
    import typer

    gateway = (REPO / "desktop/rune/src/gateway.rs").read_text(encoding="utf-8")
    app = typer.Typer()
    serve_commands.register(app)
    web = get_command(app).commands["web"]
    assert any("--print-url" in param.opts for param in web.params)
    assert '.args(["web", "--print-url"])' in gateway
    assert "/auth/exchange" in gateway
    assert "/rpc" in gateway
