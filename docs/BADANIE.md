# Badanie strategii: co wyszło

Badanie z 22 grudnia 2026 na prawdziwych notowaniach 13 rynków, od stycznia 2010 do listopada 2026, razem około 75 milionów minut. Zasady spisałem przed policzeniem wyników: [PREREJESTRACJA.md](../research/PREREJESTRACJA.md). Pełne liczby są w [results.json](../research/results.json), a panel pokazuje je na stronie Strategie.

„R” to ryzyko jednej transakcji. Przy 1000 USD i 0,25% ryzyka 1 R to 2,50 USD.

## Wynik w skrócie

1. **Żadna strategia nie jest sprawdzona.** Z 78 prób żadna nie spełniła wszystkich warunków.
2. Reguła, która co kwartał wybierała najlepsze próby, zarabiała w latach 2015–2023. W latach 2024–2026, odłożonych na koniec i otwartych raz, prawie przestała: +0,009 R na transakcji zamiast +0,041 R.
3. Złoto zachowało się odwrotnie. Trend na świecach godzinowych tracił przez większość lat 2010–2023, a w 2024–2026 zarabiał co roku.
4. Waluty odpadły: 26 prób, wszystkie na minusie w obu okresach.
5. Cztery najlepsze próby mogą działać na demo jako **eksperymenty**. Trzeba je włączyć osobnym poleceniem.

## Ile to daje na 1000 i 10 000 USD

Tabela pokazuje cztery strategie, które mogą działać na demo, w dwóch wariantach: gdyby rynek zachowywał się tak jak w ostatnich trzech latach (35 miesięcy) i tak jak w poprzednich czternastu (163 miesiące). Każdy miesiąc zaczyna się ze świeżym kontem, jak miesięczne demo. Koszty transakcji są odjęte, koszt serwera nie.

| Konto | Złoto u brokera od | Ryzyko na transakcję | Średni miesiąc jak w 2024–2026 | 9 na 10 miesięcy między | Średni miesiąc jak w 2010–2023 | 9 na 10 miesięcy między |
|---|---|---|---|---|---|---|
| 1000 USD | 1 uncji (zwykły broker) | 0,25% | +1 USD | −16 a +22 USD | −1 USD | −22 a +24 USD |
| 1000 USD | 0,1 uncji | 0,25% | +9 USD | −13 a +32 USD | −4 USD | −32 a +31 USD |
| 1000 USD | 0,01 uncji | 0,25% | +11 USD | −12 a +43 USD | −4 USD | −33 a +36 USD |
| 1000 USD | 0,01 uncji | 1% (najwyższe dozwolone) | +31 USD | −59 a +156 USD | −10 USD | −94 a +148 USD |
| 10 000 USD | 1 uncji (zwykły broker) | 0,25% | +80 USD | −162 a +329 USD | −36 USD | −322 a +357 USD |
| 10 000 USD | 0,01 uncji | 0,25% | +100 USD | −172 a +454 USD | −39 USD | −341 a +384 USD |
| 10 000 USD | 0,01 uncji | 1% (najwyższe dozwolone) | +305 USD | −731 a +1841 USD | −77 USD | −927 a +1480 USD |

Co z tego wynika:

- **20 USD dziennie na 1000 USD jest poza zasięgiem w każdym wariancie.** To około 400 USD miesięcznie. Najlepszy z 35 miesięcy przy najwyższym ryzyku dał 225 USD. Nawet w tych dobrych latach na minusie kończyło się od 27% do 56% miesięcy, zależnie od konta.
- Kolumny 2024–2026 są zbyt ładne. Te cztery strategie wybrałem, znając już te lata.
- **Na 1000 USD o wszystkim decyduje najmniejsza pozycja u brokera.** U zwykłego brokera wchodzi 13% transakcji i ani jedna na złocie, bo najmniejsza pozycja ryzykuje za dużo.
- Tabela zakłada, że na indeksach najmniejsza pozycja to 0,10 USD na punkt. Na 1000 USD mieści się wtedy tylko część sygnałów na S&P 500, a na Nasdaq i DAX prawie żaden. Pozycje dziesięć razy mniejsze dałyby więcej transakcji, ale nie więcej pieniędzy: średni miesiąc z lat 2024–2026 wyszedłby 0, +8 i +10 USD zamiast +1, +9 i +11, a z lat 2010–2023 taki sam jak w tabeli. Prawie cały zysk z ostatnich trzech lat był ze złota.
- W samym 2026 roku ceny wahały się mocniej, więc na 1000 USD mieściło się mniej: przy złocie od 0,01 uncji średnio 29 transakcji i +9 USD miesięcznie, od 0,1 uncji 16 transakcji i +6 USD, od 1 uncji 8 transakcji i +2 USD.
- Gdy broker pozwala na indeksach dopiero od 1 USD na punkt, a na złocie od 1 uncji, konto 1000 USD nie zawarłoby przez te 35 miesięcy **ani jednej transakcji**. Sprawdź to przed wyborem brokera: [INSTALACJA.md](INSTALACJA.md).
- Większe ryzyko powiększa wahania w obie strony. W gorszym wariancie powiększa też średnią stratę.
- Serwer kosztuje około 20–24 USD miesięcznie. Przy 1000 USD i ryzyku 0,25% to więcej niż średni miesiąc w lepszym wariancie.

### Tryb ryzykowny

Na prośbę właściciela demo ma też [tryb ryzykowny](INSTALACJA.md#tryb-ryzykowny): do 10% konta na transakcję i do 30% straty w ciągu dnia. Policzyłem go na tych samych transakcjach, dla 1000 USD, dźwigni 1:20 i złota od 1 uncji (0,01 lota):

| Ryzyko na transakcję | Lata | Średni miesiąc | Typowy miesiąc (mediana) | 9 na 10 miesięcy między | Miesiące na minusie | Po drodze zniknęło pół konta |
|---|---|---|---|---|---|---|
| 10% | 2024–2026 | +221 USD | +19 USD | −429 a +1751 USD | 49% | 6% |
| 10% | 2010–2023 | −67 USD | −154 USD | −583 a +664 USD | 62% | 16% |
| 5% (`per_trade = 0.05`) | 2024–2026 | +151 USD | +22 USD | −306 a +942 USD | 46% | 0% |
| 5% (`per_trade = 0.05`) | 2010–2023 | −53 USD | −104 USD | −502 a +511 USD | 59% | 6% |

- **Ryzyko nie tworzy przewagi.** Powiększa to, co strategie robią i tak: w dobrych latach zysk, w złych stratę. Od 2020 roku razem wychodzi średnio około +90 USD miesięcznie, ale typowy miesiąc jest lekko na minusie, a średnią robi kilka bardzo dobrych.
- **400 USD miesięcznie, czyli 20 USD dziennie**, dał od 2020 roku mniej więcej co szósty miesiąc.
- **Bez przerwy przez cały rok** z 1000 USD zostałoby około 3700 w 2020, 190 w 2021, 220 w 2022, 230 w 2023, 1600 w 2024 i 5500 w 2025 (trzy strategie, bez wstrzymanej `pullback`).
- Tabela zakłada 0,10 USD na punkt indeksu. Gdy broker pozwala dopiero od 1 USD, transakcji jest mniej, a średnie są podobne: +240 i −73 USD przy 10%.
- **Ostatnie 12 pełnych miesięcy** puściłem przez cały program: średnio +8 USD miesięcznie, od −517 do +902 USD. [Tabela miesiąc po miesiącu](TESTY.md#dwanaście-miesięcy-w-trybie-ryzykownym).
- Dzienny limit 30% prawie nigdy nie działa. O wielkości pozycji decydują ryzyko jednej transakcji i depozyt.
- Rachunek jest uproszczony: prowizja i poślizg jak w całym badaniu, a cena, która przeskoczy stop, może zabrać więcej niż 10%.

**Osobno złoto.** Gdyby trend na złocie szedł dalej tak jak w 2024–2026, dawałby na 1000 USD przy ryzyku 0,25% średnio około 10 USD miesięcznie przy pozycjach od 0,01 uncji (miesiące od −20 do +47 USD) i około 8 USD przy pozycjach od 0,1 uncji (od −14 do +42 USD). Gdyby wrócił do tego, co robił w 2010–2023, traciłby średnio około 3 USD miesięcznie. Nie wiem, który wariant się powtórzy.

**Sprostowanie z 22 grudnia 2026.** Pierwsza wersja tej tabeli opisywała nie te cztery strategie, ale całą regułę wyboru, która w latach 2024–2026 co kwartał trzymała inne, głównie na indeksach. Podawała przez to za małe wahania: na 1000 USD od −6 do +13 USD miesięcznie. Błąd znalazł niezależny recenzent. Strategie, transakcje i ich wyniki w R się nie zmieniły, a danych odłożonych nie otwierałem ponownie. Liczby dla samej reguły są nadal w `results.json` pod nazwą `accounts`, a dla czterech strategii pod nazwą `running`.

**Drugie sprostowanie z tego samego dnia.** Trzy indeksy często dają sygnał w tej samej minucie i w tę samą stronę, a limity wpuszczają tylko jeden. Tabela brała wtedy pierwszy według alfabetu, czyli DAX, a to był przypadkiem najlepszy wybór: na 10 000 USD średni miesiąc wychodził 101 USD zamiast 80. System wybiera inaczej: najpierw złoto, potem według oceny skanera, której dla dawnych lat nikt nie zapisał. Dlatego teraz sygnały z jednej minuty idą w losowej kolejności, po złocie, a każda liczba jest średnią z dziesięciu losowań. Na 1000 USD prawie nic się nie zmieniło. To też znalazł niezależny recenzent.

## Cztery eksperymenty

| Strategia | Pomysł prostymi słowami | 2010–2023 | 2024–2026 |
|---|---|---|---|
| `trend-8366-gold` | Średnie na świecach godzinowych zgadzają się z kierunkiem ostatnich 120 dni. Bez celu zysku, zamknięcie przed końcem dnia. | −0,060 R (3640 transakcji) | **+0,191 R** (768) |
| `noise-136f-indices` | Cena odeszła od otwarcia w Nowym Jorku dalej niż zwykle o tej porze. Zajmij pozycję w kierunku ruchu. Zamknij, gdy cena wróci do zwykłego zakresu, najpóźniej o 16:00 w Nowym Jorku. | **+0,032 R** (7596) | +0,005 R (1903) |
| `breakout-8c92-indices` | Po spokojnej nocy cena wychodzi rano w Londynie poza nocny zakres. | −0,020 R (1970) | +0,049 R (597) |
| `pullback-ac22-indices` | Silny trend, cofnięcie do średniej, dołączenie do trendu. | −0,101 R (1225) | −0,008 R (309) |

Indeksy to S&P 500, Nasdaq 100 i DAX. Wyniki są średnie na jedną transakcję, po kosztach.

Przed badaniem obiecałem osobne wyniki kupna i sprzedaży, żeby było widać, czy zysk to nie po prostu rosnący rynek. W nawiasach liczba transakcji:

| Strategia | 2010–2023 kupno | 2010–2023 sprzedaż | 2024–2026 kupno | 2024–2026 sprzedaż |
|---|---|---|---|---|
| `trend-8366-gold` | −0,076 R (2158) | −0,037 R (1482) | +0,185 R (654) | +0,226 R (114) |
| `noise-136f-indices` | +0,034 R (3837) | +0,030 R (3759) | +0,017 R (981) | −0,008 R (922) |
| `breakout-8c92-indices` | −0,010 R (1073) | −0,031 R (897) | +0,169 R (317) | −0,088 R (280) |
| `pullback-ac22-indices` | −0,071 R (835) | −0,164 R (390) | +0,024 R (219) | −0,088 R (90) |

W latach 2024–2026 wszystkie trzy pomysły na indeksach zarabiały tylko na kupnie, czyli razem z rosnącym rynkiem. Złoto zarabiało w obie strony, ale sprzedaży było mało.

Dlaczego żadna nie jest dopuszczona:

- `trend-8366-gold` traciła przez 12 z 14 lat przed 2024 rokiem. Zarabiała tylko w 2013, 2020 i 2024–2026. Dodałem ją do listy po lekturze publikacji sięgających października 2026, więc jej wynik z ostatnich lat nie jest w pełni niezależny.
- `noise-136f-indices` pochodzi z [głośnej pracy z maja 2024](https://ideas.repec.org/p/chf/rpseri/rp2497.html). Po publikacji efekt prawie zniknął. Reszta wisi na szybkości: przy wejściu o minutę późniejszym wynik z 2024–2026 spada z +0,005 do −0,008 R.
- `breakout-8c92-indices` jest nie do odróżnienia od szczęścia: 597 transakcji to za mało przy tak małym zysku.
- `pullback-ac22-indices` traciła w obu okresach. Jest na liście, bo reguła zostawia cztery miejsca, a pozostałe pomysły były jeszcze słabsze. **Radzę wstrzymać ją od razu:** `desk strategy suspend pullback-ac22-indices --reason "tracila w badaniu"`.

**A przy wyższych kosztach?** Każdą próbę policzyłem też ze spreadem i poślizgiem większymi o połowę i dwa razy większymi. Średni wynik transakcji:

| Strategia | 2010–2023: koszty zwykłe / o połowę większe / podwójne | 2024–2026: tak samo |
|---|---|---|
| `trend-8366-gold` | −0,060 / −0,127 / −0,203 R | +0,191 / +0,158 / +0,122 R |
| `noise-136f-indices` | +0,032 / +0,021 / +0,010 R | +0,005 / −0,007 / −0,019 R |
| `breakout-8c92-indices` | −0,020 / −0,043 / −0,066 R | +0,049 / +0,022 / +0,006 R |
| `pullback-ac22-indices` | −0,101 / −0,144 / −0,179 R | −0,008 / −0,043 / −0,124 R |

Drogi broker zabiera więc zysk najpierw na indeksach. Na złocie z ostatnich trzech lat zostaje zapas.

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

Dowód opiera się na jednym pomyśle. Bez rodziny `noise`, wziętej z pracy badającej te same lata, szansa na samo szczęście wynosi 93% zamiast 0,5%.

Dla porównania: handel wszystkimi 78 próbami naraz tracił 0,06 R na transakcji w pierwszym okresie i 0,08 R w drugim.

## Czego można się spodziewać na demo

- Wynik blisko zera, z przewagą zależną prawie wyłącznie od tego, czy złoto dalej będzie mocno trendować.
- Dni bez transakcji. To normalne, system niczego nie wymusza.
- Miesiąc niczego nie dowiedzie w żadną stronę. Bardzo dobra strategia (roczny Sharpe 1,5) i tak kończy co trzeci miesiąc na minusie.
- Na żywo zwykle jest gorzej niż w badaniu. Dla 215 strategii bankowych [mediana spadku Sharpe wyniosła 73%](https://alphaarchitect.com/beware-of-backtest-overfitting/).

System sam porównuje wyniki z badaniem i zawiesza strategię, która wypada wyraźnie gorzej, niż tłumaczy pech. To bezpiecznik na duże awarie, a nie szybki wykrywacz. Sprawdziłem na transakcjach z badania, jak często zauważyłby strategię gorszą o 0,3 R na każdej transakcji:

| Strategia | W 21 sesji | W 63 sesje | W 250 sesji |
|---|---|---|---|
| `trend-8366-gold` | 3–5% | 22–31% | 88–98% |
| `noise-136f-indices` | 60–72% | 92–100% | 100% |
| `breakout-8c92-indices` | 1–4% | 17–31% | 59–99% |
| `pullback-ac22-indices` | 0% | 5–7% | 11–29% |

Pierwsza liczba jest z gorszego okresu, druga z lepszego. Dobrej strategii zabiera głos rzadko: w 63 sesjach w 0–7% przypadków. Na 1000 USD transakcji jest mniej, więc wszystko trwa dłużej.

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
| Od 15.03 do 22.05.2009 zamienione kolumny kupna i sprzedaży. | Odrzucone. Te tygodnie są sprzed badania. |
| Przed 16.12.2018 spread na złocie jest sztuczny (0,35–0,55 USD) i szerszy od rynkowego. | Zostawiony. Koszty z tamtych lat są więc raczej zawyżone. |
| Od 20.02 do 31.07.2023 dziury na wszystkich rynkach, na złocie brakuje 765 z 2668 godzin. | Okres pominięty wszędzie. |
| Plik DAX-a od 15.06.2020 do 1.12.2023 zawiera inny indeks, poziomem pasujący do Euro Stoxx 50. | Okres pominięty dla DAX-a. |
| DAX tylko 14 godzin na dobę do 2018 roku. | Pozycja zamyka się z ostatnią ceną dnia. |
| Pojedyncze dni bez ruchu (święta na S&P 500, dwa dni na srebrze w 2010, USD/JPY w 2011) i jeden błędny tick na DAX-ie 26.03.2025. | Dni świąteczne pominięte, tick zostawiony. Bez niego w 2024–2026 `breakout-8c92-indices` miałaby +0,060 R zamiast +0,049 R, `noise-136f-indices` +0,006 zamiast +0,005 R, a cała reguła +0,010 zamiast +0,009 R. |
| Dłuższe przerwy: 21–24.02.2017 na trzech indeksach, 1–2.06.2014 i 30.11.2020 na wszystkich rynkach. | Zostawione, strategie po prostu nie dostają wtedy świec. |

## Jak liczony jest wynik transakcji

- Kupno po cenie sprzedaży, sprzedaż po cenie kupna, w minucie po zamknięciu świecy.
- Poślizg 0,25 spreadu przy wejściu i 0,5 spreadu przy stopie. Gdy cena przeskoczy stop, liczy się pierwsza cena za nim.
- Jeśli w jednej minucie cena dotknęła stopu i celu, liczy się stop.
- Prowizja 0,6 punktu bazowego na walutach.
- Bez swapu, bo nic nie zostaje na noc.
- Godzinę przed NFP, CPI i FOMC nie ma wejść, a 10 minut przed publikacją wszystko jest zamknięte, do 30 minut po niej (90 po FOMC).

## Czego to badanie nie mówi

- Spread twojego brokera może być inny. U różnych dostawców różni się na złocie około 3,5 raza. `desk doctor` porównuje go z badaniem przed startem, a panel potem na prawdziwych transakcjach. Collector zapisuje notowania brokera od pierwszego dnia, więc następne badanie będzie można oprzeć na nich. Dziś `desk lab` czyta tylko pliki HistData.
- Ceny na indeksach i walutach są od jednego dostawcy.
- Nie ma odrzuconych zleceń ani awarii brokera.
- Gdy limit ryzyka odrzuci sygnał, program dostaje następny, a badanie już go nie liczy. Na 1000 USD zmienia to wynik miesiąca o mniej niż dolara.
- Nieplanowane zamknięcia giełd w USA (huragan w 2012, żałoby narodowe w 2018 i 2025) nie są w żadnym kalendarzu. Pozycja na indeksie mogłaby wtedy zostać otwarta do wznowienia handlu, ze stopem u brokera.
- Na DAX-ie program zamyka pozycję 5 minut przed końcem dnia tego rynku, a badanie liczyło ostatnią cenę dnia. W 20 odtworzonych sesjach dotyczyło to trzech transakcji, a największa różnica wyniosła 0,07 R.
- Lata 2024–2026 zostały już użyte. Następne badanie potrzebuje nowych danych odłożonych, czyli czasu.

## Jak powtórzyć

Potrzebne są archiwa z HistData dla 13 rynków i około 8 GB miejsca. Samo liczenie trwa kilka minut.

```bash
desk import-histdata KATALOG_Z_PLIKAMI
```

```bash
desk lab research
```

```bash
desk lab holdout --reason "wybor na nowy kwartal"
```

Pierwsze polecenie liczy lata badania, drugie otwiera dane odłożone. Program zapisuje każde otwarcie i pokazuje ich liczbę obok wyników. Do tej pory było jedno. Dopóki nie skończy się drugie, handlują strategie z poprzedniego badania. Dane odłożone sięgają do ostatniego dnia, który mają wszystkie rynki, więc po dograniu nowych notowań reguła wybiera strategie na następny kwartał.

Drugie polecenie zapisuje też `research/stops.json`: jak daleko stały stopy tych strategii i jaki spread płaciły. Na tej podstawie `desk doctor` ocenia brokera. Samo `desk lab stops` liczy ten plik jeszcze raz z zapisanych transakcji. Niczego przy tym nie wybiera, więc nie liczy się jako otwarcie danych.
