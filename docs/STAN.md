# Co działa, a co nie

Stan na 25 grudnia 2026.

**W skrócie:** program jest gotowy i sprawdzony wszędzie tam, gdzie dało się to zrobić bez Twojego serwera i rachunku. **Nie przeszło jeszcze ani jedno zlecenie przez prawdziwy terminal z rachunkiem**, a model Claude nie dał jeszcze ani jednej prawdziwej odpowiedzi. Żadna strategia nie ma dowodu, że zarabia.

## Co działa i skąd to wiadomo

„Udawany” znaczy: sprawdzone na programie, który udaje tę rzecz, także gdy ona się psuje.

| Część | Sprawdzone na prawdziwym | Tylko na udawanym |
|---|---|---|
| Instalacja, aktualizacja, powrót do starej wersji | Windows Server 2022 i 2025 | |
| Badanie strategii | notowania 13 rynków z lat 2010–2026 | |
| Pętla handlowa: sygnały, limity, zamykanie na koniec dnia | rok nagranych notowań (257 sesji), także jednym ciągiem na rachunku 1000 USD; transakcje zgodne z badaniem | |
| Połączenie z MetaTraderem | biblioteka MetaTradera: start terminala, wszystkie pytania i odpowiedzi; sam terminal: instalacja, start, zamknięcie, odmowa bez zalogowania | terminal z rachunkiem: ceny, historia, zegar serwera |
| Zlecenia: wysłanie, odmowa, brak odpowiedzi, uzgadnianie | biblioteka MetaTradera | terminal i broker, razem z awariami |
| Wyłącznik awaryjny: panel, polecenie, plik | cały system pracujący naraz | broker |
| Limity ryzyka i blokady, także w trybie ryzykownym | nagrane sesje | losowe rynki i awarie |
| Nadzorca: procesy, które padły albo zawisły | prawdziwe procesy na Windows i Linuksie | |
| Wiadomości na telefon i zewnętrzny strażnik | ntfy i healthchecks.io | |
| Kalendarz publikacji | strony Fed i ForexFactory | |
| Przeglądy, opis dnia i propozycje AI | tylko odmowa przy złym kluczu | odpowiedzi modelu i ich koszt |
| Panel | przeglądarka Chromium na Linuksie, ekran komputera i telefonu | |
| Zamknięcie zdalnego pulpitu przed internetem | zapora Windows Server | Tailscale |
| Kopie bazy, przywracanie, kontrola dziennika | tak | |

Windows Server 2022 i 2025 to jednorazowe komputery, które GitHub włącza na czas testu i zaraz potem kasuje. Na Twoim serwerze nikt jeszcze niczego nie uruchamiał.

Liczby i sposób sprawdzania: [TESTY.md](TESTY.md).

## Czego nikt jeszcze nie sprawdził

| Co | Kiedy się okaże |
|---|---|
| Zlecenie przez prawdziwy terminal i prawdziwego brokera | w [darmowej próbie bez serwera](INSTALACJA.md#najpierw-za-darmo-próba-bez-serwera) albo dopiero w [punkcie 10 instalacji](INSTALACJA.md#10-włączenie-zleceń-na-demo) |
| Czy Twój broker ma dość małe pozycje na 1000 USD i czy nie jest za drogi | `desk doctor` po zalogowaniu, linie `symbols` i `spreads` |
| Jakość i prawdziwy koszt przeglądów AI | pierwszy dzień z kluczem; limit 0,50 USD dziennie działa od pierwszego zapytania |
| Praca bez przerwy dłużej niż 4 godziny | pierwszy tydzień w symulacji |
| Start po zalogowaniu, automatyczne logowanie po restarcie serwera, Tailscale razem z zaporą | punkty 7 i 9 instalacji |
| Panel w Safari i Firefoksie | otwórz i zobacz |
| Czy zlecenia na prawdziwym rynku kosztowałyby tyle, ile zakłada badanie | demo tego nie pokaże, bo realizuje zlecenia lepiej niż prawdziwy rynek |

## Z czym trzeba żyć

**Pieniądze**

- Strategie handlują na czterech rynkach: złoto, S&P 500, Nasdaq 100 i DAX. Program zbiera i porównuje też srebro i 8 par walut, ale na nich nie handluje. Waluty traciły w badaniu w obu okresach. Srebro też: w latach 2010–2023 wszystkie 27 sprawdzonych ustawień, w latach 2024–2026 25 z 27. Kryptowalut nie ma.
- Na 1000 USD przechodzi tylko część transakcji, u zwykłego brokera około 13% i żadna na złocie. Dlatego wybór brokera jest ważniejszy niż wszystko inne w tym projekcie: [INSTALACJA.md](INSTALACJA.md#wybór-brokera).
- W [trybie ryzykownym](INSTALACJA.md#tryb-ryzykowny) zwykły broker wystarcza, ale może przepaść całe konto. Większość miesięcy od 2020 roku skończyłaby się w nim stratą, a średnią ratuje kilka bardzo dobrych: [liczby](BADANIE.md#tryb-ryzykowny).
- Miesiąc pokaże, czy system działa bez awarii. Nie pokaże, czy strategia zarabia: [BADANIE.md](BADANIE.md#czego-można-się-spodziewać-na-demo).
- Prowizja brokera nie wchodzi do limitu jednej transakcji. Na złocie dodaje do straty około 0,7%, na walutach do 5%.
- Gdy terminal pokaże nowe saldo o chwilę wcześniej niż koniec pozycji, ta sama strata liczy się przez moment dwa razy. Limit dnia może wtedy zadziałać trochę za wcześnie, nigdy za późno.

**Rynek**

- Panel pokazuje, czy rynek jest w trendzie, czy chodzi w bok. To sam opis. Nie otwiera i nie blokuje transakcji, bo strategie były badane bez takiego filtra.
- Program działa całą dobę, ale rynek nie. Złotem można handlować od poniedziałku 0:00 do piątku 23:00, z przerwą od 23:00 do 24:00.
- Nieplanowanego zamknięcia giełdy, na przykład z powodu żałoby narodowej, program nie zna z góry. Pozycja na indeksie zostałaby wtedy na noc, ze stop lossem u brokera.
- Terminy ważnych publikacji sięgają listopada 2027. Potem bez aktualizacji system sam przestanie otwierać pozycje.

**Obsługa**

- Na tym rachunku nie handluj ręcznie. Obca pozycja wstrzymuje system, a na rachunku typu netting skleiłaby się z jego pozycją.
- Na rachunku typu netting zlecenie zamknięcia może bardzo rzadko pójść dwa razy i otworzyć odwrotną pozycję. Muszą się na to złożyć dwie rzeczy naraz: broker nie odpowie na pierwsze zlecenie, a w tej samej minucie ktoś przestawi zegar serwera do przodu albo program zatrzyma się z zablokowaną bazą danych i ruszy od nowa. Program działający w trybie demo zamknie taką pozycję sam. Zatrzymany albo przełączony w tej samej minucie na symulację nie zrobi tego. Rachunek **hedging** nie ma tego kłopotu.
- Panel nie ma hasła. Chroni go to, że słucha tylko na serwerze i jest widoczny tylko przez Twoją sieć Tailscale.
- MetaTrader po instalacji sam włącza serwer, przez który programy AI mogą składać zlecenia. Wyłącza się go ręcznie, a system sprawdza to tylko podczas `desk doctor` i przy włączaniu trybu demo.
- Zawieszanie słabej strategii to bezpiecznik na duże awarie. Małego pogorszenia nie zauważy w miesiąc.

## Nierozwiązane problemy

| Problem | Co z nim zrobić |
|---|---|
| Nie wiem, o której Twój broker kończy handel na DAX-ie w piątki. W nagraniach to 16:00 w Nowym Jorku, w inne dni 16:15. System uczy się tego z historii brokera i zamyka 5 minut wcześniej. | Przed 8 stycznia 2027 zajrzyj w terminalu do **Specification** DAX-a, część **Sessions**. Gdy w piątek handel kończy się przed 22:00 czasu polskiego, napisz to osobie, która poprawia program |
| Biblioteka MetaTrader5 potrafi zawisnąć bez końca. Nadzorca uruchamia wtedy program od nowa, ale przez kilka minut pozycji pilnuje tylko stop loss u brokera. | nic, to wada biblioteki |
| Broker może odpowiedzieć kodem, którego nie ma w dokumentacji. System zamyka wtedy wszystko i czeka na człowieka. | sprawdzić powód, potem `desk resume` |
| Gdy baza danych nie działa od pierwszej minuty, wiadomość na telefon nie wyjdzie. Zauważy to tylko zewnętrzny strażnik. | ustawić `DESK_PING_URL` |
| Po przerwanej instalacji, na przykład przez brak prądu, system sam nie wstanie. | uruchomić `install.ps1` jeszcze raz |

## Zanim ktoś wpłaci prawdziwe pieniądze

Ten program tego nie potrafi i tak zostało zaprojektowane. Jeden dobry miesiąc na demo nie jest powodem, żeby to zmienić. Potrzeba co najmniej 120 dni i 200 transakcji zgodnych z badaniem (przy 1000 USD to od pół roku do dwóch lat), umowy brokera, która pozwala na handel przez program, i własnego rachunku tej osoby. Prowadzenie cudzego rachunku może wymagać zezwolenia, a za jego brak grozi kara, więc zapytaj wcześniej prawnika.

Różnice między tym systemem a pierwotnym planem opisuje [AUDYT.md](AUDYT.md).
