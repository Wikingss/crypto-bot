# Specyfikacja systemu

Wersja 1.0, 22 grudnia 2026. To ostateczny dokument po [audycie](AUDYT.md): co system ma robić, czego mu nie wolno i skąd wiadomo, że działa. Gdy kod i ten dokument się różnią, to jest błąd do naprawienia.

## 1. Cel

System handluje w ciągu dnia na rachunku **demo** w MetaTrader 5, bez nadzoru człowieka, przez cały czas, gdy rynek jest otwarty. Najpierw złoto, potem indeksy. Srebro i waluty tylko obserwuje, bo w badaniu żadna strategia na nich nie zarobiła.

Ma odpowiedzieć na dwa pytania:

1. Czy działa niezawodnie: bez podwójnych zleceń, bez pozycji na noc, bez przekroczonych limitów?
2. Czy strategie dają po kosztach wynik zgodny z badaniem?

Celem nie jest kwota. Założenia właściciela: 1000 USD, tylko day trading, miesiąc próby.

## 2. Czego system nie robi

- Nie handluje prawdziwymi pieniędzmi. Nie ma takiego trybu, ustawienia ani przełącznika.
- Nie trzyma pozycji przez noc, weekend ani ważną publikację.
- Nie zwiększa pozycji po stracie i nie dokłada do otwartej.
- Nie pozwala modelowi językowemu wysyłać zleceń, zmieniać limitów, trybu ani stanu strategii.
- Nie handluje instrumentem bez historii, badania i rozpoznanego kontraktu u brokera.
- Nie zgaduje. Czego nie wie, tego nie robi i mówi dlaczego.

## 3. Tryby

| Tryb | Co się dzieje | Jak włączyć |
|---|---|---|
| `DRY_RUN` | Prawdziwe notowania, zlecenia tylko na papierze, z taką kwotą, jaką system będzie miał na demo. Tak zaczyna każda instalacja. | domyślnie, `desk mode dry` |
| `DEMO` | Zlecenia trafiają na rachunek demo wpisany w ustawieniach. | `desk mode demo`: przechodzi wszystkie kontrole i prosi o przepisanie numeru rachunku |

Strategie bez dowodu handlują w `DRY_RUN` zawsze, a w `DEMO` dopiero po `desk experiments on`.

Zmiana trybu zamyka najpierw wszystko, co otwarte w poprzednim. Gdy zlecenie na demo nie dostało odpowiedzi, symulacja zaczyna się dopiero po wyjaśnieniu, co się z nim stało, najpóźniej po godzinie.

Przed włączeniem `DEMO` jedno zlecenie musi przejść całą drogę na tym rachunku. Robi to polecenie `desk try-order`: na sprawdzonym rachunku demo kupuje najmniejszą pozycję ze stop lossem i od razu ją zamyka. To jedyne zlecenie poza trybem `DEMO` i wydaje je tylko człowiek.

Zgoda na zlecenia dotyczy jednego rachunku. Gdy w ustawieniach pojawi się inny, system sam wraca do `DRY_RUN`, pisze o tym na telefon i czeka na `desk try-order` oraz `desk mode demo` na nowym rachunku. Bez wpisanego rachunku nie wychodzi żadne zlecenie, nawet zamykające.

Symulacja zaczyna z kwotą, jaką demo miało pierwszego dnia, i prowadzi dalej własny rachunek. Mniejszy `capital` działa w niej od razu, a większy albo wpłata na demo dopiero w trybie `DEMO`.

## 4. Części systemu

| Część z planu | Gdzie | Odpowiedzialność |
|---|---|---|
| MT5 Connector | `desk/broker/mt5.py`, `choose.py` | terminal, czas serwera, kontrakty, jedno zlecenie naraz |
| Market Data Collector | `desk/collector.py`, `quality.py` | notowania, spready, specyfikacje, luki w danych i podejrzane ceny |
| Market Research | `desk/ai/researcher.py` | przegląd komunikatów urzędowych |
| Market Scanner | `desk/scanner.py` | porównanie rynków: koszt i zmienność; ustala tylko kolejność sygnałów |
| Quant Engine | `desk/quant/` | wskaźniki, świece, strategie |
| Strategy Lab, Backtesting | `desk/lab/` | badanie, symulator, statystyka, rejestr prób |
| Regime Detection | `desk/quant/regime.py` | opis rynku: trend, bok, duże i małe wahania; niczego nie otwiera ani nie blokuje |
| Risk Manager | `desk/risk.py`, `riskbook.py` | wielkość pozycji, limity, blokady |
| Trade Gate | `desk/gate.py` | wszystkie warunki jednego zlecenia |
| Execution Engine | `desk/execution.py` | wysyłanie, uzgadnianie, zamykanie |
| Performance Auditor | `desk/audit.py`, `performance.py` | wynik, porównanie z badaniem, zawieszanie strategii |
| Database | `desk/store/` | baza SQLite i dziennik |
| Monitoring | `desk/supervisor.py`, `pulse.py`, `alerts.py`, `doctor.py`, `tryout.py` | procesy, ceny, które przestały przychodzić, alarmy, kontrola i zlecenie próbne przed startem |
| API | `desk/api/` | dane dla panelu, wyłącznik awaryjny |
| Dashboard | `dashboard/` | panel w przeglądarce |
| Strategy Scientist | `desk/ai/scientist.py` | propozycje do następnego badania |
| Independent Auditor | `desk/ai/auditor.py` | opis dnia i nietypowych zdarzeń |

Cztery procesy: `trader`, `collector`, `agents`, `api`. Uruchamia je i pilnuje `desk up`. Opis zależności: [ARCHITEKTURA.md](ARCHITEKTURA.md).

## 5. Droga zlecenia

1. Zamyka się świeca. Strategia liczy sygnał tą samą funkcją co w badaniu.
2. Sygnał żyje 60 sekund. Kolejność, gdy jest ich kilka: strategie sprawdzone, złoto, ocena skanera.
3. Risk Manager liczy wielkość ze stopu. Zaokrągla w dół. Gdy najmniejsza pozycja jest za duża, transakcji nie ma.
4. Trade Gate sprawdza wszystkie warunki z punktu 6 i zapisuje odpowiedź, także odmowną.
5. Zamiar trafia do bazy.
6. Tuż przed wysłaniem program patrzy jeszcze raz. Gdy cena uciekła od tej z decyzji o więcej niż jedną dziesiątą odległości stopu, notowanie ma ponad 10 sekund albo sygnał ponad 60 sekund, zlecenie nie wychodzi. Na samym końcu, już po wszystkich pytaniach do terminala, sprawdza, czy ktoś w tej chwili nie wcisnął wyłącznika albo nie zmienił trybu.
7. Terminal jest pytany, czy to na pewno rachunek demo z ustawień. Zlecenie wychodzi raz, razem ze stopem i celem.
8. Odpowiedź jest zapisywana, a stan porównywany z pozycjami u brokera.
9. Pozycja zamyka się przez stop, cel, sygnał, koniec czasu, koniec dnia albo zabezpieczenie.
10. Gdy broker odmawia zamknięcia, program próbuje dalej: po 2, 5, 10 i 30 sekundach, potem co minutę. Po minucie dzwoni na telefon. Gdy ma się właśnie zatrzymać, nie czeka na swoją kolej, tylko próbuje od razu, a potem co 2 sekundy. Na rachunku typu netting po odpowiedzi, z której nic nie wynika, zawsze czeka minutę, także po ponownym uruchomieniu, bo spóźnione pierwsze zlecenie i drugie razem otworzyłyby pozycję odwrotną. Dlatego zlecenie zamknięcia jest zapisywane, zanim wyjdzie. Przy zatrzymywaniu programu zamykanie nie czeka na zablokowaną bazę dłużej niż 2 sekundy naraz. Na zapisy i ostatnią wiadomość zostaje reszta z 12 sekund, gdy nie ma już nic do zamknięcia.

## 6. Warunki wejścia (Trade Gate)

Każdy musi być spełniony. Nazwy są takie jak w dzienniku i w panelu.

| Warunek | Co znaczy |
|---|---|
| `kill` | wyłącznik awaryjny nie jest wciśnięty |
| `demo_account` | rachunek jest demonstracyjny i jest tym z ustawień |
| `connection` | terminal ma połączenie z brokerem |
| `trading_allowed` | handel automatyczny jest dozwolony w terminalu i na rachunku |
| `books` | zapisy zgadzają się z pozycjami u brokera, nie ma zlecenia w niewiadomym stanie |
| `calendar` | znane są najbliższe publikacje |
| `halt` | nie ma [blokady handlu](OBSLUGA.md#blokady-handlu) |
| `day` | strata tego dnia nie doszła do limitu |
| `strategy` | strategia dopuszczona, a jej kod taki sam jak w badaniu |
| `signal` | sygnał ma najwyżej 60 sekund |
| `quote` | notowanie ma najwyżej 10 sekund |
| `spread` | spread najwyżej 3 razy większy niż zwykle o tej godzinie albo do 2% odległości stopu |
| `symbol_open` | broker pozwala otwierać i zamykać w tym instrumencie |
| `time_left` | do zamknięcia pozycji został czas |
| `release` | nie trwa przerwa z powodu publikacji |
| `stop_distance` | stop jest dalej, niż wynosi minimum brokera |
| `numbers` | saldo, kapitał i odległość stopu to sensowne, dodatnie liczby (pojawia się tylko, gdy tak nie jest) |
| `volume` | wielkość wynikająca z ryzyka jest możliwa u brokera |
| `symbol_free` | w tym instrumencie nic nie jest otwarte |
| `same_bet` | nie ma już pozycji grającej na to samo |
| `open_risk`, `daily_loss`, `drawdown` | limity z punktu 7, liczone tak, jakby zadziałały wszystkie stopy naraz |
| `positions`, `trades_today` | limity liczby pozycji i transakcji |
| `broker` | kalkulator brokera odpowiada (pojawia się tylko, gdy milczy) |
| `money` | strata przy stopie według tego kalkulatora zgadza się z naszą co do 5% |
| `margin` | depozyt zajmuje najwyżej połowę wolnych środków (w trybie ryzykownym 90%); za duża pozycja jest najpierw zmniejszana, a odmowa zapada, gdy nie mieści się nawet najmniejsza |

Gdy przeszkadza tylko coś, co może minąć samo w kilka sekund (`connection`, `books`, `quote`, `spread`, `stop_distance`, `broker`), pytanie jest powtarzane, dopóki sygnał żyje. System czeka też na pozycję, która właśnie się zamyka. Każda inna odmowa jest ostateczna i ma swój wpis, także sygnał, o którym program dowiedział się za późno.

Gdy przez 15 minut otwartego rynku nic nie może się otworzyć, właściciel dostaje wiadomość z powodem. Dotyczy to też sytuacji, w której żadnej strategii nie można zapytać o sygnał, bo brakuje instrumentu albo historii cen. Ten sam powód jest powtarzany raz na sesję, a nowy dochodzi, gdy sam trwa już 15 minut. Gdy droga jest wolna przez 15 minut, przychodzi wiadomość, że znowu można otwierać pozycje.

Gdy strategii brakuje historii tylko na części rynków, nie szuka ona tam sygnałów. O tym właściciel też dowiaduje się po 15 minutach, a potem raz na 30 dni.

## 7. Ryzyko

| Limit | Domyślnie | Najwięcej, na ile pozwala kod | Tryb ryzykowny | Najwięcej w tym trybie |
|---|---|---|---|---|
| Strata jednej transakcji przy stopie | 0,25% kapitału | 1% | 10% | 10% |
| Suma otwartego ryzyka | 0,50% | 2% | 30% | 35% |
| Strata dnia: zamknięcie wszystkiego, koniec dnia | 1% | 3% | 30% | 35% |
| Obsunięcie od szczytu: zamknięcie wszystkiego, blokada do decyzji człowieka | 5% | 10% | bez blokady | – |
| Depozyt jednej pozycji, część wolnych środków | 50% | 50% | 90% | 90% |
| Połowa ryzyka na transakcję, z wiadomością na telefon | po połowie dozwolonego obsunięcia | – | po stracie 50% od szczytu | – |
| Otwarte pozycje | 4 | 8 | 4 | 8 |
| Transakcje dziennie | 12 | 40 | 12 | 40 |

**Tryb ryzykowny** (`risky = true`) właściciel zamówił 25 grudnia 2026 dla demo: strata dnia do jednej trzeciej konta, pozycje 0,02–0,04 lota na złocie. Włącza go tylko plik ustawień, nie AI ani panel. Wszystkie pozostałe zasady działają bez zmian: tylko rachunek demo, stop loss na każdej pozycji, zamykanie na koniec dnia, wyłącznik awaryjny. Suma otwartego ryzyka nie przekracza 35%. Dzięki temu nawet strata na wszystkich stopach naraz zostawia kapitał większy niż połowa zajętego depozytu, a dopiero przy połowie brokerzy w Unii sami zamykają pozycje.

- Kapitał to cały rachunek albo jego część wpisana w ustawieniach (`capital`). Resztą system się nie zajmuje: nie liczy jej do limitów, wielkości pozycji, depozytu ani wyników. Część ustala się raz, przy pierwszym spojrzeniu na rachunek, i nie jest dopełniana. Od nowa odlicza się ją tylko po zmianie `capital` albo rachunku oraz po `desk resume`, gdy z części nic już nie zostało.
- Straty liczone są tak, jakby wszystkie otwarte stopy zadziałały jednocześnie.
- Na ten sam ruch (metale, indeksy, dolar, jen) otwarta jest najwyżej jedna pozycja w danym kierunku.
- Limity są w ustawieniach, a górne granice w kodzie. Plik ustawień z większą wartością nie uruchomi programu.
- Dzień, w którym strata doszła do limitu, jest skończony. Nie otworzy go z powrotem ani powrót kursu, ani restart, ani wpłata, ani zmiana rachunku, ani przestawiony zegar.
- Wpłata nie jest zyskiem: o tyle samo rosną początek dnia i szczyt. Terminal pokazuje nowe saldo i koniec transakcji jedno po drugim, więc pieniądze, których nie tłumaczy żadna transakcja, są wpłatą dopiero po minucie, w której nic się nie zmieniło, a zapisy zgadzały się z brokerem. Do tego czasu program ich w ogóle nie liczy. Gdy zapisy dłużej się nie zgadzają, niewyjaśnione pieniądze zasłaniają stratę najwyżej przez 5 minut od wpłaty, od zamknięcia ostatniej stratnej transakcji albo od ponownego startu programu.
- Pieniądze, które znikły poza transakcjami, liczą się jako strata.
- Inny rachunek liczy limity od swojego kapitału. Trwająca blokada zostaje.

## 8. Kiedy system zamyka i blokuje

| Zdarzenie | Pozycje | Nowe wejścia | Kto wznawia |
|---|---|---|---|
| Wyłącznik awaryjny (panel, polecenie, plik `KILL` z dowolnym rozszerzeniem) | zamykane od razu, także gdy czas serwera brokera jest nieznany | zablokowane | człowiek: `desk unkill` |
| Limit straty dnia | zamykane | do następnego dnia handlowego | samo |
| Limit obsunięcia albo brak miejsca na następną transakcję przed nim | zamykane | zablokowane | człowiek: `desk resume` |
| Godzina zamknięcia dnia | zamykane | do następnego dnia | samo |
| 10 minut przed NFP, CPI, FOMC, także według innego terminu z ForexFactory albo strony Fed | zamykane | 30 minut po publikacji (90 po FOMC) | samo |
| Zmiana trybu | zamykane | do zamknięcia ostatniej i do odpowiedzi na ostatnie zlecenie | samo |
| Utrata połączenia | chroni je stop u brokera | zablokowane | samo |
| Terminal nie odpowiada od 10 minut (od 3, gdy coś jest otwarte) albo odpowiada samymi błędami | chroni je stop u brokera | zablokowane | nadzorca zamyka terminal, a program otwiera go od nowa |
| Ceny rynku nie przychodzą albo są stare | bez zmian | na tym rynku zablokowane, po 15 minutach wiadomość na telefon | samo |
| Zlecenie bez odpowiedzi, obca pozycja na rachunku | bez zmian | zablokowane do wyjaśnienia | samo |
| Nierozpoznana odpowiedź brokera, pozycja bez stopu, spóźniona realizacja, pozycja ze znakiem systemu spoza zapisów, pozycja bez wyjaśnienia przez godzinę | zamykane | zablokowane | człowiek: `desk resume` |
| Baza niedostępna dłużej niż 2 minuty, także od samego startu | zamykane | zablokowane | nadzorca uruchamia program ponownie |
| Zatrzymanie programu | zamykane w ciągu 12 sekund | – | człowiek |
| Błąd w kodzie strategii | bez zmian do ich końca | strategia zawieszona | człowiek: `desk strategy resume` |

## 9. Strategie i badanie

- Strategia to osobna klasa z numerem wersji i parametrami. Zmiana kodu unieważnia dopuszczenie do czasu nowego badania.
- Badanie ma zasady spisane przed wynikami, rejestr wszystkich prób i dane odłożone, których otwarcie zapisuje program.
- Stany: `APPROVED` (spełnia wszystkie warunki), `EXPERIMENT` (najlepsze z niesprawdzonych), `REJECTED`, `SUSPENDED`.
- Program przyjmuje wyniki badania tylko wtedy, gdy ocena każdej strategii wynika z liczb zapisanych obok niej. Samo dopisanie `APPROVED` w pliku niczego nie dopuści: zostają poprzednie wyniki i ostrzeżenie w dzienniku. To chroni przed pomyłką, a nie przed kimś, kto zna program i przerobi w pliku także uzasadnienia. O nowo dopuszczonej strategii program pisze na telefon.
- Co kwartał ta sama reguła wybiera najwyżej cztery próby z wyników badania.
- Zawieszenie: po co najmniej 20 transakcjach, gdy suma wyników jest niższa od obietnicy badania o więcej niż 2,5 odchylenia. Wraca tylko ręcznie.
- Słowa „potwierdzona” wolno użyć dopiero po co najmniej 120 dniach i 200 transakcjach na demo, ocenionych w terminie wyznaczonym z góry.

Zasady: [PREREJESTRACJA.md](../research/PREREJESTRACJA.md). Wyniki: [BADANIE.md](BADANIE.md).

## 10. Model językowy

| Rola | Kiedy | Co dostaje | Co może zapisać |
|---|---|---|---|
| Badacz rynku | raz dziennie przed sesją | kanały Fed, EBC i BEA | przegląd z cytatami; przerwę w handlu do 4 godzin, najwyżej 2 dziennie |
| Audytor | raz dziennie po sesji | liczby i dziennik dnia | opis i wskazane zdarzenia |
| Naukowiec | w sobotę | wyniki okresu badawczego, bez danych odłożonych | propozycję konfiguracji do następnego badania |

- Odpowiedź musi pasować do schematu. Przegląd rynku przechodzi tylko z cytatem, który dosłownie stoi w źródle. Liczb z przeglądu program nie sprawdza, cytat stoi obok nich.
- Audytor może podać tylko liczby z wyników i z wpisów, na które się powołuje. Uwaga z inną liczbą znika w całości.
- Limity 0,50 USD dziennie i 5 USD miesięcznie sprawdzane są przed wysłaniem, według najgorszego możliwego kosztu.
- Gdy zawiodą wszystkie źródła, łącze albo serwer modelu, program próbuje ponownie co 15 minut, najwyżej trzy razy i tylko w godzinach danej roli. Gdy zabraknie limitu dnia, audytor i naukowiec pytają znowu po północy UTC, a przegląd rynku przepada. Inne błędy czekają na następny termin.
- Słowa modelu czyta się w panelu i w `desk proposals`. Na telefon, do `desk status` i do `desk report` trafia tylko zdanie programu: że AI wstrzymało handel albo ma pilne uwagi. Powód przerwy, który cytuje bramka, zaczyna się od „AI:”.
- Bez klucza, po limicie albo przy awarii API system handluje dalej, tylko bez przeglądów.

## 11. Dane i odtwarzalność

- Czas w programie to zawsze UTC. Dzień handlowy zmienia się o 17:00 w Nowym Jorku.
- Baza przechowuje: zamiary i zlecenia, realizacje, pozycje, historię kapitału, stan ryzyka, strategie, próby i badania, decyzje i odmowy bramki, raporty i koszty AI, kalendarz, specyfikacje instrumentów, skany, błędy, zdarzenia i polecenia właściciela.
- Notowania leżą w plikach Parquet, po jednym na rynek i miesiąc.
- `desk replay` odtwarza zakończone sesje całym systemem: na notowaniach z HistData, gdy ten komputer je ma, a inaczej na notowaniach brokera, które zapisał collector. Nigdy ich nie miesza. Po odtworzeniu notowań brokera porównuje sygnały z dziennikiem.
- Dziennika nie da się zmienić bez śladu: każdy wpis zawiera skrót poprzedniego. `desk verify` to sprawdza.
- Kopia bazy powstaje codziennie, w chwili bez otwartych pozycji. System uruchomiony z kopii wstaje w `DRY_RUN` i z wciśniętym wyłącznikiem awaryjnym, bo kopia nie wie, co się działo później.

## 12. Panel

Pokazuje: stan procesów i terminala, saldo i kapitał, pozycje, transakcje, wynik dnia i miesiąca, obsunięcie, profit factor, skuteczność, średni wynik transakcji, strategie i wyniki badania, koszty transakcji obok kosztów z badania, historię decyzji, koszty AI i 14 ostatnich raportów każdego agenta, alarmy, stan ryzyka i bramki.

- Przy każdej liczbie widać, skąd pochodzi: rachunek demo, papier albo odtworzone dane.
- Stare dane są oznaczone jako stare.
- Czego nie ma, to jest puste, a nie zerowe.
- Jedyna rzecz, którą panel może zrobić, to wcisnąć wyłącznik awaryjny.
- Panel słucha tylko na serwerze, a z zewnątrz działa przez prywatną sieć Tailscale. Nie ma własnego hasła.
- Przyjmuje najwyżej 200 połączeń naraz, a każde ponad to od razu zamyka. Zamyka też takie, na którym zapytanie nie przyszło w całości w 10 sekund albo odpowiedzi nikt nie odbiera przez 75 sekund. Setki milczących połączeń nie wyłączą więc panelu: strona już otwarta działa dalej, a nowa może poczekać około 10 sekund. `desk kill` i plik `KILL` w ogóle nie zależą od panelu.

## 13. Bezpieczeństwo

- Klucz API i adresy alarmów są tylko w pliku `.env` na serwerze. Program ich nie wypisuje, także w dziennikach błędów, a z treści pytań do modelu językowego usuwa je nawet wtedy, gdy trafiły do dziennika.
- Hasło rachunku pamięta terminal po ręcznym logowaniu. Program go nie zna.
- Numery rachunków w logach, panelu i pytaniach do modelu są zasłonięte, na przykład `***45`.
- Wbudowany w MetaTrader serwer dla agentów AI ma być wyłączony. Kontrola przed startem to sprawdza.

## 14. Środowisko

| Rzecz | Wymaganie |
|---|---|
| System | Windows Server lub Windows 11, 64 bity |
| Maszyna | 4 rdzenie, 8 GB pamięci, 75 GB dysku |
| MetaTrader 5 | wersja 6380 lub nowsza, rachunek demo |
| Python | 3.13, instaluje go skrypt |
| Zależności | wersje zapisane w `uv.lock` i `package-lock.json` |

## 15. Odbiór

| Etap | Warunek |
|---|---|
| Testy automatyczne | wszystkie przechodzą na Linuksie i Windows |
| Instalacja | `desk doctor` bez błędów na serwerze z prawdziwym terminalem |
| Tydzień `DRY_RUN` | żadnego nieplanowanego restartu, komplet notowań (żadnego ostrzeżenia `notowania z sesji … niepelne`), sygnały zgodne z odtworzeniem tych samych dni (ostatni akapit `desk replay`) |
| Pierwszy tydzień `DEMO` | każde zlecenie ma stop, zero pozycji na noc, zero niewyjaśnionych zleceń |
| Miesiąc `DEMO` | spread zgodny z badaniem (panel, strona Wyniki, część Koszty), limity nieprzekroczone |
| Ocena wyniku | co najmniej 120 dni i 200 transakcji |

Co z tego jest już zrobione, mówi [STAN.md](STAN.md).
