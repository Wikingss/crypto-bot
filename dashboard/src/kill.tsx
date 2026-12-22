/** The kill switch: a reason, a confirmation, and an honest word about what came of it. */

import {
  type MouseEvent,
  type ReactNode,
  type RefObject,
  createContext,
  use,
  useCallback,
  useEffect,
  useRef,
  useState,
} from "react";
import { type Body, type Schemas, feed } from "./api";
import { Refusal, request } from "./feed";
import { Mark } from "./parts";
import { closing } from "./verdict";

export type Outcome =
  | { kind: "stopped"; journaled: boolean }
  /** The server says that it did not stop. */
  | { kind: "refused"; text: string }
  | { kind: "unknown" };

/** The switch works at once, but the server may wait several seconds for the database before it answers. */
const PATIENCE_MS = 15_000;

export async function stop(reason: string): Promise<Outcome> {
  // not AbortSignal.timeout: a timer of ours can be tested
  const patience = new AbortController();
  const timer = setTimeout(() => patience.abort(), PATIENCE_MS);
  try {
    const { journaled } = await request<Schemas["Killed"]>("api/kill", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-Desk": "kill" },
      body: JSON.stringify({ reason }),
      signal: patience.signal,
    });
    return { kind: "stopped", journaled };
  } catch (error) {
    return error instanceof Refusal ? { kind: "refused", text: error.message } : { kind: "unknown" };
  } finally {
    clearTimeout(timer);
  }
}

const REASONS = ["Coś jest nie tak", "Ważne wydarzenie na rynku", "Wyjeżdżam i nie będę zaglądać"];
/** The server shortens longer ones. */
const LONGEST = 500;

type Step = "reason" | "confirm" | "sending" | Outcome;

const Open = createContext(() => {});

export function StopButton() {
  return (
    <button type="button" className="stop" onClick={use(Open)}>
      Zatrzymaj handel
    </button>
  );
}

interface SwitchProps {
  overview: Body<"/api/overview"> | null;
  /** Seconds since `overview` came. */
  age: number | null;
  children: ReactNode;
}

/** The dialog belongs to the whole panel: what came of a stop has to be told even when its page is gone. */
export function KillSwitch({ overview, age, children }: SwitchProps) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [step, setStep] = useState<Step>("reason");
  const [reason, setReason] = useState("");
  const open = useCallback(() => {
    setStep("reason");
    setReason("");
    dialog.current?.showModal();
  }, []);
  const positions = closing(overview, age);
  const atBroker = (overview?.account ?? overview?.origin)?.source === "mt5";

  async function confirm() {
    setStep("sending");
    setStep(await stop(reason.trim()));
    // whoever is determined can close any dialog, but not the answer with it
    if (!dialog.current?.open) dialog.current?.showModal();
    void feed("/api/overview").refresh();
  }

  return (
    <Open value={open}>
      {children}
      <dialog
        ref={dialog}
        aria-labelledby="kill-title"
        onCancel={(e) => step === "sending" && e.preventDefault()}
      >
        {step === "reason" && (
          <Ask reason={reason} setReason={setReason} next={() => setStep("confirm")} dialog={dialog} />
        )}
        {step === "confirm" && (
          <>
            <Title>Na pewno zatrzymać?</Title>
            <p>Od tej chwili system nie otworzy żadnej nowej pozycji. {positions}</p>
            <p>Wznowić handel da się tylko na serwerze, nie w tym panelu.</p>
            <p className="quote">Powód: {reason.trim()}</p>
            <Actions>
              <button type="button" onClick={() => setStep("reason")}>
                Wróć
              </button>
              <button type="button" className="danger" onClick={() => void confirm()}>
                Tak, zatrzymaj
              </button>
            </Actions>
          </>
        )}
        {step === "sending" && (
          <>
            <Title>Zatrzymuję…</Title>
            <p>Może to potrwać kilkanaście sekund. Nie zamykaj tej strony.</p>
          </>
        )}
        {typeof step === "object" && (
          <Result
            of={step}
            again={() => setStep("confirm")}
            dialog={dialog}
            positions={positions}
            atBroker={atBroker}
          />
        )}
      </dialog>
    </Open>
  );
}

/** One and the same for every drawing, because a new one would take the focus again, out of a field in use. */
const focus = (title: HTMLElement | null) => title?.focus();

/** Takes the focus of the step before, so that a key held down confirms nothing and a reader hears the news. */
function Title({ children }: { children: ReactNode }) {
  return (
    <h2 id="kill-title" tabIndex={-1} ref={focus}>
      {children}
    </h2>
  );
}

/** Long enough for the second half of a double click, which was meant for the step before. */
const PAUSE_MS = 700;

function Actions({ children }: { children: ReactNode }) {
  const [ready, setReady] = useState(false);
  useEffect(() => {
    const timer = setTimeout(() => setReady(true), PAUSE_MS);
    return () => clearTimeout(timer);
  }, []);
  // a click that a key makes has no number; whoever has gone to a button with the keys means it
  const hold = (event: MouseEvent) => !ready && event.detail > 0 && event.stopPropagation();
  return (
    // not disabled: the focus would find nothing in the dialog and leave it
    <div className={`actions ${ready ? "" : "waiting"}`} onClickCapture={hold}>
      {children}
    </div>
  );
}

type Dialog = { dialog: RefObject<HTMLDialogElement | null> };

interface AskProps extends Dialog {
  reason: string;
  setReason: (reason: string) => void;
  next: () => void;
}

function Ask({ reason, setReason, next, dialog }: AskProps) {
  const ready = reason.trim() !== "";
  return (
    <>
      <Title>Dlaczego zatrzymujesz handel?</Title>
      <p className="note">Powód trafi do dziennika. Za miesiąc nikt nie będzie go pamiętał.</p>
      <div className="reasons">
        {REASONS.map((text) => (
          <button key={text} type="button" aria-pressed={reason === text} onClick={() => setReason(text)}>
            {text}
          </button>
        ))}
      </div>
      <label>
        Własnymi słowami
        <input
          type="text"
          value={reason}
          maxLength={LONGEST}
          autoComplete="off"
          onChange={(event) => setReason(event.target.value)}
          onKeyDown={(event) => event.key === "Enter" && ready && next()}
        />
      </label>
      <Actions>
        <button type="button" onClick={() => dialog.current?.close()}>
          Anuluj
        </button>
        <button type="button" className="danger" disabled={!ready} onClick={next}>
          Dalej
        </button>
      </Actions>
    </>
  );
}

interface ResultProps extends Dialog {
  of: Outcome;
  again: () => void;
  /** What becomes of the open positions, and whether they are at the broker. */
  positions: string;
  atBroker: boolean;
}

function Result({ of, again, dialog, positions, atBroker }: ResultProps) {
  const stopped = of.kind === "stopped";
  return (
    <>
      <Title>
        <Mark tone={stopped ? "good" : "bad"} />{" "}
        {stopped
          ? "Handel zatrzymany"
          : of.kind === "refused"
            ? "Handel NIE jest zatrzymany"
            : "Nie wiadomo, czy zadziałało"}
      </Title>
      {stopped && (
        <>
          <p>
            Nowe pozycje się nie otworzą. {positions} Sprawdź potem, czy lista otwartych pozycji jest pusta.
          </p>
          {!of.journaled && <p>Powodu nie udało się zapisać w dzienniku, bo baza danych nie odpowiada.</p>}
          <p>
            Wznowienie, na serwerze: <code>desk unkill --reason "tu powód"</code>
          </p>
        </>
      )}
      {of.kind === "refused" && <p>{of.text}</p>}
      {of.kind === "unknown" && (
        <p>Serwer nie odpowiedział. Spróbuj jeszcze raz: ponowne zatrzymanie niczego nie zepsuje.</p>
      )}
      {!stopped && (
        <p>
          Handel zatrzymasz też na serwerze, poleceniem <code>desk kill</code>.
          {atBroker && (
            <>
              {" "}
              Można też wyłączyć w MetaTraderze przycisk <b>Algo Trading</b>, a otwarte pozycje zamknąć w
              aplikacji MetaTrader 5 na telefonie.
            </>
          )}
        </p>
      )}
      <Actions>
        {!stopped && (
          <button type="button" className="danger" onClick={again}>
            Spróbuj jeszcze raz
          </button>
        )}
        <button type="button" onClick={() => dialog.current?.close()}>
          Zamknij
        </button>
      </Actions>
    </>
  );
}
