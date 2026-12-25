# Instalacja na serwerze

Przejdź punkty po kolei. Każdy kończy się sprawdzeniem. Jeśli sprawdzenie nie wychodzi, nie idź dalej, tylko zajrzyj do [tabeli na końcu](#gdy-coś-nie-działa).

Instalacja, aktualizacja, zabezpieczenie serwera i odinstalowanie przeszły na prawdziwych Windows Server 2022 i 2025, w testach na GitHubie. Program spotkał tam też prawdziwy terminal MetaTrader 5, ale bez zalogowanego rachunku. **Pierwsze prawdziwe połączenie z brokerem będzie u Ciebie.** Dlatego system startuje bez zleceń, punkt 6 sprawdza wszystko po kolei, a w punkcie 10 najpierw idzie jedno zlecenie próbne.

Chcesz najpierw zobaczyć, jak to działa? Punkty 3–6 możesz przejść na zwykłym komputerze z Windows 11. Do miesięcznej próby potrzebny jest serwer, bo komputer w domu zatrzyma każda przerwa w prądzie.

## Co będzie potrzebne

| Rzecz | Koszt |
|---|---|
| Serwer VPS z Windows: 4 rdzenie, 8 GB pamięci, 75 GB dysku | około 60–120 zł miesięcznie |
| Rachunek **demo** MetaTrader 5 | 0 |
| Aplikacja MetaTrader 5 na telefon, żeby w razie kłopotu zamknąć pozycję spoza domu | 0 |
| Konto [Tailscale](https://tailscale.com/pricing), prywatna sieć między serwerem a telefonem | 0 |
| Klucz [Claude API](https://platform.claude.com/) (nieobowiązkowy) | najwyżej 5 USD miesięcznie, tyle przepuszcza program |
| Aplikacja [ntfy](https://ntfy.sh/) na telefon i konto [healthchecks.io](https://healthchecks.io/) (alarmy) | 0 |

## Najpierw za darmo: próba bez serwera

Zanim zapłacisz za serwer, możesz sprawdzić to, czego nikt jeszcze nie sprawdził: czy zlecenie przechodzi przez prawdziwy terminal. GitHub włącza wtedy na chwilę komputer z Windows i MetaTraderem, loguje go na Twoje demo, kupuje i od razu zamyka najmniejszą pozycję, a potem przez kilka minut prowadzi cały system w symulacji.

1. Zainstaluj na telefonie aplikację **MetaTrader 5**. Na liście rachunków wybierz **Open an account** (na iPhonie **New Account**) i wpisz `MetaQuotes`.
2. Stuknij serwer `MetaQuotes-Demo`, potem **Demo account**. Wypełnij formularz swoimi danymi, włącz **Use hedge in trading** i wybierz wpłatę około 10 000 USD. Na koniec stuknij **Register**.
3. Z ostatniego ekranu zapisz numer (**Login**) i hasło (**Password**).
4. Na GitHubie [dodaj trzy sekrety](https://github.com/Wikingss/crypto-bot/settings/secrets/actions/new), każdy osobno: `MT5_LOGIN` to numer, `MT5_PASSWORD` to hasło, a `MT5_SERVER` to `MetaQuotes-Demo`. Zapisanych sekretów GitHub nikomu już nie pokazuje.
5. W dzień roboczy między 9:00 a 21:00 otwórz [próbę z terminalem](https://github.com/Wikingss/crypto-bot/actions/workflows/terminal.yml) i kliknij **Run workflow**. Trwa około 20 minut.

**Sprawdzenie:** próba ma zielony znak, a na jej stronie stoi `Zlecenie przeszło całą drogę`. Przy czerwonym znaku ta sama strona mówi, co się nie udało, w linii z `BLAD`.

Ten rachunek nadaje się tylko do tej próby. MetaQuotes to nie broker, a indeksami [nie da się tam handlować](https://www.mql5.com/en/forum/522015). Na cały miesiąc wybierz brokera z punktu 3.

## 1. Serwer

Zamów serwer z **Windows Server 2022 albo 2025**, w Polsce lub w Niemczech. Ceny z 22 grudnia 2026:

| Dostawca | Cena za 4 rdzenie i 8 GB | Uwagi |
|---|---|---|
| [OVHcloud VPS-2](https://www.ovhcloud.com/pl/vps/) | 86,47 zł brutto | 22 grudnia wersja z Windows była wyprzedana, wraca na krótko |
| [LordHosting](https://lordhosting.com/cloud/vps-windows) | 14 EUR brutto | mała firma, znam tylko cennik |
| [YorkHost](https://yorkhost.fr/en/vps-windows/) | 14,99 EUR | mała firma, znam tylko cennik |
| [Aruba Cloud](https://www.arubacloud.com/vps/) | 22,49 EUR netto | duża firma |

Dostaniesz adres serwera, nazwę użytkownika (zwykle `Administrator`) i hasło. Na swoim komputerze otwórz „Podłączanie pulpitu zdalnego”, wpisz adres i zaloguj się.

**Wszystko dalej rób z tego jednego konta.** Tailscale na Windows słucha tylko tego użytkownika, który go włączył.

**Sprawdzenie:** widzisz pulpit serwera.

## 2. Prywatne wejście: Tailscale

Zdalny pulpit wystawiony do internetu to najczęstsza droga włamania. Tailscale daje wejście tylko Twoim urządzeniom.

1. Na serwerze zainstaluj [Tailscale dla Windows](https://tailscale.com/download/windows) i zaloguj się.
2. Kliknij prawym przyciskiem ikonę Tailscale przy zegarze, wybierz **Preferences**, potem **Run unattended** i potwierdź. Bez tego połączenie znika, gdy nikt nie jest zalogowany.
3. Na stronie [login.tailscale.com/admin/machines](https://login.tailscale.com/admin/machines) znajdź serwer i z menu `…` wybierz **Disable key expiry**. Inaczej po 180 dniach stracisz dostęp.
4. Zainstaluj Tailscale na swoim komputerze i telefonie, z tym samym kontem.
5. Rozłącz zdalny pulpit i połącz się jeszcze raz, tym razem z adresem serwera z Tailscale (zaczyna się od `100.`).

**Sprawdzenie:** jesteś na serwerze przez adres `100.…`.

## 3. Rachunek demo i MetaTrader 5

### Wybór brokera

Przy 1000 USD i ryzyku 0,25% jedna transakcja może stracić 2,50 USD. Najmniejsza zwykła pozycja złota (0,01 lota, czyli 1 uncja) ryzykuje kilka razy więcej, więc system odrzuci wszystkie albo prawie wszystkie sygnały na złocie. Pomaga broker z mniejszym kontraktem:

| Broker | Najmniejsza pozycja złota | Demo |
|---|---|---|
| [FBS EU, konto Cent](https://fbs.eu/trading/cent) | 0,01 uncji | [osobne demo Cent](https://fbs.eu/trading/democent), wygasa po 90 dniach; saldo w centach |
| [OANDA TMS, GOLD.pro](https://www.oanda.com/eu-en/instrument-specification/28022) | 0,1 uncji | zaczyna z 50 000 PLN, wygasa 180 dni po ostatnim logowaniu |
| Zwykłe konto u innego brokera | zwykle 1 uncja | saldo zwykle do wyboru |

To warunki ze stron brokerów z grudnia 2026, niesprawdzone w terminalu.

**Najważniejsze jest złoto.** W badaniu to z niego był prawie cały zysk z lat 2024–2026. Mniejsze pozycje na indeksach dają więcej transakcji, ale nie dawały więcej pieniędzy. Tyle sygnałów mieściło się na koncie 1000 USD w 2026 roku, zależnie od najmniejszej pozycji u brokera:

| Rynek | Dobra najmniejsza pozycja | Za duża |
|---|---|---|
| Złoto | 0,01 uncji: wszystkie sygnały | 0,1 uncji: 36%, od sierpnia 60% |
| S&P 500 | 0,05 USD na punkt: 94% | 0,10 USD na punkt: 33% |
| Nasdaq 100 | 0,01 USD na punkt: 84% | 0,02 USD na punkt: 27% |
| DAX | 0,01 USD na punkt: 98% | 0,02 USD na punkt: 49% |

W terminalu policzysz to tak: prawy przycisk na instrumencie, **Specification**, potem **Contract size** razy **Minimal volume**. Gdy na indeksach wychodzi 1 USD na punkt, a złoto jest od 1 uncji, konto 1000 USD nie zawrze ani jednej transakcji.

Liczy się też spread, czyli różnica między ceną kupna i sprzedaży. Badanie zakładało na złocie około 0,60 USD, na S&P 500 0,8 punktu, na Nasdaq 1,3, a na DAX 3 punkty (przy cenach z listopada 2026). Przy kosztach dwa razy wyższych na indeksach prawie nic nie zostaje: [tabela w wynikach badania](BADANIE.md#cztery-eksperymenty). Po zalogowaniu porówna to za Ciebie `desk doctor`.

Otwórz rachunek **demo** z saldem 1000 USD, bez bonusu. Gdy broker pyta o rodzaj rachunku, wybierz **hedging**. Zapisz numer, hasło i dokładną nazwę serwera.

Chcesz [trybu ryzykownego](#tryb-ryzykowny)? Wtedy wystarczy zwykłe konto demo ze złotem od 1 uncji. Ważniejsza jest dźwignia: przy 1:20 depozyt za 0,04 lota złota to około 780 USD (cena z listopada 2026).

Broker daje demo tylko z inną kwotą, na przykład 50 000 PLN? To nie szkodzi. W punkcie 5 wpiszesz, że system ma grać tylko częścią wartą 1000 USD.

### Instalacja terminala

1. Pobierz MetaTrader 5 ze strony swojego brokera. W pierwszym oknie instalatora kliknij **Settings** i wpisz katalog `C:\MT5`.
2. Uruchom terminal. Gdy zapyta o firmę, znajdź swojego brokera, wybierz „Connect with an existing trade account” i zaloguj się ręcznie na demo. **Zaznacz zapisanie hasła.** Program nie zna Twojego hasła, pamięta je terminal. Świeży terminal przez kilka minut się aktualizuje i pokazuje okno LiveUpdate. Pozwól mu skończyć. Na koniec żadne okno nie może na nic czekać.
3. Nie włączaj na tym rachunku Passkey ani haseł jednorazowych. Po restarcie nikt by ich nie wpisał.
4. Przełącz terminal na angielski: **View > Languages > English**. Nazwy poniżej są wtedy takie same jak na ekranie.
5. Otwórz **Tools > Options** i ustaw:

| Zakładka | Ustawienie |
|---|---|
| Charts | **Max. bars in chart**: Unlimited |
| Expert Advisors | zaznaczone **Allow Auto Trading** (w nowszych wersjach „Allow algorithmic trading”) |
| Expert Advisors | **odznaczone** „Disable automatic trading through the external Python API” |
| MCP | **odznaczone** „Enable internal server”; świeży terminal włącza to sam |
| AI Assistant | handel zabroniony, „Dangerous shell operations” wyłączone |

6. Zamknij terminal, uruchom go ponownie i sprawdź, czy przycisk **Algo Trading** na górnym pasku jest zielony.
7. Nie otwieraj programu MetaEditor. Uruchamia własny serwer, przez który inne programy mogą sterować MetaTraderem.

**Sprawdzenie:** w prawym dolnym rogu terminala widać połączenie, a w oknie Market Watch zmieniają się ceny (w weekend stoją, to normalne).

## 4. Program

1. Zainstaluj [Git dla Windows](https://git-scm.com/download/win). Wszystkie pytania instalatora możesz zostawić bez zmian.
2. Otwórz zwykłe okno PowerShell, nie „jako administrator”, i wpisz:

```powershell
git clone https://github.com/Wikingss/crypto-bot C:\desk
```

3. Otworzy się przeglądarka z logowaniem do GitHuba. Zaloguj się kontem, które ma dostęp do tego repozytorium.
4. Uruchom instalator:

```powershell
cd C:\desk
powershell -ExecutionPolicy Bypass -File deploy\windows\install.ps1
```

Instalator pobiera Pythona i biblioteki, tworzy polecenie `desk` i zadanie, które uruchamia system po każdym zalogowaniu. Potem pokazuje listę kontroli. Za pierwszym razem część z nich ma `BLAD`, bo ustawień jeszcze nie ma. Na końcu włącza system i czeka do 3 minut, aż odezwie się każda jego część. System już wtedy działa, ale niczego nie wysyła.

**Sprawdzenie:** pod koniec widać `GOTOWE. System dziala`, a na serwerze pod adresem <http://127.0.0.1:8000> otwiera się panel.

## 5. Ustawienia

Otwórz w Notatniku plik `C:\desk\config\desk.toml` i w części `[broker]` wpisz numer rachunku demo oraz nazwę serwera, dokładnie taką jak w terminalu:

```toml
[broker]
terminal = "C:/MT5/terminal64.exe"
login = 12345678
server = "Nazwa-Demo"
```

Na rachunku jest inna kwota niż 1000 USD? Znajdź w tym samym pliku, w części `[risk]`, wiersz `capital`, usuń z jego początku znak `#` i wpisz kwotę, którą ma grać system, w walucie rachunku:

```toml
capital = 1000.0
```

- Rachunek w złotych: przelicz 1000 USD po dzisiejszym kursie.
- Rachunek centowy: wpisz centy, czyli `100000.0`.

Reszty pieniędzy system nie rusza. Limity, wielkość pozycji i wyniki liczy tylko od swojej części, a panel pokazuje resztę osobno. Późniejsze zyski, straty i wpłaty idą na konto tej części. Ile w niej teraz jest, mówi linia `account` w `desk doctor`.

### Tryb ryzykowny

Domyślnie jedna transakcja ryzykuje 0,25% konta, a dzień kończy się po stracie 1%. Tryb ryzykowny gra dużo ostrzej i **może przepaść w nim całe konto**. Jest tylko na demo, jak cały system.

Zdecyduj przed startem miesiąca na demo, bo zmiana w trakcie pomiesza wyniki. W części `[risk]` usuń znak `#` z początku tego wiersza:

```toml
risky = true
```

| Na koncie 1000 USD | Zwykle | W trybie ryzykownym |
|---|---|---|
| Strata jednej transakcji | 2,50 USD | do 100 USD |
| Strata w ciągu dnia, potem przerwa do jutra | 10 USD | 300 USD |
| Spadek od szczytu, po którym system staje i czeka na Ciebie | 50 USD | nie ma; po stracie połowy konta gra dwa razy mniejszymi pozycjami |
| Typowa pozycja na złocie w 2026 roku | żadna przy złocie od 1 uncji | 0,02–0,04 lota |

Kwoty to części konta, więc maleją i rosną razem z nim. Za dużą pozycję na wolny depozyt system zmniejsza.

- **Spokojniej.** Dopisz `per_trade = 0.05`. Jedna transakcja ryzykuje wtedy do 50 USD, a pozycje mają zwykle 0,01–0,02 lota.
- **Ile to daje.** W latach 2020–2026 średnio około +90 USD miesięcznie, ale 56% miesięcy kończyło się stratą, a co dwunasty zabrał po drodze ponad pół konta. Rok 2021 zostawiłby z 1000 USD około 200, a ostatnie 12 miesięcy dało średnio +8 USD miesięcznie. [Pełne liczby](BADANIE.md#tryb-ryzykowny).
- **Sprawdzenie.** `desk doctor` w linii `config` i `desk status` piszą `TRYB RYZYKOWNY`, a panel ma ten napis przy limitach.

Żeby wrócić do zwykłych limitów, wstaw `#` z powrotem. Każda zmiana zaczyna działać po ponownym uruchomieniu instalatora, tak jak na końcu tego punktu.

### Klucze i alarmy

Otwórz w Notatniku plik `C:\desk\.env`:

```
ANTHROPIC_API_KEY=
DESK_ALERT_URL=https://ntfy.sh/tu-wymysl-dluga-losowa-nazwe
DESK_PING_URL=https://hc-ping.com/adres-z-healthchecks
```

- **Klucz API.** Bez klucza wpisz w `desk.toml` w części `[ai]` `enabled = false`. System handluje wtedy tak samo, tylko nie pisze przeglądów. Z kluczem ustaw dodatkowo limit wydatków w panelu Claude.
- **Alarmy.** W aplikacji ntfy na telefonie zasubskrybuj tę samą nazwę, którą wpisałeś. Kto zna nazwę, może czytać powiadomienia, więc wymyśl długą i losową.
- **Cisza serwera.** W healthchecks.io dodaj sprawdzenie z okresem 1 minuta i tolerancją 10 minut, a jego adres wklej do pliku. Gdy padnie cały serwer, odezwie się ta usługa. Domyślnie wyśle tylko e-mail, a w nocy go nie usłyszysz. Wejdź w **Integrations**, dodaj **ntfy** i wpisz tę samą nazwę co wyżej, z najwyższym priorytetem.

Tych plików nikomu nie wysyłaj i nie wklejaj klucza do czatów. Po każdej zmianie uruchom instalator jeszcze raz:

```powershell
powershell -ExecutionPolicy Bypass -File C:\desk\deploy\windows\install.ps1
```

**Sprawdzenie:** instalator pod koniec pisze `GOTOWE`, a na telefon przychodzi wiadomość `desk uruchomiony`. Jeśli nie przyszła, nazwa w pliku i w aplikacji ntfy różnią się choćby jedną literą. Program sam tego nie wykryje.

## 6. Kontrola

Zrób ją, gdy złoto jest w obrocie: od poniedziałku 0:00 do piątku 23:00, poza przerwą między 23:00 a 24:00. 24 grudnia handel złotem kończy się wcześniej, a 25 grudnia i 1 stycznia go nie ma. W nowym oknie PowerShell:

```powershell
desk doctor
```

Program sprawdza 22 rzeczy: rachunek, zegar serwera brokera, kwoty, spread, historię, klucz API (bez kosztów), wyłączone serwery AI i całą resztę. Za pierwszym razem może to potrwać kilka minut, bo terminal dopiero pobiera historię. Przy każdej pisze `ok` albo `BLAD` z podpowiedzią.

Przeczytaj też linie z `uwaga`. Najważniejsza jest `symbols`. Mówi, jaka część sygnałów z badania mieści się na Twoim koncie u tego brokera, osobno dla każdego rynku:

| W linii `symbols` | Co znaczy |
|---|---|
| `zloto 50% sygnalow` | przy połowie sygnałów na złocie najmniejsza pozycja mieści się w limicie, resztę system odrzuci |
| `razem okolo 14 sygnalow miesiecznie` | tyle sygnałów w miesiącu zmieści się na koncie, jeśli będzie ich tyle co w latach 2024–2026; transakcji będzie mniej, bo część zatrzymają inne zasady, na przykład limit pozycji otwartych naraz; `co najmniej` zamiast `okolo` znaczy, że któregoś rynku w tej sumie brakuje |
| `wiec system nie zawrze zadnej transakcji` | najmniejsza pozycja jest wszędzie za duża |
| `broker nie ma: …` | system nie znalazł tego rynku; jeśli broker nazywa go inaczej, wpisz tę nazwę w `desk.toml` |
| `nie wiadomo: …` | broker nie podał warunków albo historii tego rynku, powód stoi w nawiasie; otwórz wykres M1 tego rynku, odczekaj kilka minut i powtórz `desk doctor` |

Program używa własnych nazw: `XAUUSD` to złoto, `SPXUSD` to S&P 500, `NSXUSD` to Nasdaq 100, a `GRXEUR` to DAX. Gdy system nie znalazł na przykład DAX-a, a Twój broker ma go pod nazwą DE30, dopisz na końcu pliku `desk.toml`, pod wierszem `[symbols]`:

```toml
GRXEUR = "DE30"
```

Brokera oceniaj dopiero wtedy, gdy w linii nie ma już `nie wiadomo`, a rynków z `broker nie ma` naprawdę nie ma w terminalu. Gdy system nie zawrze żadnej transakcji albo na każdym rynku wychodzi po kilka procent, zmień brokera albo typ konta teraz, nie po miesiącu.

Linia `spreads` porównuje zwykły spread tego brokera z ostatnich czterech tygodni z tym z badania, który stoi w nawiasie. Gdy pisze `ponad dwa razy wiekszy niz w badaniu`, koszty mogą zjeść cały wynik. Poszukaj wtedy tańszego brokera.

Linia `try_order` ma na razie `uwaga`. To normalne, zlecenie próbne jest w punkcie 10.

**Sprawdzenie:** żadnej linii z `BLAD`.

## 7. Praca bez człowieka

1. **Automatyczne logowanie.** Pobierz [Autologon](https://learn.microsoft.com/en-us/sysinternals/downloads/autologon) od Microsoftu, uruchom, wpisz hasło serwera i kliknij **Enable**. MetaTrader wymaga pulpitu, więc po restarcie ktoś musi się zalogować. Robi to ten program.
2. **Ustawienia Windows.** Połącz się przez adres `100.…`, otwórz PowerShell **jako administrator** i uruchom:

```powershell
powershell -ExecutionPolicy Bypass -File C:\desk\deploy\windows\harden.ps1
```

Skrypt wyłącza usypianie, pilnuje zegara, wstrzymuje samoczynne aktualizacje i zamyka zdalny pulpit przed internetem. Po zamknięciu pyta, czy nadal widzisz okno. **Naciśnij wtedy T.** Bez tego po 2 minutach otworzy pulpit z powrotem, żeby Cię nie odciąć.

Gdy zamiast pytania jest `UWAGA: zdalny pulpit NIE jest zamkniety przed internetem`, zrób to, co stoi za tym zdaniem, i uruchom skrypt jeszcze raz. Bez tego punktu nie idź dalej.

3. **Od teraz zdalny pulpit zamykaj krzyżykiem, nigdy przez „Wyloguj”.** Wylogowanie zamyka terminal i system.
4. Uruchom serwer ponownie, odczekaj 5 minut i połącz się przez Tailscale.

**Sprawdzenie:** bez dotykania czegokolwiek działa terminal i panel, a `desk status` pokazuje pracujące procesy.

## 8. Telefon

### Panel

Na serwerze:

```powershell
tailscale serve --bg 8000
```

Za pierwszym razem polecenie poda link, pod którym trzeba włączyć certyfikaty HTTPS. Potem wypisze adres w rodzaju `https://serwer.nazwa.ts.net`. Otwórz go w telefonie z włączonym Tailscale.

Nigdy nie używaj `tailscale funnel`. To polecenie wystawia panel do internetu, a panel nie ma hasła.

### MetaTrader 5 i alarmy

1. Zainstaluj na telefonie aplikację **MetaTrader 5** i zaloguj się na ten sam rachunek demo: nazwa serwera, numer, hasło. Znajdź listę otwartych pozycji i zobacz, jak się je zamyka. Aplikacja przyda się, gdy serwer nie odpowiada. Zatrzymać programu nią nie można.
2. Pozwól ntfy budzić Cię w nocy. Na Androidzie przytrzymaj ikonę aplikacji ntfy, wybierz **Powiadomienia** i kanałowi o najwyższym priorytecie pozwól pomijać tryb „Nie przeszkadzać”. Tym kanałem przychodzą alarmy. Na iPhonie dodaj ntfy do dozwolonych aplikacji w ustawieniach trybu skupienia.

**Sprawdzenie:** panel otwiera się na telefonie, a po wyłączeniu Tailscale już nie. W aplikacji MetaTrader 5 widać saldo rachunku demo.

## 9. Próba generalna

Zrób ją, zanim włączysz zlecenia.

1. W Menedżerze zadań zakończ `terminal64.exe`. Program ma sam uruchomić terminal i w ciągu kilku minut `desk status` ma znów pokazywać pracę. Wiadomość na telefon przychodzi dopiero po 15 minutach bez połączenia, a przy otwartej pozycji po 2.
2. Uruchom serwer ponownie i nie loguj się. Po kilku minutach na telefon ma przyjść `desk uruchomiony`.
3. Naciśnij w panelu **Zatrzymaj handel** i potwierdź. Na telefon ma przyjść wiadomość, a `desk status` ma pokazać, że nowe pozycje są wstrzymane. Potem zwolnij go: `desk unkill --reason "proba"`.
4. Sprawdź strażnika z zewnątrz. Zatrzymaj system na 15 minut:

```powershell
powershell -ExecutionPolicy Bypass -File C:\desk\deploy\windows\install.ps1 -Stop
```

Na telefon ma przyjść wiadomość od healthchecks.io. To jedyny alarm, który działa, gdy serwer nie żyje. Potem włącz system, uruchamiając `install.ps1` bez `-Stop`.

5. Zostaw system na co najmniej 4 dni handlu bez ingerencji.
6. W sobotę każ mu przeżyć te same dni jeszcze raz, na zapisanych cenach. Wpisz datę poniedziałku i liczbę dni, w które rynek działał. W tygodniu z Bożym Narodzeniem i w tygodniu z Nowym Rokiem są cztery:

```powershell
desk replay --start 2026-12-28 --days 4
```

**Sprawdzenie:** `desk report` pokazuje sygnały, a w panelu na stronie Decyzje każdy z nich ma odpowiedź: transakcja na papierze albo powód odmowy. Nie ma też czerwonych alarmów, których nie rozumiesz. Odtworzenie kończy się akapitem, który zaczyna się od `Sygnaly zgodne`. Inne zakończenia objaśnia [obsługa](OBSLUGA.md#odtworzenie-tygodnia). Dopiero potem przejdź do punktu 10.

## 10. Włączenie zleceń na demo

Zacznij od 4 stycznia 2027. W święta rynek działa krócej i spready są szersze.

Badanie nie potwierdziło żadnej strategii ([wyniki](BADANIE.md)). Cztery mogą handlować na demo jako eksperyment, ale trzeba to włączyć świadomie:

```powershell
desk experiments on
```

Jedną z nich proponuję od razu wstrzymać, bo traciła w obu okresach badania:

```powershell
desk strategy suspend pullback-ac22-indices --reason "tracila w badaniu"
```

Na telefon przyjdzie ALARM ze słowem `SUSPENDED`. To tylko potwierdzenie tego polecenia.

Gdy złoto jest w obrocie, wyślij jedno zlecenie próbne. Program kupi najmniejszą pozycję ze stop lossem, sprawdzi ją u brokera i od razu zamknie. Kosztuje to tyle co spread, zwykle mniej niż dolara:

```powershell
desk try-order
```

Na końcu ma być `Cala droga zlecenia dziala`. Bez tego program nie pozwoli włączyć zleceń. Gdy złoto jest za duże na limit, sam weźmie inny rynek.

Włącz zlecenia. Program powtórzy wszystkie kontrole i poprosi o przepisanie numeru rachunku:

```powershell
desk mode demo
```

**Sprawdzenie:** `desk status` pokazuje tryb `DEMO`. Co dalej, jest w [OBSLUGA.md](OBSLUGA.md).

### Zmiana rachunku

Zgoda dotyczy tylko tego jednego rachunku. Gdy chcesz grać na innym demo, zachowaj tę kolejność. Po zalogowaniu terminala na nowy rachunek system nie widzi już pozycji na starym i nikt by ich nie pilnował.

1. Wpisz `desk mode dry`. System zamyka swoje pozycje na starym rachunku i wraca do symulacji.
2. Zatrzymaj system tak jak w [punkcie 9](#9-próba-generalna), z dopiskiem `-Stop`. Gdy skrypt odmówi, bo coś jest jeszcze otwarte, poczekaj i powtórz.
3. Zaloguj terminal na nowy rachunek i zaznacz zapisanie hasła. Na ten sam rachunek zaloguj aplikację MetaTrader 5 na telefonie, bo w niej zamyka się pozycje, gdy serwer nie działa.
4. Wpisz numer i serwer w `desk.toml` i uruchom `install.ps1` bez `-Stop`.
5. Powtórz `desk try-order` i `desk mode demo`.

## Gdy coś nie działa

| Objaw | Co zrobić |
|---|---|
| `terminal`: brak połączenia, błąd `-10005` | Zaloguj się w terminalu ręcznie i zapisz hasło. Zamknij wszystkie okna, które na coś czekają. Świeży terminal przez kilka minut się aktualizuje, potem spróbuj jeszcze raz. |
| `terminal`: handel automatyczny jest wyłączony | Przycisk Algo Trading ma być zielony, a opcja „Disable automatic trading through the external Python API” odznaczona. |
| `build`: terminal za stary | Zostaw terminal zalogowany, sam pobierze aktualizację, potem uruchom go ponownie. |
| `account`: to nie jest konto demo | Zaloguj terminal na demo. Na innym rachunku system nie działa i nie da się tego zmienić. |
| `history`: za mało dni złota albo innego rynku | **Max. bars in chart** ustaw na Unlimited, uruchom terminal ponownie, otwórz wykres M1 tego rynku i odczekaj kilka minut. |
| `symbols`: broker nie ma złota pod znaną nazwą | W Market Watch znajdź nazwę złota i wpisz ją w `desk.toml`: `[symbols]`, `XAUUSD = "nazwa"`. Indeksy: [punkt 6](#6-kontrola). |
| `clock`: zegar się spóźnia albo serwer czasu nie odpowiada | Uruchom `harden.ps1`. Zapora musi przepuszczać wychodzący UDP 123. |
| `mcp_ports`: działa serwer AI | Wyłącz „Enable internal server” w terminalu i zamknij MetaEditor. |
| `try_order`: żadne zlecenie nie przeszło drogi | Przy otwartym rynku wpisz `desk try-order` (punkt 10). |
| `desk try-order`: `POZYCJA PROBY MOZE BYC OTWARTA` | Zamknij ją w terminalu albo w aplikacji MetaTrader 5 na telefonie, potem powtórz próbę. |
| Instalator: `System jest wlaczony, ale nie pracuje caly` | Komunikat wymienia części, które milczą. Przyczyna jest w plikach w `C:\desk\var\logs`. |
| Instalator mówi o braku uprawnień | Otwórz PowerShell jako administrator i uruchom go jeszcze raz. |
| Instalator: `UWAGA: to okno ma prawa administratora` | Zamknij MetaTradera, jeśli otworzył go instalator. System otworzy go sobie sam. |
| `harden.ps1` nie widzi Tailscale | Tailscale włączył inny użytkownik Windows. Zaloguj się na to konto. |
| `harden.ps1`: `Zdalny pulpit jest znowu otwarty` | Nikt nie nacisnął T w ciągu 2 minut. Połącz się przez adres `100.…` i uruchom go jeszcze raz. |
| Nie możesz się połączyć z serwerem | Użyj konsoli w panelu dostawcy. Zaporę cofa `Remove-NetFirewallRule -Group Desk`. |

Dzienniki programu są w `C:\desk\var\logs`.
