# Architektura

Dla osoby, która będzie czytać albo zmieniać kod. Co system ma robić, mówi [SPECYFIKACJA.md](SPECYFIKACJA.md), a dlaczego tak, [AUDYT.md](AUDYT.md).

## Procesy

Wszystko działa na jednym komputerze, jako jeden pakiet Pythona `desk` i jedna baza SQLite.

```mermaid
flowchart LR
    SUP["nadzorca<br/>desk up"] -->|uruchamia, pilnuje| T & C & A & P
    MT5["terminal<br/>MetaTrader 5"] <-->|notowania, zlecenia| T["trader"]
    MT5 -->|notowania| C["collector"]
    NET["Fed, EBC, BEA,<br/>kalendarz"] --> C & A["agents"]
    LLM["Claude API"] <--> A
    T & C & A <--> DB[("SQLite")]
    C --> PQ[("Parquet")]
    DB --> P["api + panel"]
    SUP --> TEL["telefon"]
```

| Proces | Moduł | Robi | Nie może |
|---|---|---|---|
| `trader` | `desk/trader.py` | co sekundę: rachunek, pozycje, sygnały, bramka, zlecenia | – |
| `collector` | `desk/collector.py` | świece minutowe i ocena, czy sesja jest w komplecie, warunki kontraktów, skaner, kalendarz | wysyłać zleceń |
| `agents` | `desk/ai/runner.py` | przegląd rano, opis dnia, pomysły w sobotę | wysyłać zleceń, zmieniać limitów, trybu, strategii |
| `api` | `desk/api/` | dane dla panelu, wyłącznik awaryjny | nic poza wciśnięciem wyłącznika |
| nadzorca | `desk/supervisor.py` | uruchamia procesy, zastępuje martwe i zawieszone, wysyła alarmy, robi kopię bazy | handlować |

**Dlaczego osobne procesy.** Biblioteka MetaTrader5 blokuje cały proces Pythona, dopóki terminal nie odpowie. Zawieszony trader sam tego nie zauważy, nawet w osobnym wątku. Widzi to dopiero nadzorca.

**Rozmowa między procesami** idzie tylko przez bazę. Trader wywiesza na „tablicy” (`desk/board.py`) ostatni widok rachunku, pozycji, ryzyka i bramki, razem z czasem. Kto czyta, musi stary widok traktować jak stary.

## Droga jednego sygnału

```mermaid
flowchart TD
    B["zamknięta świeca"] --> S["signals.py: pyta strategie"]
    S --> W["życzenie, żyje 60 s"]
    W --> G["gate.py: wszystkie warunki<br/>wielkość z risk.py"]
    G -->|odmowa| J["dziennik"]
    G -->|zgoda| I["execution.py: zamiar w bazie"]
    I --> K["ostatnie pytanie: rachunek demo?"]
    K --> O["jedno zlecenie ze stopem i celem"]
    O --> R["uzgodnienie z brokerem"]
    R --> X["prowadzenie i zamknięcie"]
```

Strategia to funkcja: dostaje zamknięte świece, oddaje życzenia. Nie zna rachunku, wielkości ani brokera. Laboratorium i system na żywo wołają tę samą funkcję, z tymi samymi świecami (`desk/quant/bars.py`) i tym samym kalendarzem (`desk/releases.py`).

## Stany zlecenia

```mermaid
stateDiagram-v2
    [*] --> PENDING: zapisany zamiar
    PENDING --> REJECTED: odmowa przy sprawdzeniu
    PENDING --> ABANDONED: program stanął przed wysłaniem
    PENDING --> SENT: tuż przed wysłaniem
    SENT --> REJECTED: odmowa brokera
    SENT --> OPEN: wykonane
    SENT --> UNKNOWN: brak jasnej odpowiedzi
    UNKNOWN --> OPEN: znaleziona pozycja
    UNKNOWN --> ABANDONED: przez godzinę ani śladu u brokera
    OPEN --> CLOSING: zamykanie, powtarzane do skutku
    OPEN --> CLOSED: stop, cel albo zamknięcie ręczne
    CLOSING --> CLOSED: broker już jej nie pokazuje
```

- Zamiar jest w bazie, **zanim** cokolwiek wyjdzie do brokera. Po awarii w dowolnym miejscu następny start wie, czego szukać.
- Każde zlecenie niesie identyfikator zamiaru w komentarzu i numer systemu (`magic`). Po nich pozycja jest rozpoznawana.
- `UNKNOWN` blokuje wszystkie nowe wejścia i nigdy nie powoduje ponownego wysłania.
- Jeden sygnał może mieć najwyżej jedno zlecenie. Pilnuje tego warunek `UNIQUE` w bazie, także po restarcie.

Niektórzy brokerzy zastępują komentarz własnym, dlatego uzgadnianie zna też numer pozycji, a w wątpliwych przypadkach porównuje numer systemu, instrument, kierunek i czas.

## Zasady, których pilnuje kod

| Zasada | Gdzie |
|---|---|
| Tylko `execution.py` wysyła zlecenia. Część z AI i panel nie mają dostępu do niczego, co handluje, i nie zmieniają limitów, przełączników, strategii ani zleceń. Panel może tylko wcisnąć wyłącznik | `tests/test_boundaries.py` przegląda cały kod: importy, polecenia do bazy, przełączniki, wywołania po nazwie |
| Rachunek jest sprawdzany tuż przed każdym zleceniem | `execution.py`, adapter MT5; ten sam test pilnuje, że w adapterze przed wysłaniem stoi odmowa dla rachunku, który nie jest demo |
| Adapter pracuje na jednym rachunku z ustawień | `broker/mt5.py` |
| Limity mają górne granice w kodzie | `risk.py`, typy pydantic |
| Handlować może tylko próba z zamkniętej listy, zbadana tym samym kodem, a jej ocena musi wynikać z liczb, które stoją obok niej | `lab/universe.py`, `lab/verdict.py`, `registry.py` |
| Dziennik jest tylko do dopisywania, a wpisy łączy skrót | `store/schema.sql`, `store/db.py` |
| Godzina pochodzi z wstrzykniętego zegara | `clock.py` |
| Bez odpowiedzi na pytanie „czy wolno” odpowiedź brzmi „nie” | `gate.py`, `switches.py` |

## Awarie

| Co się psuje | Co się dzieje |
|---|---|
| Terminal nie odpowiada | trader łączy się coraz rzadziej, wejścia stoją, pozycji pilnuje stop u brokera |
| Terminal działa, ale nikogo nie wpuszcza | po 10 minutach (po 3, gdy coś jest otwarte) trader prosi o nowy start, nadzorca zamyka terminal, a trader otwiera go od nowa; najwyżej raz na godzinę |
| Terminal wisi | nadzorca po minucie ciszy (po 5 minutach, gdy trader zapowiedział długą rozmowę) uruchamia tradera od nowa, a za drugim razem w ciągu godziny także terminal |
| Ceny jednego rynku stoją albo przychodzą stare | `pulse.py` porównuje je ze zwykłymi godzinami tego rynku; wejścia na nim stoją, a po 15 minutach idzie wiadomość na telefon |
| W notowaniach z sesji brakuje godzin albo jest błędna cena | collector ocenia każdą sesję 6–12 godzin po jej końcu (`quality.py`) i zapisuje jedno ostrzeżenie |
| Broker jest dużo droższy niż badanie | `desk doctor` mówi to przed startem, a po pięciu transakcjach ostrzega audytor (`audit.py`) |
| Baza zablokowana, także od samego startu | trader próbuje dalej; po 2 minutach zamyka pozycje bezpośrednio u brokera i kończy pracę |
| Baza zablokowana, wciśnięty wyłącznik w pliku | to samo od razu |
| Błąd w strategii | ta strategia zostaje wstrzymana, reszta działa |
| Błąd w traderze | zamyka pozycje, zapisuje ślad błędu, nadzorca uruchamia go ponownie; gdy błąd się powtarza, przerwy rosną od 5 sekund do 5 minut, a dopóki na demo może być coś otwarte, najwyżej do minuty |
| Zanik prądu | po starcie uzgodnienie zamiarów z pozycjami, potem dalsza praca |
| Brak internetu dla AI albo kłopot u dostawcy modelu | najwyżej trzy ponowne próby, co 15 minut i w godzinach danej roli; gdy się nie uda, nie ma przeglądu, handel działa |
| Wyczerpany limit AI | nie ma przeglądu, handel działa |
| Setki otwartych połączeń z panelem | panel trzyma najwyżej 200, a milczące zamyka po 10 sekundach; handel to osobny proces i działa dalej |

## Baza danych

`var/desk.db`, tryb z dziennikiem wycofania i pełną synchronizacją z dyskiem. Nie WAL, bo SQLite w Pythonie dla Windows ma [błąd, który może wtedy uszkodzić bazę](https://www.sqlite.org/wal.html).

| Tabela | Treść |
|---|---|
| `events` | dziennik: każda decyzja, odmowa, błąd i polecenie |
| `controls` | przełączniki właściciela |
| `intents` | jeden wiersz to całe życie jednej transakcji |
| `paper` | pozycje rachunku symulowanego |
| `equity` | kapitał co minutę |
| `risk_state`, `risk_days` | szczyt, blokada i pieniądze poza systemem (`capital`), początek każdego dnia i powód jego wcześniejszego końca |
| `strategies`, `trials`, `lab_runs`, `holdout_access` | strategie, każda próba, przebiegi badania, otwarcia danych odłożonych |
| `ai_calls`, `ai_reports`, `proposals`, `blackouts` | wywołania i koszty modelu, raporty, propozycje, przerwy w handlu |
| `calendar`, `instruments`, `scans` | publikacje, warunki kontraktów w czasie, wyniki skanera |
| `heartbeats`, `board` | znaki życia i tablica |

Notowania są w plikach Parquet: `data/bars/<źródło>/<rynek>/<rok-miesiąc>.parquet`, osobno ceny kupna i sprzedaży.

## Mapa kodu

```
src/desk/
  domain, markets, clock, releases   wspólne pojęcia, bez wejścia i wyjścia
  config, context, switches, board   ustawienia, przełączniki, tablica
  store/, data/                      baza z dziennikiem, pliki z notowaniami
  quant/                             świece, wskaźniki, reżimy, strategie
  lab/                               symulator, badanie, statystyka, werdykty
  history, signals, pulse            pamięć rynku, pytanie strategii na żywo, czy ceny żyją
  gate, risk, riskbook               warunki, wielkość, limity
  execution                          jedyne miejsce, które wysyła zlecenia
  broker/                            MT5, rachunek papierowy, odtwarzanie
  recordings, comparison             czyje notowania odtwarzamy, sygnały obok dziennika
  trader, collector, supervisor      procesy
  scanner, calendar_feed             porównanie rynków, terminy publikacji z sieci
  quality                            czy notowania z sesji są w komplecie
  registry, audit, performance       stan strategii, ocena, wyniki
  ai/                                role modelu, budżet, źródła
  api/                               serwer panelu
  reports, alerts, cli               teksty, telefon, polecenia
  doctor, tryout                     kontrola całości, zlecenie próbne
dashboard/                           źródła panelu (React, TypeScript)
deploy/windows/                      instalacja, aktualizacja, ustawienia Windows
research/                            zasady badania, opublikowany wynik, stopy i spready dla `desk doctor`
tests/                               testy
```

## Jak coś zmienić

- **Nowa strategia.** Moduł w `desk/quant/strategies/`, wpis na zamkniętej liście `desk/lab/universe.py`, potem nowe badanie. Lista prób liczy się do kary za szukanie, więc dopisywanie „na próbę” kosztuje wiarygodność.
- **Każda zmiana w `desk/quant/`, `clock.py` albo `releases.py`** zmienia odcisk kodu. Strategie przestają być dopuszczone, dopóki badanie nie zostanie powtórzone (`desk lab research`, a potem `desk lab holdout`). Dotyczy to też samego formatowania.
- **Nowy rynek.** Wpis w `desk/markets.py`, historia i nowe badanie.
- **Nowy broker.** Zwykle nic, system rozpoznaje popularne nazwy. Nietypową wpisuje się w `[symbols]`.
- **Zmiana API.** Po zmianie `desk/api/models.py` uruchom w `dashboard/` `npm run types` i `npm run build`. Test sprawdza, czy to zrobiono.

Testy i kontrole: [TESTY.md](TESTY.md).
