# Raport z testów

Stan na 22 grudnia 2026. Co z tego wynika dla właściciela i czego nikt jeszcze nie sprawdził, mówi [STAN.md](STAN.md).

## Wynik

| Co | Gdzie | Wynik |
|---|---|---|
| Testy programu | Windows Server 2025 i Ubuntu 24.04 | @WIN@ i @LIN@, wszystkie przeszły |
| Testy panelu | Ubuntu 24.04 | 82, wszystkie przeszły |
| Testy skryptów instalacyjnych | Windows PowerShell 5.1 na Windows Server 2022 i 2025 | 90, wszystkie przeszły |
| Prawdziwa instalacja: dwa razy z rzędu, praca, aktualizacja, dwie zepsute wersje, zabezpieczenie serwera, odinstalowanie | Windows Server 2022 i 2025 | przeszła |
| Kontrola typów i stylu | Windows i Linux | bez uwag |

Wszystko to uruchamia się samo na GitHubie po każdej zmianie kodu. Przebieg, z którego są te liczby: [@RUN@](https://github.com/Wikingss/crypto-bot/actions/runs/@RUN@).

Testy nie potrzebują MetaTradera, internetu ani klucza API. Brokera udaje w nich program napisany na podstawie dokumentacji i zgłoszeń użytkowników: odmawia, milczy, gubi odpowiedzi, wykonuje zlecenia z opóźnieniem i po części.

## Co jest testowane

| Część | Testów | Przykłady |
|---|---|---|
| Połączenie z MetaTraderem | 557 | złe i puste odpowiedzi, utrata połączenia, zegar serwera, rachunek prawdziwy zamiast demo |
| Dane, kalendarz, wybór rynków | 459 | dziury w notowaniach, zmiana czasu, święta, inny termin publikacji |
| Model językowy | 422 | odpowiedzi zepsute, sprzeczne i zmyślone, limity kosztów, ponowienia |
| Serwer panelu | 368 | każda liczba ma źródło i czas, wyłącznik awaryjny |
| Strategie i laboratorium | 274 | żadna strategia nie widzi przyszłości, koszty, statystyka |
| Kontrola przed startem i zlecenie próbne | 203 | co zatrzymuje, a co tylko ostrzega |
| Polecenia `desk` | 156 | każde polecenie i każda odmowa |
| Nadzorca i alarmy | 147 | procesy, które padły, zawisły albo nie chcą się skończyć |
| Pętla handlowa | 146 | te same transakcje co w badaniu, restart w dowolnej chwili, limity |
| Zlecenia | 113 | podwójne wysłanie, częściowa realizacja, brak odpowiedzi |
| Limity ryzyka i bramka | 109 | każdy warunek osobno i losowe ciągi transakcji |
| Reszta | 216 | baza, dziennik, raporty, ustawienia, granice między częściami |

**Czy te testy coś łapią?** Sprawdzałem to, psując program celowo na kilkaset sposobów, na przykład zmieniając „mniej” na „nie więcej” albo usuwając jeden warunek. Tam, gdzie testy niczego nie zauważyły, dopisałem brakujące.

## Próby całego systemu

### Nagrane dni: system kontra badanie

Cały system dostał 20 prawdziwych sesji (12 października – 6 listopada 2026) minuta po minucie i handlował na rachunku papierowym. Potem jego transakcje porównałem z transakcjami z badania.

| Rachunek | Transakcji w badaniu | W systemie | Takich samych | Średnia różnica wyniku |
|---|---|---|---|---|
| 1000 USD, złoto od 0,01 uncji | 99 | 24 | 24 | 0,006–0,009 R |
| 5 000 000 USD (żeby zmieściła się każda) | 99 | 63 | 57 | 0,001–0,005 R |

Skąd różnice:

- **Limity.** Badanie liczy każdą strategię osobno. System nie bierze transakcji, na którą rachunek jest za mały (75 z 99 przy 1000 USD), ani drugiej grającej na to samo (42 z 99 przy dużym rachunku). Każda brakująca transakcja ma w dzienniku swoją odmowę. Gdy system odmówi pierwszej, może wziąć późniejszą, której badanie nie miało. Tak powstało 6 dodatkowych.
- **Broker.** Próba na 1000 USD zakłada najmniejszy kontrakt, jaki znalazłem. U brokera z pozycją od 0,1 uncji z tych 99 sygnałów przeszłoby 19, od 1 uncji 3.
- **Koniec dnia.** System zamyka pozycję 5 minut przed końcem dnia danego rynku. Na DAX-ie to 15:55 w Nowym Jorku zamiast 16:00. Trafiło na to 3 z 57 transakcji.
- **Zaokrąglenie stopu.** Broker przyjmuje ceny z dokładnością do ułamka punktu. Dwie transakcje zamknęły się przez to 1 i 32 minuty później niż w badaniu.
- **Kolejność w jednej minucie.** Badanie pozwala wejść od nowa w tej samej minucie, w której zadziałał poprzedni stop. System najpierw widzi, że pozycji już nie ma. Sygnał czeka na to do 60 sekund.

Największa pojedyncza różnica to 0,074 R.

### Próby generalne z awariami

Cały system, ze wszystkimi procesami, pracował w trybie demo ze sztucznym terminalem, a osobny program psuł mu otoczenie. Trzeci program, niezależny, co 5 sekund porównywał zapisy systemu z tym, co ma broker.

| | Pierwsza próba | Druga próba |
|---|---|---|
| Czas | 95 minut | @T2@ |
| Zakłócenia | 57 | @N2@ |
| Rodzaje | procesy zabijane i zamrażane, zawieszony terminal, brak połączenia, stojące ceny, zablokowana baza, zgubione odpowiedzi brokera, wyłącznik awaryjny | te same oraz terminal zamknięty i terminal, który nie wpuszcza programu |
| Zlecenia | 30 | @O2@ |
| Naruszenia: podwójne zlecenie, pozycja bez stopu, przekroczony limit, pozycja nieznana systemowi | 0 | @V2@ |

W pierwszej próbie strata doszła do limitu dnia i system odmówił wszystkich 41 następnych wejść. Raz zatrzymał się sam, bo spóźnione zlecenie zamykające otworzyło pozycję w drugą stronę: rozpoznał ją, zamknął w sekundę i wysłał alarm.

Sygnały w tych próbach były losowe, żeby było ich dużo. Wynik w dolarach niczego więc nie mówi o strategiach.

### Losowe światy

21 losowych rynków z awariami, wpłatami, wypłatami i restartami, razem 83 668 kroków. Każdą z ponad 23 000 decyzji ocenił drugi, osobno napisany sędzia. Ani razu system nie pozwolił na coś, czego sędzia zabraniał.

Osobno jeden dzień z czterema strategiami powtórzono setki razy. Za każdym razem w innym miejscu nie udawało się jedno pytanie do terminala albo jeden zapis w bazie, program ginął albo ktoś kazał mu się zatrzymać. Żadne zlecenie nie wyszło dwa razy i nigdy nie zostawała otwarta pozycja bez opieki.

### Prawdziwe rzeczy

| Co | Wynik |
|---|---|
| MetaTrader 5, wersja 6416, na Windows Server 2025 ([przebieg](https://github.com/Wikingss/crypto-bot/actions/runs/51143252511)) | Instaluje się bez pytań. Nadzorca zamyka go grzecznie w 2 sekundy, także gdy wiszą w nim okna, a program sam uruchamia go od nowa. Bez zalogowanego rachunku nie wpuszcza programu, a `desk doctor` mówi, co zrobić. |
| Strony Fed, EBC, BEA i ForexFactory | Czytane poprawnie. Terminy posiedzeń Fed zgadzają się z tymi w programie. |
| Wiadomości na telefon (ntfy) i zewnętrzny strażnik (healthchecks.io) | Działają, także polskie litery. |
| Serwer Claude API | Tylko odmowa przy zmyślonym kluczu, rozpoznana poprawnie. Prawdziwej odpowiedzi modelu nie było. |

Ten sam przebieg z terminalem potrafi więcej, gdy w ustawieniach repozytorium (Settings, Secrets and variables, Actions) są trzy sekrety z rachunkiem **demo**: `MT5_LOGIN`, `MT5_PASSWORD` i `MT5_SERVER`. Loguje wtedy terminal, wysyła jedno zlecenie próbne i przez kilka minut prowadzi cały system w symulacji. Tej części nikt jeszcze nie uruchomił.

## Niezależne przeglądy

Każdą część po napisaniu przejrzał ktoś inny niż autor, z poleceniem, żeby ją zepsuł. Najważniejsze cztery części (zlecenia, pętla, limity, badanie) przeszły to dwa razy: drugi recenzent próbował obalić ustalenia pierwszego i szukał dalej. Autorzy i recenzenci to agenci AI, nie ludzie.

Znaleźli razem około 200 błędów. Najgroźniejsze, wszystkie naprawione:

- Wpłata na rachunek wyłączała limit straty dnia.
- Gdy broker nie pokazywał historii transakcji, wyłącznik awaryjny nie zamykał pozostałych pozycji.
- Po świątecznym piątku pozycja na DAX-ie zostawała na weekend.
- Tabela zarobków opisywała inny zestaw strategii niż ten, który będzie działał na demo.

Świadomie zostawiłem kilkanaście drobnych uwag, na przykład o tekstach pomocy.

## Jak uruchomić to samemu

W katalogu projektu, na Windowsie albo Linuksie:

```bash
uv run pytest -n auto
```

```bash
uv run ruff check && uv run ruff format --check && uv run mypy
```

Panel:

```bash
cd dashboard && npm ci && npm run check && npm run test
```

Skrypty instalacyjne, w PowerShell:

```powershell
tests/deploy/run.ps1
```

Skryptu `tests/deploy/on-windows.ps1` nie uruchamiaj u siebie. Naprawdę instaluje, zabezpiecza i odinstalowuje system, więc działa tylko na jednorazowych maszynach GitHuba.

Prawdziwe dni z nagranych notowań (potrzebny katalog `data/`):

```bash
uv run desk replay --start 2026-11-02 --days 5
```
