import pytest
from sqlalchemy import create_engine, inspect, insert

import publication.publication_cli as cli
from publication.publication_migrations import runner


@pytest.mark.parametrize("state", ["empty", "current", "future"])
def test_schema_status_reports_versions_without_startup_initialization(state, monkeypatch, capsys):
    engine = create_engine("sqlite://")
    try:
        if state != "empty":
            runner.migrate(engine)
        if state == "future":
            with engine.begin() as conn:
                conn.execute(insert(runner.versions).values(version=99, name="future"))
        tables_before = inspect(engine).get_table_names()
        monkeypatch.setattr(cli, "get_engine", lambda: engine)
        monkeypatch.setattr("sys.argv", ["publication_cli.py", "schema-status"])
        monkeypatch.setattr(engine, "dispose", lambda: None)

        def unexpected_initialize(_):
            pytest.fail("schema-status must not use application startup initialization")

        monkeypatch.setattr(cli, "initialize", unexpected_initialize)
        if state == "current":
            cli.main()
            output = capsys.readouterr().out
        else:
            with pytest.raises(SystemExit) as caught:
                cli.main()
            assert caught.value.code == 1
            output = capsys.readouterr().err
        assert f"current version: {dict(empty='none', current=1, future=99)[state]}" in output
        assert "expected version: 1" in output
        assert inspect(engine).get_table_names() == tables_before
    finally:
        monkeypatch.undo()
        engine.dispose()
