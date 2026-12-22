"""What every process opens at its start."""

from pathlib import Path

from desk.context import open_context


def test_context_puts_everything_under_the_home_of_the_configuration(tmp_path: Path):
    config = tmp_path / "config" / "desk.toml"
    config.parent.mkdir()
    config.write_text("[paper]\nbalance = 2000\n", encoding="utf-8")
    (tmp_path / ".env").write_text("DESK_ALERT_URL=https://ntfy.sh/x\n", encoding="utf-8")
    with open_context(config) as ctx:
        assert ctx.settings.paper.balance == 2000
        assert ctx.secrets.alert_url == "https://ntfy.sh/x"
        assert ctx.db.path == tmp_path / "var" / "desk.db"
        assert ctx.state_dir == tmp_path / "var"
        assert ctx.store.root == tmp_path / "data" / "bars"


def test_a_separate_state_directory_keeps_a_replay_away_from_the_real_journal(tmp_path: Path):
    config = tmp_path / "config" / "desk.toml"
    with open_context(config, state=tmp_path / "var" / "replay") as ctx:
        assert ctx.db.path == tmp_path / "var" / "replay" / "desk.db"
        assert ctx.state_dir == tmp_path / "var" / "replay"
