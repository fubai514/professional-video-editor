import pytest


def test_version_prints_plugin_version(capsys):
    try:
        from pve.cli import main
    except (ModuleNotFoundError, ImportError) as exc:
        pytest.fail(f"pve CLI is not implemented: {exc}")

    assert main(["version"]) == 0
    assert capsys.readouterr().out.strip() == "0.1.0"
