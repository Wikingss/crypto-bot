# Raport z testów

Stan na 25 grudnia 2026. Co z tego wynika dla właściciela i czego nikt jeszcze nie sprawdził, mówi [STAN.md](STAN.md).

## Wynik

| Co | Gdzie | Wynik |
|---|---|---|
| Testy programu | Windows Server 2025 i Ubuntu 24.04 | 4244 i 4192, wszystkie przeszły |
| Testy połączenia i zleceń jeszcze raz, przez prawdziwą bibliotekę MetaTradera | Windows Server 2025 | 777, wszystkie przeszły |
| Testy panelu | Ubuntu 24.04 | 85, wszystkie przeszły |
| Testy skryptów instalacyjnych | Windows PowerShell 5.1 na Windows Server 2022 i 2025 | 90, wszystkie przeszły |
| Prawdziwa instalacja: dwa razy z rzędu, praca, aktualizacja, dwie zepsute wersje, zabezpieczenie serwera, odinstalowanie | Windows Server 2022 i 2025 | przeszła |
| Kontrola typów i stylu | Windows i Linux | bez uwag |

Wszystko to uruchamia się samo na GitHubie po każdej zmianie kodu. Przebieg, z którego są te liczby: [51828854124](https://github.com/Wikingss/crypto-bot/actions/runs/51828854124).

Testy nie potrzebują MetaTradera, internetu ani klucza API. Brokera udaje w nich program napisany na podstawie dokumentacji i zgłoszeń użytkowników: odmawia, milczy, gubi odpowiedzi, wykonuje zlecenia z opóźnieniem i po części.

## Co jest testowane

| Część | Testów | Przykłady |
|---|---|---|
| Połączenie z MetaTraderem | 615 | złe i puste odpowiedzi, utrata połączenia, zegar serwera, rachunek prawdziwy zamiast demo |
| Dane, kalendarz, wybór rynków | 495 | dziury i błędne ceny w notowaniach, zmiana czasu, święta, inny termin publikacji |
| Model językowy | 461 | odpowiedzi zepsute, sprzeczne i zmyślone, limity kosztów, ponowienia |
| Serwer panelu | 391 | każda liczba ma źródło i czas, wyłącznik awaryjny, setki milczących połączeń |
| Strategie i laboratorium | 327 | żadna strategia nie widzi przyszłości, koszty, statystyka, sfałszowana ocena strategii |
| Kontrola przed startem i zlecenie próbne | 250 | co zatrzymuje, a co tylko ostrzega, za drogi broker |
| Pętla handlowa | 472 | te same transakcje co w badaniu, restart w dowolnej chwili, limity |
| Polecenia `desk` | 179 | każde polecenie i każda odmowa |
| Nadzorca i alarmy | 200 | procesy, które padły, zawisły albo nie chcą się skończyć |
| Zlecenia | 156 | podwójne wysłanie, częściowa realizacja, brak odpowiedzi, spóźniona cena |
| Limity ryzyka i bramka | 151 | każdy warunek osobno i losowe ciągi transakcji |
| Rachunek papierowy i odtwarzanie | 105 | te same zasady co na demo, sygnały obok dziennika |
| Reszta | 390 | baza, dziennik, raporty, ustawienia, granice między częściami |

**Czy te testy coś łapią?** Sprawdzałem to, psując program celowo na kilkaset sposobów, na przykład zmieniając „mniej” na „nie więcej” albo usuwając jeden warunek. Tam, gdzie testy niczego nie zauważyły, dopisałem brakujące.

## Próby całego systemu

### Nagrane dni: system kontra badanie

Cały system przeszedł rok prawdziwych notowań minuta po minucie: 257 sesji od 17 listopada 2025 do 13 listopada 2026. Handlował na rachunku papierowym, a potem każdą jego transakcję porównałem z badaniem. Stawka była celowo maleńka, a rachunek ogromny, żeby nie odmówił żaden limit kwotowy. Chodziło o sprawdzenie programu, a nie o pieniądze.

| Transakcje | Liczba |
|---|---|
| W badaniu | 1231 |
| W systemie | 757 |
| W obu | 722 |
| Z tych 722: zamknięte w tej samej minucie i z tego samego powodu | 673 |
| Zamknięte 5 minut wcześniej | 48 |
| Niezamknięta | 1 |

W tych 673 wynik różni się najwyżej o 0,015 R. Skąd reszta różnic:

- **Jedna pozycja na ten sam zakład.** Badanie liczy każdą strategię osobno, a system nie bierze drugiej transakcji, która gra na to samo co otwarta. Dlatego nie wziął 508 transakcji. Jednej odmówił, bo w tej sekundzie spread na złocie był ponad trzy razy większy niż zwykle. Każda z 509 odmów jest w dzienniku.
- **Transakcje, których badanie nie miało (35).** Gdy system odmówi jednej, może wziąć późniejszą. Badanie było wtedy jeszcze zajęte tą pierwszą.
- **Koniec dnia.** System zamyka pozycję 5 minut przed końcem dnia danego rynku. Na DAX-ie to 15:55 w Nowym Jorku zamiast 16:00. Stąd 48 wcześniejszych zamknięć i największe różnice wyniku, do 0,3 R w jedną albo drugą stronę.
- **Dziura w nagraniu.** W piątek 5 grudnia 2025 ceny złota urywają się o 17:00 czasu polskiego i wracają dopiero w niedzielę. System nie miał po czym zamknąć pozycji i trzy razy wysłał alarm, tak jak powinien.

### Ten sam rok na jednym rachunku 1000 USD

Potem ten sam rok przeszedł jednym ciągiem na ustawieniach, z którymi system ma pracować na demo: 1000 USD na starcie, 0,25% ryzyka na transakcję, spread i poślizg jak u brokera. Złoto było dostępne od 0,01 uncji, a indeksy od 0,10 USD za punkt, więc to broker dobry dla małego konta. U zwykłego, ze złotem od jednej uncji, transakcji byłoby dużo mniej.

Po roku na rachunku było 1081,38 USD: 81,38 USD zysku z 361 transakcji. Serwer przez ten czas kosztowałby 240–290 USD.

| Miesiąc | Transakcje | Wynik w USD |
|---|---|---|
| Listopad 2025, od 17. | 15 | −7,78 |
| Grudzień | 29 | +2,99 |
| Styczeń 2026 | 43 | +14,46 |
| Luty | 30 | +0,55 |
| Marzec | 23 | −11,20 |
| Kwiecień | 31 | +18,39 |
| Maj | 24 | −10,85 |
| Czerwiec | 21 | +5,90 |
| Lipiec | 26 | +1,96 |
| Sierpień | 37 | +44,84 |
| Wrzesień | 41 | +11,83 |
| Październik | 30 | −6,85 |
| Listopad, do 13. | 11 | +17,15 |

To nie jest dowód, że system zarabia, bo te cztery strategie wybrałem, znając już ten rok. Pokazuje za to, jak wygląda takie konto:

- **Prawie połowę zysku dała jedna transakcja:** 37,19 USD na S&P 500 4 sierpnia. Bez niej rok skończyłby się na +44 USD.
- **20 USD dziennie to inna skala.** Średnia z 20 kolejnych sesji mieściła się między −1,04 a +2,54 USD dziennie.
- **Limity trzymały.** Najgorszy dzień to −6,16 USD, największy spadek od szczytu 29,31 USD (2,7%). Cztery razy spadek przekroczył 2,5% i system sam zmniejszył stawkę o połowę.
- **Audyt wstrzymał jedną strategię.** `noise-136f-indices` straciła 11,4 R w 33 transakcjach. To już więcej, niż audyt uznaje za zwykłego pecha, więc od 4 września nie handlowała.
- **System robił to samo co badanie.** Do 12 listopada wziął 359 transakcji i 358 z nich jest też w badaniu. 339 zamknęło się w tej samej minucie i z tego samego powodu, a 17 kilka minut później, bo stop loss stał w systemie o włos dalej. Zostają dwie: dziura w nagraniu z 5 grudnia i złoto z 9 grudnia, gdzie w badaniu stop loss zadziałał o 2 centy, a w systemie nie. Pozostałych 870 transakcji z badania system nie wziął: przy 718 najmniejsza możliwa pozycja ryzykowałaby więcej, niż wolno, 144 przypadły na czas po wstrzymaniu strategii, a 8 zatrzymały inne limity.

Baza po roku ma 38 MB, a jej dziennik jest nienaruszony (4005 wpisów).

### Dwanaście miesięcy w trybie ryzykownym

Cały system przeszedł też 12 pełnych miesięcy nagrań w [trybie ryzykownym](INSTALACJA.md#tryb-ryzykowny). Każdy miesiąc zaczynał od 1000 USD, jak miesięczne demo. Dźwignia 1:20, złoto od 1 uncji (0,01 lota), indeksy od 0,10 USD na punkt, wszystkie cztery strategie.

| Miesiąc | Transakcje | Wynik w USD | Najniższy stan konta |
|---|---|---|---|
| Listopad 2025 | 46 | −257 | 743 |
| Grudzień | 52 | −517 | 463 |
| Styczeń 2026 | 68 | −89 | 741 |
| Luty | 52 | +406 | 717 |
| Marzec | 40 | −205 | 450 |
| Kwiecień | 54 | −331 | 568 |
| Maj | 60 | −383 | 606 |
| Czerwiec | 60 | +902 | 736 |
| Lipiec | 62 | +130 | 615 |
| Sierpień | 54 | +194 | 982 |
| Wrzesień | 74 | +63 | 641 |
| Październik | 63 | +181 | 658 |

- **Średnio +8 USD miesięcznie**, czyli mniej niż kosztuje serwer. Sześć miesięcy na minusie, dwa powyżej 400 USD, w dwóch konto spadło po drodze poniżej połowy.
- **Pozycje takie, jak miały być:** 78% transakcji na złocie miało 0,02–0,04 lota.
- **Limity trzymały.** Najgorszy dzień zabrał 25% konta (388 USD z 1521), a limit to 30%. Jedna transakcja straciła najwyżej 1,3 raza tyle, ile miała ryzykować, bo cena przeskoczyła stop.
- **Zgadza się z symulacją** z [badania](BADANIE.md#tryb-ryzykowny): dla tych samych miesięcy daje ona średnio −2 USD.

Osobny sędzia ocenił też 1500 losowych przebiegów w tym trybie. Z ponad 53 000 przyjętych zleceń żadne nie wyszło ponad limit ani ponad wolny depozyt.

### Próby generalne z awariami

Cały system, ze wszystkimi procesami, pracował w trybie demo ze sztucznym terminalem, a osobny program psuł mu otoczenie. Trzeci program, niezależny, co 5 sekund porównywał zapisy systemu z tym, co ma broker.

| Próba | Czas | Zakłócenia | Zlecenia | Naruszenia |
|---|---|---|---|---|
| 1 | 95 minut | 57 | 30 | 0 |
| 2 | 91 minut | 44 | 70 | 0 |
| 3 | 97 minut | 40 | 78 | 0 |
| 4 | 97 minut | 28 | 54 | 0 |
| 5 | 159 minut | 40 | 86 | jedna pozycja zamknięta 6 minut po czasie |
| 6 | 4 godziny | 74 | 84 | 0 |
| 7, gotowa wersja | 2 godziny | 47 | 59 | dwie pozycje zamknięte 5 minut po czasie |

Naruszenie to podwójne zlecenie, pozycja bez stopu, przekroczony limit, pozycja nieznana systemowi albo zamknięta za późno.

W pierwszych sześciu próbach biblioteka MetaTradera też była udawana. Siódma była najbliżej prawdy: cały program działał na Pythonie dla Windowsa (na Linuksie, przez Wine) i w każdym procesie używał prawdziwej biblioteki MetaTrader5. Udawany był tylko terminal, osobny program, który ta biblioteka sama uruchamiała. Prośba o zakończenie szła przez plik, bo Wine nie przekazuje programom sygnału, którego używa do tego Windows. Sam ten sygnał sprawdzają testy na prawdziwym Windowsie.

Dwie spóźnione pozycje z siódmej próby to skutek błędu w udawanym terminalu: po zamknięciu nie potrafił się uruchomić. Program próbował dalej, po 4 minutach wysłał alarm, a gdy terminal wstał, zamknął obie w kilka sekund. Później sam poradził sobie i z terminalem, który zawisł, i z takim, który nikogo nie wpuszczał.

Zakłócenia to: procesy zabijane i zamrażane, terminal zawieszony, zamknięty albo taki, który nikogo nie wpuszcza, brak połączenia, stojące ceny, zablokowana baza, zgubione i spóźnione odpowiedzi brokera, wyłącznik awaryjny z panelu i z pliku. Od trzeciej próby terminal pokazuje też nowe pozycje dopiero po chwili, tak jak prawdziwy. Od piątej program był też zatrzymywany w najgorszych chwilach: przy zablokowanej bazie, bez połączenia i zaraz po zleceniu, na które nikt nie odpowiedział. Od szóstej ginął też sam nadzorca.

W trzeciej próbie zdarzyło się też coś, czego nie planowałem: zrestartował się cały komputer, na którym to działało, z dwiema otwartymi pozycjami. Baza przetrwała nienaruszona, a system 16 sekund po starcie zamknął obie, bo ich czas już minął.

W pierwszej próbie strata doszła do limitu dnia i system odmówił wszystkich 41 następnych wejść. Raz zatrzymał się sam, bo spóźnione zlecenie zamykające otworzyło pozycję w drugą stronę: rozpoznał ją, zamknął w sekundę i wysłał alarm.

Czwarta próba znalazła błąd w treści alarmu. Zlecenie przepadło przy braku połączenia, a telefon napisał, że została otwarta pozycja. Teraz system odróżnia pozycję od zlecenia bez odpowiedzi.

Piąta znalazła za długą przerwę nadzorcy. Program handlujący padł siedem razy w krótkim czasie, więc nadzorca czekał z następnym startem 5 minut. Przez ten czas jednej pozycji pilnował tylko stop loss u brokera. Teraz, dopóki na demo może być coś otwarte, przerwa trwa najwyżej minutę.

Program różnił się w tych próbach od gotowego trzema rzeczami, żeby w krótkim czasie działo się dużo. Sygnały były losowe, więc wynik w dolarach niczego nie mówi o strategiach. Nie działał limit 12 transakcji dziennie. Zlecenie bez odpowiedzi było uznawane za przepadłe po 4 minutach, a nie po godzinie.

### Losowe światy

21 losowych rynków z awariami, wpłatami, wypłatami i restartami, razem 83 668 kroków. Każdą z ponad 23 000 decyzji ocenił drugi, osobno napisany sędzia. Ani razu system nie pozwolił na coś, czego sędzia zabraniał.

Same limity ryzyka przeszły 6000 losowych przebiegów: z ponad 31 000 zleceń żadne przyjęte nie wyszło ponad limit.

Osobno jeden dzień z czterema strategiami powtórzono setki razy. Za każdym razem w innym miejscu nie udawało się jedno pytanie do terminala albo jeden zapis w bazie, program ginął albo ktoś kazał mu się zatrzymać. Żadne zlecenie nie wyszło dwa razy i nigdy nie zostawała otwarta pozycja bez opieki. Ostatni przegląd dołożył 970 przebiegów jednej minuty, w której jedna pozycja ma się zamknąć, a dwie otworzyć, w tym 450 z dwiema albo trzema awariami naraz.

### Prawdziwe rzeczy

| Co | Wynik |
|---|---|
| MetaTrader 5, wersja 6416, na Windows Server 2025 ([przebieg](https://github.com/Wikingss/crypto-bot/actions/runs/51143252511)) | Instaluje się bez pytań. Nadzorca zamyka go grzecznie w 2 sekundy, także gdy wiszą w nim okna, a program sam uruchamia go od nowa. Bez zalogowanego rachunku nie wpuszcza programu, a `desk doctor` mówi, co zrobić. |
| Biblioteka MetaTrader5 5.0.6231 | Ta próba wykryła najgroźniejszy błąd ze wszystkich: biblioteka odrzucała sprawdzenie każdego zlecenia, więc na prawdziwym terminalu system nie otworzyłby żadnej transakcji. Udawany terminal tego nie pokazywał. Po naprawie przeszły przez nią testy połączenia, zleceń, kontroli przed startem i pętli handlowej, razem około miliona pytań. Biblioteka wysyła do terminala dokładnie to, o co pyta program, bajt po bajcie, i oddaje bez zmian to, co terminal odpowiedział. Po drugiej stronie stał nadal udawany terminal. |
| Strony Fed, EBC, BEA i ForexFactory | Czytane poprawnie. Terminy posiedzeń Fed zgadzają się z tymi w programie. |
| Wiadomości na telefon (ntfy) i zewnętrzny strażnik (healthchecks.io) | Działają, także polskie litery. |
| Serwer Claude API | Tylko odmowa przy zmyślonym kluczu, rozpoznana poprawnie. Prawdziwej odpowiedzi modelu nie było. |

Ten sam przebieg z terminalem potrafi więcej, gdy dostanie rachunek **demo**: loguje terminal, wysyła jedno zlecenie próbne i przez kilka minut prowadzi cały system w symulacji. Na prawdziwym rachunku nikt tego jeszcze nie uruchomił, tylko na udawanym brokerze. Jak to zrobić, mówi [INSTALACJA.md](INSTALACJA.md#najpierw-za-darmo-próba-bez-serwera).

## Niezależne przeglądy

Każdą część po napisaniu przejrzał ktoś inny niż autor, z poleceniem, żeby ją zepsuł. Najważniejsze cztery części (zlecenia, pętla, limity, badanie) przeszły to dwa razy: drugi recenzent próbował obalić ustalenia pierwszego i szukał dalej. Autorzy i recenzenci to agenci AI, nie ludzie.

Na koniec pięciu nowych recenzentów sprawdziło całość jeszcze raz: zgodność z planem, instrukcje, bezpieczeństwo, pieniądze i pętlę handlową. Po nich osiemnastu następnych, w siedmiu rundach, oglądało już głównie same naprawy, bo to one potrafiły wnieść nowy błąd. Ostatni dwaj nie znaleźli już nic poważnego.

Znaleźli razem około 390 błędów i braków. Najgroźniejsze, wszystkie naprawione:

- Wpłata na rachunek wyłączała limit straty dnia, a system mógł wziąć własny zysk za wpłatę.
- Gdy baza albo terminal stanęły między decyzją a zleceniem, zlecenie wychodziło po nowej cenie, ale ze starą wielkością.
- Gdy broker nie pokazywał historii transakcji, wyłącznik awaryjny nie zamykał pozostałych pozycji.
- Gdy terminal padł w trakcie zlecenia, a zaraz potem ktoś włączył symulację, pozycja na demo zostawała bez opieki i bez słowa.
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
