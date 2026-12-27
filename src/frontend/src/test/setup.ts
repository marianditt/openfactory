import { afterEach } from "vitest";
import { cleanup } from "@testing-library/react";

// Unmount everything between tests so one render never leaks into the next.
afterEach(() => {
  cleanup();
});

// The test browser knows <dialog>, but not how to open one as a window.
HTMLDialogElement.prototype.showModal = function showModal() {
  this.open = true;
};
