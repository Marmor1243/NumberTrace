// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Accounts from "../pages/Accounts";
import Migration from "../pages/Migration";
import { account, installFakeBackend, type Backend } from "../test/fakeBackend";

let be: Backend;
const google = account({ id: 1, service_name: "Google", domain: "google.com", importance: "critical" });
const sparkasse = account({ id: 2, service_name: "Sparkasse", domain: "sparkasse.de", importance: "critical" });
const mystery = account({ id: 3, service_name: "Mystery", domain: "mystery.example", importance: "medium", importance_source: "rule" });
const marked = account({ id: 6, service_name: "Marked", domain: "marked.example", importance: "critical", importance_override: "critical", importance_source: "user", automatic_importance: "medium" });
const unmarked = account({ id: 7, service_name: "Unmarked", domain: "unmarked.example", importance: "low", importance_override: "low", importance_source: "user", automatic_importance: "high" });
const paypalDe = account({ id: 4, service_name: "PayPal", domain: "paypal.de", group_members: [{ id: 5, domain: "paypal.com", migration_status: "not_reviewed" }] });
const paypalCom = account({ id: 5, service_name: "PayPal", domain: "paypal.com", in_queue: false, grouped_under: 4, group_members: [{ id: 4, domain: "paypal.de", migration_status: "not_reviewed" }] });

function client() { return new QueryClient({ defaultOptions: { queries: { retry: false } } }); }
function wizard(entry = "/migration?account=3") {
  return render(<QueryClientProvider client={client()}><MemoryRouter initialEntries={[entry]}><Migration /></MemoryRouter></QueryClientProvider>);
}
function accountsPage(entry = "/accounts") {
  return render(<QueryClientProvider client={client()}><MemoryRouter initialEntries={[entry]}><Accounts /></MemoryRouter></QueryClientProvider>);
}
const patches = () => be.calls.filter((c) => c.method === "PATCH");
const popover = () => screen.getByTestId("priority-popover");
const slider = () => screen.getByTestId("priority-slider") as HTMLInputElement;
const setSlider = (i: number) => fireEvent.change(slider(), { target: { value: String(i) } });
const open = async (user: ReturnType<typeof userEvent.setup>) => { await user.click(screen.getByRole("button", { name: "Change priority" })); return popover(); };

beforeEach(() => { sessionStorage.clear(); be = installFakeBackend([google, sparkasse, mystery, marked, unmarked, paypalDe, paypalCom]); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("the editor in the Migration wizard", () => {
  it("replaces the two buttons with one 'Change priority' control and labels the priority as automatic", async () => {
    wizard();
    await screen.findByRole("heading", { name: "Mystery" });
    expect(screen.queryByRole("button", { name: /mark (un)?important/i })).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Change priority" })).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByText(/Automatic · rule-based/)).toBeInTheDocument();
  });

  it("opens a labelled dialog with a four-position slider showing the automatic level", async () => {
    const user = userEvent.setup();
    wizard();
    await screen.findByRole("heading", { name: "Mystery" });
    const dialog = await open(user);
    expect(screen.getByRole("button", { name: "Change priority" })).toHaveAttribute("aria-expanded", "true");
    expect(dialog).toHaveAttribute("role", "dialog");
    expect(dialog).toHaveAttribute("aria-label", "Change priority for Mystery");
    expect(slider()).toHaveAttribute("min", "0");
    expect(slider()).toHaveAttribute("max", "3");
    expect(slider()).toHaveAttribute("step", "1"); // snaps to exactly four positions
    expect(slider()).toHaveValue("1"); // medium
    expect(slider()).toHaveAttribute("aria-valuetext", "Medium priority, automatic");
    expect(slider()).toHaveFocus(); // keyboard users land on the control
    for (const l of ["Low", "Medium", "High", "Critical"]) expect(within(dialog).getByRole("button", { name: l, hidden: true })).toBeInTheDocument();
    expect(screen.getByTestId("priority-mode")).toHaveTextContent("Automatic");
    expect(screen.getByTestId("priority-meaning")).toHaveTextContent(/worth updating/i);
    expect(within(dialog).getByRole("button", { name: "Save priority" })).toBeDisabled(); // nothing changed yet
  });

  for (const [index, level, label] of [[0, "low", "Low"], [1, "medium", "Medium"], [2, "high", "High"], [3, "critical", "Critical"]] as const) {
    it(`selects ${label}, announces it, and saves exactly that value only after Save`, async () => {
      const user = userEvent.setup();
      // start from the opposite end so every level is a real change
      be.accounts[2].importance_override = index === 1 ? "low" : null;
      wizard();
      await screen.findByRole("heading", { name: "Mystery" });
      await open(user);
      setSlider(index);
      expect(slider()).toHaveAttribute("aria-valuetext", `${label} priority, set by you`);
      expect(screen.getByTestId("priority-mode")).toHaveTextContent("Set by you");
      expect(patches()).toHaveLength(0); // a draft is not persisted
      await user.click(screen.getByRole("button", { name: "Save priority" }));
      await waitFor(() => expect(screen.queryByTestId("priority-popover")).not.toBeInTheDocument());
      expect(patches()).toHaveLength(1);
      expect(patches()[0].body).toEqual({ importance: level, apply_to_group: false });
      expect(be.accounts[2].importance_override).toBe(level);
      expect(screen.getByTestId("priority-saved")).toHaveTextContent("Priority saved");
      await waitFor(() => expect(screen.getAllByText(`${label} priority`).length).toBeGreaterThan(0));
      expect(screen.getByText(/Set by you \(manual\)/)).toBeInTheDocument(); // clearly a user decision now
    });
  }

  it("Cancel, Escape and a click outside all discard the draft and change nothing", async () => {
    const user = userEvent.setup();
    wizard();
    await screen.findByRole("heading", { name: "Mystery" });
    for (const how of ["cancel", "escape", "outside"] as const) {
      await open(user);
      setSlider(3);
      if (how === "cancel") await user.click(screen.getByRole("button", { name: "Cancel" }));
      else if (how === "escape") await user.keyboard("{Escape}");
      else await user.click(document.body);
      expect(screen.queryByTestId("priority-popover")).not.toBeInTheDocument();
    }
    expect(patches()).toHaveLength(0);
    expect(be.accounts[2].importance_override).toBeNull();
    await open(user);
    expect(slider()).toHaveValue("1"); // the old draft is gone: it shows the real current priority again
    expect(screen.queryByTestId("priority-saved")).not.toBeInTheDocument();
  });

  it("Escape returns focus to the button that opened the editor", async () => {
    const user = userEvent.setup();
    wizard();
    await screen.findByRole("heading", { name: "Mystery" });
    await open(user);
    await user.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "Change priority" })).toHaveFocus();
  });

  it("'Reset to automatic' shows the automatic level in the draft and only removes the override when saved", async () => {
    const user = userEvent.setup();
    wizard("/migration?account=6");
    await screen.findByRole("heading", { name: "Marked" });
    await open(user);
    expect(screen.getByTestId("priority-mode")).toHaveTextContent("Set by you");
    expect(slider()).toHaveValue("3"); // existing "Mark important" = critical
    await user.click(screen.getByRole("button", { name: /reset to automatic/i }));
    expect(slider()).toHaveValue("1"); // what the rules say (medium)
    expect(screen.getByTestId("priority-mode")).toHaveTextContent("Automatic");
    expect(screen.getByTestId("priority-explainer")).toHaveTextContent("Automatic:");
    expect(patches()).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Save priority" }));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0].body).toEqual({ importance: "auto", apply_to_group: false });
    expect(be.accounts.find((a) => a.id === 6)!.importance_override).toBeNull();
    expect(be.accounts.find((a) => a.id === 6)!.importance).toBe("medium");
  });

  it("existing 'important' (Critical) and 'unimportant' (Low) decisions show as set by you at their level", async () => {
    const user = userEvent.setup();
    wizard("/migration?account=6");
    await screen.findByRole("heading", { name: "Marked" });
    await open(user);
    expect(slider()).toHaveAttribute("aria-valuetext", "Critical priority, set by you");
    expect(screen.getByTestId("priority-explainer")).toHaveTextContent(/never change it/i);
    cleanup();
    wizard("/migration?account=7");
    await screen.findByRole("heading", { name: "Unmarked" });
    await open(user);
    expect(slider()).toHaveAttribute("aria-valuetext", "Low priority, set by you");
  });

  it("does not show a saved state before the backend confirms, and prevents duplicate requests", async () => {
    const user = userEvent.setup();
    wizard();
    await screen.findByRole("heading", { name: "Mystery" });
    await open(user);
    setSlider(2);
    be.hold = true;
    const save = screen.getByRole("button", { name: "Save priority" });
    await user.click(save);
    await user.click(save); // second click while pending
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(screen.queryByTestId("priority-saved")).not.toBeInTheDocument(); // not confirmed yet
    expect(screen.getByTestId("priority-popover")).toBeInTheDocument();
    expect(save).toBeDisabled();
    await user.keyboard("{Escape}"); // cannot be dismissed mid-request
    expect(screen.getByTestId("priority-popover")).toBeInTheDocument();
    be.release();
    await waitFor(() => expect(screen.getByTestId("priority-saved")).toBeInTheDocument());
    expect(patches()).toHaveLength(1);
  });

  it("a failed save keeps the editor open with an error and leaves the priority unchanged", async () => {
    const user = userEvent.setup();
    be.failPatch = 500;
    wizard();
    await screen.findByRole("heading", { name: "Mystery" });
    await open(user);
    setSlider(3);
    await user.click(screen.getByRole("button", { name: "Save priority" }));
    expect(await screen.findByTestId("priority-error")).toHaveTextContent(/Your priority was not changed/);
    expect(screen.queryByTestId("priority-saved")).not.toBeInTheDocument();
    expect(be.accounts[2].importance_override).toBeNull();
    expect(slider()).toHaveValue("3"); // the draft is kept so the user can retry
    be.failPatch = null;
    await user.click(screen.getByRole("button", { name: "Save priority" }));
    await waitFor(() => expect(be.accounts[2].importance_override).toBe("critical"));
  });
});

describe("reordering keeps the wizard where it is", () => {
  it("moves the account in the queue but keeps it selected, with its status and the other accounts untouched", async () => {
    const user = userEvent.setup();
    be.accounts[2].migration_status = "needs_update";
    wizard("/migration?account=3");
    await screen.findByRole("heading", { name: "Mystery" });
    const names = () => screen.getAllByTestId(/^queue-/).map((b) => b.getAttribute("data-testid"));
    expect(names().indexOf("queue-Mystery")).toBeGreaterThan(names().indexOf("queue-Google"));
    await open(user);
    setSlider(3);
    await user.click(screen.getByRole("button", { name: "Save priority" }));
    await waitFor(() => expect(be.accounts[2].importance).toBe("critical"));
    await screen.findByTestId("priority-saved");
    expect(screen.getByRole("heading", { name: "Mystery" })).toBeInTheDocument(); // still the selected account
    expect(screen.getByTestId("queue-Mystery")).toHaveAttribute("aria-current", "true");
    expect(be.accounts[2].migration_status).toBe("needs_update"); // progress untouched
    expect(patches()).toHaveLength(1);
    expect(be.accounts.filter((a) => a.id !== 3).every((a) => a.importance_override === (a.id === 6 ? "critical" : a.id === 7 ? "low" : null))).toBe(true);
  });
});

describe("the same editor on the Accounts page", () => {
  const expand = async (user: ReturnType<typeof userEvent.setup>, name: string) => user.click(screen.getByRole("button", { name: `Show details for ${name}` }));

  it("saves a manual priority and the priority badge, sort and filter follow it", async () => {
    const user = userEvent.setup();
    accountsPage();
    await screen.findByText("Mystery");
    await expand(user, "Mystery");
    await open(user);
    setSlider(0);
    await user.click(screen.getByRole("button", { name: "Save priority" }));
    await waitFor(() => expect(be.accounts[2].importance).toBe("low"));
    await user.selectOptions(screen.getByLabelText("Priority filter"), "low");
    const rows = screen.getAllByTestId("account-row");
    expect(rows.map((r) => r.getAttribute("data-account-id"))).toContain("3");
    expect(rows.every((r) => /Low priority/.test(r.textContent ?? ""))).toBe(true);
  });

  it("opens only one popover per account and is absent from collapsed rows", async () => {
    const user = userEvent.setup();
    accountsPage();
    await screen.findByText("Mystery");
    expect(screen.queryByRole("button", { name: "Change priority" })).not.toBeInTheDocument();
    await expand(user, "Mystery");
    expect(screen.getAllByRole("button", { name: "Change priority" })).toHaveLength(1);
  });
});

describe("vendors with several rows (PayPal)", () => {
  it("offers to apply the priority to the vendor's other row, on by default, and sends that choice", async () => {
    const user = userEvent.setup();
    wizard("/migration?account=4");
    await screen.findByRole("heading", { name: "PayPal" });
    await open(user);
    const box = within(popover()).getByRole("checkbox");
    expect(box).toBeChecked();
    expect(popover()).toHaveTextContent("paypal.com");
    expect(popover()).toHaveTextContent(/never overwritten/i);
    setSlider(1);
    await user.click(screen.getByRole("button", { name: "Save priority" }));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0].body).toEqual({ importance: "medium", apply_to_group: true });
    expect(be.accounts.find((a) => a.id === 5)!.importance_override).toBe("medium");
    expect(be.accounts.find((a) => a.id === 3)!.importance_override).toBeNull(); // nothing unrelated changed
  });

  it("only this row changes when the box is unticked", async () => {
    const user = userEvent.setup();
    wizard("/migration?account=4");
    await screen.findByRole("heading", { name: "PayPal" });
    await open(user);
    await user.click(within(popover()).getByRole("checkbox"));
    setSlider(1);
    await user.click(screen.getByRole("button", { name: "Save priority" }));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0].body).toEqual({ importance: "medium", apply_to_group: false });
    expect(be.accounts.find((a) => a.id === 5)!.importance_override).toBeNull();
  });

  it("says which sibling keeps its own different priority instead of overwriting it", async () => {
    const user = userEvent.setup();
    be.accounts.find((a) => a.id === 5)!.importance_override = "high";
    wizard("/migration?account=4");
    await screen.findByRole("heading", { name: "PayPal" });
    await open(user);
    setSlider(0);
    await user.click(screen.getByRole("button", { name: "Save priority" }));
    expect(await screen.findByTestId("priority-saved")).toHaveTextContent("paypal.com keeps its own priority (High)");
    expect(be.accounts.find((a) => a.id === 5)!.importance_override).toBe("high");
  });

  it("a normal account has no vendor option", async () => {
    const user = userEvent.setup();
    wizard();
    await screen.findByRole("heading", { name: "Mystery" });
    await open(user);
    expect(within(popover()).queryByRole("checkbox")).not.toBeInTheDocument();
  });
});
