import { fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { anAccount, renderApp } from "../test/data";
import { ModelList } from "./ModelList";

const api = vi.hoisted(() => ({ accounts: vi.fn(), accountModels: vi.fn(), setAgentModels: vi.fn() }));
vi.mock("../lib/api", () => ({ api }));

const LARGE = { account: "first", model: "large" };
const SMALL = { account: "second", model: "small" };
const AGENT = { name: "tester", description: "Tests.", skill: "", models: [LARGE, SMALL] };

beforeEach(() => {
  vi.resetAllMocks();
  api.accounts.mockResolvedValue([
    anAccount(),
    anAccount({ name: "second", label: "Second AI", connected: false }),
  ]);
  api.accountModels.mockResolvedValue([
    { id: "large", note: "" },
    { id: "free", note: "The provider may keep your code." },
  ]);
});

describe("ModelList", () => {
  it("changes the order and saves it", async () => {
    api.setAgentModels.mockResolvedValue(AGENT);
    renderApp(<ModelList agent={AGENT} />);

    expect(await screen.findByText("Not connected")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Move small up" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(api.setAgentModels).toHaveBeenCalledWith("tester", [SMALL, LARGE]));
  });

  it("offers only models that are not in the list, with their warning", async () => {
    renderApp(<ModelList agent={AGENT} />);
    await screen.findByRole("option", { name: "free" });
    expect(screen.queryByRole("option", { name: "large" })).toBeNull();

    fireEvent.change(screen.getByLabelText("Model"), { target: { value: "free" } });
    expect(screen.getByText("The provider may keep your code.")).toBeTruthy();
    fireEvent.click(screen.getByRole("button", { name: "Add" }));
    expect(screen.getAllByRole("listitem")).toHaveLength(3);
  });

  it("keeps the draft when a model does not answer", async () => {
    api.setAgentModels.mockRejectedValue(new Error("large did not answer"));
    renderApp(<ModelList agent={AGENT} />);

    fireEvent.click(await screen.findByRole("button", { name: "Remove small" }));
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    expect(await screen.findByText("large did not answer")).toBeTruthy();
    expect(screen.getAllByRole("listitem")).toHaveLength(1);

    fireEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(screen.getAllByRole("listitem")).toHaveLength(2);
    expect(screen.queryByText("large did not answer")).toBeNull();
  });

  it("does not save an empty list", async () => {
    renderApp(<ModelList agent={{ ...AGENT, models: [LARGE] }} />);
    fireEvent.click(await screen.findByRole("button", { name: "Remove large" }));
    expect(screen.getByRole("button", { name: "Save" }).hasAttribute("disabled")).toBe(true);
  });
});
