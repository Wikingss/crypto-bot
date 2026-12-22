# Obsługa i zatrzymanie awaryjne

System pracuje sam. Ten dokument mówi, co sprawdzać, jak go natychmiast zatrzymać i co znaczą wiadomości na telefonie. Polecenia wpisuje się na serwerze, w zwykłym oknie PowerShell.

## Zatrzymanie awaryjne

Wyłącznik awaryjny **blokuje nowe pozycje i od razu zamyka wszystkie otwarte**. Są cztery sposoby, zacznij od pierwszego dostępnego:

1. **Panel** (także na telefonie): przycisk **Zatrzymaj handel**, powód, potem **Tak, zatrzymaj**.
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

## Wiadomości na telefonie

Alarmy mają w tytule słowo `ALARM`. Wiadomość może przyjść dwa razy, to nie jest osobne zdarzenie.

### Działaj od razu

| Wiadomość | Co znaczy | Co zrobić |
|---|---|---|
| `pozycje zostaly otwarte`, `na rachunku demo sa otwarte pozycje`, `NIE UDALO SIE zamknac` albo `POZYCJA PROBY MOZE BYC OTWARTA` | Program kończył pracę i nie zdołał czegoś zamknąć. Pilnuje tego tylko stop loss u brokera. | Zamknij tę pozycję ręcznie, w terminalu albo w aplikacji MetaTrader 5 na telefonie. |
| `na rachunku u brokera sa otwarte pozycje systemu … W trybie DRY_RUN nikt ich nie pilnuje` | System pracuje w symulacji, a na demo została jego pozycja, na przykład po przywróceniu kopii. | Zamknij ją w terminalu. |
| `od … min nie ma polaczenia z brokerem` | Terminal nie łączy się z brokerem od 15 minut, a przy otwartej pozycji od 2. Wejścia są wstrzymane, pozycji pilnuje stop u brokera. | Sprawdź na serwerze, czy terminal jest zalogowany i czy nie czeka w nim jakieś okno. Otwarte pozycje możesz zamknąć w telefonie. |
| `handel zatrzymany: …` | Blokada, która sama nie mija. Powód stoi po dwukropku. Wszystko zostało zamknięte. | [Ustal powód i dopiero potem zdejmij blokadę](#blokady-handlu). |
| `…; pozycje sa zamykane, nowych nie bedzie` | Ktoś nacisnął wyłącznik awaryjny. | Jeśli to nie Ty, sprawdź, kto ma dostęp do panelu i serwera. |
| `… BROKER: … zamkniete poza systemem (SO)` | Broker sam zamknął pozycję, bo na rachunku zabrakło depozytu. | Naciśnij wyłącznik i sprawdź rachunek w terminalu. Przy ustawionych limitach to się nie powinno zdarzyć. |
| `baza danych nie odpowiada` | Coś blokuje plik bazy. Po 2 minutach program sam zamyka pozycje. | Zamknij programy, które otwierają `desk.db`. Gdy to nie one, uruchom serwer ponownie. |
| `baza danych jest uszkodzona` albo `dziennik zmieniony poza programem` | Baza danych nie przeszła codziennej kontroli. | [Przywróć kopię](#kopie-i-przywracanie). |
| Alarm z healthchecks.io | Milczy cały serwer albo internet, albo system jest zatrzymany. | Połącz się przez Tailscale. Gdy się nie da, użyj konsoli dostawcy serwera, a pozycje sprawdź w telefonie. |

### Sprawdź jeszcze tego dnia

| Wiadomość | Co znaczy | Co zrobić |
|---|---|---|
| `brak nowych notowan od … min` albo `notowania przychodza juz stare` | Ceny jednego rynku nie dochodzą albo zegar się rozjechał. Dopóki to trwa, na tym rynku nic się nie otworzy. | W lokalne święto to normalne, na przykład w Poniedziałek Wielkanocny na DAX. W zwykły dzień sprawdź terminal, a potem `desk doctor`. |
| `zlecenie … bez odpowiedzi brokera od … s`, `pozycja … nie jest jeszcze zamknieta` albo `pozycja … zniknela, a broker nie pokazuje jej zamkniecia` | Broker długo nie odpowiada. Program pyta dalej i sam to wyjaśnia. | Jeśli wiadomość się powtarza, porównaj pozycje w telefonie z `desk status`. |
| `nie ma u brokera czynnego instrumentu dla rynku …` | Strategie na tym rynku nie handlują. | Jeśli broker nazywa go inaczej, wpisz tę nazwę w `desk.toml`, część `[symbols]`. |
| `broker zmienil warunki kontraktu` | Zmieniła się na przykład wielkość kontraktu albo najmniejsza pozycja. | Uruchom `desk doctor`. |
| `poslizgi w … kosztuja srednio …` | Zlecenia tej strategii realizują się gorzej, niż zakładało badanie. | Zapisz to do oceny miesiąca. Prawdziwy wynik byłby gorszy od badania. |
| `W kalendarzu programu brakuje`, `w kalendarzu programu zabraknie` albo `Rozne terminy` | Nie wiadomo, kiedy jest ważna publikacja. W tym czasie system nie otwiera pozycji. | Zaktualizuj program. Terminy sięgają listopada 2027. |
| `dysk jest prawie pelny` | Zostało mniej niż 2 GB. | Usuń zbędne pliki z serwera. |
| `trader zatrzymany przez blad …` albo `nadzorca, …` | Błąd w programie. Przy pierwszym pozycje zostały zamknięte, a handel startuje od nowa. | Prześlij treść razem z plikami z `C:\desk\var\logs` osobie, która poprawia program. |
| `liczba procesow, ktore nadal dzialaja` | System jest wyłączony, ale coś po nim zostało. | Uruchom serwer ponownie. |

### Nic nie musisz robić

| Wiadomość | Co znaczy |
|---|---|
| `Wynik dnia: …` | Podsumowanie po każdej sesji. |
| `desk uruchomiony`, `desk zatrzymany` | System wstał albo został wyłączony. Jeśli nikt tego nie robił, zajrzyj do alarmów w panelu. |
| `… dzis nic juz nie otworze` | Strata dnia doszła do limitu i wszystko zostało zamknięte. Handel wraca sam z następnym dniem handlowym. |
| `proces nie daje znaku zycia, zatrzymany` albo `proces zakonczyl sie sam` | Część programu zawisła albo padła kilka razy z rzędu. Nadzorca uruchamia ją od nowa, a gdy handel zawiśnie drugi raz w ciągu godziny, także terminal. Przy powtórkach zajrzyj do `C:\desk\var\logs`. |
| `znowu pracuje`, `polaczenie z brokerem wrocilo`, `baza danych znowu odpowiada`, `wylacznik awaryjny zwolniony` | Wcześniejszy kłopot minął. |
| `… SUSPENDED: …` z nazwą strategii | Strategia miała błąd albo wynik wyraźnie gorszy niż w badaniu i została wstrzymana. Nie przywracaj jej bez zrozumienia powodu. |

Niektóre rzeczy są tylko w panelu, w alarmach. Najważniejsza to `terminal nie odpowiada, zostanie uruchomiony od nowa`: gdy MetaTrader przez kilka minut nie wpuszcza programu, system sam go zamyka i otwiera. Jeśli chcesz dłużej pracować w terminalu, zatrzymaj najpierw system.

## Blokady handlu

**Limit dnia (1%)** mija sam. Wszystko jest zamykane, a nowe wejścia wracają następnego dnia handlowego, od 23:00 czasu polskiego. Wcześniej nie wrócą, nawet gdy kurs zawróci albo coś wpłacisz.

Pozostałe blokady trwają, dopóki ich nie zdejmiesz:

| Powód | Co się stało | Co sprawdzić |
|---|---|---|
| `obsuniecie … od szczytu …` | Obsunięcie doszło do 5% od szczytu albo brakuje do niego mniej, niż może stracić jedna transakcja. | Czy strata wynika ze strategii, czy z błędu albo złych warunków brokera. Przeczytaj `desk report` z ostatnich dni. To moment, żeby się zatrzymać, a nie formalność. |
| `nierozpoznana odpowiedz brokera` | Broker odpowiedział na zlecenie kodem, którego program nie zna. | Czy w MetaTraderze nie ma pozycji, której nie widać w `desk status`. |
| `pozycja … zniknela … od godziny` | Pozycji już nie ma, a broker przez godzinę nie pokazał, jak się zamknęła. Wyniku tej transakcji nie ma w zapisach. | Historię tej transakcji w terminalu. |
| `pozycja … nie ma stop lossa` | Stop loss zniknął u brokera, więc program zamknął pozycję. | Czy ktoś nie zmienił go ręcznie. |
| `spozniona realizacja` | Broker wykonał zlecenie, które program uznał już za przepadłe. Pozycja jest od razu zamykana. | Łącze z brokerem w tym czasie. |
| `pozycja … ma znak systemu, a nie ma jej w zapisach` | Coś poza tym programem handluje na tym rachunku albo baza pochodzi z kopii. Pozycja jest zamykana. | Czy nie działa drugi komputer z tym samym rachunkiem. |

Gdy znasz powód:

```powershell
desk resume --reason "co ustalilem"
```

Po blokadzie za obsunięcie liczy się ono od tej chwili od nowa, od obecnego kapitału. Po kilku takich wznowieniach łączna strata może więc być dużo większa niż 5%. Po każdej innej blokadzie szczyt zostaje ten sam.

Wpłata na rachunek nie jest zyskiem: program zapisze w dzienniku `na rachunku przybylo …` i o tyle samo podniesie początek dnia i szczyt. Wypłata liczy się jak strata, więc może zatrzymać handel. Bonusu od brokera program nie liczy, dlatego panel pokazuje mniejszy kapitał niż terminal.

Gdy w `desk.toml` jest `capital`, system gra tylko tą częścią rachunku. Zyski, straty, wpłaty i wypłaty idą na jej konto, a reszta jest nietykana i panel pokazuje ją osobno. Po zmianie `capital` limity liczą się od nowa, od nowej kwoty.

Limitów nie da się podnieść powyżej granic zapisanych w kodzie. Możesz je obniżyć w `config\desk.toml`.

## Polecenia

| Polecenie | Co robi |
|---|---|
| `desk status` | stan systemu na jednym ekranie |
| `desk report` | podsumowanie ostatniej sesji, z `--day 2027-01-15` wybranego dnia |
| `desk doctor` | kontrola całości, do 2 minut |
| `desk try-order` | kupuje i od razu zamyka najmniejszą pozycję na demo; potrzebne raz na każdym rachunku, przed włączeniem zleceń |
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
3. Po restarcie sprawdź `desk status`, a w poniedziałek rano `desk doctor`. Terminal mógł się w międzyczasie sam zaktualizować.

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

Gdy po powrocie system pisze `baza ma nowsza wersje`, [przywróć kopię](#kopie-i-przywracanie), którą zrobił ten skrypt.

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

Transakcji zawartych po zrobieniu kopii baza nie zna. Jeśli jakaś jest jeszcze otwarta, to w trybie DEMO system sam ją zamknie i zatrzyma handel, dopóki nie wpiszesz `desk resume`. W symulacji tylko przyśle alarm, wtedy zamknij ją ręcznie.

## Po miesiącu

Jeden miesiąc odpowiada na pytanie, czy system działa. Na pytanie, czy zarabia, jeszcze nie.

| Pytanie | Gdzie szukać | Dobrze |
|---|---|---|
| Czy działał bez przerwy? | alarmy, `desk report` | żadnego restartu, którego nie rozumiesz |
| Czy trzymał zasady? | panel, ryzyko i transakcje | zero pozycji na noc, limity nieprzekroczone |
| Czy koszty są takie jak w badaniu? | wiadomości `poslizgi w …`, panel, szczegóły transakcji | żadnej takiej wiadomości |
| Czy wynik pasuje do badania? | panel, strategie | żadna nie została wstrzymana za wynik |
| Czy to się opłaca? | wynik minus serwer i API | patrz [liczby z badania](BADANIE.md) |

Ujemny miesiąc nie znaczy, że system jest zepsuty, a dodatni nie znaczy, że zarabia. Do oceny wyniku potrzeba co najmniej 120 dni i 200 transakcji.

Ten program nie obsługuje prawdziwych pieniędzy i odmówi pracy na takim rachunku. Zanim ktokolwiek zacznie o tym myśleć, przeczytaj ostatnie rozdziały [audytu](AUDYT.md) i [badania](BADANIE.md).
