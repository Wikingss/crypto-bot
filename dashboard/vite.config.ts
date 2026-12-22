import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

export default defineConfig({
  base: "./",
  plugins: [react()],
  build: {
    // committed to the repository, so that the server never needs node
    outDir: "../src/desk/api/static",
    emptyOutDir: true,
    // the server's Content-Security-Policy forbids data: addresses
    assetsInlineLimit: 0,
    modulePreload: { polyfill: false },
  },
  server: {
    // the API refuses unknown host names, hence `changeOrigin`
    proxy: { "/api": { target: "http://127.0.0.1:8000", changeOrigin: true } },
  },
  test: {
    include: ["src/**/*.test.{ts,tsx}"],
    // neither Warsaw nor New York: a time that is shown must not depend on the zone of the computer
    env: { TZ: "Asia/Tokyo" },
  },
});
