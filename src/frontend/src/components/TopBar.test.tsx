import { render, screen } from "@testing-library/react";
import { MemoryRouter } from "react-router-dom";
import { describe, expect, it } from "vitest";
import { aConfig } from "../test/data";
import { TopBar } from "./TopBar";

describe("TopBar", () => {
  it("shows the running factory version", () => {
    render(
      <MemoryRouter>
        <TopBar config={aConfig()} />
      </MemoryRouter>,
    );

    expect(screen.getByText("v1.2.14")).toBeTruthy();
  });

  it("hides the version badge when the backend served none", () => {
    render(
      <MemoryRouter>
        <TopBar config={aConfig({ version: "" })} />
      </MemoryRouter>,
    );

    expect(screen.queryByText(/^v\d/)).toBeNull();
  });

  it("leads an unfinished factory to the setup", () => {
    render(
      <MemoryRouter>
        <TopBar config={aConfig({ ready: false })} />
      </MemoryRouter>,
    );

    const link = screen.getByRole("link", { name: /Finish setup/ });
    expect(link.getAttribute("href")).toBe("/setup");
  });
});
