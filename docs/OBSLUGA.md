# Obsługa i zatrzymanie awaryjne

System pracuje sam. Ten dokument mówi, co sprawdzać, jak go natychmiast zatrzymać i co znaczą wiadomości na telefonie. Polecenia wpisuje się na serwerze, w zwykłym oknie PowerShell.

## Zatrzymanie awaryjne

Wyłącznik awaryjny **blokuje nowe pozycje i od razu zamyka wszystkie otwarte**. Są cztery sposoby, zacznij od pierwszego dostępnego:

1. **Panel** (także na telefonie): przycisk **Zatrzymaj handel**, powód, potem **Tak, zatrzymaj**.
2. **Polecenie** na serwerze:

```powershell
desk kill "dlaczego zatrzymuje"
```

3. **Plik.** Utwórz pusty plik o nazwie `KILL` w katalogu `C:\desk\var`. Może mieć dowolne rozszerzenie, na przykład `KILL.txt`. Działa także przy zepsutej bazie danych. W PowerShell:

```powershell
New-Item C:\desk\var\KILL
```

4. **MetaTrader** na serwerze, gdy program nie odpowiada: wyłącz przycisk **Algo Trading** i zamknij pozycje ręcznie.

**Aplikacja MetaTrader 5 na telefonie nie zatrzymuje programu.** Możesz w niej tylko zamknąć pozycję, a program przy następnym sygnale otworzy nową. Gdy masz pod ręką sam telefon i panel się nie otwiera, wyłącz serwer w panelu jego dostawcy, a potem zamknij pozycje w aplikacji.

Potem sprawdź, czy nic nie zostało:

```powershell
desk status
```

Zlecenie, które w tej samej chwili było już w drodze do brokera, może jeszcze otworzyć pozycję. Program zamknie ją zaraz potem.

Każda pozycja ma stop loss u brokera, więc jest chroniona także wtedy, gdy cały serwer nie działa.

Po wciśnięciu wyłącznika healthchecks.io też przyśle alarm. To normalne, bo zatrzymany system celowo przestaje meldować, że wszystko jest w porządku.

### Wznowienie

Najpierw ustal, co się stało (`desk status`, strona **Alerty** w panelu). Potem:

```powershell
desk unkill --reason "co bylo przyczyna"
```

Wyłącznika nie da się zwolnić z panelu. Plik `KILL` polecenie usuwa samo, a gdy nie może, mówi, który plik usunąć ręcznie. Po sposobie 4 włącz też z powrotem przycisk **Algo Trading**.

## Codziennie

Po każdej sesji, między 23:05 a 23:25 czasu polskiego, na telefon przychodzi podsumowanie dnia. Jeśli przyszło, w wierszu `Problemy` stoi `brak` i nie ma wiersza `Nowe pozycje: WSTRZYMANE`, nic nie musisz robić.

Gdy są problemy, podsumowanie wymienia najwyżej pięć: najpierw alarmy, potem najnowsze ostrzeżenia. Znajdź je w tabelach niżej. Wszystkie są w panelu, na stronie Alerty. Poniedziałkowe podsumowanie obejmuje też weekend.

Dokładniej pokazują to panel i:

```powershell
desk status
desk report
```

Wiersze zaczynające się od `!` wymagają uwagi. Dzień bez transakcji jest normalny. Wiersz `Sygnaly: 5, przyjete: 0` mówi, że strategie coś znalazły, a system to odrzucił. Powód każdej odmowy jest w panelu, na stronie Decyzje. Na rachunku 1000 USD to najczęściej za duża najmniejsza pozycja u brokera.

## Wiadomości na telefonie

Alarmy mają tytuł `Trading desk: ALARM`, pozostałe wiadomości `Trading desk`. Wiadomość może przyjść dwa razy, a przy zatrzymywaniu systemu nawet trzy. To nie są osobne zdarzenia. Gdy wiadomość ma kilka linii, najnowsza jest pierwsza.

Alarmy i ostrzeżenia są też w panelu, na stronie Alerty. Nie ma tam podsumowań dnia (pokaże je `desk report`), wiadomości o starcie i o końcu kłopotu ani wiadomości `baza danych nie odpowiada`, bo wtedy nie ma jej gdzie zapisać.

### Działaj od razu

| Wiadomość | Co znaczy | Co zrobić |
|---|---|---|
| `pozycje zostaly otwarte`, `na rachunku demo sa otwarte pozycje`, `NIE UDALO SIE zamknac` albo `POZYCJA PROBY MOZE BYC OTWARTA` | Program kończył pracę i nie zdołał czegoś zamknąć. Pilnuje tego tylko stop loss u brokera. | Zamknij tę pozycję ręcznie, w terminalu albo w aplikacji MetaTrader 5 na telefonie. |
| `… nie wiadomo, czy cos jest otwarte na rachunku demo` | Program kończył pracę, a coś blokowało bazę danych, więc nikt nie sprawdził, czy wszystko jest zamknięte. | Zajrzyj do aplikacji MetaTrader 5 na telefonie. Jeśli jest w niej pozycja systemu, zamknij ją. |
| `zlecenie bez odpowiedzi moze jeszcze otworzyc pozycje` albo `… moglo otworzyc pozycje` | Broker nie odpowiedział na zlecenie, a program właśnie się zatrzymał albo nie ma połączenia, więc nie widzi, co się z nim stało. Stop loss idzie do brokera razem ze zleceniem. | Zajrzyj do aplikacji MetaTrader 5 na telefonie teraz, po kilku minutach i jeszcze raz po godzinie. Jeśli na tym rynku jest pozycja, zamknij ją. Działający program znajdzie ją sam. |
| `pozycja … nie jest jeszcze zamknieta, zamknij ja teraz …` | Broker nie zamyka pozycji, a jej rynek może się skończyć za kilka minut. Program próbuje dalej. | Zamknij ją teraz, w terminalu albo w aplikacji MetaTrader 5 na telefonie. |
| `na rachunku u brokera sa otwarte pozycje systemu … W trybie DRY_RUN nikt ich nie pilnuje` | System pracuje w symulacji, a na demo została jego pozycja, na przykład po przywróceniu kopii. | Zamknij ją w terminalu. |
| `od … min nie ma polaczenia z brokerem` | Terminal nie łączy się z brokerem od 15 minut, a przy otwartej pozycji albo zleceniu bez odpowiedzi od 2. Wejścia są wstrzymane, pozycji pilnuje stop u brokera. | Sprawdź na serwerze, czy terminal jest zalogowany i czy nie czeka w nim jakieś okno. Otwarte pozycje możesz zamknąć w telefonie. |
| `handel zatrzymany: …` | Blokada, która sama nie mija. Powód stoi po dwukropku. Wszystko zostało zamknięte. | [Ustal powód i dopiero potem zdejmij blokadę](#blokady-handlu). |
| `…; pozycje sa zamykane, nowych nie bedzie` | Ktoś nacisnął wyłącznik awaryjny. | Jeśli to nie Ty, sprawdź, kto ma dostęp do panelu i serwera. |
| `… BROKER: … zamkniete poza systemem (SO)` | Broker sam zamknął pozycję, bo na rachunku zabrakło depozytu. | Naciśnij wyłącznik i sprawdź rachunek w terminalu. Przy ustawionych limitach to się nie powinno zdarzyć. |
| `baza danych nie odpowiada` | Coś blokuje plik bazy. Po 2 minutach program sam zamyka pozycje. | Zamknij programy, które otwierają `desk.db`. Gdy to nie one, uruchom serwer ponownie. |
| `baza danych jest uszkodzona` albo `dziennik zmieniony poza programem` | Baza danych nie przeszła codziennej kontroli. | [Przywróć kopię](#kopie-i-przywracanie). |
| `… proces nie daje znaku zycia i nie daje sie zatrzymac` albo `poprzedni proces nie daje sie zatrzymac` | Część programu wisi i nie da się jej uruchomić od nowa. | Uruchom serwer ponownie, a pozycje sprawdź w telefonie. |
| `… nie da sie uruchomic (…)` | Windows nie pozwala uruchomić części programu, najczęściej przez program antywirusowy albo brak miejsca. | Sprawdź wolne miejsce i historię programu antywirusowego, potem uruchom `install.ps1`. Pozycje sprawdź w telefonie. |
| Alarm z healthchecks.io | Milczy cały serwer albo internet, albo system jest zatrzymany. | Połącz się przez Tailscale. Gdy się nie da, użyj konsoli dostawcy serwera, a pozycje sprawdź w telefonie. |

### Sprawdź jeszcze tego dnia

| Wiadomość | Co znaczy | Co zrobić |
|---|---|---|
| `od … min nic nie moze sie otworzyc: …` albo `nadal nic nie moze sie otworzyc: …` | System działa, ale nie otworzy żadnej pozycji. Powód stoi po dwukropku. Wiadomość wraca raz na sesję, dopóki to trwa. O nowym powodzie przychodzi, gdy trwa on już 15 minut. | `handel automatyczny jest wylaczony`: włącz w terminalu **Algo Trading**, a gdy świeci na zielono, zapytaj brokera, czy demo nie wygasło. `obca pozycja` albo `wieksza niz w zapisach`: zamknij to, co ktoś otworzył albo dokupił na tym rachunku ręcznie. `eksperymenty wylaczone`: `desk experiments on`. `za malo historii`: zrób to, co w następnym wierszu. |
| `…: za malo historii, … potrzebuje … dni` albo `…: wczytywanie historii` | Terminal nie daje wszystkich cen, których potrzebuje strategia, więc na tym rynku nie szuka ona sygnałów. | Ustaw w terminalu **Tools > Options > Charts > Max. bars in chart** na **Unlimited**, uruchom go ponownie i wpisz `desk doctor`. Gdy to nie pomoże, broker ma za krótką historię tego rynku. |
| godzina, rynek i powód od brokera, na przykład `XAUUSD: … (Invalid stops)` | Broker odrzucił zlecenie. Nic się nie otworzyło, a system handluje dalej. | Jeden raz: nic. Gdy się powtarza, uruchom `desk doctor` i sprawdź w terminalu warunki tego rynku. |
| `inny rachunek niz ten, na ktorym wlaczono zlecenia` | W `desk.toml` jest inny rachunek niż ten, na którym włączyłeś zlecenia. System sam wrócił do symulacji. | Jeśli to Twoja zmiana: `desk try-order`, potem `desk mode demo`. |
| `obsuniecie …: transakcja ryzykuje teraz o polowe mniej` | Połowa dozwolonego obsunięcia jest już stracona. Na rachunku 1000 USD mieści się wtedy niewiele transakcji, więc system może ucichnąć na długo. | Przeczytaj `desk report` z ostatnich dni i zdecyduj, czy grać dalej. Zwykłe ryzyko wraca samo, gdy strata się zmniejszy. |
| `audyt sesji …, pilne uwagi AI: …` (w podsumowaniu dnia i w panelu) | Agent, który po sesji czyta dziennik, uważa, że coś trzeba obejrzeć. Może się mylić. | W panelu, na stronie AI, przeczytaj część Audyt i wpisy, na które się powołuje. |
| `sygnal dla straznika z zewnatrz: nie dochodzi (adres nieznany)` (w podsumowaniu dnia) | Adres healthchecks.io w pliku `.env` jest zły, więc nikt nie zauważy, że serwer padł. | Popraw adres i uruchom `install.ps1`. |
| `brak nowych notowan od … min` albo `notowania przychodza juz stare` | Ceny jednego rynku nie dochodzą albo zegar się rozjechał. Dopóki to trwa, na tym rynku nic się nie otworzy. | W lokalne święto to normalne, na przykład w Poniedziałek Wielkanocny na DAX. W zwykły dzień sprawdź terminal, a potem `desk doctor`. |
| `zlecenie … bez odpowiedzi brokera od … s` albo `pozycja … zniknela, a broker nie pokazuje jej zamkniecia` | Broker długo nie odpowiada. Program pyta dalej i sam to wyjaśnia. | Jeśli wiadomość się powtarza, porównaj pozycje w telefonie z `desk status`. |
| `nie ma u brokera czynnego instrumentu dla rynku …` | Strategie na tym rynku nie handlują. | Jeśli broker nazywa go inaczej, wpisz tę nazwę w `desk.toml`, część `[symbols]`. |
| `broker zmienil warunki kontraktu` | Zmieniła się na przykład wielkość kontraktu albo najmniejsza pozycja. | Uruchom `desk doctor`. |
| `koszty sa … raza wieksze niz w badaniu …` albo `spread jest … raza wiekszy niz w badaniu …` | Ostatnie transakcje kosztowały o ponad połowę więcej, niż zakładało badanie. Z takimi kosztami strategie głównie tracą. W drugiej wiadomości drogi jest tylko spread: demo często wykonuje zlecenia bez poślizgu, a na prawdziwym rachunku poślizg do niego dojdzie. Przychodzi najwyżej raz w miesiącu, osobno dla symulacji i dla rachunku demo. | Otwórz w panelu stronę Wyniki, część Koszty. Jeśli winny jest spread, poszukaj tańszego brokera. |
| `nowe badanie dopuscilo strategie: …` | Nowe wyniki badania dopuściły te strategie. Handlują na demo także przy wyłączonych eksperymentach. | Jeśli to nie Ty powtórzyłeś badanie ani nie zaktualizowałeś programu, naciśnij wyłącznik i sprawdź, kto ma dostęp do serwera. |
| `W kalendarzu programu brakuje` albo `Rozne terminy` | Nie wiadomo, kiedy jest ważna publikacja. W tym czasie system nie otwiera pozycji. | Zaktualizuj program. Terminy sięgają listopada 2027. |
| `dysk jest prawie pelny` | Zostało mniej niż 2 GB. | Usuń zbędne pliki z serwera. |
| `nie udalo sie zrobic kopii bazy: …` (w podsumowaniu dnia) | Po tej sesji nie ma kopii. Handel działa dalej. | Sprawdź wolne miejsce, potem wpisz `desk backup`. |
| `powiadomienie na telefon: nie dochodzi (…)` (w podsumowaniu dnia) | Przez jakiś czas nic nie docierało na telefon. Końca kłopotu nie ma ani w podsumowaniu, ani na stronie Alerty. Jeśli to podsumowanie przyszło na telefon, wiadomości znowu docierają. | Zaległe wiadomości przyjdą same. Gdy wpis wraca codziennie, porównaj adres w `.env` z nazwą w aplikacji ntfy. |
| `nie moge przyjac wynikow badania …` (w podsumowaniu dnia) | Plik z wynikami badania jest uszkodzony albo ktoś go zmienił. Działają poprzednie wyniki. | Wpisz `git -C C:\desk checkout -- research`. System wczyta plik następnego dnia handlowego. `update.ps1` tego nie naprawi, bo zachowuje pliki zmienione na serwerze. Jeśli wpis wróci, prześlij go osobie, która poprawia program. |
| `trader zatrzymany przez blad …` albo `nadzorca, …` | Błąd w programie. Przy pierwszym koniec wiadomości mówi, co z pozycjami, a handel startuje od nowa. Gdy błąd wraca z tą samą treścią i nic nie zostaje otwarte, telefon dzwoni najwyżej co pół godziny. | Jeśli na końcu stoi `NIE UDALO SIE zamknac` albo `zlecenie bez odpowiedzi`, zrób najpierw to, co w części [Działaj od razu](#działaj-od-razu). Prześlij treść razem z plikami z `C:\desk\var\logs` osobie, która poprawia program. |
| `liczba procesow, ktore nadal dzialaja` | System jest wyłączony, ale coś po nim zostało. | Uruchom serwer ponownie. |

### Nic nie musisz robić

| Wiadomość | Co znaczy |
|---|---|
| `Wynik dnia: …` | Podsumowanie po każdej sesji. |
| `desk uruchomiony`, `desk zatrzymany` | System wstał albo został wyłączony. Jeśli nikt tego nie robił, zajrzyj do alarmów w panelu. Dopisek `pozycje sa zamkniete, wynik trafi do zapisow przy nastepnym starcie` znaczy, że pozycje zamknięto bez zajrzenia do zapisów, bo nie było wiadomo, która godzina jest na serwerze brokera, albo program zatrzymał błąd; nic nie trzeba robić. Po `install.ps1 -Stop` wiadomość `desk zatrzymany` nie przychodzi. |
| `… dzis nic juz nie otworze` | Strata dnia doszła do limitu i wszystko zostało zamknięte. Handel wraca sam z następnym dniem handlowym. |
| `proces nie daje znaku zycia, zatrzymany` albo `proces zakonczyl sie sam` | Część programu zawisła albo padła kilka razy z rzędu. Nadzorca uruchamia ją od nowa, a gdy handel zawiśnie drugi raz w ciągu godziny, także terminal. Przy powtórkach zajrzyj do `C:\desk\var\logs`. |
| `znowu pracuje`, `polaczenie z brokerem wrocilo`, `baza danych znowu odpowiada`, `wylacznik awaryjny zwolniony`, `znowu mozna otwierac pozycje`, `historii cen wystarcza juz wszystkim strategiom` | Wcześniejszy kłopot minął. |
| `… SUSPENDED: …` z nazwą strategii (przychodzi jako ALARM) | Strategia została wstrzymana. Jeśli sam ją wstrzymałeś, to tylko potwierdzenie. W innym wypadku miała błąd albo wynik wyraźnie gorszy niż w badaniu. Nie przywracaj jej bez zrozumienia powodu. |
| `i … kolejnych, ostatni: …` | Przyszło naraz wiele wiadomości. Alarmy i ostrzeżenia z tej chwili są w panelu, na stronie Alerty. |
| `ForexFactory: kalendarza nie pobrano …` albo `Fed: kalendarza nie pobrano …` (w podsumowaniu dnia) | Strona z terminami publikacji przez chwilę nie odpowiadała. Program ma własny kalendarz i próbuje dalej. |
| `przerwa w handlu … wedlug AI, powod w panelu` (w podsumowaniu dnia) | Agent znalazł zapowiedź ważnego wydarzenia. Przez najwyżej 4 godziny nie będzie nowych pozycji, otwarte zostają. Godziny są w UTC: w Polsce zimą jest godzinę później, latem dwie. Powód i cytat są w panelu, na stronie AI. |
| `researcher: …`, `auditor: …` albo `scientist: …` z końcówką `sprobuje ponownie o …` (w podsumowaniu dnia) | Agent AI nie dostał odpowiedzi i spróbuje jeszcze najwyżej trzy razy. Drugi wpis, już bez tej końcówki, znaczy, że tego przeglądu najpewniej nie będzie. Handel działa bez zmian. |

Niektóre ostrzeżenia nie przychodzą osobno na telefon, tylko w podsumowaniu dnia. Najważniejsze:

- `terminal nie ma polaczenia z serwerem brokera` albo `brak danych od brokera: …`: przez chwilę nie było cen. Krótka przerwa mija sama. Gdy wpis wraca codziennie, sprawdź terminal na serwerze.
- `terminal nie odpowiada …`, a po nim `zamknieto program MetaTrader`: gdy MetaTrader przez kilka minut nie wpuszcza programu, system sam go zamyka i otwiera. Jeśli chcesz dłużej pracować w terminalu, zatrzymaj najpierw system. Gdy zamiast tego widzisz `program MetaTrader nie daje sie zamknac`, uruchom serwer ponownie.
- `zamykam wszystkie pozycje (…): …`: ślad po wyłączniku, limicie dnia, blokadzie albo zmianie trybu. Powód stoi na końcu.
- `zlecenia … nie wyslano na czas …`: baza danych nie odpowiadała, więc przepadł jeden sygnał. Nic się nie otworzyło.
- `u brokera jest nadal pozycja, ktora byla uznana za zamknieta: …`: terminal pokazał ją dopiero jakiś czas po starcie. Program pilnuje jej dalej.
- `zatrzymano proces, ktory przetrwal poprzedniego nadzorce` albo `plik swiec z … jest uszkodzony, pobieram ten miesiac od nowa`: program sam posprzątał po awarii.
- `w kalendarzu programu zabraknie …`: kończą się zapisane terminy publikacji. Zaktualizuj program.
- `notowania z sesji … niepelne`: w zapisanych cenach z tego dnia brakuje około trzech godzin albo więcej. Przychodzi raz, zwykle 6–12 godzin po końcu sesji. W lokalne święto to normalne. W zwykły dzień sprawdź, czy serwer i terminal działały. Dopisek `podejrzane, skok ceny na jedna minute` znaczy, że cena na minutę uciekła daleko i wróciła. Porównaj ją z wykresem w terminalu.

## Blokady handlu

**Limit dnia** (1%, w trybie ryzykownym 30%) mija sam. Wszystko jest zamykane, a nowe wejścia wracają następnego dnia handlowego, od 23:00 czasu polskiego. Wcześniej nie wrócą, nawet gdy kurs zawróci albo coś wpłacisz.

Pozostałe blokady trwają, dopóki ich nie zdejmiesz:

| Powód | Co się stało | Co sprawdzić |
|---|---|---|
| `obsuniecie … od szczytu …` | Obsunięcie doszło do 5% od szczytu (w trybie ryzykownym tej blokady nie ma) albo brakuje do niego mniej, niż może stracić jedna transakcja. | Czy strata wynika ze strategii, czy z błędu albo złych warunków brokera. Przeczytaj `desk report` z ostatnich dni. To moment, żeby się zatrzymać, a nie formalność. |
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

Gdy w `desk.toml` jest `capital`, system gra tylko tą częścią rachunku. Zyski, straty, wpłaty i wypłaty idą na jej konto, a reszta jest nietykana i panel pokazuje ją osobno. Ile jest w tej części teraz, mówi linia `account` w `desk doctor`. Po zmianie `capital` limity liczą się od nowa, od nowej kwoty.

Gdy broker ustawi demo od nowa z mniejszą kwotą, z części systemu może nic nie zostać. System stoi wtedy na blokadzie `obsuniecie …`, a `desk doctor` pisze `dla systemu nic nie zostalo`. Polecenie `desk resume` odlicza tę część jeszcze raz, od kwoty `capital`.

Symulacja ma tyle pieniędzy, ile demo miało pierwszego dnia, i żyje dalej własnym życiem. Późniejsza wpłata na demo albo większy `capital` jej nie zmienia.

Limitów nie da się podnieść powyżej granic zapisanych w kodzie. Możesz je obniżyć w `config\desk.toml`. Wyższe granice ma [tryb ryzykowny](INSTALACJA.md#tryb-ryzykowny), włączany jednym wierszem w tym samym pliku. Po zmianie uruchom `install.ps1` jeszcze raz. Zmiana trybu nie zeruje dzisiejszej straty ani szczytu, a otwarte pozycje zostają takie, jakie były.

## Polecenia

| Polecenie | Co robi |
|---|---|
| `desk status` | stan systemu na jednym ekranie |
| `desk report` | podsumowanie ostatniej sesji, z `--day 2027-01-15` wybranego dnia; na końcu, czy notowania z tej sesji są w komplecie |
| `desk doctor` | kontrola całości, do kilku minut |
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
| `desk replay --start 2027-01-11 --days 5` | odtwarza zakończone dni na zapisanych notowaniach, w osobnym katalogu; na końcu mówi, czy sygnały były takie same jak naprawdę |

## Co tydzień, w sobotę

1. Przeczytaj tydzień w panelu: wynik, transakcje, odmowy bramki, alarmy i raporty agentów AI (strona AI, **Poprzednie raporty**).
2. Zdecyduj o pomysłach agenta AI. `desk proposals` pokazuje listę z numerami, potem `desk proposals accept 3` albo `desk proposals reject 3 --note "dlaczego"`. Przyjęcie niczego nie uruchamia. Gdy trzy pomysły czekają na decyzję, agent nie szuka następnych.
3. Zainstaluj aktualizacje Windows i uruchom serwer ponownie. Same się nie instalują, wyłączył to `harden.ps1`.
4. Po restarcie sprawdź `desk status`, a w poniedziałek rano `desk doctor`. Terminal mógł się w międzyczasie sam zaktualizować.

Zdalny pulpit zamykaj krzyżykiem, nigdy przez „Wyloguj”.

### Odtworzenie tygodnia

Po pierwszym tygodniu symulacji odtwórz te dni:

```powershell
desk replay --start 2027-01-11 --days 5
```

`--start` to poniedziałek, a `--days` liczba dni, w które rynek działał. W tygodniu ze świętem jest ich mniej niż pięć, a program podpowie ile. System przeżywa wtedy te same dni jeszcze raz, na zapisanych cenach. Sygnały mają wyjść takie same. Transakcje i wynik mogą się różnić, bo w odtworzeniu nie ma opóźnień ani przerw. Tak kończy się wynik:

| Początek ostatniego akapitu | Co zrobić |
|---|---|
| `Sygnaly zgodne` | Nic, tak ma być. |
| `Sygnaly ROZNE` | Prześlij cały wynik osobie, która poprawia program. Najpierw sprawdź, czy w alarmach z tego tygodnia nie ma `notowania z sesji … niepelne`, bo wtedy ceny są niepełne i różnica nic nie mówi. |
| `Sygnalow nie ma z czym porownac` | System w te dni nie pracował albo nie miał połączenia z brokerem. Odtwórz inny tydzień. |
| `Sygnalow nie bylo jak porownac` | W te dni żadna strategia nic nie znalazła. Powtórz po następnym tygodniu. |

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

Przywracanie, w zwykłym oknie PowerShell:

1. Jeśli baza jeszcze odpowiada, zamknij najpierw pozycje i poczekaj, aż `desk status` nie pokaże żadnej:

```powershell
desk kill "przywracam kopie"
desk status
```

2. Zatrzymaj system:

```powershell
powershell -ExecutionPolicy Bypass -File C:\desk\deploy\windows\install.ps1 -Stop -Force
```

3. Odłóż zepsutą bazę. Drugie polecenie może odpowiedzieć, że takiego pliku nie ma, i to jest w porządku:

```powershell
Rename-Item C:\desk\var\desk.db desk-stara.db
Rename-Item C:\desk\var\desk.db-journal desk-stara.db-journal
```

4. Zobacz listę kopii i wstaw najnowszą dobrą, tu z 14 stycznia:

```powershell
Get-ChildItem C:\desk\var\backup
Copy-Item C:\desk\var\backup\desk-2027-01-14.db C:\desk\var\desk.db
```

5. Włącz system i sprawdź bazę:

```powershell
powershell -ExecutionPolicy Bypass -File C:\desk\deploy\windows\install.ps1
desk verify
```

Przywrócony system celowo wstaje **w symulacji i z wciśniętym wyłącznikiem awaryjnym**, bo kopia nie wie, co się działo po jej zrobieniu. Zanim pójdziesz dalej:

6. Otwórz terminal. Jeśli na rachunku jest jeszcze pozycja systemu, zamknij ją ręcznie. Nikt inny już tego nie zrobi.
7. Porównaj `desk status` i `desk strategy list` z tym, co pamiętasz. Strategia wstrzymana, blokada założona albo eksperymenty wyłączone po zrobieniu kopii wróciły do poprzedniego stanu. Ustaw je jeszcze raz.
8. Zwolnij wyłącznik:

```powershell
desk unkill --reason "baza przywrocona"
```

9. Zlecenia (`desk mode demo`) włącz dopiero następnego dnia handlowego. Kopia nie zna dzisiejszych strat, więc dzisiejszy limit liczyłby się od nowa.

## Po miesiącu

Jeden miesiąc odpowiada na pytanie, czy system działa. Na pytanie, czy zarabia, jeszcze nie.

| Pytanie | Gdzie szukać | Dobrze |
|---|---|---|
| Czy działał bez przerwy? | alarmy, `desk report` | żadnego restartu, którego nie rozumiesz |
| Czy trzymał zasady? | panel, ryzyko i transakcje | zero pozycji na noc, limity nieprzekroczone |
| Czy koszty są takie jak w badaniu? | panel, strona Wyniki, część Koszty; wiersz `Koszty transakcji` w `desk report` | spread zbliżony do tego z badania; poślizgu demo zwykle nie ma, więc suma wychodzi mniejsza i niczego nie dowodzi |
| Czy wynik pasuje do badania? | panel, strategie | żadna nie została wstrzymana za wynik |
| Czy to się opłaca? | wynik minus serwer i API | patrz [liczby z badania](BADANIE.md) |

Ujemny miesiąc nie znaczy, że system jest zepsuty, a dodatni nie znaczy, że zarabia. Do oceny wyniku potrzeba co najmniej 120 dni i 200 transakcji. W tempie z 2026 roku 200 transakcji na koncie 1000 USD zbiera się około 7 miesięcy przy złocie od 0,01 uncji, ponad rok przy 0,1 uncji i dwa lata przy 1 uncji.

Kończysz próbę? [Wyłącz system](#zmiana-ustawień-aktualizacja-wyłączenie) i wypowiedz serwer u dostawcy. Dostawca zwykle liczy opłatę także za wyłączony serwer.

Ten program nie obsługuje prawdziwych pieniędzy i odmówi pracy na takim rachunku. Zanim ktokolwiek zacznie o tym myśleć, przeczytaj [co musi się stać przed prawdziwymi pieniędzmi](STAN.md#zanim-ktoś-wpłaci-prawdziwe-pieniądze) i [czego badanie nie mówi](BADANIE.md#czego-to-badanie-nie-mówi).
