# Obsługa i zatrzymanie awaryjne

System pracuje sam. Ten dokument mówi, co sprawdzać, jak go natychmiast zatrzymać i co znaczą wiadomości na telefonie. Polecenia wpisuje się na serwerze, w zwykłym oknie PowerShell.

## Zatrzymanie awaryjne

Wyłącznik awaryjny **blokuje nowe pozycje i od razu zamyka wszystkie otwarte**. Są cztery sposoby, zacznij od pierwszego dostępnego:

1. **Panel** (także na telefonie): przycisk wyłącznika awaryjnego, potem potwierdzenie.
2. **Polecenie** na serwerze:

```powershell
desk kill "dlaczego zatrzymuje"
```

3. **Plik.** Utwórz pusty plik o nazwie `KILL`, bez rozszerzenia, w katalogu `C:\desk\var`. Działa także przy zepsutej bazie danych.
4. **MetaTrader**, gdy program nie odpowiada: w terminalu wyłącz przycisk **Algo Trading** i zamknij pozycje ręcznie. To samo zrobisz w aplikacji MetaTrader 5 na telefonie, po zalogowaniu na ten sam rachunek demo.

Potem sprawdź, czy nic nie zostało:

```powershell
desk status
```

Każda pozycja ma stop loss u brokera, więc jest chroniona także wtedy, gdy cały serwer nie działa.

Po wciśnięciu wyłącznika healthchecks.io też przyśle alarm. To normalne, bo zatrzymany system celowo przestaje meldować, że wszystko jest w porządku.

### Wznowienie

Najpierw ustal, co się stało (`desk status`, zakładka z alarmami w panelu). Potem:

```powershell
desk unkill --reason "co bylo przyczyna"
```

Wyłącznika nie da się zwolnić z panelu.

## Codziennie

Po każdej sesji na telefon przychodzi podsumowanie dnia. Jeśli przyszło i nie ma alarmów, nic nie musisz robić. Dokładniej pokazują to panel i:

```powershell
desk status
desk report
```

Wiersze zaczynające się od `!` wymagają uwagi. Dzień bez transakcji jest normalny.

## Alarmy na telefonie

| Wiadomość | Co znaczy | Co zrobić |
|---|---|---|
| `desk uruchomiony` | System wstał, na przykład po restarcie serwera. | Nic. Jeśli nikt go nie restartował, zajrzyj do alarmów w panelu. |
| `wylacznik awaryjny …` | Ktoś nacisnął wyłącznik. Wszystko jest zamykane. | Jeśli to nie Ty, sprawdź, kto ma dostęp do panelu i serwera. |
| `od … min nie ma polaczenia z brokerem` | Terminal nie łączy się z brokerem od 15 minut, a przy otwartej pozycji od 2. Wejścia są wstrzymane, pozycji pilnuje stop u brokera. | Wejdź na serwer i sprawdź, czy terminal jest zalogowany i czy nie czeka w nim jakieś okno. Otwarte pozycje możesz zamknąć w aplikacji MetaTrader na telefonie. |
| `strata dnia … przekroczyla dzienny limit …` | Dzisiejsza strata doszła do limitu. Wszystko zostało zamknięte i dziś nic się już nie otworzy. | Nic. Handel wraca sam z następnym dniem handlowym. |
| `handel zatrzymany: …` | Blokada, która sama nie mija. Powód stoi po dwukropku. Wszystko zostało zamknięte. | [Ustal powód i dopiero potem zdejmij blokadę](#blokady-handlu). |
| `proces nie daje znaku zycia, zatrzymany` albo `proces zakonczyl sie sam` | Część programu zawisła albo padła kilka razy z rzędu. Nadzorca uruchamia ją ponownie, a gdy handel zawiśnie drugi raz w ciągu godziny, zamyka też terminal. | Nic, jeśli przyjdzie `znowu pracuje`. Przy powtórkach zajrzyj do `C:\desk\var\logs`. |
| `baza danych nie odpowiada` | Coś blokuje plik bazy. Po 2 minutach program sam zamyka pozycje. | Zamknij programy, które otwierają `desk.db`. Gdy to nie one, uruchom serwer ponownie. |
| `trader zatrzymany przez blad …` | Błąd w programie handlu. Pozycje zostały zamknięte, program startuje od nowa. | Prześlij treść razem z plikiem `trader.log` osobie, która poprawia program. |
| `pozycje zostaly otwarte`, `sa otwarte pozycje` albo `NIE UDALO SIE zamknac` | Program kończył pracę i nie zdołał czegoś zamknąć. Pilnuje tego tylko stop loss u brokera. | Zamknij tę pozycję ręcznie w MetaTraderze. |
| `broker zmienil warunki kontraktu` | Zmieniła się na przykład wielkość kontraktu albo minimalna pozycja. | Uruchom `desk doctor`. |
| Alarm z nazwą strategii | Strategia miała błąd albo wynik wyraźnie gorszy niż w badaniu i została wstrzymana. | Nic nie musisz robić. Nie przywracaj jej bez zrozumienia powodu. |
| `W kalendarzu programu brakuje` albo różnica w terminach | Nie wiadomo, kiedy jest ważna publikacja. Wejścia są wstrzymane albo termin się przesunął. | Zaktualizuj program. Terminy w programie sięgają listopada 2027. |
| `baza danych jest uszkodzona` albo `dziennik zmieniony poza programem` | Baza danych nie przeszła codziennej kontroli. | [Przywróć kopię](#kopie-i-przywracanie). |
| `dysk jest prawie pelny` | Zostały mniej niż 2 GB. | Usuń zbędne pliki z serwera. |
| Alarm z healthchecks.io | Milczy cały serwer, internet albo system jest zatrzymany. | Połącz się przez Tailscale. Gdy się nie da, użyj konsoli dostawcy serwera, a pozycje sprawdź w telefonie. |

## Blokady handlu

**Limit dnia (1%)** mija sam. Wszystko jest zamykane, a nowe wejścia wracają następnego dnia handlowego, od 23:00 czasu polskiego. Wcześniej nie wrócą, nawet gdy kurs zawróci albo coś wpłacisz.

Pozostałe blokady trwają, dopóki ich nie zdejmiesz:

| Powód | Co się stało | Co sprawdzić |
|---|---|---|
| `obsuniecie … od szczytu …` | Obsunięcie doszło do 5% od szczytu albo brakuje do niego mniej, niż może stracić jedna transakcja. | Czy strata wynika ze strategii, czy z błędu albo złych warunków brokera. Przeczytaj `desk report` z ostatnich dni. To moment, żeby się zatrzymać, a nie formalność. |
| `nierozpoznana odpowiedz brokera` | Broker odpowiedział na zlecenie kodem, którego program nie zna. | Czy w MetaTraderze nie ma pozycji, której nie widać w `desk status`. |
| `pozycja … nie ma stop lossa` | Stop loss zniknął u brokera, więc program zamknął pozycję. | Czy ktoś nie zmienił go ręcznie. |
| `spozniona realizacja zlecenia` | Broker wykonał zlecenie, które program uznał już za przepadłe. | Łącze z brokerem w tym czasie. |
| `pozycja … ma znak systemu, a nie ma jej w zapisach` | Coś poza tym programem handluje na tym rachunku. | Czy nie działa drugi komputer z tym samym rachunkiem. |

Gdy znasz powód:

```powershell
desk resume --reason "co ustalilem"
```

Po blokadzie za obsunięcie liczy się ono od tej chwili od nowa, od obecnego kapitału. Po kilku takich wznowieniach łączna strata może więc być dużo większa niż 5%. Po każdej innej blokadzie szczyt zostaje ten sam.

Wpłata na rachunek nie jest zyskiem: program zapisze w dzienniku `na rachunku przybylo …` i o tyle samo podniesie początek dnia i szczyt. Wypłata liczy się jak strata, więc może zatrzymać handel.

Limitów nie da się podnieść powyżej granic zapisanych w kodzie. Możesz je obniżyć w `config\desk.toml`.

## Polecenia

| Polecenie | Co robi |
|---|---|
| `desk status` | stan systemu na jednym ekranie |
| `desk report` | podsumowanie ostatniej sesji, z `--day 2027-01-15` wybranego dnia |
| `desk doctor` | kontrola całości, do 2 minut |
| `desk kill`, `desk unkill --reason "…"` | wyłącznik awaryjny i jego zwolnienie |
| `desk resume --reason "…"` | zdjęcie [blokady handlu](#blokady-handlu) |
| `desk mode dry`, `desk mode demo` | symulacja albo zlecenia na demo; zmiana zamyka pozycje z poprzedniego trybu |
| `desk experiments on`, `off` | czy strategie bez dowodu mogą handlować na demo |
| `desk strategy list` | strategie i ich stan |
| `desk strategy suspend NAZWA --reason "…"` | wstrzymanie strategii, jej otwarte pozycje prowadzone są do końca |
| `desk strategy resume NAZWA --reason "…"` | przywrócenie |
| `desk proposals` | propozycje agenta AI do następnego badania; przyjęcie niczego nie uruchamia |
| `desk backup`, `desk verify` | kopia bazy, kontrola bazy i dziennika |
| `desk replay --start 2026-10-05 --days 2` | praca systemu na nagranych dniach, w osobnym katalogu |

## Co tydzień, w sobotę

1. Przeczytaj tydzień w panelu: wynik, transakcje, odmowy bramki, alarmy.
2. Zainstaluj aktualizacje Windows i uruchom serwer ponownie. Same się nie instalują, wyłączył to `harden.ps1`.
3. Po restarcie sprawdź `desk status`, a w niedzielę po 23:00 `desk doctor`. Terminal mógł się w międzyczasie sam zaktualizować.

Zdalny pulpit zamykaj krzyżykiem, nigdy przez „Wyloguj”.

## Zmiana ustawień, aktualizacja, wyłączenie

Najlepiej, gdy nic nie jest otwarte. Przy otwartych pozycjach skrypty odmówią.

Po zmianie `config\desk.toml` albo `.env`:

```powershell
powershell -ExecutionPolicy Bypass -File C:\desk\deploy\windows\install.ps1
```

Nowa wersja programu. Skrypt robi kopię bazy, a gdy nowa wersja nie wstanie, wraca do poprzedniej:

```powershell
powershell -ExecutionPolicy Bypass -File C:\desk\deploy\windows\update.ps1
```

Wyłączenie do odwołania, także po restarcie serwera:

```powershell
powershell -ExecutionPolicy Bypass -File C:\desk\deploy\windows\install.ps1 -Stop
```

Usunięcie programu, bez bazy i ustawień: `deploy\windows\uninstall.ps1`.

## Kopie i przywracanie

Kopia bazy powstaje po każdej sesji w `C:\desk\var\backup`, czternaście ostatnich zostaje. Raz na jakiś czas skopiuj ten katalog poza serwer.

Przywracanie:

1. Jeśli baza jeszcze odpowiada, wpisz `desk kill "przywracam kopie"` i poczekaj, aż `desk status` nie pokaże żadnej pozycji. Potem zatrzymaj system (`install.ps1 -Stop -Force`).
2. W katalogu `C:\desk\var` zmień nazwę `desk.db` na `desk-stara.db`. Jeśli jest `desk.db-journal`, zmień nazwę też temu plikowi.
3. Skopiuj najnowszą dobrą kopię z `backup` i nazwij ją `desk.db`.
4. Uruchom `install.ps1`, potem `desk verify` i `desk status`. Na końcu zwolnij wyłącznik: `desk unkill --reason "baza przywrocona"`.

Transakcji zawartych po zrobieniu kopii baza nie zna. Jeśli jakaś jest jeszcze otwarta, system wstrzyma wejścia i pokaże obcą pozycję. Zamknij ją ręcznie w MetaTraderze.

## Po miesiącu

Jeden miesiąc odpowiada na pytanie, czy system działa. Na pytanie, czy zarabia, jeszcze nie.

| Pytanie | Gdzie szukać | Dobrze |
|---|---|---|
| Czy działał bez przerwy? | alarmy, `desk report` | żadnego restartu, którego nie rozumiesz |
| Czy trzymał zasady? | panel, ryzyko i transakcje | zero pozycji na noc, limity nieprzekroczone |
| Czy koszty są takie jak w badaniu? | panel, poślizg i spread | poślizg na stopie złota średnio około 0,30 USD na uncję |
| Czy wynik pasuje do badania? | panel, strategie | żadna nie została wstrzymana za wynik |
| Czy to się opłaca? | wynik minus serwer i API | patrz [liczby z badania](BADANIE.md) |

Ujemny miesiąc nie znaczy, że system jest zepsuty, a dodatni nie znaczy, że zarabia. Do oceny wyniku potrzeba co najmniej 120 dni i 200 transakcji.

Ten program nie obsługuje prawdziwych pieniędzy i odmówi pracy na takim rachunku. Zanim ktokolwiek zacznie o tym myśleć, przeczytaj ostatnie rozdziały [audytu](AUDYT.md) i [badania](BADANIE.md).
