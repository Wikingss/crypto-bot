"""Writes the schema of the API, from which the dashboard's TypeScript types are generated.

python -m desk.api.export DIRECTORY
"""

from __future__ import annotations

import json
import sys
from collections.abc import Sequence
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from desk.api.app import create_app
from desk.context import open_context

_RESEARCH = "Wynik okresu badawczego, czyli danych, na których szukano strategii"
_HOLDOUT = "Wynik okresu odłożonego na koniec; null, dopóki go nie otwarto"
_TRIAL = {
    "id": "Identyfikator, ten sam co w rejestrze strategii",
    "family": "Rodzina strategii, czyli jej zasada działania",
    "params": "Parametry",
    "symbols": "Rynki, na których ją zbadano",
    "research": _RESEARCH,
    "holdout": _HOLDOUT,
}

#: What the fields of the lab's report mean. Its models belong to `desk.lab.report`, which explains them
#: in English for its own readers. 1 R is the money risked on one trade.
LAB = {
    "LabReport": {
        "created": "Kiedy powstał raport (UTC)",
        "code": "Odcisk kodu, który zbadano",
        "data": "Odcisk danych każdego rynku",
        "trials_counted": "Ile konfiguracji zbadano; im więcej, tym łatwiej o szczęśliwy przypadek",
        "pbo": "Szansa, że najlepsza próba jednej połowy danych w drugiej wypada poniżej środka, od 0 do 1",
        "winner_loses": "Jak często najlepsza próba jednej połowy danych traci w drugiej, od 0 do 1",
        "spa": "Szansa, że najlepsza próba wygląda tak dobrze, choć żadna nie ma przewagi, od 0 do 1",
        "gates": "Warunki, które musiał spełnić cały sposób wyboru; ustalone, zanim poznano wyniki",
        "trials": "Wszystkie zbadane konfiguracje, także odrzucone",
        "portfolios": "Połączenia wielu prób według reguły ustalonej z góry",
        "curves": "Przebieg wyników w czasie",
        "accounts": "Co transakcje samej reguły wyboru, która co kwartał brała inne strategie, zrobiłyby "
        "z rachunkiem o danej wielkości",
        "running": "To samo dla strategii dopuszczonych teraz: najpierw lata, na których ich szukano, potem "
        "lata odłożone na koniec",
        "checks": "Te same konfiguracje na rynku odłożonym na bok; tylko do wglądu, nic z tego nie wybrano",
        "openings": "Kiedy zaglądano do okresu odłożonego na koniec; każde spojrzenie osłabia jego dowód",
        "quarter": "Pierwszy dzień kwartału, na który wybrano strategie",
        "notes": "Zastrzeżenia do danych i metody",
    },
    "Score": {
        "start": "Pierwszy dzień okresu",
        "end": "Ostatni dzień okresu",
        "trades": "Liczba transakcji",
        "mean_r": "Średni wynik transakcji w R, po wszystkich kosztach",
        "std_r": "Odchylenie standardowe wyniku jednej transakcji w R",
        "cost_r": "Średni koszt transakcji w R: spread, poślizg i prowizja",
        "sharpe": "Roczny współczynnik Sharpe'a z wyników dziennych, razem z dniami bez transakcji",
        "t": "Średni wynik dzienny podzielony przez jego niepewność; poniżej 2 to może być przypadek",
        "profit_factor": "Suma zysków podzielona przez sumę strat; null, gdy nie było straty",
        "win_rate": "Udział transakcji zyskownych, od 0 do 1",
        "max_drawdown_r": "Największy spadek sumy wyników od szczytu, w R",
        "positive_years": "Udział lat zakończonych na plusie, od 0 do 1",
        "buys": "Ile z tych transakcji to kupno; reszta to sprzedaż",
        "buy_r": "Średni wynik kupna w R; null, gdy go nie było",
        "sell_r": "Średni wynik sprzedaży w R; null, gdy jej nie było",
    },
    "Trial": _TRIAL
    | {
        "group": "Grupa rynków, które oceniano razem",
        "stressed_mean_r": "Średni wynik transakcji w R, gdyby spread i poślizg były o połowę większe",
        "deflated": "Szansa na prawdziwą przewagę po poprawce na liczbę prób, od 0 do 1",
        "adjusted_p": "Szansa na tak dobry wynik bez przewagi, po poprawce na pozostałe próby, od 0 do 1",
        "verdict": "REJECTED: odrzucona. EXPERIMENT: może handlować na próbę. APPROVED: przeszła testy.",
        "reasons": "Dlaczego taki werdykt",
    },
    "SideCheck": _TRIAL,
    "Gate": {
        "name": "Nazwa warunku w programie",
        "ok": "Czy warunek jest spełniony",
        "detail": "Zdanie do pokazania, z liczbami",
    },
    "Portfolio": {
        "name": "Nazwa do pokazania",
        "description": "Według jakiej reguły powstało",
        "research": _RESEARCH,
        "holdout": _HOLDOUT,
        "probability": "Szansa, że prawdziwy wynik jest dodatni, od 0 do 1 (okres badawczy)",
        "low": "Dolna granica średniego wyniku dziennego w R (przedział ufności 95%)",
        "high": "Górna granica średniego wyniku dziennego w R (przedział ufności 95%)",
    },
    "Curve": {
        "name": "Nazwa połączenia albo identyfikator próby",
        "months": "Miesiące w postaci RRRR-MM",
        "total_r": "Suma wyników w R na koniec każdego z tych miesięcy",
        "holdout_from": "Miesiąc, od którego zaczyna się okres odłożony na koniec; null, gdy go nie otwarto",
    },
    "AccountCase": {
        "balance": "Saldo na początku; każdy miesiąc zaczyna się z nim od nowa",
        "contract": "Najmniejsza pozycja na złocie, na jaką pozwala broker",
        "risk_per_trade": "Ryzyko jednej transakcji jako część salda",
        "months": "Liczba policzonych miesięcy",
        "traded": "Udział sygnałów, na które rachunek było stać, od 0 do 1",
        "month_p05": "Słaby miesiąc: gorszy był co dwudziesty. Część salda; 0.02 to 2%",
        "month_median": "Typowy miesiąc: połowa była lepsza, połowa gorsza. Część salda",
        "month_p95": "Dobry miesiąc: lepszy był co dwudziesty. Część salda",
        "month_mean": "Średnio na miesiąc. Część salda",
        "losing_months": "Udział miesięcy ze stratą, od 0 do 1",
        "max_drawdown": "Największe obsunięcie w ciągu jednego miesiąca. Część salda",
        "period": "Z jakich miesięcy pochodzą transakcje",
    },
    "Opening": {
        "ts": "Kiedy (UTC)",
        "reason": "Dlaczego",
        "code": "Odcisk kodu, który wtedy sprawdzano",
    },
}


def schema() -> dict[str, Any]:
    with TemporaryDirectory() as folder, open_context(Path(folder) / "config" / "desk.toml") as ctx:
        found = create_app(ctx).openapi()
    parts = found["components"]["schemas"]
    for name, fields in LAB.items():
        for field, text in fields.items():
            parts[name]["properties"][field]["description"] = text
    for part in parts.values():
        if "properties" in part:
            # the lab's models have defaults for older reports, but an answer always holds every field
            part["required"] = list(part["properties"])
    return found


def main(arguments: Sequence[str]) -> int:
    if len(arguments) != 1 or arguments[0].startswith("-"):
        print("uzycie: python -m desk.api.export KATALOG", file=sys.stderr)
        return 2
    target = Path(arguments[0]) / "openapi.json"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(schema(), ensure_ascii=False, indent=2) + "\n", "utf-8", newline="\n")
    print(f"zapisano {target}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
