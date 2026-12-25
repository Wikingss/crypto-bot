# Audyt planu „Autonomous AI Trading Desk”

Stan na 23 grudnia 2026. Audyt powstawał tego samego dnia co pierwsze części programu, a nie przed nimi. Zasady badania strategii zapisałem przed pierwszym wynikiem, a wyniki dopisałem tutaj później.

Jak czytać oznaczenia:

- **Fakt**: ma źródło, link jest obok.
- **Pomiar**: policzone przez nas, na danych opisanych w [BADANIE.md](BADANIE.md) albo w symulacji.
- **Hipoteza**: może być prawdą, ale nikt tego jeszcze nie wykazał.
- **Zalecenie**: moja decyzja projektowa, z powodem.

## Najkrócej

1. Szkielet planu jest dobry: liczy i decyduje zwykły kod, ryzyko pilnuje zwykły kod, a model językowy nie dotyka zleceń. To zostaje.
2. 20 USD dziennie na 1000 USD to 40% miesięcznie. Tego celu nie da się osiągnąć przy kontrolowanym ryzyku i nie ma go w specyfikacji.
3. Ryzyko 0,25% na transakcję to na 1000 USD tylko 2,50 USD. Zwykły kontrakt na złoto nie pozwala na tak małą pozycję. Potrzebny jest broker z mniejszym kontraktem.
4. Żadna z trzech rodzin strategii z planu nie zarabiała na złocie po kosztach w latach 2010–2023.
5. Miesiąc na demo sprawdza, czy system działa. Nie sprawdza, czy strategia zarabia.
6. Sam serwer kosztuje około 2% kapitału 1000 USD miesięcznie. To więcej, niż zarobiły strategie w typowym miesiącu badania.

Wynik badania: żadna strategia nie spełniła wszystkich warunków dopuszczenia. Cztery najlepsze mogą działać na demo jako eksperymenty, wyraźnie tak oznaczone.

---

## 1. Ocena koncepcji

Dobre i zostawione bez zmian:

- Kod liczy sygnały, a model językowy nie głosuje nad transakcją.
- Zarządzanie ryzykiem stoi ponad wszystkim innym i jest w kodzie.
- Jedno miejsce wysyła zlecenia.
- Testy poza próbą, realne koszty i ostrożność wobec „najlepszego backtestu”.
- Zwykły serwer z Windows, bez Kubernetesa i kilkunastu kontenerów.

Do zmiany:

- Plan nie zderza swoich własnych liczb: 1000 USD, 0,25% ryzyka i kontrakt na złoto wykluczają się nawzajem.
- Najwięcej miejsca zajmują w nim agenci AI, a o wyniku decydują koszty transakcji, wielkość kontraktu i to, czy przewaga w ogóle istnieje.
- Brakuje stanu „nie wiadomo, czy zlecenie weszło”. To najdroższa luka techniczna.
- Kolejność „miesiąc demo, a potem prawdziwe pieniądze” daje fałszywe poczucie dowodu.

## 2. Słabości i zagrożenia

28 problemów. W kolumnie „Rozwiązanie” jest to, co system robi dzisiaj, chyba że napisano inaczej.

### Krytyczne

| Nr | Problem | Skąd to wiadomo | Rozwiązanie |
|---|---|---|---|
| K1 | **Cel 20 USD dziennie na 1000 USD** wymusza ryzyko, które szybko niszczy konto. | **Fakt:** indeks dużych funduszy CTA dał [4,6% rocznie od 2002 do 2026](https://www.imgp.com/us/dbmf/the-case-for-managed-futures/). **Pomiar:** przy 0,25% ryzyka, 3 transakcjach dziennie i dobrej przewadze +0,10 R potrzeba 26 667 USD kapitału. | Kwoty w dolarach nie ma w żadnej regule. System mierzy wynik w R, czyli w wielokrotnościach ryzyka jednej transakcji. |
| K2 | **Najmniejsza pozycja na złocie jest za duża.** 0,01 lota to zwykle 1 uncja, więc 1 USD ruchu ceny to 1 USD wyniku. | **Fakt:** [specyfikacja RoboMarkets](https://www.robomarkets.de/en/market-trading/trading/specifications/card/pro-stan/XAUUSD). **Pomiar:** typowy stop na świecach godzinowych jesienią 2026 to 24 USD, a dozwolona strata 2,50 USD. Przechodzi 0% sygnałów. | Program nigdy nie zaokrągla pozycji w górę, tylko rezygnuje z transakcji. `desk doctor` pokazuje najmniejszą możliwą stratę u wybranego brokera. Broker z kontraktem 0,1 uncji lub mniejszym jest warunkiem startu, lista w [INSTALACJA.md](INSTALACJA.md). |
| K3 | **Strategie z planu nie mają przewagi na złocie.** | **Fakt:** cofnięcie w trendzie na M5 [traciło 0,20–0,36 USD na uncji](https://ripbacktest.com/posts/gold-5-minute-trend-pullback-strategy/), wybicie zakresu otwarcia [nie działa na żadnym z 29 rynków](https://zenodo.org/records/25252522/files/ORB_29_markets_same_bar_bias_Klinger_2026.pdf), a powrót do średniej [jest ujemny po kosztach](https://ripbacktest.com/posts/vwap-bands-mean-reversion-strategy-gold/). **Pomiar:** 27 prób na złocie, w latach 2010–2023 wszystkie na minusie. | Strategia może handlować dopiero po przejściu warunków zapisanych, zanim policzono wyniki. Bez tego działa najwyżej jako eksperyment na demo. |
| K4 | **Miesiąc na demo ma rozstrzygnąć, czy system jest dobry.** | **Pomiar:** strategia z bardzo dobrym rocznym Sharpe 1,5 kończy miesiąc na minusie w 33% przypadków, a istotny wynik daje w 11%. **Fakt:** z [wzoru na minimalną długość historii](https://www.davidhbailey.com/dhbpapers/sharpe-frontier.pdf) wychodzi dla niej 306 dni handlu. | Miesiąc sprawdza wykonanie zleceń, koszty i stabilność. O zysku można mówić po co najmniej 120 dniach i 200 transakcjach, w terminie wyznaczonym z góry. |
| K5 | **Brak odpowiedzi brokera nie znaczy, że zlecenia nie ma.** Ponowienie tworzy podwójną pozycję. | **Fakt:** użytkownik opisał [5 ponowionych zleceń na złocie, które weszły naraz po 30–40 minutach](https://www.mql5.com/en/forum/389253). Knight Capital stracił [ponad 460 mln USD w 45 minut](https://www.sec.gov/files/litigation/admin/2013/34-70694.pdf), bo nikt nie porównywał zleceń wysłanych z zamierzonymi. | Zamiar jest zapisany w bazie przed wysłaniem. Każda niejasna odpowiedź to stan UNKNOWN: brak ponowień, brak nowych wejść i uzgadnianie z terminalem aż do wyjaśnienia. |
| K6 | **Prawdziwe pieniądze znajomego.** | **Fakt:** według ESMA automatyczne wykonywanie sygnałów na cudzym rachunku to [zarządzanie portfelem](https://www.esma.europa.eu/sites/default/files/2023-03/ESMA35-42-1428_Supervisory_Briefing_on_Copy_Trading.pdf), a art. 178 polskiej ustawy o obrocie przewiduje za działalność bez zezwolenia grzywnę do 5 mln zł lub więzienie do 5 lat. W 2025 roku straciło [72,2% klientów polskich brokerów forex i CFD](https://www.financemagnates.com/forex/analysis/polands-forex-and-cfd-trader-pool-climbs-50-in-2025-as-total-losses-hit-record-268b-zlotys). | Trybu dla prawdziwych pieniędzy nie ma w kodzie. Czy pomoc jednej osobie podlega tej ustawie, powinien ocenić prawnik. |

### Wysokie

| Nr | Problem | Skąd to wiadomo | Rozwiązanie |
|---|---|---|---|
| W1 | **Koszt serwera jest większy niż typowy wynik.** | **Fakt:** najtańszy sensowny serwer z Windows kosztuje [16,49 EUR netto miesięcznie](https://api.ovh.com/1.0/order/catalog/public/vps?ovhSubsidiary=IE). **Pomiar:** to około 2% z 1000 USD, a typowy miesiąc wybranych strategii w latach 2024–2026 zakończył się wynikiem 0. | Na demo to cena za sprawdzenie systemu. Przy kapitale 1000 USD koszt trzeba odejmować od wyniku, zanim powie się „zarabia”. |
| W2 | **„Wszystko w UTC” nie zachodzi samo.** Terminal podaje czas serwera brokera, a nasz dostawca danych źle opisuje własny zegar. | **Fakt:** [zapytanie o 08:33 UTC zwróciło bez błędu inne świece](https://www.mql5.com/en/forum/519372), a brokerzy zmieniają czas [według różnych reguł](https://www.mql5.com/en/forum/516958). **Pomiar:** pliki HistData nie mają stałego czasu EST, choć [tak je opisano](https://www.histdata.com/f-a-q/). | Program sam rozpoznaje strefę serwera po godzinach handlu złotem i porównuje ją z żywym notowaniem. Gdy nie umie, nie handluje. |
| W3 | **MT5 Strategy Tester jako ostateczny dowód.** | **Fakt:** w teście „100% real ticks” na złocie [72,7% minut było wygenerowanych](https://www.mql5.com/en/articles/24562), a opóźnienie [dotyczy tylko składania zleceń oczekujących](https://www.metatrader5.com/en/terminal/help/algotrading/testing). | Własny symulator na minutach z ceną kupna i sprzedaży. Testera MT5 nie używamy. |
| W4 | **PBO i Deflated Sharpe jako bramka.** | **Fakt:** autorzy PBO ostrzegają, że [dokładanie słabych wariantów zniekształca wynik](https://www.davidhbailey.com/dhbpapers/backtest-prob.pdf). **Pomiar:** 40 celowo złych wariantów zbija PBO do zera, a próg DSR 0,95 odrzuca większość prawdziwych przewag. U nas PBO wyszło prawie 0, a wybrane strategie i tak osłabły. | Decyduje test SPA Hansena na wszystkich próbach, wynik poza próbą i dane odłożone na koniec. PBO i DSR są tylko pokazywane. |
| W5 | **Agent, który bez końca wymyśla strategie**, w końcu znajdzie szczęśliwą. | **Fakt:** przy 5 latach danych [45 prób wystarcza](https://www.davidhbailey.com/dhbpapers/backtest-pseudo.pdf), żeby bezwartościowa strategia pokazała średnio Sharpe 1. | Rejestr wszystkich prób, lista zamknięta przed badaniem, dane 2024–2026 otwarte raz. Pomysł modelu to tylko kandydat do następnego badania. |
| W6 | **Model językowy jako źródło sygnału albo „niezależny audytor”.** | **Fakt:** badanie na [3505 rachunkach](https://arxiv.org/pdf/2609.05663) i [test na dwóch dekadach](https://arxiv.org/pdf/2505.07078) nie znalazły przewagi. Backtest takich sygnałów jest [skażony wiedzą modelu o przyszłości](https://arxiv.org/pdf/2504.14765), a fałszywa wiadomość oszukała agenta w [62% prób](https://arxiv.org/pdf/2610.26438). | Model czyta i komentuje. Kierunek, wielkość i moment wejścia liczy kod. O dopuszczeniu i zawieszeniu strategii decydują liczby. |
| W7 | **Terminal ma własne wejście dla AI.** Od lipca 2026 MT5 zawiera serwer MCP, który pozwala modelowi składać zlecenia. | **Fakt:** [dokumentacja MetaTradera](https://www.metatrader5.com/en/terminal/help/mcp_and_ai/capabilities.md). | Serwer MCP ma być wyłączony. `desk doctor` sprawdza porty i nie pozwala włączyć trybu DEMO, gdy są otwarte. |
| W8 | **Zawieszony terminal zatrzymuje cały program.** | **Fakt:** wątki [nie przyspieszają `order_send`](https://www.mql5.com/en/forum/454563), bo pakiet blokuje Pythona. Limitu czasu takie wywołanie nie ma (analiza pliku binarnego 5.0.6231, bez testu na Windows). | Handel, zbieranie danych, AI i panel to osobne procesy. Nadzorca restartuje proces bez oznak życia, a gdy to się powtórzy, także terminal. Stop loss leży zawsze na serwerze brokera. |
| W9 | **Publikacje danych.** Spread rośnie, a cena przeskakuje stop. | **Pomiar:** w pierwszych 10 sekundach spread 3,7–7,5 razy większy; po NFP 4.09.2026 cena minęła stop nawet o 43,6 USD. Oficjalny plik kalendarza BLS kończył się na grudniu 2026, choć **fakt:** [strona BLS](https://www.bls.gov/schedule/news_release/empsit.htm) podaje już terminy na styczeń. | Godzinę przed NFP, CPI i FOMC nie ma wejść, 10 minut przed wszystko jest zamknięte. Brak kalendarza na najbliższe dni blokuje wejścia. |
| W10 | **Demo wypada lepiej niż rzeczywistość.** | **Fakt:** IG pisze, że transakcje demo [nie mają poślizgu i nie są odrzucane](https://www.ig.com/sg/help-and-support/accounts-and-statements/my-accounts/how-does-a-demo-account-differ-from-a-live-account), a u Saxo w lutym 2026 [85% stopów na złocie miało poślizg](https://www.home.saxo/en-gb/rates-and-conditions/forex/orders-and-execution). | Symulator zawsze dolicza poślizg. Panel stawia koszty z rachunku obok kosztów z badania, a audytor ostrzega, gdy są o ponad połowę większe. Na demo patrzy się przede wszystkim na spread. |

### Średnie

| Nr | Problem | Skąd to wiadomo | Rozwiązanie |
|---|---|---|---|
| S1 | **PostgreSQL jest zbędny** dla kilku procesów na jednej maszynie. | **Fakt:** SQLite obsługuje [wielu czytających i jednego piszącego](https://www.sqlite.org/wal.html), ale tryb WAL ma w wersjach z Pythona 3.13 rzadki błąd uszkadzający bazę. | SQLite z klasycznym dziennikiem i pełnym zapisem na dysk. Notowania w plikach Parquet. Nie ma serwera bazy do utrzymania. |
| S2 | **Aktualizacje w środku tygodnia.** | **Fakt:** aktualizacji MT5 [nie da się wyłączyć](https://www.metatrader5.com/en/terminal/help/start_advanced/autoupdate), a Windows bez aktywnej sesji RDP [może się sam zrestartować](https://learn.microsoft.com/en-us/windows/deployment/update/waas-restart). | Windows tylko powiadamia, restart robi właściciel w weekend. Po każdym starcie system uzgadnia pozycje, zanim cokolwiek otworzy. |
| S3 | **Domyślne ustawienia Windows zabijają bota.** | **Fakt:** harmonogram zadań [zatrzymuje zadanie po 72 godzinach](https://learn.microsoft.com/en-us/windows/win32/taskschd/tasksettings-executiontimelimit), a usługi działają w [sesji bez pulpitu](https://learn.microsoft.com/en-us/windows/win32/services/service-changes-for-windows-vista), w której terminal nie działa poprawnie. | Zadanie przy logowaniu, bez limitu czasu, w zwykłej sesji. Ustawia to skrypt instalacyjny. `desk doctor` sprawdza, czy program działa w sesji z pulpitem. |
| S4 | **Dane brokera bywają błędne.** | **Fakt:** wartość punktu na złocie bywa [zaniżona dziesięciokrotnie](https://www.mql5.com/en/blogs/post/783100), a sukcesem `order_check` jest [kod 0, nie 10009](https://www.mql5.com/en/docs/python_metatrader5/mt5ordercheck_py). | Wartość punktu porównywana z kalkulatorem brokera. Tryb wypełnienia dobierany z własności symbolu. |
| S5 | **M1 jako podstawa strategii.** | **Pomiar:** spread to w 2026 roku 26% typowej świecy M1, 11% M5, 6% M15 i 3% H1. | Decyzje na świecach 15-, 30- i 60-minutowych. M1 służy tylko do dokładnego odtworzenia wykonania. |
| S6 | **Próg 5% obsunięcia nie odróżnia dobrej strategii od złej.** | **Fakt:** przy Sharpe 0,5 obsunięcie równe rocznemu odchyleniu jest w ciągu 10 lat [prawie pewne (97,1%)](https://www.man.com/insights/youre-fired). **Pomiar:** 5% to około 21 strat po 0,25%. | Próg zostaje jako bezpiecznik całego rachunku. Po 2,5% ryzyko spada o połowę. O strategii decyduje osobny test audytora. |
| S7 | **Kilka pozycji może być jednym zakładem**, na przykład S&P 500 i Nasdaq w górę. | **Pomiar:** w trzech odtworzonych dniach października 2026 ten powód pojawił się w 24 z 26 odmów. | Najwyżej jedna pozycja na ten sam kierunek w grupie: złoto i srebro, indeksy, dolar. |
| S8 | **Jakość danych historycznych.** | **Pomiar:** plik DAX-a zawiera przez ponad 3 lata Euro Stoxx 50, w 2023 roku brakuje 765 godzin złota, a przed grudniem 2018 spread jest sztuczny. | Błędne okresy wypadają z badania. Pełna lista w [BADANIE.md](BADANIE.md). |
| S9 | **Instrukcje ukryte w wiadomościach.** | **Fakt:** OWASP pisze, że [nie ma niezawodnej ochrony](https://genai.owasp.org/llm2026/llm012026-prompt-injection/), więc chronić ma architektura. | Model nie ma narzędzi, dostępu do bazy ani do zleceń. Może najwyżej zaproponować przerwę w handlu, do 4 godzin i 2 razy dziennie, z cytatem sprawdzonym w kodzie. Jego słowa czyta się w panelu i w `desk proposals`, nie trafiają na telefon. |
| S10 | **Koszt wyszukiwania w sieci.** | **Fakt:** wyszukiwarka kosztuje [10 USD za 1000 zapytań i dodatkowo tokeny wyników](https://platform.claude.com/docs/en/about-claude/pricing). | Wyszukiwarki nie ma. Python pobiera darmowe kanały urzędowe, a model dostaje gotowy tekst. |

### Niskie

| Nr | Problem | Skąd to wiadomo | Rozwiązanie |
|---|---|---|---|
| N1 | **Debaty wielu agentów.** | **Fakt:** na ETF-ach surowcowych debata [nie była lepsza od jednego agenta](https://arxiv.org/pdf/2606.08283). | Trzy role modelu, każda z jednym zadaniem. Skaner jest zwykłym kodem. |
| N2 | **Średnia z 20 sesji jako KPI** wygląda dokładniej, niż jest. | **Pomiar:** przy 1000 USD jej błąd to około 1,12 USD dziennie, a spodziewany wynik dobrej strategii 0,47 USD. | Panel pokazuje średnią z 20 i 60 sesji razem z dniami bez transakcji i nie wydaje na jej podstawie wyroku. |

## Co usunąć, uprościć, zastąpić

| Z planu | Decyzja | Powód |
|---|---|---|
| Cel 20 USD dziennie | usunięty | K1 |
| Orkiestrator agentów | usunięty | wystarcza harmonogram w jednym procesie |
| Agent Market Scanner | zastąpiony kodem | porównanie kosztów i zmienności to arytmetyka |
| Agent audytor decydujący o strategiach | zastąpiony testem w kodzie | model tylko opisuje wyniki słowami |
| PostgreSQL | zastąpiony SQLite | S1 |
| MT5 Strategy Tester | zastąpiony własnym symulatorem | W3 |
| Swap w testach | uproszczony | wszystko zamyka się tego samego dnia, więc swapu nie ma |
| Osobny serwer frontendu | uproszczony | gotowe pliki panelu podaje ten sam program |
| Handel tylko w reżimie, w którym strategia była sprawdzona | nie ma takiego filtra | Reżim jest pokazywany w panelu, ale niczego nie otwiera ani nie blokuje. Strategie były badane bez niego, a dopisanie go teraz byłoby nową, niesprawdzoną próbą. Wybicie i cofnięcie mają własny warunek na siłę trendu albo wąski zakres. |
| Śledzenie wydarzeń geopolitycznych | nie ma | Agent czyta tylko źródła urzędowe: Fed, EBC i BEA. Darmowego i pewnego źródła takich wiadomości nie ma, a fałszywa wiadomość jest groźniejsza niż jej brak (W6). |
| Testy Monte Carlo | są pod inną nazwą | Robią to losowania z wyników badania: bootstrap blokowy, test SPA i dziesięć losowań kolejności sygnałów na koncie. |
| Ticki z MT5 | nie są zbierane | Program zapisuje świece minutowe z ceną kupna (bid) i spreadem, które podaje terminal. Strategie decydują na świecach 15-, 30- i 60-minutowych. |
| Śledzenie dolara i rentowności obligacji | nie ma | Agent czyta komunikaty Fed, EBC i BEA. Kursu dolara i rentowności nikt nie śledzi i żadna strategia ich nie używa. |
| Wymienny dostawca modelu AI | tylko Claude | Model wybiera się w ustawieniach, ale tylko spośród modeli Claude, których ceny program zna. Inny dostawca wymaga dopisania kodu. |
| Program w MQL5 wewnątrz terminala | nie ma | Wszystko robi Python. Gdy padnie, pozycji pilnuje stop loss u brokera. |

## 3. Architektura po poprawkach

```
                    nadzorca (desk up)
      uruchamia, pilnuje oznak życia, restartuje, alarmuje
   ┌───────────────┬────────────────┬───────────────┬──────────────┐
   │ trader        │ collector      │ agents        │ api          │
   │ sygnały       │ notowania      │ przegląd      │ panel        │
   │ ryzyko        │ kalendarz      │ audyt         │ wyłącznik    │
   │ bramka        │ skaner         │ pomysły       │ awaryjny     │
   │ ZLECENIA      │                │               │              │
   └───────┬───────┴────────────────┴───────────────┴──────────────┘
           │        wspólna baza SQLite, pliki Parquet
     terminal MT5, rachunek DEMO
```

- Do zleceń ma dostęp tylko proces `trader`, a w nim jeden moduł. Pilnuje tego test, który czyta kod źródłowy.
- Każda ważna decyzja trafia do dziennika, w którym wpisów nie da się zmienić ani usunąć bez śladu.
- Awaria AI, panelu albo kolektora nie zatrzymuje zamykania pozycji.

Które zadania wymagają modelu językowego:

| Zadanie | Kto | Powód |
|---|---|---|
| Sygnały, wielkość pozycji, ryzyko, zlecenia | kod | musi być powtarzalne i sprawdzalne |
| Reżim rynku, skaner, kalendarz | kod | liczby z danych |
| Dopuszczanie i zawieszanie strategii | kod | statystyka z progami ustalonymi z góry |
| Przegląd komunikatów Fed, EBC i BEA | model | czytanie tekstu |
| Opis dnia i wskazanie nietypowych zdarzeń | model | streszczenie dziennika, liczby wstawia kod |
| Pomysły na nowe hipotezy | model | propozycja, o której decyduje człowiek i następne badanie |

Szczegóły modułów: [ARCHITEKTURA.md](ARCHITEKTURA.md).

## 4. Jak badać strategie

1. **Lista i zasady przed wynikami.** 78 prób, koszty, reguła wyboru i progi trafiły do repozytorium, zanim policzono pierwszy wynik: [PREREJESTRACJA.md](../research/PREREJESTRACJA.md).
2. **Trzy okresy.** Uczenie i sprawdzanie krok po kroku na latach 2010–2023, a lata 2024–2026 odłożone i otwarte jeden raz. Otwarcie zapisuje program.
3. **Reguła zamiast zwycięzcy.** Co kwartał ta sama reguła wybiera najwyżej cztery próby, znając tylko przeszłość. Oceniana jest reguła, nie najładniejsza krzywa.
4. **Koszty zawsze.** Spread z danych, poślizg przy wejściu i stopie, prowizja na walutach, a do tego powtórka przy kosztach wyższych o połowę i dwa razy wyższych.

Jak unikamy typowych błędów:

| Błąd | Zabezpieczenie |
|---|---|
| Podglądanie przyszłości | Świeca jest widoczna dopiero po zamknięciu, a wejście następuje w kolejnej minucie. Test obcina dane w losowym miejscu i sprawdza, że wcześniejsze decyzje się nie zmieniają. |
| Wyciek danych | Okres odłożony jest zablokowany w programie. Każde otwarcie zostaje w bazie. |
| Wybór szczęśliwej próby | Test SPA i poprawka Romano–Wolfa liczą wszystkie 78 prób, także nieudane. |
| Strojenie parametrów | Najwyżej kilka wartości na pomysł, wybranych z sensu ekonomicznego. Nie ma optymalizatora. |
| Lepszy wynik w badaniu niż na rachunku | Program handlujący używa tych samych funkcji co badanie. Test porównuje ich transakcje jedna po drugiej. |

**Kilka strategii, system adaptacyjny czy portfel?** Portfel wybierany stałą regułą. Handel wszystkimi próbami naraz dał −0,06 R na transakcji (**pomiar**), a system, który sam zmienia parametry, to nieograniczona liczba prób, czyli problem W5.

**Kiedy strategia wchodzi na demo:** szansa na przypadek najwyżej 10% (SPA), pewność wyniku poza próbą co najmniej 90%, dodatni wynik przy kosztach wyższych o połowę, co najmniej 300 transakcji w tym 20 stratnych i dodatni wynik na danych odłożonych. Jeśli czegoś brakuje, strategia jest eksperymentem i wymaga osobnej zgody.

**Kiedy jest wyłączana:** po co najmniej 20 transakcjach, gdy jej wynik na rachunku jest gorszy od obiecanego w badaniu o więcej, niż tłumaczy pech (2,5 odchylenia). Wrócić może tylko ręcznie.

## 5. Hipotezy dla złota

Co zmierzyliśmy (średni wynik transakcji po kosztach):

| Rodzina | Prób | 2010–2023 | 2024–2026 | Koszt w obu okresach |
|---|---|---|---|---|
| Trend na H1, bez celu zysku | 3 | −0,076 R | **+0,148 R** | 0,134 → 0,061 R |
| Godziny z trwałym kierunkiem | 4 | −0,043 R | −0,024 R | 0,058 → 0,029 R |
| Ruch poza zwykły zakres | 4 | −0,043 R | −0,026 R | 0,074 → 0,037 R |
| Fixing w Londynie | 2 | −0,057 R | −0,015 R | 0,078 → 0,036 R |
| Kierunek dnia w ostatniej półgodzinie | 2 | −0,094 R | −0,056 R | 0,115 → 0,053 R |
| Wybicie po wąskim zakresie | 4 | −0,122 R | −0,075 R | 0,143 → 0,065 R |
| Cofnięcie w trendzie | 4 | −0,129 R | −0,084 R | 0,226 → 0,102 R |
| Powrót do średniej w rynku bocznym | 4 | −0,162 R | −0,070 R | 0,150 → 0,064 R |

Najważniejszy wniosek: koszt względem zmienności spadł w 2024–2026 o połowę, bo złoto rusza się dziś kilka razy mocniej. Reguły, które przegrywały głównie z kosztem, są teraz bliżej zera.

Na co warto patrzeć dalej, od najciekawszej:

1. **Hipoteza: trend na H1 w obie strony.** Zarabiał w 2013, 2020 i 2024–2026, tracił w pozostałych latach. Może działać tylko w okresach bardzo dużej zmienności. Sprawdzi to demo, jako eksperyment.
2. **Hipoteza: kwadrans przed aukcją LBMA w Londynie (10:15–10:30).** Opłacalna po kosztach dopiero od października 2025. To za krótko, żeby ją dopuścić. Kandydat do następnego badania.
3. **Hipoteza: te same reguły tylko przy wysokiej zmienności.** Wymaga nowej listy prób i nowych danych odłożonych.

Co wpływa na wynik:

- **Interwał:** im krótszy, tym więcej zjada spread (S5).
- **Sesje:** najtaniej handluje się między 13 a 15 UTC, najdrożej o 4 rano i po 22 UTC (**pomiar**).
- **Publikacje:** pozycje są zamykane przed NFP, CPI i FOMC (W9).
- **Dolar i rentowności:** **fakt:** długookresowy związek złota z realną stopą 10-letnią [zniknął po 2022 roku](https://www.mdpi.com/2227-7099/15/1/1). Dlatego program ich nie używa: nie są filtrem transakcji i żaden agent ich nie śledzi. Wspólny limit dla dolara dotyczy tylko par walut, a na nich żadna strategia nie handluje.
- **Zmiana reżimu:** **fakt:** wersja „tylko kupno” [zarabiała prawie wyłącznie w latach wzrostu](https://ripbacktest.com/posts/ttm-squeeze-strategy-gold/). Kierunek bierze się z trendu, a nie z założenia.

## 6. Market Scanner

Skaner jest zwykłym kodem. Porównuje rynki, dla których mamy historię i sprawdzony sposób zawierania transakcji. **Pomiar** z ostatnich 12 miesięcy:

| Rynek | Typowy dzienny zakres | Koszt wejścia i wyjścia jako część tego zakresu |
|---|---|---|
| Nasdaq 100 | 1,65% | 0,3% |
| **Złoto** | 2,11% | 0,7% |
| DAX | 1,32% | 0,9% |
| S&P 500 | 1,08% | 1,0% |
| USD/JPY, EUR/USD, srebro | 0,55%, 0,48%, 4,49% | 1,9–2,0% |
| GBP/USD, EUR/JPY, USD/CHF | 0,53–0,62% | 2,3–2,6% |
| AUD/USD, GBP/JPY, USD/CAD | 0,40–0,70% | 3,0–3,9% |

- **Złoto i indeksy** są kilka razy tańsze od walut. Na walutach żadna z 26 prób nie zarobiła w żadnym okresie.
- **Srebro** porusza się za złotem, więc nie jest osobnym zakładem.
- **Akcje CFD** odpadają: nie mamy dla nich danych, a dochodzą wyniki spółek, prowizje i krótkie sesje.
- **Kryptowaluty i energia** odpadają z tego samego powodu: brak danych i sprawdzonego adaptera.

Ocena rynku zależy od kosztu w stosunku do typowego ruchu i od tego, jak żywy jest rynek na tle własnej historii. Ustala kolejność, gdy kilka sygnałów przychodzi naraz. Niczego nie otwiera i niczego nie blokuje, także wtedy, gdy panel pokazuje „Nadaje się: nie”. O każdym zleceniu rozstrzyga bramka. Gdy broker jest dużo droższy, niż zakładało badanie, ostrzega `desk doctor`.

## 7. Risk Manager

| Limit z planu | Ocena | W systemie |
|---|---|---|
| 0,25% na transakcję | rozsądne, ale na 1000 USD wymaga małego kontraktu | 0,25%, w kodzie nie więcej niż 1% |
| 0,50% łącznie | dobre, brakowało limitu na ten sam zakład | 0,50% oraz jedna pozycja na kierunek w grupie |
| 1% straty dziennie | przy 3 transakcjach nie zadziała nigdy, więc to wykrywacz awarii | 1%: zamknięcie wszystkiego i koniec dnia |
| 5% obsunięcia | dobre jako bezpiecznik, złe jako ocena strategii | po 2,5% połowa ryzyka, po 5% stop do decyzji człowieka |
| Bez martingale i uśredniania | dobre | program nie umie dołożyć do pozycji |

25 grudnia 2026 właściciel poprosił o osobny tryb ryzykowny dla demo, z wyższymi granicami. Domyślnie jest wyłączony, a liczby są w [SPECYFIKACJA.md](SPECYFIKACJA.md#7-ryzyko).

Dodatkowe zabezpieczenia:

| Zdarzenie | Reakcja |
|---|---|
| Utrata połączenia | brak wejść; po 2 minutach z otwartą pozycją (po 15 bez pozycji) alarm |
| Notowanie starsze niż 10 sekund | brak wejść |
| Nietypowy spread dla tej godziny | brak wejść |
| Zmiana parametrów instrumentu | świeże parametry przed każdym zleceniem |
| Niejasna odpowiedź brokera | stan UNKNOWN, bez ponowień (K5) |
| Pozycja, której system nie zna | brak wejść i alarm |
| Restart w dowolnym momencie | najpierw uzgodnienie z terminalem |
| Wyłącznik awaryjny | natychmiastowe zamknięcie pozycji i blokada, działa także przy zepsutej bazie |

**Zalecenie na przyszłość, nie na teraz:** gdyby kiedyś chodziło o prawdziwe pieniądze, zamiast 5% lepszy jest układ: −3 R kończy dzień, −10 R zmniejsza ryzyko o połowę, −20 R zatrzymuje, −40 R kończy wersję strategii.

## 8. Integracja z MT5

- Oficjalny pakiet Pythona działa tylko na Windows i tylko obok uruchomionego terminala.
- Rachunek jest sprawdzany tuż przed każdym zleceniem. Jeśli terminal nie mówi jednoznacznie „demo”, zlecenie nie wychodzi.
- Zlecenie ma w sobie stop loss i, jeśli strategia go używa, cel. Nie ma chwili bez ochrony.
- Każda pozycja ma numer systemu i własny identyfikator. **Pomiar:** pakiet odrzuca komentarz dłuższy niż 29 znaków, więc identyfikator jest krótki.
- Po każdym spojrzeniu na rachunek program porównuje go z własnymi zapisami. Różnica wstrzymuje wejścia.
- Brak odpowiedzi, częściowe wykonanie, odrzucenie i nieznany kod mają osobne ścieżki i testy.

**Czego nie sprawdziliśmy:** pracy z terminalem, w którym ktoś jest zalogowany na rachunek. Biblioteka 5.0.6231 jest w testach prawdziwa, ale po drugiej stronie stoi program, który udaje terminal. Pierwsze uruchomienie na serwerze jest częścią odbioru.

## 9. Hosting

| Rozwiązanie | Decyzja | Powód |
|---|---|---|
| Serwer VPS z Windows, 4 rdzenie, 8 GB | **tak** | terminal wymaga Windows, a 8 GB mieści wszystko |
| Hosting MetaQuotes | nie | [nie pozwala na biblioteki DLL](https://www.mql5.com/en/vps/rules), a rdzeń jest w Pythonie |
| Linux z Wine | nie | od grudnia 2026 [wymaga Wine 11](https://www.metatrader5.com/en/releasenotes), a oszczędność to 8 EUR miesięcznie |
| Komputer w domu | na próbę | działa, ale zatrzyma go każda przerwa w prądzie lub internecie |

Panel słucha tylko na samym serwerze. Z telefonu wchodzi się przez prywatną sieć Tailscale, [darmową do użytku osobistego](https://tailscale.com/pricing). Kroki: [INSTALACJA.md](INSTALACJA.md).

## 10. Plan realizacji i 11. Kryteria akceptacji

Plan zaczynał od konektora MT5. Zamieniłem kolejność: najpierw badanie, bo bez przewagi reszta nie ma sensu.

| Etap | Warunek zakończenia | Stan |
|---|---|---|
| 1. Dane i audyt danych | zegar zgodny z godzinami publikacji, znane braki spisane | zrobione |
| 2. Silnik i laboratorium | testy na danych losowych: brak przewagi daje brak wyniku | zrobione |
| 3. Badanie | zasady zapisane przed wynikami, dane odłożone otwarte raz | zrobione |
| 4. Ryzyko, bramka, zlecenia | losowe awarie nie tworzą podwójnej ani niechronionej pozycji | zrobione na atrapie |
| 5. Pętla handlowa | transakcje zgodne z laboratorium co do minuty i powodu | zrobione na danych nagranych, różnice są opisane w [TESTY.md](TESTY.md#nagrane-dni-system-kontra-badanie) |
| 6. AI, panel, alarmy, nadzorca | awaria każdej części nie zatrzymuje zamykania pozycji | zrobione na atrapach |
| 7. Instalacja na Windows VPS | `desk doctor` bez błędów na prawdziwym terminalu demo | **do zrobienia przez właściciela** |
| 8. Tydzień bez zleceń (DRY_RUN) | bez nieplanowanych restartów, notowania i sygnały kompletne | **do zrobienia** |
| 9. Miesiąc demo z eksperymentami | zero pozycji na noc, zero nieuzgodnionych zleceń, spread zgodny z badaniem | **do zrobienia, od 4 stycznia 2027** |
| 10. Ocena wyniku | co najmniej 120 dni i 200 transakcji, data wyznaczona z góry | **do zrobienia** |

Dlaczego od 4 stycznia: **fakt:** 24 grudnia metale [kończą handel wcześniej](https://www.marketframework.com/tools/futures-holiday-hours), a 25 grudnia i 1 stycznia rynek jest zamknięty. Święta nie są typowym okresem.

Wykonanie, testy i ich wyniki opisuje [TESTY.md](TESTY.md).

## 12. Koszty miesięczne

| Pozycja | Koszt | Założenia |
|---|---|---|
| Serwer VPS z Windows | 86,47 zł brutto | [cennik OVHcloud](https://api.ovh.com/1.0/order/catalog/public/vps?ovhSubsidiary=IE) z 22.12.2026, VPS-2 2027 z licencją Windows, bez umowy terminowej. Tego dnia wersja z Windows [była wyprzedana](https://vps-in-stock.ovh/plan/vps-2-2027), inne oferty są w [INSTALACJA.md](INSTALACJA.md) |
| Model językowy | około 3,50 USD, najwyżej 5 USD | Opus 5.6, jeden przegląd i jeden opis dnia w każdy dzień handlowy, jeden zestaw pomysłów w tygodniu; liczba tokenów założona, nie zmierzona |
| Panel przez Tailscale | 0 | [plan Personal](https://tailscale.com/pricing) |
| Alarm, gdy zamilknie cały serwer | 0 | [healthchecks.io](https://healthchecks.io/pricing/), plan darmowy |
| Notowania, kalendarz | 0 | terminal brokera i kanały urzędowe |

Limity 0,50 USD dziennie i 5 USD miesięcznie są w kodzie. Po ich wyczerpaniu system handluje dalej, tylko bez przeglądów. Bez klucza API też działa.

## 13. Specyfikacja

Ostateczny dokument: [SPECYFIKACJA.md](SPECYFIKACJA.md).
