# Desk

System, który sam handluje w ciągu dnia w MetaTrader 5: złoto i trzy indeksy giełdowe (S&P 500, Nasdaq 100, DAX). Srebro i waluty tylko obserwuje, bo w badaniu na nich tracił. **Działa wyłącznie na rachunku demo.** Trybu dla prawdziwych pieniędzy nie ma w kodzie.

Co sekundę sprawdza rachunek i pozycje, pyta strategie o nowe sygnały, przepuszcza je przez limity ryzyka i wysyła zlecenia ze stop lossem. Wszystko zamyka tego samego dnia. Panel w przeglądarce i alarmy na telefon mówią, co się dzieje.

## Najpierw przeczytaj to

- **Żadna strategia nie jest sprawdzona.** Z 78 prób na prawdziwych notowaniach z lat 2010–2026 żadna nie spełniła wszystkich warunków. Cztery najlepsze mogą działać na demo jako eksperymenty.
- Na 1000 USD przy domyślnym ryzyku 0,25% średni miesiąc dałby od +1 do +11 USD, gdyby było tak jak w latach 2024–2026, i od −1 do −4 USD, gdyby było tak jak w 2010–2023. W obu wariantach 9 na 10 miesięcy mieściło się między −33 a +43 USD. **Serwer kosztuje 20–24 USD miesięcznie, więc po jego opłaceniu średni miesiąc jest na minusie w każdym wariancie.** Liczby i sposób liczenia: [BADANIE.md](docs/BADANIE.md).
- Na życzenie jest [tryb ryzykowny](docs/INSTALACJA.md#tryb-ryzykowny): do 10% konta na transakcję i 30% straty dziennie. Potrafi zarobić w miesiąc kilkaset dolarów i potrafi zabrać pół konta. Przewagi strategiom nie dodaje.
- Model językowy czyta komunikaty i opisuje dzień. Nie wysyła zleceń i nie zmienia limitów. Bez klucza API reszta działa normalnie.
- System potrzebuje Windowsa, bo tylko tam działa MetaTrader 5 z Pythonem.

## Od czego zacząć

| Chcę | Dokument |
|---|---|
| zainstalować na serwerze | [INSTALACJA.md](docs/INSTALACJA.md) |
| obsługiwać, zatrzymać, zrozumieć alarm | [OBSLUGA.md](docs/OBSLUGA.md) |
| wiedzieć, ile to zarabia | [BADANIE.md](docs/BADANIE.md) |
| wiedzieć, co działa, a co nie | [STAN.md](docs/STAN.md) |
| wiedzieć, co system ma robić i czego nie | [SPECYFIKACJA.md](docs/SPECYFIKACJA.md) |
| poznać ocenę pierwotnego planu | [AUDYT.md](docs/AUDYT.md) |
| zmieniać kod | [ARCHITEKTURA.md](docs/ARCHITEKTURA.md), [TESTY.md](docs/TESTY.md) |

**Zatrzymanie awaryjne:** przycisk „Zatrzymaj handel” w panelu, `desk kill` na serwerze albo pusty plik `var\KILL`. Zamyka wszystkie pozycje i nie otwiera nowych.

## Dla programisty

Python 3.13 i [uv](https://docs.astral.sh/uv/). Panel: Node 22.

```bash
uv sync
```

```bash
uv run pytest -n auto
```

```bash
uv run ruff check && uv run ruff format --check && uv run mypy
```

Testy działają na Linuksie i Windowsie, bez MetaTradera i bez internetu.
