import { expect, test } from "vitest";
import { replaced } from "./update";

const page = (script: string) => `<script type="module" src="${script}"></script><div id="root"></div>`;

test("only another build of the panel replaces the one that is open", () => {
  const mine = "./assets/index-BMILRKQ6.js";
  expect(replaced(page("./assets/index-go7hmhBI.js"), mine)).toBe(true);
  expect(replaced(page(mine), mine)).toBe(false);
  // whatever stands between the phone and the server, or a server without the files of the panel
  for (const other of ["", "<title>Hotel</title>", "<h1>Panel nie jest zbudowany</h1>"])
    expect(replaced(other, mine)).toBe(false);
});
