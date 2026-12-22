"""Settings from `config/desk.toml`, secrets from `.env`.

Two things are deliberately not settings. The hard caps on risk live in `desk.risk`. And sending
orders is not a line in a file: it is switched on by hand with `desk mode demo`, after the checks.
"""

from __future__ import annotations

import os
import tomllib
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator

from desk.markets import MARKETS
from desk.risk import RiskLimits

OPUS = "claude-opus-5-6"
#: Some editors on Windows put an invisible mark before the text, and it belongs to nothing.
_TEXT = "utf-8-sig"


class ConfigError(RuntimeError):
    """The configuration is unusable; the desk does not start on guesses."""


class _Section(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Paths(_Section):
    data: str = "data"
    state: str = "var"


class BrokerSettings(_Section):
    terminal: str = "C:/MT5/terminal64.exe"
    login: int = Field(0, ge=0)
    """Number of the demo account. The desk trades on this account only; 0 means not chosen yet."""
    server: str = ""
    magic: int = Field(26_122_200, gt=0)
    """Stamp on every order of the desk."""


class PaperSettings(_Section):
    balance: float | None = Field(None, ge=100)
    """What the simulated account of DRY_RUN begins with, in the currency of the demo account. Without it
    the simulation begins with as much as the demo account has."""


class AiSettings(_Section):
    enabled: bool = True
    daily_usd: float = Field(0.5, ge=0, le=20)
    monthly_usd: float = Field(5.0, ge=0, le=200)
    researcher: str = OPUS
    scientist: str = OPUS
    auditor: str = OPUS


class ApiSettings(_Section):
    host: str = "127.0.0.1"
    port: int = Field(8000, ge=1024, le=65535)

    @field_validator("host")
    @classmethod
    def _local(cls, value: str) -> str:
        if value not in ("127.0.0.1", "localhost", "::1"):
            raise ValueError("panel moze sluchac tylko lokalnie; dostep z zewnatrz daje Tailscale")
        return value


class Settings(_Section):
    paths: Paths = Paths()
    broker: BrokerSettings = BrokerSettings()
    paper: PaperSettings = PaperSettings()
    risk: RiskLimits = RiskLimits()
    ai: AiSettings = AiSettings()
    api: ApiSettings = ApiSettings()
    symbols: dict[str, str] = {}
    """Broker names given by hand, for symbols that are not recognised: {"XAUUSD": "GOLD.x"}."""
    home: Path = Field(Path(), exclude=True)

    @field_validator("symbols")
    @classmethod
    def _of_real_markets(cls, value: dict[str, str]) -> dict[str, str]:
        if strange := [name for name in value if name not in MARKETS]:
            raise ValueError(f"nieznany rynek {', '.join(strange)}, mozliwe: {', '.join(MARKETS)}")
        if empty := [name for name, symbol in value.items() if not symbol.strip()]:
            raise ValueError(f"brak nazwy u brokera: {', '.join(empty)}")
        if twice := [symbol for symbol, times in Counter(value.values()).items() if times > 1]:
            raise ValueError(f"jedna nazwa u brokera dla dwoch rynkow: {', '.join(twice)}")
        return value

    @property
    def data_dir(self) -> Path:
        return self.home / self.paths.data

    @property
    def state_dir(self) -> Path:
        return self.home / self.paths.state


def load(path: Path) -> Settings:
    """Read the settings file; a missing file means the safe defaults."""
    path = Path(path).resolve()
    try:
        raw = tomllib.loads(path.read_text(encoding=_TEXT)) if path.exists() else {}
        return Settings.model_validate({**raw, "home": path.parent.parent})
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"{path.name}: niepoprawny plik TOML: {exc}") from exc
    except ValidationError as exc:
        problems = "; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors())
        raise ConfigError(f"{path.name}: {problems}") from exc


@dataclass(frozen=True, repr=False)
class Secrets:
    anthropic_api_key: str = field(default="", metadata={"env": "ANTHROPIC_API_KEY"})
    alert_url: str = field(default="", metadata={"env": "DESK_ALERT_URL"})
    """Address that shows a push message on the phone, e.g. a private ntfy topic."""
    ping_url: str = field(default="", metadata={"env": "DESK_PING_URL"})
    """Address called while everything is fine; the service behind it raises the alarm when calls stop."""

    @classmethod
    def load(cls, path: Path, environ: Mapping[str, str] = os.environ) -> Secrets:
        values: dict[str, str] = {}
        if path.exists():
            for line in path.read_text(encoding=_TEXT).splitlines():
                name, separator, value = line.strip().partition("=")
                if separator and not name.startswith("#"):
                    values[name.strip()] = value.strip().strip("'\"")
        return cls(
            **{
                f.name: environ.get(f.metadata["env"]) or values.get(f.metadata["env"], "")
                for f in fields(cls)
            }
        )

    def __repr__(self) -> str:
        state = ", ".join(
            f"{f.name}={'ustawione' if getattr(self, f.name) else 'brak'}" for f in fields(self)
        )
        return f"Secrets({state})"
