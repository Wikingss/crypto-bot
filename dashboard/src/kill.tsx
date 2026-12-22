/** The kill switch: a reason, a confirmation, and an honest word about what came of it. */

import { type ReactNode, type RefObject, useRef, useState } from "react";
import { createPortal } from "react-dom";
import type { Schemas } from "./api";
import { feed } from "./api";
import { Refusal, request } from "./feed";
import { Mark } from "./parts";

export type Outcome =
  | { kind: "stopped"; journaled: boolean }
  /** The server says that it did not stop. */
  | { kind: "refused"; text: string }
  | { kind: "unknown" };

/** The switch works at once, but a locked database can delay the answer by 15 seconds. */
const PATIENCE_MS = 30_000;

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

/** `offered` hides only the button: the dialog stays, because it still has to tell what came of the stop. */
export function KillSwitch({ offered }: { offered: boolean }) {
  const dialog = useRef<HTMLDialogElement>(null);
  const [step, setStep] = useState<Step>("reason");
  const [reason, setReason] = useState("");

  function open() {
    setStep("reason");
    setReason("");
    dialog.current?.showModal();
  }

  async function confirm() {
    setStep("sending");
    setStep(await stop(reason.trim()));
    void feed("/api/overview").refresh();
  }

  return (
    <>
      {offered && (
        <button type="button" className="stop" onClick={open}>
          Zatrzymaj handel
        </button>
      )}
      {createPortal(
        <dialog ref={dialog} aria-labelledby="kill-title" onCancel={(e) => step === "sending" && e.preventDefault()}>
          {step === "reason" && (
            <Ask reason={reason} setReason={setReason} next={() => setStep("confirm")} dialog={dialog} />
          )}
          {step === "confirm" && (
            <>
              <Title>Na pewno zatrzymać?</Title>
              <p>Od tej chwili system nie otworzy żadnej nowej pozycji, a program handlowy zamknie te, które są otwarte.</p>
              <p>Wznowić handel da się tylko na serwerze, nie w tym panelu.</p>
              <p className="quote">Powód: {reason.trim()}</p>
              <p className="actions">
                <button type="button" onClick={() => setStep("reason")}>
                  Wróć
                </button>
                <button type="button" className="danger" onClick={() => void confirm()}>
                  Tak, zatrzymaj
                </button>
              </p>
            </>
          )}
          {step === "sending" && (
            <>
              <Title>Zatrzymuję…</Title>
              <p>Może to potrwać do pół minuty. Nie zamykaj tej strony.</p>
            </>
          )}
          {typeof step === "object" && <Result of={step} again={() => setStep("confirm")} dialog={dialog} />}
        </dialog>,
        document.body,
      )}
    </>
  );
}

/** Takes the focus of the step before, so that a key held down confirms nothing and a reader hears the news. */
function Title({ children }: { children: ReactNode }) {
  return (
    <h2 id="kill-title" tabIndex={-1} ref={(title) => title?.focus()}>
      {children}
    </h2>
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
      <p className="actions">
        <button type="button" onClick={() => dialog.current?.close()}>
          Anuluj
        </button>
        <button type="button" className="danger" disabled={!ready} onClick={next}>
          Dalej
        </button>
      </p>
    </>
  );
}

const BY_HAND = (
  <p>
    Handel zatrzymasz też ręcznie na serwerze: poleceniem <code>desk kill</code> albo w MetaTraderze, wyłączając przycisk{" "}
    <b>Algo Trading</b>.
  </p>
);

function Result({ of, again, dialog }: Dialog & { of: Outcome; again: () => void }) {
  const stopped = of.kind === "stopped";
  return (
    <>
      <Title>
        <Mark tone={stopped ? "good" : "bad"} />{" "}
        {stopped ? "Handel zatrzymany" : of.kind === "refused" ? "Handel NIE jest zatrzymany" : "Nie wiadomo, czy zadziałało"}
      </Title>
      {stopped && (
        <>
          <p>Nowe pozycje się nie otworzą. Otwarte zamyka program handlowy: sprawdź za chwilę, czy lista jest pusta.</p>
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
      {!stopped && BY_HAND}
      <p className="actions">
        {!stopped && (
          <button type="button" className="danger" onClick={again}>
            Spróbuj jeszcze raz
          </button>
        )}
        <button type="button" onClick={() => dialog.current?.close()}>
          Zamknij
        </button>
      </p>
    </>
  );
}
