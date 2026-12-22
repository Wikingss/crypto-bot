# Zasady badania strategii, spisane przed zobaczeniem wyników

Data: 22 grudnia 2026. Ten plik trafił do repozytorium, zanim policzono wynik jakiejkolwiek strategii na prawdziwych notowaniach. Do tej chwili sprawdzano tylko jakość danych (zegar, luki, spread, zmienność) i działanie programu na notowaniach wylosowanych.

Po co to: kto przejrzy sto strategii i pokaże najlepszą, prawie zawsze pokaże szczęście. Dlatego lista prób, sposób wyboru i progi są ustalone z góry i nie zmienią się po zobaczeniu wyników. Każda późniejsza zmiana trafi na koniec tego pliku razem z powodem.

## Pytanie

Czy stosując co kwartał jedną, z góry ustaloną regułę wyboru spośród 78 prób, zarobiłoby się po kosztach w latach, których reguła nie widziała?

Oceniana jest cała procedura, nie pojedyncza strategia. Wynik każdego kwartału powstaje, zanim ten kwartał posłuży do następnego wyboru.

## Dane

| Co | Skąd | Uwagi |
|---|---|---|
| Złoto, minuty z ceną kupna i sprzedaży | ticki HistData, 2009-03 do 2026-11 | przed 16.12.2018 spread dostawcy jest sztuczny i szerszy od rynkowego |
| 8 par walut, S&P 500, Nasdaq 100, DAX, srebro | minuty HistData, 2010 do 2026-11 | prawdziwa cena kupna; cena sprzedaży dołożona ze zmierzonego spreadu dla danej godziny (`research/spreads.json`) |
| Publikacje NFP, CPI, FOMC | oficjalne kalendarze BLS i Fed | `src/desk/releases.csv` |

- Zegar plików HistData nie zgadza się z ich opisem. Poprawka jest w `src/desk/data/histdata.py`, sprawdzona na godzinach publikacji NFP i na dziennej przerwie w handlu złotem.
- Okres badawczy: 4.01.2010 do 29.12.2023 (indeksy od 15.11.2010, wcześniej nie ma notowań).
- Dane odłożone na koniec: 2.01.2024 do 13.11.2026. Otwieram je raz, po zapisaniu wyników okresu badawczego. Każde otwarcie zapisuje program, zanim wczyta pierwszą cenę.
- Pomijam 20.02 do 31.07.2023, bo dostawca ma wtedy dziury we wszystkich rynkach, oraz dni świąteczne, w które system i tak nie handluje.

## Koszty

- Spread z danych, przy wejściu dodatkowo 0,25 spreadu poślizgu, przy stopie 0,5 spreadu. Luka przez stop zamyka po gorszej cenie.
- Waluty: prowizja 0,6 punktu bazowego za wejście i wyjście razem.
- Minuta, w której cena dotknęła stopu i celu, liczy się jako stop. Wejście dopiero w następnej minucie po sygnale.
- Od 10 minut przed ważną publikacją do 30 minut po niej (90 po FOMC) nie ma otwartych pozycji. Godzinę przed nią nie ma nowych wejść.
- Każda próba liczona jest też przy spreadzie i poślizgu wyższych o połowę i dwa razy wyższych.
- Srebro, waluty i indeksy mają dzisiejszy spread także w starych latach, bo pytanie dotyczy przyszłości.

## Lista prób: 78

Próba to jedna konfiguracja na jednej grupie rynków. W grupie każdy rynek waży tyle samo. Grupy: złoto, indeksy (3), waluty (8). Srebro liczy się osobno, tylko dla informacji: porusza się za złotem, więc nie jest niezależnym dowodem.

| Rodzina | Pomysł | Co zmieniane | Prób |
|---|---|---|---|
| `noise` | ruch poza zwykły zakres dla danej godziny trwa do końca dnia | otwarcie Londyn lub Nowy Jork; szerokość 1,0 lub 1,5 | 12 |
| `breakout` | wybicie z zakresu przed sesją | Londyn lub Nowy Jork; zawsze lub tylko po wąskim zakresie | 12 |
| `pullback` | dołączenie do silnego trendu po cofnięciu | siła trendu 0,2 lub 0,3; bez celu lub cel 2 R | 12 |
| `fade` | powrót do średniej, tylko w rynku bocznym | odchylenie 2,0 lub 2,5; noc lub cała doba | 12 |
| `hours` | godziny z trwałym kierunkiem | 60 lub 120 dni; istotność 2 lub 3 | 12 |
| `late` | kierunek dnia trwa w ostatniej półgodzinie | każdy ruch lub co najmniej 0,3 dziennego zakresu | 6 |
| `fix` | dolar przed fixingiem w Londynie i po nim | przed lub po | 4 |
| `trend` | trend na świecach godzinowych, bez celu | oba kierunki, tylko wzrosty, tylko zgodnie z ostatnimi 120 dniami | 8 |

Dokładne definicje są w `src/desk/quant/strategies/`, a lista w `src/desk/lab/universe.py`. Wszystko zamyka się przed końcem dnia handlowego.

## Reguła wyboru

Wybrałem ją wyłącznie na wynikach wylosowanych komputerowo, w czterech światach: przewaga trwa, przewaga gaśnie o połowę w 5 lat, w 2 lata, przewagi nie ma wcale.

1. Co kwartał dla każdej próby liczę roczny Sharpe z dotychczasowych dni. Wyniki sprzed trzech lat ważą połowę.
2. Z wariantów tego samego pomysłu na tej samej grupie rynków zostaje jeden, najlepszy.
3. Do handlu wchodzą najwyżej cztery z Sharpe'em powyżej 0,6 i co najmniej 100 transakcjami. Każda dostaje ćwierć ryzyka.
4. Puste miejsce zostaje puste.
5. Pierwszy wybór zapada po pięciu latach danych, czyli od 2015 roku.

## Co musi być spełnione

Bramka 1. Strategie wybrane przez regułę dostają stan `APPROVED`, jeśli wszystko poniżej jest prawdą:

| Warunek | Próg |
|---|---|
| Szansa, że najlepsza z 78 prób to samo szczęście (test SPA Hansena, gorszy wynik z dwóch długości bloku) | najwyżej 10% |
| Pewność, że reguła zarabia poza próbą, lata 2015–2023 (PSR) | co najmniej 90% |
| Średni wynik reguły przy kosztach wyższych o połowę | dodatni |
| Transakcje poza próbą | co najmniej 300, w tym 20 stratnych |
| Średni wynik reguły na danych odłożonych na koniec | dodatni |

Pojedyncza strategia musi do tego mieć co najmniej 300 transakcji, dodatni wynik przy kosztach wyższych o połowę i dodatni wynik na danych odłożonych na koniec.

Jeśli choć jeden warunek nie jest spełniony, najlepsze strategie dostają stan `EXPERIMENT`. Wtedy działają bez wysyłania zleceń, a na koncie demo tylko po świadomym włączeniu eksperymentów.

Bramka 2, dopiero ona pozwala powiedzieć „potwierdzone”: istotność po poprawce na wszystkie próby najwyżej 5% i t co najmniej 3, PSR co najmniej 95%, Deflated Sharpe co najmniej 95% oraz co najmniej 120 dni i 200 transakcji na demo bez zmiany ustawień, ocenione w dniu wyznaczonym z góry.

Obok pokazuję, bez prawa weta: Deflated Sharpe, PBO, szansę, że zwycięzca jednej połowy danych traci w drugiej, i wynik handlu wszystkimi próbami po równo.

## Czego spodziewam się przed badaniem

- Raczej słabych wyników. Najlepsza znana mi opublikowana reguła na złoto, która kończy dzień bez pozycji, daje po kosztach 0,02 do 0,035 R na transakcji. To mniej, niż da się odróżnić od zera.
- Strategie na krótkich świecach mogą przegrać z kosztami. W 2026 spread na złocie to około 11% typowego ruchu świecy M5, 6% na M15 i 3% na H1.
- Przy pięciu latach wyników poza próbą bramka przepuszcza bezwartościowy zestaw w 4 do 5% przypadków, a prawdziwą przewagę o rocznym Sharpe 1,5 łapie w ponad 80%. Tak wyszło na danych wylosowanych.

## Co nie jest w pełni czyste

- Trzydzieści pierwszych konfiguracji zamroziłem w commicie `872db03`, zanim przeczytałem publikacje o złocie. Rodzinę `trend` (8 prób) dodałem po ich lekturze, a sięgają one października 2026. Jej wynik na danych odłożonych na koniec traktuję więc jako skażony.
- Znam ogólny przebieg rynków do jesieni 2026, na przykład to, że złoto mocno zdrożało. Dlatego przy każdej strategii podaję osobno kupno i sprzedaż.
- Przy sprawdzaniu publikacji policzono na tych samych notowaniach złota trzy cudze reguły za lata 2009–2024. Dwie są podobne do moich prób. Trend na H1 z samym kupnem i zamknięciem tego samego dnia dał −0,011 R (podobny do `trend` z samymi wzrostami). Wybicie z zakresu nocy w Londynie dało po ówczesnych kosztach wynik nie do odróżnienia od zera (podobne do `breakout` w Londynie). Nie zmieniłem przez to ani listy, ani reguły.
- W pełni czystym sprawdzianem będzie dopiero handel na demo.

## Dziennik zmian

**22.12.2026, po pierwszym policzeniu okresu badawczego, przed otwarciem danych odłożonych na koniec.** Zobaczyłem wtedy wyniki wszystkich 78 prób. Jedna transakcja na DAX-ie miała wynik +1417 R, co jest niemożliwe. Znalazłem dwie przyczyny i obie usunąłem:

1. Plik DAX-a od dostawcy zawiera od 15.06.2020 do 1.12.2023 inny indeks. Poziom 3000–4500 zamiast 12 000–16 000 zgadza się z Euro Stoxx 50. Te dni wypadają. W okresie badawczym DAX liczy się więc tylko do 12.06.2020, a w danych odłożonych na koniec od początku, bo plik jest dobry od 3.12.2023.
2. Gdy rynek kończył notowania wcześniej niż o godzinie zamykania pozycji, program trzymał pozycję do pierwszej ceny następnego dnia. Dotyczyło to 7899 z 894 162 transakcji, prawie wszystkie na DAX-ie. Teraz taka pozycja zamyka się po ostatniej cenie dnia, bo godziny handlu są znane z góry.

Lista prób, reguła wyboru, koszty i progi zostały bez zmian. Danych odłożonych na koniec nadal nikt nie otworzył.

**22.12.2026, po drugim liczeniu okresu badawczego, przed otwarciem danych odłożonych na koniec.** Wyniki okresu badawczego są w `research/results.json`. Nic w zasadach nie zmieniam, dopisuję tylko zastrzeżenie, którego zabrakło w części „Co nie jest w pełni czyste”. Pomysł `noise` pochodzi z [pracy Zarattiniego, Aziza i Barbona](https://ideas.repec.org/p/chf/rpseri/rp2497.html) z maja 2024, sprawdzonej przez autorów na S&P 500 w latach 2007–2024. Dobry wynik tej rodziny na indeksach w okresie badawczym jest więc w dużej części powtórzeniem ich wyniku, a nie niezależnym potwierdzeniem. Niezależne są lata po publikacji, czyli prawie całość danych odłożonych na koniec, i handel na demo.

**22.12.2026, po otwarciu danych odłożonych na koniec.** Niezależny recenzent sprawdził, jak często myli się sama bramka. W światach złożonych z prawdziwych dziennych wyników przepuszczała bezwartościowy zestaw w 1,6% przypadków, a prawdziwą przewagę o rocznym Sharpe 1,5 łapała w około 60%. Wyżej podałem 4–5% i ponad 80%, policzone na innych wylosowanych danych. Bramka jest więc ostrzejsza, niż zapowiadałem. Zasady i wyniki zostają bez zmian.
