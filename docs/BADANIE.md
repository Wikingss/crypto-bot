# Badanie strategii: co wyszło

Badanie z 22 grudnia 2026 na prawdziwych notowaniach 13 rynków, od stycznia 2010 do listopada 2026, razem około 75 milionów minut. Zasady spisałem przed policzeniem wyników: [PREREJESTRACJA.md](../research/PREREJESTRACJA.md). Pełne liczby są w [results.json](../research/results.json), a panel pokazuje je w zakładce badań.

„R” to ryzyko jednej transakcji. Przy 1000 USD i 0,25% ryzyka 1 R to 2,50 USD.

## Wynik w skrócie

1. **Żadna strategia nie jest sprawdzona.** Z 78 prób żadna nie spełniła wszystkich warunków.
2. Reguła, która co kwartał wybierała najlepsze próby, zarabiała w latach 2015–2023. W latach 2024–2026, odłożonych na koniec i otwartych raz, prawie przestała: +0,009 R na transakcji zamiast +0,041 R.
3. Złoto zachowało się odwrotnie. Trend na świecach godzinowych tracił przez większość lat 2010–2023, a w 2024–2026 zarabiał co roku.
4. Waluty odpadły: 26 prób, wszystkie na minusie w obu okresach.
5. Cztery najlepsze próby mogą działać na demo jako **eksperymenty**. Trzeba je włączyć osobnym poleceniem.

## Ile to daje na 1000 i 10 000 USD

Policzyłem 35 miesięcy z lat 2024–2026. Każdy miesiąc zaczyna się ze świeżym kontem, tak jak miesięczne demo. Koszty transakcji są odjęte, koszt serwera nie.

| Konto | Ryzyko na transakcję | Typowy miesiąc | 9 na 10 miesięcy mieści się między | Miesiące na minusie |
|---|---|---|---|---|
| 1000 USD, zwykły broker | 0,25% | 0 USD | −6 a +10 USD | 26% |
| 1000 USD, złoto od 0,01 uncji | 0,25% | 0 USD | −6 a +13 USD | 26% |
| 1000 USD, złoto od 0,01 uncji | 1% (najwyższe dozwolone) | 0 USD | −33 a +35 USD | 43% |
| 10 000 USD, zwykły broker | 0,25% | 0 USD | −106 a +100 USD | 43% |
| 10 000 USD, złoto od 0,01 uncji | 1% (najwyższe dozwolone) | 0 USD | −545 a +434 USD | 46% |

Co z tego wynika:

- **20 USD dziennie na 1000 USD jest poza zasięgiem.** Nawet bardzo dobry miesiąc przy najwyższym ryzyku daje kilkadziesiąt dolarów, nie 400.
- Na 1000 USD u zwykłego brokera wchodzi tylko 16% sygnałów, bo reszta wymaga większej pozycji, niż pozwala ryzyko. Broker z pozycjami dziesięć razy mniejszymi dałby na 1000 USD ten sam procent co konto 10 000 USD.
- Większe ryzyko nie poprawia typowego miesiąca. Powiększa tylko wahania w obie strony.
- Serwer kosztuje około 20–24 USD miesięcznie. Przy 1000 USD to więcej niż dobry miesiąc przy ryzyku 0,25%.

**Osobno złoto.** Gdyby trend na złocie szedł dalej tak jak w 2024–2026, dawałby na 1000 USD przy ryzyku 0,25% średnio około 10 USD miesięcznie, z miesiącami od −17 do +45 USD. Gdyby wrócił do tego, co robił w 2010–2023, traciłby średnio około 3 USD miesięcznie. Nie wiem, który wariant się powtórzy. Oba wymagają brokera z pozycją 0,1 uncji lub mniejszą.

## Cztery eksperymenty

| Strategia | Pomysł prostymi słowami | 2010–2023 | 2024–2026 |
|---|---|---|---|
| `trend-8366-gold` | Średnie na świecach godzinowych zgadzają się z kierunkiem ostatnich 120 dni. Bez celu zysku, zamknięcie przed końcem dnia. | −0,060 R (3640 transakcji) | **+0,191 R** (768) |
| `noise-136f-indices` | Cena odeszła od otwarcia w Nowym Jorku dalej niż zwykle o tej porze. Zajmij pozycję w kierunku ruchu i trzymaj do końca sesji. | **+0,032 R** (7596) | +0,005 R (1903) |
| `breakout-8c92-indices` | Po spokojnej nocy cena wychodzi rano w Londynie poza nocny zakres. | −0,020 R (1970) | +0,049 R (597) |
| `pullback-ac22-indices` | Silny trend, cofnięcie do średniej, dołączenie do trendu. | −0,101 R (1225) | −0,008 R (309) |

Indeksy to S&P 500, Nasdaq 100 i DAX. Wyniki są średnie na jedną transakcję, po kosztach.

Dlaczego żadna nie jest dopuszczona:

- `trend-8366-gold` traciła przez 12 z 14 lat przed 2024 rokiem. Zarabiała tylko w 2013, 2020 i 2024–2026. Dodałem ją do listy po lekturze publikacji sięgających października 2026, więc jej wynik z ostatnich lat nie jest w pełni niezależny.
- `noise-136f-indices` pochodzi z [głośnej pracy z maja 2024](https://ideas.repec.org/p/chf/rpseri/rp2497.html). Po publikacji efekt prawie zniknął.
- `breakout-8c92-indices` jest nie do odróżnienia od szczęścia: 597 transakcji to za mało przy tak małym zysku.
- `pullback-ac22-indices` traciła w obu okresach. Jest na liście, bo reguła zostawia cztery miejsca, a pozostałe pomysły były jeszcze słabsze. **Radzę wstrzymać ją od razu:** `desk strategy suspend pullback-ac22-indices --reason "tracila w badaniu"`.

## Cała reguła wyboru

| | 2015–2023 | 2024–2026 |
|---|---|---|
| Transakcje | 3019 | 1515 |
| Średni wynik transakcji | +0,041 R | +0,009 R |
| Koszt transakcji | 0,021 R | 0,025 R |
| Roczny Sharpe | 0,78 | 0,35 |
| Wygrane transakcje | 39% | 38% |
| Lata na plusie | 78% | 67% |

Warunki całej reguły:

| Warunek | Wynik | Próg | |
|---|---|---|---|
| Szansa, że najlepsza próba to samo szczęście (test SPA) | 0,5% | najwyżej 10% | spełniony |
| Pewność zysku poza próbą | 99,4% | co najmniej 90% | spełniony |
| Średnio dziennie przy kosztach o połowę wyższych | +0,0045 R | powyżej 0 | spełniony |
| Transakcje poza próbą, w tym stratne | 3019, w tym 1834 | 300 i 20 | spełniony |
| Średnio dziennie na danych odłożonych | +0,0033 R | powyżej 0 | spełniony, ledwo |

Reguła przeszła, ale każda strategia musi też spełnić własne warunki. Na 2027 rok nie spełnia ich żadna.

Dla porównania: handel wszystkimi 78 próbami naraz tracił 0,06 R na transakcji w pierwszym okresie i 0,08 R w drugim.

## Czego można się spodziewać na demo

- Wynik blisko zera, z przewagą zależną prawie wyłącznie od tego, czy złoto dalej będzie mocno trendować.
- Dni bez transakcji. To normalne, system niczego nie wymusza.
- Miesiąc niczego nie dowiedzie w żadną stronę. Bardzo dobra strategia (roczny Sharpe 1,5) i tak kończy co trzeci miesiąc na minusie.
- Na żywo zwykle jest gorzej niż w badaniu. Dla 215 strategii bankowych [mediana spadku Sharpe wyniosła 73%](https://alphaarchitect.com/beware-of-backtest-overfitting/).

System sam porównuje wyniki z badaniem i zawiesza strategię, która wypada wyraźnie gorzej, niż tłumaczy pech.

## Dane

Źródło: [HistData](https://www.histdata.com/f-a-q/). Pliki są tylko na maszynie, na której liczono badanie, a w repozytorium jest ich odcisk, żeby dało się sprawdzić, że ktoś liczy na tych samych.

| Rynek | Od | Dni z notowaniami | Cena sprzedaży |
|---|---|---|---|
| Złoto (XAUUSD) | 16.03.2009 | 4576 | prawdziwa |
| Srebro (XAGUSD) | 4.01.2010 | 4367 | dołożony spread |
| S&P 500 | 15.11.2010 | 4133 | dołożony spread |
| Nasdaq 100 | 15.11.2010 | 4132 | dołożony spread |
| DAX | 15.11.2010 | 4093 | dołożony spread |
| 8 par walut | 4.01.2010 | 4392–4411 | dołożony spread |

„Dołożony spread” oznacza prawdziwą cenę kupna i typowy dzisiejszy spread dla danej godziny, zmierzony na tickach. Wszystkie dane kończą się 13 listopada 2026.

Wady, które znalazłem, i co z nimi zrobiłem:

| Wada | Co zrobiłem |
|---|---|
| Zegar plików nie jest stałym czasem EST, choć tak go opisano. Do 14.12.2018 to czas Nowego Jorku, od 16.12.2018 czas Londynu minus 5 godzin. | Przeliczone na UTC. Sprawdzone godzinami publikacji NFP i porównaniem z notowaniami Exness i Dukascopy. |
| Od 15.03 do 22.05.2009 zamienione kolumny kupna i sprzedaży. | Zamienione z powrotem. |
| Przed 16.12.2018 spread na złocie jest sztuczny (0,35–0,55 USD) i szerszy od rynkowego. | Zostawiony. Koszty z tamtych lat są więc raczej zawyżone. |
| Od 20.02 do 31.07.2023 dziury na wszystkich rynkach, na złocie brakuje 693 godzin. | Okres pominięty wszędzie. |
| Plik DAX-a od 15.06.2020 do 1.12.2023 zawiera inny indeks, poziomem pasujący do Euro Stoxx 50. | Okres pominięty dla DAX-a. |
| DAX tylko 14 godzin na dobę do 2018 roku. | Pozycja zamyka się z ostatnią ceną dnia. |
| Pojedyncze dni bez ruchu (święta na S&P 500, dwa dni na srebrze w 2010, USD/JPY w 2011) i jeden błędny tick na DAX-ie 26.03.2025. | Dni świąteczne pominięte, tick bez wpływu na wynik. |
| Dłuższe przerwy: 1–2.06.2014 i 30.11.2020. | Zostawione, strategie po prostu nie dostają wtedy świec. |

## Jak liczony jest wynik transakcji

- Kupno po cenie sprzedaży, sprzedaż po cenie kupna, w minucie po zamknięciu świecy.
- Poślizg 0,25 spreadu przy wejściu i 0,5 spreadu przy stopie. Gdy cena przeskoczy stop, liczy się pierwsza cena za nim.
- Jeśli w jednej minucie cena dotknęła stopu i celu, liczy się stop.
- Prowizja 0,6 punktu bazowego na walutach.
- Bez swapu, bo nic nie zostaje na noc.
- Godzinę przed NFP, CPI i FOMC nie ma wejść, a 10 minut przed publikacją wszystko jest zamknięte, do 30 minut po niej (90 po FOMC).

## Czego to badanie nie mówi

- Spread twojego brokera może być inny. U różnych dostawców różni się na złocie około 3,5 raza. Collector zapisuje go od pierwszego dnia, więc następne badanie można oprzeć na jego danych.
- Ceny na indeksach i walutach są od jednego dostawcy.
- Nie ma odrzuconych zleceń ani awarii brokera.
- Na DAX-ie program zamyka pozycję 5 minut przed końcem dnia tego rynku, a badanie liczyło ostatnią cenę dnia. W dwóch odtworzonych dniach różnica wyniosła 0,01 i 0,07 R.
- Lata 2024–2026 zostały już użyte. Następne badanie potrzebuje nowych danych odłożonych, czyli czasu.

## Jak powtórzyć

Potrzebne są archiwa z HistData dla 13 rynków i około 8 GB miejsca. Samo liczenie trwa kilka minut.

```bash
desk import-histdata KATALOG_Z_PLIKAMI
```

```bash
desk lab research
```

Polecenie `desk lab holdout` otwiera dane odłożone. Program zapisuje każde otwarcie i pokazuje ich liczbę obok wyników. Do tej pory było jedno.
