import { fireEvent, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import SetupPage from "../../pages/SetupPage";
import { aConfig, anAccount, renderApp } from "../../test/data";
import { AccountList } from "./AccountList";
import { ChecksCard } from "./ChecksCard";
import { QualityPicker } from "./QualityPicker";
import { RepositoryForm } from "./RepositoryForm";

const api = vi.hoisted(() => ({
  config: vi.fn(),
  accounts: vi.fn(),
  disconnectAccount: vi.fn(),
  setQuality: vi.fn(),
  connectRepository: vi.fn(),
  disconnectRepository: vi.fn(),
  repoChecks: vi.fn(),
  saveRepoChecks: vi.fn(),
}));
vi.mock("../../lib/api", () => ({ api }));

beforeEach(() => {
  vi.resetAllMocks();
  api.config.mockResolvedValue(aConfig());
  api.accounts.mockResolvedValue([anAccount()]);
});

const NEW = aConfig({
  ready: false,
  account_connected: false,
  repo_connected: false,
  repo_default: null,
  github_configured: false,
});

describe("AccountList", () => {
  it("shows how much of an account is used and what has to wait", async () => {
    const soon = new Date(Date.now() + 60_000).toISOString();
    api.accounts.mockResolvedValue([
      anAccount({
        usage: [{ name: "5-hour limit", used: 0.254, resets_at: soon }],
        limited: [{ model: "large", until: soon }],
      }),
    ]);
    renderApp(<AccountList />);

    expect((await screen.findByRole("progressbar", { name: "5-hour limit" })).getAttribute("aria-valuenow")).toBe("25");
    expect(screen.getByText(/large has reached its limit and works again/)).toBeTruthy();
  });

  it("asks before it disconnects, and shows a refusal", async () => {
    api.disconnectAccount.mockRejectedValue(new Error("a run is still using it"));
    renderApp(<AccountList />);

    fireEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
    expect(api.disconnectAccount).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByRole("button", { name: "Disconnect" })[1]);

    expect(await screen.findByText("a run is still using it")).toBeTruthy();
    expect(api.disconnectAccount).toHaveBeenCalledWith("first");
  });
});

describe("QualityPicker", () => {
  it("changes the level at once", async () => {
    api.setQuality.mockResolvedValue([]);
    renderApp(<QualityPicker />);

    await waitFor(() =>
      expect(screen.getByRole("radio", { name: /Balanced/ }).getAttribute("aria-checked")).toBe("true"),
    );
    fireEvent.click(screen.getByRole("radio", { name: /Best quality/ }));
    await waitFor(() => expect(api.setQuality).toHaveBeenCalledWith("best"));
  });

  it("asks before it replaces models the user chose", async () => {
    api.config.mockResolvedValue(aConfig({ quality: null }));
    api.setQuality.mockRejectedValue(new Error("None of the models answered."));
    renderApp(<QualityPicker />);

    await screen.findByText(/You chose your own models/);
    fireEvent.click(screen.getByRole("radio", { name: /Economical/ }));
    expect(api.setQuality).not.toHaveBeenCalled();
    fireEvent.click(screen.getByRole("button", { name: "Replace" }));

    expect(await screen.findByText("None of the models answered.")).toBeTruthy();
  });
});

describe("RepositoryForm", () => {
  it("names every permission the token needs and connects", async () => {
    api.config.mockResolvedValue(NEW);
    api.connectRepository.mockResolvedValue({});
    renderApp(<RepositoryForm />);

    fireEvent.change(await screen.findByLabelText("GitHub repository"), { target: { value: "acme/widgets" } });
    const button = screen.getByRole("button", { name: "Connect" });
    expect(button.hasAttribute("disabled")).toBe(true);
    for (const permission of ["Contents", "Issues", "Pull requests"]) expect(screen.getByText(permission)).toBeTruthy();
    const link = new URL(screen.getByRole("link").getAttribute("href")!);
    expect(Object.fromEntries(link.searchParams)).toEqual({
      name: "OpenFactory",
      contents: "write",
      issues: "write",
      pull_requests: "write",
      target_name: "acme",
    });

    fireEvent.change(screen.getByLabelText("GitHub access token"), { target: { value: "secret" } });
    fireEvent.click(button);
    await waitFor(() =>
      expect(api.connectRepository).toHaveBeenCalledWith({
        connector: "github",
        repo: "acme/widgets",
        branch: null,
        token: "secret",
      }),
    );
  });

  it("asks before it disconnects", async () => {
    renderApp(<RepositoryForm />);
    fireEvent.click(await screen.findByRole("button", { name: "Disconnect" }));
    expect(api.disconnectRepository).not.toHaveBeenCalled();
    fireEvent.click(screen.getAllByRole("button", { name: "Disconnect" })[1]);
    await waitFor(() => expect(api.disconnectRepository).toHaveBeenCalled());
  });
});

describe("ChecksCard", () => {
  it("saves an edited check and keeps where it came from", async () => {
    const check = { name: "lint", command: "make lint", stage: "precommit", source: "discovered" };
    api.repoChecks.mockResolvedValue({ checks: [check], setup_command: "" });
    api.saveRepoChecks.mockResolvedValue({ checks: [], setup_command: "" });
    renderApp(<ChecksCard repo="acme/widgets" />);

    fireEvent.change(await screen.findByDisplayValue("make lint"), { target: { value: "make check" } });
    fireEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(api.saveRepoChecks).toHaveBeenCalledWith(
        { checks: [{ ...check, command: "make check" }], setup_command: "" },
        "acme/widgets",
      ),
    );
  });
});

describe("SetupPage", () => {
  it("opens one step after the other", async () => {
    api.config.mockResolvedValue(NEW);
    api.accounts.mockResolvedValue([anAccount({ connected: false })]);
    renderApp(<SetupPage />);

    expect(await screen.findByRole("button", { name: "Connect" })).toBeTruthy();
    expect(screen.queryByLabelText("GitHub repository")).toBeNull();
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.queryByRole("link", { name: /Start your first run/ })).toBeNull();
  });

  it("leads to the first run when everything is connected", async () => {
    renderApp(<SetupPage />);
    expect((await screen.findByRole("link", { name: /Start your first run/ })).getAttribute("href")).toBe("/");
    expect(screen.getAllByLabelText("Done")).toHaveLength(3);
  });
});
