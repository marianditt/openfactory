import { defineConfig } from "vitest/config";

// The UI test toolchain (vitest + jsdom + Testing Library) transforms JSX
// through esbuild; the dev-server react plugin is deliberately not loaded
// here, so tests never touch the browser-dev preamble it injects.
export default defineConfig({
  test: {
    environment: "jsdom",
    // Mirrors the root manifest's declared test glob for this app
    // (`src/frontend/src/**/*.test.{ts,tsx}` in openfactory.yaml,
    // project-root-relative here): exactly the files the factory counts
    // as this app's tests are the ones vitest runs.
    include: ["src/**/*.test.{ts,tsx}"],
    setupFiles: ["src/test/setup.ts"],
  },
});
