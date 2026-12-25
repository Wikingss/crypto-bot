"""What the panel receives. The TypeScript types of the dashboard are generated from these models.

Descriptions are Polish because the panel shows them as labels and explanations. A value that can be
unknown is nullable and is never replaced by a zero. No field has a default: a field with a default
would be marked as optional in the schema.
"""

from __future__ import annotations

from datetime import date, datetime
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, field_validator

from desk.lab.report import LabReport, Verdict

type Mode = Annotated[
    Literal["DRY_RUN", "DEMO"],
    Field(
        description="DRY_RUN: zlecenia są tylko symulowane. DEMO: zlecenia trafiają na rachunek demo brokera."
    ),
]
type Source = Annotated[
    Literal["mt5", "paper", "replay"],
    Field(
        description="mt5: rachunek demo u brokera. paper: rachunek symulowany na bieżących notowaniach. "
        "replay: odtwarzanie historii. Tylko mt5 wolno pokazać jako rachunek brokera."
    ),
]
type Side = Annotated[Literal[1, -1], Field(description="1: kupno (long). -1: sprzedaż (short).")]
type ExitReason = Annotated[
    Literal["STOP", "TARGET", "TIME", "END_OF_DAY", "SIGNAL", "KILL", "BROKER"],
    Field(
        description="STOP: stop loss. TARGET: cel zysku. TIME: minął czas trzymania. "
        "END_OF_DAY: koniec dnia handlowego. SIGNAL: strategia odwołała sygnał. "
        "KILL: zatrzymanie handlu, czyli wyłącznik awaryjny, limit straty, blokada, zmiana trybu albo "
        "wyłączenie programu. BROKER: zamknięcie poza systemem (broker albo ręcznie w terminalu)."
    ),
]
type Outcome = Annotated[
    Literal["FILLED", "PARTIAL", "REJECTED", "UNKNOWN"],
    Field(
        description="FILLED: zrealizowane. PARTIAL: zrealizowane częściowo. REJECTED: odrzucone. "
        "UNKNOWN: broker nie potwierdził, czy zlecenie istnieje; system to wyjaśnia i niczego nie ponawia."
    ),
]
type IntentState = Annotated[
    Literal["PENDING", "SENT", "UNKNOWN", "OPEN", "CLOSING", "CLOSED", "REJECTED", "ABANDONED"],
    Field(
        description="PENDING: zapisane, jeszcze niewysłane. SENT: wysłane, bez odpowiedzi. "
        "UNKNOWN: los zlecenia nieznany. OPEN: pozycja otwarta. CLOSING: trwa zamykanie. "
        "CLOSED: zamknięte i rozliczone. REJECTED: odrzucone przez brokera. ABANDONED: porzucone, niewysłane."
    ),
]
type StrategyStatus = Annotated[
    Literal["RESEARCH", "EXPERIMENT", "APPROVED", "SUSPENDED", "RETIRED"],
    Field(
        description="RESEARCH: tylko w badaniach. EXPERIMENT: bez dowodu skuteczności, handluje na próbę. "
        "APPROVED: przeszła wszystkie testy. SUSPENDED: wstrzymana. RETIRED: wycofana."
    ),
]
type ProposalStatus = Annotated[
    Literal["NEW", "ACCEPTED", "REJECTED"],
    Field(description="NEW: czeka na decyzję człowieka. ACCEPTED: przyjęta. REJECTED: odrzucona."),
]
type ProcessName = Literal["trader", "collector", "agents", "api", "supervisor"]
type ProcessStatus = Annotated[
    Literal["ok", "busy", "degraded", "error"],
    Field(
        description="ok: pracuje. busy: czeka na odpowiedź z zewnątrz. "
        "degraded: działa, ale bez części funkcji. error: zgłasza błąd."
    ),
]
type Severity = Annotated[
    Literal["warning", "critical"],
    Field(
        description="warning: ostrzeżenie; na telefon idą tylko najważniejsze, reszta zostaje w panelu. "
        "critical: alarm; wymaga reakcji, więc na telefon idzie zawsze, gdy powiadomienia są włączone."
    ),
]
type Agent = Annotated[
    Literal["auditor", "researcher", "scientist"],
    Field(
        description="auditor: ocenia zakończoną sesję. researcher: czyta ogłoszenia. "
        "scientist: proponuje, co jeszcze zbadać."
    ),
]
type Weight = Annotated[
    Literal["low", "medium", "high"],
    Field(
        description="low: drobiazg. medium: coś stale kosztuje pieniądze albo transakcje. "
        "high: zlecenia, pozycje albo zapisy mogą być błędne, warto sprawdzić dzisiaj."
    ),
]
type Group = Annotated[
    Literal["GOLD", "SILVER", "INDICES", "FX"],
    Field(description="GOLD: złoto. SILVER: srebro. INDICES: indeksy giełdowe. FX: waluty."),
]

type Regime = Annotated[
    Literal["MIXED", "RANGING", "TREND_UP", "TREND_DOWN", "HIGH_VOLATILITY", "LOW_VOLATILITY"],
    Field(
        description="MIXED: bez wyraźnego kierunku. RANGING: ruch w bok. TREND_UP: trend w górę. "
        "TREND_DOWN: trend w dół. HIGH_VOLATILITY: dużo większe wahania niż zwykle. "
        "LOW_VOLATILITY: dużo mniejsze wahania niż zwykle."
    ),
]

StrategyId = Annotated[str, Field(description="Strategia; to samo co id w /api/strategies")]


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class Answer(_Part):
    now: datetime = Field(
        description="Czas serwera w chwili odpowiedzi (UTC). Wiek danych licz od niego, "
        "a nie od zegara telefonu. Przy odtwarzaniu historii strony z jego danymi podają tu chwilę, "
        "do której ono doszło."
    )


class Problem(Answer):
    """Body of every answer that is not a success."""

    error: str = Field(description="Komunikat do pokazania użytkownikowi")


class Seen(_Part):
    """Something that another process left behind: it describes the moment `as_of`, not the present."""

    as_of: datetime = Field(description="Chwila, którą opisują te dane (UTC)")
    age_seconds: float = Field(description="Wiek danych w sekundach")
    stale: bool = Field(description="Dane są starsze, niż powinny być: pokaż je jako nieaktualne")


class Origin(_Part):
    """Whose money the numbers are. It goes with every result and has to be shown with it."""

    mode: Mode = Field(description="Tryb, w którym powstały te wyniki")
    source: Source = Field(description="Rachunek, którego dotyczą te wyniki")
    currency: str | None = Field(description="Waluta kwot; null, gdy jeszcze nieznana")


# -- overview ------------------------------------------------------------------------------------


class Kill(_Part):
    engaged: bool = Field(
        description="Wyłącznik awaryjny działa: nic nowego nie zostanie otwarte. "
        "Zwolnić go można tylko na serwerze poleceniem desk unkill."
    )
    reason: str | None = Field(description="Powód zatrzymania; null, gdy wyłącznik nie działa")
    since: datetime | None = Field(
        description="Od kiedy; null, gdy wyłącznik nie działa albo zatrzymuje sam plik KILL"
    )
    actor: str | None = Field(description="Kto go użył, na przykład panel albo cli")


class TradeGate(Seen):
    """Conditions that hold for every order, whatever the signal."""

    mode: Mode = Field(description="Tryb, w którym program handlowy naprawdę teraz pracuje")
    open: bool = Field(description="Czy nowe pozycje są w tej chwili dozwolone")
    blocked_by: list[str] = Field(description="Powody blokady; pusta lista, gdy bramka jest otwarta")


class Account(Seen):
    source: Source = Field(description="Skąd są te liczby: od brokera, z symulacji czy z historii")
    server: str = Field(description="Serwer brokera")
    login: str = Field(description="Numer rachunku, widoczne tylko ostatnie cyfry")
    currency: str = Field(description="Waluta rachunku")
    balance: float = Field(description="Saldo: kapitał bez wyniku otwartych pozycji")
    equity: float = Field(description="Kapitał: saldo razem z wynikiem otwartych pozycji")
    margin_free: float = Field(description="Wolny depozyt zabezpieczający")
    beyond: float = Field(
        description="Pieniądze na rachunku, których system nie używa, bo ma grać mniejszą kwotą (capital)."
        " Nie ma ich w pozostałych liczbach."
    )
    is_demo: bool = Field(
        description="Rachunek jest na pewno rachunkiem demo. Przy fałszu system nie wyśle żadnego zlecenia."
    )
    hedging: bool = Field(
        description="Prawda: każda pozycja osobno (hedging). Fałsz: jedna pozycja na instrument (netting)."
    )


class Terminal(Seen):
    connected: bool = Field(description="MetaTrader ma połączenie z serwerem brokera")
    trade_allowed: bool = Field(description="W MetaTraderze włączony jest handel automatyczny")
    build: int = Field(description="Numer wersji MetaTradera")
    ping_ms: float = Field(description="Czas odpowiedzi serwera brokera w milisekundach")


class Risk(Seen):
    """Every limit in money next to its use, for the worst case: all stops are hit."""

    halted: str = Field(
        description="Powód zatrzymania, które może zdjąć tylko człowiek; pusty, gdy go nie ma"
    )
    over: str = Field(
        description="Dlaczego dziś nic się już nie otworzy (dzienny limit straty); mija samo z nową sesją, "
        "pusty, gdy dzień trwa"
    )
    per_trade: float = Field(description="Najwięcej, ile wolno zaryzykować na jednej transakcji")
    open_risk: float = Field(description="Łączne ryzyko otwartych pozycji: strata, gdy zadziałają stopy")
    open_limit: float = Field(description="Limit łącznego ryzyka otwartych pozycji")
    day_start: float = Field(description="Kapitał na początku dnia handlowego")
    day_worst: float = Field(
        description="Strata dnia, gdyby zadziałały wszystkie stopy; ujemna, gdy dzień i tak będzie na plusie"
    )
    day_limit: float = Field(description="Dzienny limit straty")
    peak: float = Field(description="Najwyższy kapitał w historii rachunku")
    drawdown_worst: float = Field(description="Obsunięcie od szczytu, gdyby zadziałały wszystkie stopy")
    drawdown_limit: float = Field(description="Limit obsunięcia; po przekroczeniu decyduje człowiek")
    trades_today: int = Field(description="Transakcje otwarte dzisiaj")
    trades_limit: int = Field(description="Najwięcej transakcji w ciągu dnia")
    positions: int = Field(description="Otwarte pozycje")
    positions_limit: int = Field(description="Najwięcej pozycji otwartych jednocześnie")
    risky: bool = Field(description="Tryb ryzykowny: w grze jest całe konto")


class Process(_Part):
    name: ProcessName
    label: str = Field(description="Nazwa procesu do pokazania")
    alive: bool = Field(
        description="Proces daje znaki życia, według prawdziwego zegara także przy odtwarzaniu historii; "
        "fałsz również wtedy, gdy nigdy się nie zgłosił"
    )
    status: ProcessStatus | None = Field(
        description="Ostatni zgłoszony stan; null, gdy nigdy się nie zgłosił"
    )
    detail: str = Field(description="Szczegóły podane przez proces, często puste")
    as_of: datetime | None = Field(description="Ostatni znak życia (UTC)")
    age_seconds: float | None = Field(description="Ile sekund minęło od ostatniego znaku życia")
    pid: int | None = Field(description="Numer procesu w systemie")


class Figures(_Part):
    """`desk.performance.Metrics`; null means that the number cannot be known yet."""

    sessions: int = Field(description="Liczba sesji w okresie, także tych bez transakcji")
    trades: int = Field(
        description="Liczba zamkniętych transakcji; te o nieznanym wyniku (net równe null na liście "
        "transakcji) nie wchodzą do żadnej sumy"
    )
    net: float = Field(description="Wynik netto, po wszystkich kosztach")
    daily_mean: float | None = Field(
        description="Średni wynik netto na sesję; sesja bez transakcji liczy się jako zero"
    )
    win_rate: float | None = Field(description="Udział transakcji zyskownych, od 0 do 1")
    profit_factor: float | None = Field(
        description="Suma zysków podzielona przez sumę strat; powyżej 1 system zarabia. "
        "Null, gdy nie było jeszcze straty."
    )
    expectancy: float | None = Field(description="Średni wynik netto jednej transakcji")
    expectancy_r: float | None = Field(
        description="Średni wynik transakcji w R; 1 R to kwota ryzykowana na tej transakcji"
    )
    max_drawdown: float = Field(description="Największy spadek sumy wyników od szczytu, sesja do sesji")
    best_day: float | None = Field(description="Wynik najlepszej sesji")
    worst_day: float | None = Field(description="Wynik najgorszej sesji")


class Today(_Part):
    day: date = Field(description="Dzień handlowy; zaczyna się poprzedniego dnia o 17:00 w Nowym Jorku")
    session: bool = Field(description="Czy to dzień sesyjny, a nie weekend albo święto")
    market_open: bool = Field(description="Czy rynek złota jest teraz otwarty według zwykłych godzin")
    flat_by: datetime | None = Field(
        description="O tej porze (UTC) system ma już zamknięte wszystkie pozycje; null poza dniem sesyjnym"
    )
    net: float = Field(description="Wynik netto transakcji zamkniętych dzisiaj")
    trades: int = Field(description="Liczba transakcji zamkniętych dzisiaj")
    open_profit: float | None = Field(
        description="Bieżący wynik otwartych pozycji; null, gdy program handlowy go nie podał "
        "albo podał zbyt dawno"
    )


class Overview(Answer):
    origin: Origin
    kill: Kill
    gate: TradeGate | None = Field(
        description="Bramka zleceń; null, gdy program handlowy jeszcze jej nie podał"
    )
    account: Account | None = Field(description="Stan rachunku; null, gdy jeszcze nieznany")
    risk: Risk | None = Field(description="Limity ryzyka i ich wykorzystanie; null, gdy jeszcze nieznane")
    terminal: Terminal | None = Field(description="Stan MetaTradera; null, gdy jeszcze nieznany")
    processes: list[Process]
    today: Today
    last_20: Figures = Field(description="Ostatnie 20 zakończonych sesji; trwająca sesja jest w today")
    last_60: Figures = Field(description="Ostatnie 60 zakończonych sesji")
    total: Figures = Field(description="Wszystkie zakończone sesje od uruchomienia systemu")
    problems: list[str] = Field(
        description="Co nie działa, gotowymi zdaniami; pusta lista, gdy wszystkie procesy żyją, "
        "dane są świeże, a rachunek brokera jest rachunkiem demo"
    )


class Health(Answer):
    ok: bool = Field(description="Prawda, gdy lista problemów jest pusta")
    problems: list[str] = Field(description="Co nie działa, gotowymi zdaniami")


# -- positions and results -----------------------------------------------------------------------


class Position(_Part):
    intent_id: str = Field(description="Identyfikator transakcji, ten sam co w decyzjach i historii")
    strategy_id: StrategyId
    market: str = Field(description="Nazwa rynku w systemie, na przykład XAUUSD")
    symbol: str = Field(description="Nazwa instrumentu u brokera")
    side: Side
    volume: float = Field(description="Wielkość w lotach")
    entry: float = Field(description="Cena otwarcia")
    sl: float | None = Field(description="Stop loss u brokera; null, gdy go nie ma")
    tp: float | None = Field(description="Cel zysku u brokera; null, gdy strategia go nie używa")
    price: float | None = Field(
        description="Cena, po której pozycję można teraz zamknąć; null, gdy nie ma notowania"
    )
    profit: float = Field(description="Bieżący wynik")
    r: float = Field(description="Bieżący wynik w R; 1 R to kwota ryzykowana na tej transakcji")
    risk: float = Field(description="Strata, gdy zadziała stop")
    opened: datetime
    hold_until: datetime = Field(description="Najpóźniejsza pora zamknięcia (UTC)")


class PositionTable(Seen):
    rows: list[Position]


class Unsettled(_Part):
    """An order on its way: not a position yet, or not closed yet."""

    intent_id: str = Field(description="Identyfikator transakcji")
    strategy_id: StrategyId
    market: str | None = Field(description="Nazwa rynku w systemie; null, gdy nierozpoznana")
    symbol: str = Field(description="Nazwa instrumentu u brokera")
    side: Side
    volume: float = Field(description="Wielkość w lotach")
    mode: Mode = Field(description="Tryb, w którym powstało zlecenie; bywa inny niż obecny")
    state: IntentState
    updated: datetime = Field(description="Ostatnia zmiana stanu (UTC)")
    message: str | None = Field(description="Ostatnia odpowiedź brokera")


class Positions(Answer):
    origin: Origin
    table: PositionTable | None = Field(
        description="Otwarte pozycje; null, gdy program handlowy jeszcze ich nie podał, "
        "czyli nie wiadomo, czy jakieś są"
    )
    unsettled: list[Unsettled] = Field(
        description="Zlecenia w drodze z obu trybów, od najnowszych. UNKNOWN wstrzymuje otwieranie pozycji."
    )


class Trade(_Part):
    intent_id: str = Field(description="Identyfikator transakcji")
    strategy_id: StrategyId
    market: str | None = Field(description="Nazwa rynku w systemie; null, gdy nierozpoznana")
    symbol: str = Field(description="Nazwa instrumentu u brokera")
    side: Side
    volume: float = Field(description="Wielkość w lotach")
    opened: datetime | None = Field(description="Czas otwarcia (UTC)")
    closed: datetime = Field(description="Czas zamknięcia (UTC)")
    entry: float | None = Field(description="Cena otwarcia")
    exit: float | None = Field(description="Cena zamknięcia")
    sl: float | None = Field(description="Stop loss")
    tp: float | None = Field(description="Cel zysku; null, gdy strategia go nie używa")
    exit_reason: ExitReason | None = Field(description="Powód zamknięcia; null, gdy nieznany")
    risk: float | None = Field(
        description="Kwota ryzykowana na tej transakcji, czyli 1 R; null, gdy nieznana"
    )
    slippage: float | None = Field(
        description="Poślizg otwarcia w jednostkach ceny; dodatni: cena gorsza niż w chwili decyzji"
    )
    gross: float | None = Field(description="Wynik przed prowizją, swapem i opłatami")
    costs: float | None = Field(description="Prowizja, swap i opłaty; ujemne, gdy zapłacone")
    net: float | None = Field(description="Wynik netto")
    r: float | None = Field(description="Wynik netto w R; null, gdy ryzyko jest nieznane")


class Trades(Answer):
    origin: Origin
    rows: list[Trade] = Field(description="Zamknięte transakcje, od najnowszej")
    next: str | None = Field(description="Wartość before dla starszej strony; null, gdy to już wszystkie")


class EquityPoint(_Part):
    """The last reading of its interval, with the extremes between the readings kept."""

    time: datetime = Field(description="Czas odczytu (UTC)")
    balance: float = Field(description="Saldo")
    equity: float = Field(description="Kapitał razem z otwartymi pozycjami")
    low: float = Field(description="Najniższy kapitał w przedziale kończącym się tym odczytem")
    high: float = Field(description="Najwyższy kapitał w przedziale kończącym się tym odczytem")
    open_risk: float = Field(description="Ryzyko otwartych pozycji")


class Equity(Answer):
    origin: Origin
    step_seconds: int = Field(
        description="Największa odległość sąsiednich punktów, gdy żadnego odczytu nie brakuje. "
        "Większa oznacza brak danych: nie łącz takich punktów linią."
    )
    points: list[EquityPoint] = Field(description="Od najstarszego")


class DayResult(_Part):
    day: date = Field(description="Dzień handlowy")
    finished: bool = Field(description="Fałsz: sesja trwa i wynik jeszcze się zmieni")
    net: float = Field(description="Wynik netto")
    r: float = Field(description="Suma wyników w R")
    trades: int = Field(description="Liczba zamkniętych transakcji")
    mean_20: float | None = Field(
        description="Średni wynik 20 sesji kończących się tą; null, gdy było ich mniej albo sesja trwa"
    )
    mean_60: float | None = Field(
        description="Średni wynik 60 sesji kończących się tą; null, gdy było ich mniej albo sesja trwa"
    )


class Daily(Answer):
    origin: Origin
    rows: list[DayResult] = Field(description="Sesje od najstarszej, także te bez transakcji")


class Costs(_Part):
    """What an average trade has cost, and beside it what the study reckons with for the same trades."""

    trades: int = Field(description="Ile zamkniętych transakcji z ostatnich 20 sesji porównano")
    spread: float = Field(description="Spread brokera w chwili decyzji")
    rest: float = Field(
        description="Poślizg na wejściu i na stop lossie razem z prowizją; ujemne, gdy ceny były lepsze niż "
        "zamówione. Na rachunku demo poślizgu zwykle nie ma, na prawdziwym jest."
    )
    studied_spread: float = Field(description="Spread, który badanie płaciło na tym rynku o tej godzinie")
    studied_rest: float = Field(description="Poślizg i prowizja, które zakłada badanie")
    dear: Literal["all", "spread"] | None = Field(
        description="Co kosztuje ponad półtora raza więcej niż w badaniu: `all`, gdy wszystko razem, "
        "`spread`, gdy tylko on. Null, gdy nic albo gdy transakcji jest za mało, żeby to ocenić"
    )


class CostCheck(Answer):
    origin: Origin
    costs: Costs | None = Field(
        description="Średnio na transakcję, w walucie rachunku; null, gdy nie ma czego porównać"
    )


class Month(Figures):
    month: str = Field(description="Miesiąc w postaci RRRR-MM")
    start_equity: float | None = Field(description="Pierwszy odczyt kapitału w tym miesiącu")
    growth: float | None = Field(
        description="Wynik netto jako część kapitału z początku miesiąca; 0.02 to 2%. "
        "Null także w miesiącu, w którym zmienił się rachunek albo kwota dla systemu."
    )


class Monthly(Answer):
    origin: Origin
    rows: list[Month] = Field(description="Miesiące od najstarszego; ostatni zwykle jeszcze trwa")


# -- strategies and research ---------------------------------------------------------------------


class Strategy(_Part):
    id: str = Field(description="Nazwa, pod którą strategia występuje w transakcjach i w raporcie z badań")
    family: str = Field(description="Rodzina strategii, czyli jej zasada działania")
    version: int = Field(description="Wersja tej zasady")
    params: dict[str, JsonValue] = Field(description="Parametry")
    fingerprint: str = Field(description="Odcisk kodu, który zbadano")
    current: bool = Field(
        description="Czy program ma nadal dokładnie ten kod, który zbadano; wynik badania dotyczy tylko jego"
    )
    symbols: list[str] = Field(description="Rynki, na których strategia może handlować")
    status: StrategyStatus
    reason: str = Field(description="Dlaczego ma taki status")
    verdict: Verdict | None = Field(
        description="Na co pozwoliło badanie; do tego statusu strategia wraca po wstrzymaniu. "
        "Null, gdy rejestr tego nie mówi."
    )
    updated: datetime = Field(description="Ostatnia zmiana statusu (UTC)")
    live: Figures = Field(description="Wyniki w tym systemie, od początku do teraz")
    last_trade: datetime | None = Field(
        description="Ostatnia zamknięta transakcja; null, gdy nie było żadnej"
    )


class FormerStrategy(_Part):
    """Results of a strategy that the register no longer lists. They count in the totals, so they show."""

    id: str
    live: Figures
    last_trade: datetime | None = Field(description="Ostatnia zamknięta transakcja")


class Strategies(Answer):
    origin: Origin
    experiments: bool = Field(
        description="Czy strategie o statusie EXPERIMENT mogą handlować na rachunku demo; "
        "w trybie DRY_RUN mogą zawsze"
    )
    rows: list[Strategy]
    former: list[FormerStrategy] = Field(
        description="Strategie spoza rejestru, które mają wyniki w tym trybie, a także pozycje znalezione "
        "u brokera, których system nie otwierał; zwykle pusta lista"
    )


class Lab(Answer):
    report: LabReport | None = Field(description="Ostatni raport z badań; null, gdy go jeszcze nie ma")
    problem: str | None = Field(
        description="Dlaczego raportu nie da się pokazać; null, gdy wszystko w porządku"
    )


# -- decisions -----------------------------------------------------------------------------------


class DecisionCheck(_Part):
    name: str = Field(description="Nazwa warunku w programie, na przykład spread")
    label: str = Field(description="Nazwa warunku do pokazania; nieznany warunek ma tu samo name")
    ok: bool | None = Field(description="Czy warunek był spełniony; null, gdy zapis tego nie mówi")
    detail: str = Field(description="Liczby stojące za odpowiedzią")


class OrderStep(_Part):
    """What the broker answered to an order that followed from the decision."""

    time: datetime
    action: Literal["open", "close"] | None = Field(description="Otwarcie albo zamknięcie pozycji")
    outcome: Outcome | None
    code: int | None = Field(description="Kod odpowiedzi brokera")
    message: str = Field(description="Odpowiedź brokera")
    price: float | None = Field(description="Cena realizacji; null, gdy zlecenie nie zostało zrealizowane")
    volume: float | None = Field(description="Zrealizowana wielkość w lotach")


class Decision(_Part):
    """One verdict of the gate. A field that an old or damaged record lacks is null, never guessed."""

    id: int = Field(description="Numer wpisu w dzienniku")
    time: datetime
    mode: Mode = Field(description="Tryb, w którym zapadła decyzja")
    ok: bool | None = Field(
        description="Prawda: sygnał przyjęty. Fałsz: odrzucony. Null: zapis tego nie mówi."
    )
    intent_id: str | None = Field(description="Identyfikator transakcji")
    strategy_id: StrategyId | None
    market: str | None = Field(description="Nazwa rynku w systemie")
    symbol: str | None = Field(description="Nazwa instrumentu u brokera")
    side: Side | None
    signal_time: datetime | None = Field(description="Zamknięcie świecy, z której powstał sygnał (UTC)")
    volume: float | None = Field(description="Wielkość policzona przez system, w lotach")
    risk: float | None = Field(description="Kwota ryzykowana")
    checks: list[DecisionCheck] = Field(description="Wszystkie sprawdzone warunki, w kolejności sprawdzania")
    state: IntentState | None = Field(
        description="Co się stało z transakcją; null, gdy nie powstała, na przykład po odmowie"
    )
    orders: list[OrderStep] = Field(
        description="Odpowiedzi brokera na zlecenia tej transakcji, od najstarszej"
    )


class Decisions(Answer):
    rows: list[Decision] = Field(description="Od najnowszej")
    next: int | None = Field(description="Wartość before dla starszej strony; null, gdy to już wszystkie")


# -- markets and calendar ------------------------------------------------------------------------


class MarketQuote(_Part):
    market: str = Field(description="Nazwa rynku w systemie")
    group: Group | None = Field(description="Rodzaj rynku; null, gdy rynek jest nieznany")
    symbol: str = Field(description="Nazwa instrumentu u brokera")
    bid: float | None = Field(description="Cena sprzedaży; null, gdy nie było jeszcze notowania")
    ask: float | None = Field(description="Cena kupna; null, gdy nie było jeszcze notowania")
    spread: float | None = Field(description="Różnica między kupnem a sprzedażą, w jednostkach ceny")
    usual_spread: float | None = Field(description="Zwykły spread o tej porze; null, gdy za mało danych")
    quote_time: datetime | None = Field(description="Czas notowania (UTC); gdy rynek śpi, bywa stary")
    state: str = Field(description="Dlaczego nie można teraz handlować; puste, gdy można")
    next_release: datetime | None = Field(description="Najbliższa ważna publikacja danych (UTC)")


class MarketTable(Seen):
    rows: list[MarketQuote]


class ScanMetrics(_Part):
    """What the scanner measured. A value that could not be measured is null."""

    days: float | None = Field(description="Ile dni handlowych historii zna system")
    spread: float | None = Field(description="Spread z ostatnich minut, w jednostkach ceny")
    usual_spread: float | None = Field(description="Zwykły spread o tej godzinie, w jednostkach ceny")
    spread_ratio: float | None = Field(description="Ile razy obecny spread jest większy od zwykłego")
    cost_r: float | None = Field(
        description="Koszt wejścia i wyjścia (spread i prowizja) w R; powyżej 0,10 R przegląd uznaje rynek "
        "za zbyt drogi, ale zleceń to nie blokuje"
    )
    stop: float | None = Field(
        description="Typowy stop loss: 0,4 średniego dziennego zakresu, w jednostkach ceny"
    )
    range_pct: float | None = Field(description="Średni dzienny zakres w procentach ceny")
    range_rank: float | None = Field(
        description="Zmienność na tle ostatnich 250 dni tego rynku, od 0 (najspokojniej) do 1 (najżywiej)"
    )
    regime: Regime | None = Field(
        description="Rodzaj rynku teraz, sam opis: niczego nie otwiera ani nie blokuje; null, gdy nieznany"
    )
    min_risk: float | None = Field(
        description="Ile ryzykuje najmniejsza możliwa pozycja z takim stopem, w walucie rachunku"
    )
    budget: float | None = Field(description="Ile wolno zaryzykować w jednej transakcji, w walucie rachunku")


class ScanRow(_Part):
    market: str = Field(description="Nazwa rynku w systemie")
    symbol: str = Field(description="Nazwa instrumentu u brokera")
    eligible: bool = Field(
        description="Czy przegląd uznaje rynek za nadający się teraz do handlu. Niczego nie blokuje: "
        "o każdym zleceniu rozstrzyga bramka."
    )
    score: float = Field(
        description="Ocena od 0 do 100: w 60% taniość, w 40% zmienność. To nie jest prognoza. Ustala tylko "
        "kolejność, gdy kilka sygnałów przychodzi naraz."
    )
    reasons: list[str] = Field(description="Dlaczego rynek się nie nadaje; pusta lista, gdy się nadaje")
    metrics: ScanMetrics


class Scan(Seen):
    rows: list[ScanRow] = Field(description="Najpierw rynki, które się nadają, od najwyższej oceny")


class Markets(Answer):
    quotes: MarketTable | None = Field(
        description="Notowania z programu handlowego; null, gdy jeszcze ich nie podał"
    )
    scan: Scan | None = Field(description="Ostatni przegląd rynków; null, gdy żadnego jeszcze nie było")


class CalendarEvent(_Part):
    time: datetime = Field(description="Czas publikacji (UTC)")
    country: str = Field(description="Waluta kraju, na przykład USD")
    title: str = Field(description="Nazwa publikacji; źródła obce podają ją po angielsku")
    impact: str = Field(description="Ważność podana przez źródło, na przykład High")
    source: str = Field(description="official: lista w programie, która decyduje. Inne tylko ją sprawdzają.")
    fetched: datetime = Field(description="Kiedy system przejął ten wpis (UTC)")


class CalendarSource(_Part):
    """An outside list. It can only add windows and raise an alarm, never remove anything."""

    name: str = Field(description="Ta sama nazwa co source we wpisach")
    label: str = Field(description="Nazwa do pokazania")
    as_of: datetime | None = Field(description="Ostatnie udane pobranie (UTC); null, gdy żadnego nie było")
    problem: str | None = Field(
        description="Dlaczego ostatnie pobranie się nie udało; null, gdy się udało albo go nie było"
    )


class Blackout(_Part):
    """A window in which nothing may be opened."""

    id: int
    start: datetime
    stop: datetime
    symbols: list[str] = Field(description="Rynki, których dotyczy; pusta lista oznacza wszystkie")
    reason: str
    source: str = Field(description="Kto je dodał: kalendarz albo agent AI")
    active: bool = Field(description="Czy okno trwa w tej chwili")


class Calendar(Answer):
    sources: list[CalendarSource] = Field(description="Źródła zewnętrzne, z którymi porównywana jest lista")
    events: list[CalendarEvent] = Field(
        description="Publikacje od wczoraj na 60 dni naprzód, od najstarszej. Ta sama publikacja może być "
        "na liście kilka razy, raz z każdego źródła."
    )
    blackouts: list[Blackout] = Field(description="Trwające i przyszłe przerwy w handlu, od najbliższej")
    missing: list[str] = Field(
        description="Czego brakuje w oficjalnym kalendarzu; dopóki lista nie jest pusta, system nie handluje"
    )


# -- AI ------------------------------------------------------------------------------------------


class AiSpending(_Part):
    """An unfinished call counts at the full amount that was reserved for it."""

    today: float = Field(description="Wydane dzisiaj, w dolarach")
    today_limit: float = Field(description="Dzienny limit, w dolarach")
    month: float = Field(description="Wydane w tym miesiącu, w dolarach")
    month_limit: float = Field(description="Miesięczny limit, w dolarach")


class AiUsage(_Part):
    role: str = Field(description="Agent: researcher, scientist albo auditor")
    model: str = Field(description="Model językowy")
    calls: int = Field(description="Liczba wywołań w tym miesiącu")
    failed: int = Field(description="Ile z nich się nie udało")
    input_tokens: int = Field(
        description="Tokeny wejściowe, razem z odczytanymi i zapisanymi w pamięci podręcznej"
    )
    output_tokens: int = Field(description="Tokeny wyjściowe")
    cost: float = Field(description="Koszt w dolarach; niedokończone wywołanie liczy się w całości")


class AiRun(_Part):
    """When an agent last worked: it tells a quiet week from a broken agent."""

    role: str = Field(description="Agent: researcher, scientist albo auditor")
    time: datetime = Field(description="Czas ostatniego uruchomienia (UTC)")
    ok: bool | None = Field(
        description="Czy się udało, także gdy nie było nic do zrobienia; null, gdy nie wiadomo"
    )
    text: str = Field(description="Co z tego wyszło")


class AiItem(_Part):
    """An announcement that the researcher has read."""

    id: str
    source: str = Field(description="Wydawca, na przykład Fed albo EBC")
    title: str = Field(description="Tytuł w języku wydawcy")
    url: str | None = Field(description="Adres na stronie wydawcy; null, gdy nieznany")
    published: datetime | None = Field(description="Czas publikacji (UTC); null, gdy nieznany")


class AiClaim(_Part):
    text: str = Field(description="Stwierdzenie agenta")
    quote: str = Field(description="Dosłowny cytat z ogłoszenia, na którym opiera się to stwierdzenie")
    item: AiItem | None = Field(description="Ogłoszenie, z którego pochodzi cytat")


class AiBlackout(_Part):
    """A pause that the researcher has added. The list in force, with all sources, is in the calendar."""

    start: datetime
    stop: datetime
    reason: str
    quote: str = Field(description="Dosłowny cytat z ogłoszenia, na którym opiera się ta przerwa")
    item: AiItem | None = Field(description="Ogłoszenie, z którego pochodzi cytat")


class JournalEntry(_Part):
    id: int = Field(description="Numer wpisu w dzienniku")
    time: datetime
    kind: str = Field(description="Rodzaj wpisu, na przykład gate, order, trade, error")
    text: str = Field(description="Treść do pokazania")


class AiFinding(_Part):
    text: str = Field(description="Co się stało i co sprawdzić")
    severity: Weight
    events: list[JournalEntry] = Field(description="Wpisy w dzienniku, na których opiera się ta uwaga")


class AiHypothesis(_Part):
    """A configuration that nobody has tested yet."""

    family: str = Field(description="Rodzina strategii")
    params: dict[str, JsonValue] = Field(description="Parametry inne niż domyślne")
    reason: str = Field(description="Dlaczego mogłoby to działać i jaki wynik by temu zaprzeczył")


class AiReport(_Part):
    """What an agent wrote. It is for a person; the program acts on none of it, except that the pauses of
    the researcher hold."""

    id: int
    time: datetime
    role: Agent
    model: str = Field(description="Model, który odpowiedział")
    cost: float | None = Field(
        description="Koszt raportu w dolarach, tak jak liczy go limit wydatków; null, gdy nieznany"
    )
    session: date | None = Field(description="Sesja, której dotyczy audyt; null w innych raportach")
    summary: str | None = Field(description="Podsumowanie po polsku; null, gdy raport go nie ma")
    claims: list[AiClaim] = Field(description="Fakty z ogłoszeń, które znalazł researcher")
    blackouts: list[AiBlackout] = Field(description="Przerwy w handlu, które dodał researcher")
    findings: list[AiFinding] = Field(description="Uwagi, które zgłosił auditor")
    hypotheses: list[AiHypothesis] = Field(
        description="Pomysły na badania, które miał scientist; na decyzję czekają w proposals"
    )
    caveat: str | None = Field(
        description="Zastrzeżenie, które trzeba pokazać razem z pomysłami; null w innych raportach"
    )
    discarded: int = Field(
        description="Ile stwierdzeń modelu program odrzucił, bo nie miały pokrycia w danych"
    )
    items: list[AiItem] = Field(description="Ogłoszenia, które przeczytał researcher")
    content: dict[str, JsonValue] = Field(description="Cały zapis raportu, do rozwinięcia szczegółów")


class Proposal(_Part):
    """An idea of an agent. It changes nothing until a person accepts it on the server."""

    id: int = Field(description="Numer do polecenia desk proposals")
    time: datetime
    source: str = Field(description="Kto zaproponował")
    kind: str = Field(description="Rodzaj propozycji")
    hypothesis: AiHypothesis | None = Field(
        description="Treść, gdy kind to hypothesis; null, gdy zapis ma inną postać"
    )
    payload: dict[str, JsonValue] = Field(description="Cały zapis propozycji")
    status: ProposalStatus
    decided_at: datetime | None = Field(description="Kiedy zapadła decyzja (UTC); null, gdy jeszcze nie")
    decided_by: str | None = Field(description="Kto zdecydował; null, gdy decyzji jeszcze nie ma")
    note: str = Field(description="Uzasadnienie decyzji")


class Ai(Answer):
    enabled: bool = Field(description="Czy agenci AI są włączeni w ustawieniach")
    key_present: bool = Field(
        description="Czy na serwerze jest klucz do modeli; bez niego agenci nic nie robią"
    )
    spending: AiSpending
    usage: list[AiUsage] = Field(description="Wywołania w tym miesiącu według agenta i modelu")
    runs: list[AiRun] = Field(description="Ostatnie uruchomienie każdego agenta, także takie bez raportu")
    reports: list[AiReport] = Field(
        description="Ostatni raport każdego agenta; może być starszy niż runs. Wcześniejsze są w /api/reports"
    )
    proposals: list[Proposal] = Field(description="Propozycje od najnowszej, najwyżej 50")


class AiReports(Answer):
    rows: list[AiReport] = Field(description="Raporty jednego agenta od najnowszego, najwyżej 14")


# -- alerts --------------------------------------------------------------------------------------


class Alert(_Part):
    id: int = Field(description="Numer wpisu w dzienniku")
    time: datetime
    severity: Severity
    kind: str = Field(description="Rodzaj wpisu, na przykład order, risk, control, calendar, error")
    actor: str = Field(description="Kto zapisał: proces albo człowiek przez cli lub panel")
    ref: str = Field(description="Czego dotyczy, na przykład identyfikator transakcji; bywa puste")
    text: str = Field(description="Treść do pokazania, ta sama co w powiadomieniu na telefon")
    payload: dict[str, JsonValue] = Field(description="Cały zapis, do rozwinięcia szczegółów")


class Alerts(Answer):
    rows: list[Alert] = Field(description="Od najnowszego")
    next: int | None = Field(description="Wartość before dla starszej strony; null, gdy to już wszystkie")


# -- kill switch ---------------------------------------------------------------------------------


class KillRequest(_Part):
    reason: str = Field(
        min_length=1, description="Powód zatrzymania; trafi do dziennika. Zbyt długi zostanie skrócony."
    )

    @field_validator("reason", mode="before")
    @classmethod
    def _repaired(cls, value: object) -> object:
        """An odd character must not be a reason to refuse an emergency stop; only no reason at all is."""
        if not isinstance(value, str):
            return value
        return " ".join("".join(c if c.isprintable() else " " for c in value).split())[:500]


class Killed(Answer):
    kill: Kill
    journaled: bool = Field(
        description="Czy powód zapisano w dzienniku. Fałsz: baza nie odpowiadała, "
        "ale handel i tak zatrzymuje plik KILL."
    )
