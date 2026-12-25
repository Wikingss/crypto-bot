"""Settings: safe defaults, hard caps that no file can lift, secrets that never leak."""

import re
from pathlib import Path

import pytest

from desk.config import ConfigError, Secrets, load
from desk.risk import HIGHEST, HIGHEST_RISKY, RISKY, RiskLimits

REPO = Path(__file__).parents[1]


def write(tmp_path: Path, text: str) -> Path:
    path = tmp_path / "desk.toml"
    path.write_text(text, encoding="utf-8")
    return path


def test_the_defaults_are_those_of_the_specification():
    limits = RiskLimits()
    assert (limits.per_trade, limits.open_total) == (0.0025, 0.005)
    assert (limits.daily_loss, limits.drawdown) == (0.01, 0.05)


def test_the_shipped_configuration_is_valid():
    settings = load(REPO / "config" / "desk.toml")
    assert settings.risk == RiskLimits()
    assert settings.api.host == "127.0.0.1"


def test_the_risky_line_of_the_shipped_configuration_works_as_soon_as_its_mark_is_gone(tmp_path):
    """No other line of the file may hold the careful numbers against it."""
    shipped = (REPO / "config" / "desk.toml").read_text(encoding="utf-8")
    assert shipped.count("\n# risky = true ") == 1
    limits = load(write(tmp_path, shipped.replace("\n# risky = true ", "\nrisky = true "))).risk
    assert limits == RiskLimits(risky=True)


def test_the_numbers_told_in_the_shipped_configuration_are_those_in_force():
    shipped = (REPO / "config" / "desk.toml").read_text(encoding="utf-8")
    for name in ("per_trade", "open_total", "daily_loss", "drawdown"):
        [told] = re.findall(
            rf"^# {name} = [\d.]+ +# +([\d.]+) +([\d.]+) +\| +([\d.]+) +([\d.]+) ", shipped, re.M
        )
        usual = getattr(RiskLimits(), name), HIGHEST[name], RISKY[name], HIGHEST_RISKY[name]
        assert tuple(map(float, told)) == usual


def test_the_mark_that_an_editor_puts_before_the_text_is_no_part_of_it(tmp_path):
    """Notepad can write one, and nobody can see it."""
    path = write(tmp_path, "\ufeff[risk]\ncapital = 5000\n")
    assert load(path).risk.capital == 5000
    secrets = tmp_path / ".env"
    secrets.write_text("\ufeffDESK_ALERT_URL=https://ntfy.sh/x\n", encoding="utf-8")
    assert Secrets.load(secrets, {}).alert_url == "https://ntfy.sh/x"


def test_a_missing_file_means_defaults(tmp_path):
    assert load(tmp_path / "none.toml").risk == RiskLimits()


@pytest.mark.parametrize(
    "line",
    [
        "per_trade = 0.02",  # above the hard cap
        "per_trade = 0.006\nopen_total = 0.005",  # one trade larger than everything together
        "open_total = 0.02\ndaily_loss = 0.01",  # open risk alone could break the daily limit
        "daily_loss = 0.03\ndrawdown = 0.02",
        "drawdown = 0.5",
        "margin = 0.6",
        "per_trade = 0",
        "per_trade = nan",
        "martingale = true",  # unknown keys are typing errors, not wishes
    ],
)
def test_unsafe_limits_are_refused(tmp_path, line):
    with pytest.raises(ConfigError, match="risk"):
        load(write(tmp_path, f"[risk]\n{line}\n"))


def test_the_risky_mode_is_one_line_with_numbers_of_its_own(tmp_path):
    """The owner asked for it, for the demo: up to a third of the account in a day."""
    limits = load(write(tmp_path, "[risk]\nrisky = true\n")).risk
    assert (limits.per_trade, limits.open_total) == (0.10, 0.30)
    assert (limits.daily_loss, limits.drawdown, limits.margin) == (0.30, 1.0, 0.9)
    assert (limits.positions, limits.trades_per_day) == (4, 12)
    assert not RiskLimits().risky
    assert RiskLimits().margin == 0.5
    assert load(write(tmp_path, "[risk]\nrisky = false\n")).risk == RiskLimits()


def test_a_number_of_the_owner_counts_in_the_risky_mode_too(tmp_path):
    limits = load(write(tmp_path, "[risk]\nrisky = true\nper_trade = 0.05\ndrawdown = 0.6\n")).risk
    assert (limits.per_trade, limits.daily_loss, limits.drawdown) == (0.05, 0.30, 0.6)


@pytest.mark.parametrize(
    "line", ["per_trade = 0.11", "open_total = 0.36", "daily_loss = 0.36", "drawdown = 1.01", "margin = 0.95"]
)
def test_the_risky_mode_has_hard_caps_as_well(tmp_path, line):
    with pytest.raises(ConfigError, match=f"{line.split()[0]}.*najwyzej"):
        load(write(tmp_path, f"[risk]\nrisky = true\n{line}\n"))


def test_a_number_above_the_cap_says_which_one_and_that_there_is_a_risky_mode(tmp_path):
    with pytest.raises(ConfigError, match=r"risk\.per_trade: najwyzej 0\.01 \(bez risky = true\)$"):
        load(write(tmp_path, "[risk]\nper_trade = 0.05\n"))


@pytest.mark.parametrize("value", ["1", '"tak"', "2", '"true"'])
def test_the_risky_mode_takes_nothing_but_true_or_false(tmp_path, value):
    with pytest.raises(ConfigError, match="risky"):
        load(write(tmp_path, f"[risk]\nrisky = {value}\n"))


def test_the_file_cannot_switch_on_order_sending(tmp_path):
    with pytest.raises(ConfigError):
        load(write(tmp_path, 'mode = "DEMO"\n'))


def test_the_dashboard_is_never_exposed_to_the_network(tmp_path):
    with pytest.raises(ConfigError, match="host"):
        load(write(tmp_path, '[api]\nhost = "0.0.0.0"\n'))


def test_names_at_the_broker_are_given_for_markets_that_exist(tmp_path):
    assert load(write(tmp_path, '[symbols]\nXAUUSD = "GOLD.x"\n')).symbols == {"XAUUSD": "GOLD.x"}


@pytest.mark.parametrize(
    ("line", "said"),
    [
        ('XAUUDS = "GOLD.x"', "XAUUDS.*XAUUSD"),  # a slip of the pen, answered with the names that exist
        ('GOLD = "XAUUSD"', "GOLD"),
        ('XAUUSD = " "', "XAUUSD"),
        ('XAUUSD = "GOLD.x"\nXAGUSD = "GOLD.x"', r"GOLD\.x"),  # silver traded with the prices of gold
    ],
)
def test_a_wrong_name_of_a_market_is_noticed_at_once(tmp_path, line, said):
    with pytest.raises(ConfigError, match=rf"symbols.*{said}"):
        load(write(tmp_path, f"[symbols]\n{line}\n"))


def test_a_broken_file_is_reported_with_its_name(tmp_path):
    with pytest.raises(ConfigError, match=r"desk\.toml"):
        load(write(tmp_path, "[risk\n"))


def test_secrets_come_from_the_env_file_and_the_environment_wins(tmp_path):
    env = tmp_path / ".env"
    env.write_text(
        "# komentarz\nANTHROPIC_API_KEY='from-file'\n\nDESK_ALERT_URL = https://ntfy.sh/x # nie komentarz\n",
        encoding="utf-8",
    )
    secrets = Secrets.load(env, environ={})
    assert secrets.anthropic_api_key == "from-file"
    assert secrets.alert_url == "https://ntfy.sh/x # nie komentarz"
    assert Secrets.load(env, environ={"ANTHROPIC_API_KEY": "from-shell"}).anthropic_api_key == "from-shell"
    assert Secrets.load(tmp_path / "none", environ={}).anthropic_api_key == ""


def test_secrets_do_not_appear_when_printed(tmp_path):
    secrets = Secrets.load(tmp_path / "none", environ={"ANTHROPIC_API_KEY": "sk-very-secret"})
    assert "very-secret" not in repr(secrets)
    assert "very-secret" not in str(secrets)
