import { defineConfig } from "vitest/config";

// The UI test toolchain (vitest + jsdom + Testing Library) transforms JSX
// through esbuild; the dev-server react plugin is deliberately not loaded
// here, so tests never touch the browser-dev preamble it injects.
export default defineConfig({
  test: {
    environment: "jsdom",
    setupFiles: ["src/test/setup.ts"],
  },
});
