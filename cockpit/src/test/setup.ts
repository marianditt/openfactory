import { afterEach } from "vitest";
import { cleanup } from "@testing-library/react";

// Unmount everything between tests so one render never leaks into the next.
afterEach(() => {
  cleanup();
});
