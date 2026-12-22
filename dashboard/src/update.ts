/** A page left open outlives an update of the program, and the old panel would misread what the new one says. */

import { useEffect, useRef } from "react";

/** Does the server have another build of the panel by now? The login page of a hotel is no build at all. */
export const replaced = (page: string, script: string): boolean =>
  page.includes('id="root"') && !page.includes(script);

/** An update restarts the server, so the time to look is when it answers again. */
export function useUpdates(answers: boolean): void {
  const before = useRef(answers);
  useEffect(() => {
    if (answers && !before.current) void look();
    before.current = answers;
  }, [answers]);
}

async function look(): Promise<void> {
  const script = document.querySelector("script[src]")!.getAttribute("src")!;
  const page = await fetch("./", { cache: "no-store" }).then(
    (response) => response.text(),
    () => "",
  );
  // whoever is about to stop the trading must not be interrupted; there will be another time
  if (replaced(page, script) && !document.querySelector("dialog[open]")) location.reload();
}
