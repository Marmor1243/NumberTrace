// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { account, installFakeBackend, type Backend } from "../test/fakeBackend";
import Migration from "./Migration";

let be: Backend;
const google = account({ id: 1, service_name: "Google", domain: "google.com" });
const sparkasse = account({ id: 2, service_name: "Sparkasse", domain: "sparkasse.de" });
const whatsapp = account({ id: 3, service_name: "WhatsApp", domain: "whatsapp.com", importance: "high" });
const paypalDe = account({ id: 4, service_name: "PayPal", domain: "paypal.de", group_members: [{ id: 5, domain: "paypal.com", migration_status: "not_reviewed" }] });
const paypalCom = account({ id: 5, service_name: "PayPal", domain: "paypal.com", in_queue: false, grouped_under: 4, group_members: [{ id: 4, domain: "paypal.de", migration_status: "not_reviewed" }] });

/** A fresh page load = a fresh React Query cache talking to the same backend. */
function page(entry = "/migration?account=1") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}><Migration /></MemoryRouter>
    </QueryClientProvider>,
  );
}
const radio = (name: RegExp) => screen.getByRole("radio", { name });
const counter = (label: string) => Number(screen.getByTestId(`counter-${label}`).textContent);
const patches = () => be.calls.filter((c) => c.method === "PATCH");

beforeEach(() => { sessionStorage.clear(); be = installFakeBackend([google, sparkasse, whatsapp, paypalDe, paypalCom]); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("Step 2: the three answers", () => {
  it("'My old number is set here' saves Needs phone number update, shows a selected state and a confirmation, and does not mark it updated", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    expect(radio(/old number is set here/i)).toHaveAttribute("aria-checked", "false");
    await user.click(radio(/old number is set here/i));

    await waitFor(() => expect(radio(/old number is set here/i)).toHaveAttribute("aria-checked", "true")); // visible selected state
    expect(patches()).toHaveLength(1);
    expect(patches()[0].body).toEqual({ migration_status: "needs_update", apply_to_group: false }); // the API request
    expect(be.accounts[0].migration_status).toBe("needs_update"); // persisted by the backend
    expect(screen.getByTestId("status-badge")).toHaveTextContent("Needs phone number update");
    expect(screen.getByTestId("decision")).toHaveTextContent("Saved: your old number is set here");
    expect(screen.getByTestId("decision")).toHaveTextContent("It is not marked updated");
    expect(screen.getByTestId("step-3")).toHaveAttribute("data-state", "current"); // the next relevant step is highlighted
    expect(screen.getByTestId("step-2")).toHaveAttribute("data-state", "done");
    expect(counter("Updated")).toBe(0);
    expect(counter("To do")).toBe(4); // still to do: it is not finished
    expect(screen.getByRole("button", { name: "Mark as updated" })).toBeDisabled();
  });

  it("'Old number is not linked' saves it, moves the account to Done, shows the next account and updates progress; Undo restores it", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    expect(screen.getByRole("tab", { name: "To do (4)" })).toBeInTheDocument();
    await user.click(radio(/not linked/i));

    await screen.findByRole("heading", { name: "Sparkasse" }); // advanced only after the save succeeded
    expect(screen.getByRole("tab", { name: "Done (1)" })).toBeInTheDocument();
    expect(screen.getByRole("tab", { name: "To do (3)" })).toBeInTheDocument();
    expect(patches()[0].body).toMatchObject({ migration_status: "not_linked" });
    expect(be.accounts[0].migration_status).toBe("not_linked");
    expect(screen.getByTestId("quick-toast")).toHaveTextContent("Google marked as not linked");
    expect(counter("To do")).toBe(3);
    expect(counter("Updated")).toBe(0); // reviewed and finished, but not "updated"

    await user.click(within(screen.getByTestId("quick-toast")).getByRole("button", { name: /undo/i }));
    await screen.findByRole("heading", { name: "Google" });
    await waitFor(() => expect(screen.getByRole("tab", { name: "To do (4)" })).toBeInTheDocument());
    expect(be.accounts[0].migration_status).toBe("not_reviewed");
    expect(radio(/not linked/i)).toHaveAttribute("aria-checked", "false");
    expect(screen.queryByTestId("quick-undo")).not.toBeInTheDocument(); // nothing left to undo
    expect(screen.getByTestId("quick-toast")).toHaveTextContent('Google is back to "Not reviewed"');
  });

  it("'I can't check' saves Unable to verify, keeps the account in the queue and does not count it as migrated", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    await user.click(radio(/can't check/i));
    await waitFor(() => expect(radio(/can't check/i)).toHaveAttribute("aria-checked", "true"));
    expect(patches()[0].body).toMatchObject({ migration_status: "unable_to_verify" });
    expect(screen.getByTestId("status-badge")).toHaveTextContent("Unable to verify");
    expect(screen.getByTestId("decision")).toHaveTextContent("stays in your queue");
    expect(screen.getByRole("tab", { name: "To do (4)" })).toBeInTheDocument();
    expect(counter("Updated")).toBe(0);
    expect(screen.getByTestId("queue-Google")).toBeInTheDocument(); // still reachable for later
  });

  it("an answer can be corrected by choosing another one", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    await user.click(radio(/old number is set here/i));
    await waitFor(() => expect(radio(/set here/i)).toHaveAttribute("aria-checked", "true"));
    await user.click(radio(/not linked/i));
    await waitFor(() => expect(radio(/not linked/i)).toHaveAttribute("aria-checked", "true"));
    expect(radio(/set here/i)).toHaveAttribute("aria-checked", "false");
    expect(be.accounts[0].migration_status).toBe("not_linked");
  });
});

describe("failures, loading and duplicate submissions", () => {
  it("a rejected save shows an actionable error next to the buttons, rolls the choice back, and 'Try again' works", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    be.failPatch = 500;
    await user.click(radio(/set here/i));
    const alert = await screen.findByTestId("save-error");
    expect(alert).toHaveTextContent("Your choice was not saved");
    expect(radio(/set here/i)).toHaveAttribute("aria-checked", "false"); // optimistic update rolled back
    expect(screen.getByTestId("status-badge")).toHaveTextContent("Not reviewed");
    expect(be.accounts[0].migration_status).toBe("not_reviewed");

    be.failPatch = null;
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    await waitFor(() => expect(radio(/set here/i)).toHaveAttribute("aria-checked", "true"));
    expect(screen.queryByTestId("save-error")).not.toBeInTheDocument();
    expect(be.accounts[0].migration_status).toBe("needs_update");
  });

  it("a blocked/unreachable backend (what a CORS rejection looks like in a browser) is explained, not silent", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    be.offline = true;
    await user.click(radio(/not linked/i));
    expect(await screen.findByTestId("quick-error")).toHaveTextContent(/backend could not be reached.*browser blocked/i);
    expect(screen.getByRole("tab", { name: "To do (4)" })).toBeInTheDocument(); // nothing moved
    expect(screen.getByRole("heading", { name: "Google" })).toBeInTheDocument(); // and nothing was skipped
  });

  it("shows a saving state, disables every answer while saving, and sends one request even if clicked twice", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    be.hold = true;
    await user.click(radio(/not linked/i));
    await waitFor(() => expect(screen.getByText("Saving…")).toBeInTheDocument());
    for (const r of screen.getAllByRole("radio")) expect(r).toBeDisabled();
    await user.click(radio(/set here/i)); // a second click while pending is ignored
    await user.click(radio(/not linked/i));
    be.release();
    await waitFor(() => expect(screen.queryByText("Saving…")).not.toBeInTheDocument());
    expect(patches()).toHaveLength(1);
    expect(be.accounts[0].migration_status).toBe("not_linked");
  });

  it("refetches the accounts after a successful save (query invalidation)", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    const before = be.getCount();
    await user.click(radio(/set here/i));
    await waitFor(() => expect(be.getCount()).toBeGreaterThan(before));
  });
});

describe("persistence, refresh and independent accounts", () => {
  it("survives a browser refresh: a fresh page shows the saved decision", async () => {
    const user = userEvent.setup();
    const first = page();
    await screen.findByRole("heading", { name: "Google" });
    await user.click(radio(/old number is set here/i));
    await waitFor(() => expect(patches()).toHaveLength(1));
    first.unmount(); // refresh: all client state is gone
    page();
    await screen.findByRole("heading", { name: "Google" });
    expect(radio(/set here/i)).toHaveAttribute("aria-checked", "true");
    expect(screen.getByTestId("decision")).toHaveTextContent("Saved: your old number is set here");
    expect(screen.getByTestId("status-badge")).toHaveTextContent("Needs phone number update");
  });

  it("keeps each account's progress separate when switching between accounts", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    await user.click(radio(/set here/i));
    await waitFor(() => expect(radio(/set here/i)).toHaveAttribute("aria-checked", "true"));

    await user.click(screen.getByTestId("queue-Sparkasse"));
    await screen.findByRole("heading", { name: "Sparkasse" });
    expect(screen.queryByTestId("decision")).not.toBeInTheDocument(); // nothing leaks from Google
    expect(radio(/set here/i)).toHaveAttribute("aria-checked", "false");
    await user.click(radio(/not linked/i));
    await waitFor(() => expect(radio(/not linked/i)).toHaveAttribute("aria-checked", "true"));

    await user.click(screen.getByTestId("queue-Google"));
    await screen.findByRole("heading", { name: "Google" });
    expect(radio(/set here/i)).toHaveAttribute("aria-checked", "true"); // still saved
    expect(radio(/not linked/i)).toHaveAttribute("aria-checked", "false");
    expect(be.accounts.map((a) => a.migration_status).slice(0, 2)).toEqual(["needs_update", "not_linked"]);
  });

  it("Done lists finished accounts; unfinished ones stay in To do", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    await user.click(radio(/not linked/i));
    await waitFor(() => expect(screen.getByRole("tab", { name: "Done (1)" })).toBeInTheDocument());
    await user.click(screen.getByRole("tab", { name: "Done (1)" }));
    expect(screen.getByTestId("queue-Google")).toBeInTheDocument();
    expect(screen.queryByTestId("queue-Sparkasse")).not.toBeInTheDocument();
  });
});

describe("full workflow: Mark as updated needs your explicit confirmation", () => {
  it("is disabled until the confirmation is ticked, then records 'updated', counts it, and can be undone", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    await user.click(radio(/set here/i));
    await waitFor(() => expect(screen.getByTestId("step-3")).toHaveAttribute("data-state", "current"));
    const mark = screen.getByRole("button", { name: "Mark as updated" });
    expect(mark).toBeDisabled();
    expect(screen.getByText(/never marks an account as updated by itself/i)).toBeInTheDocument();

    await user.click(screen.getByRole("checkbox", { name: /confirmed it works/i }));
    expect(screen.getByTestId("step-5")).toHaveAttribute("data-state", "current");
    expect(mark).toBeEnabled();
    await user.click(mark);
    await waitFor(() => expect(screen.getByTestId("status-badge")).toHaveTextContent("Successfully updated"));
    expect(be.accounts[0].migration_status).toBe("updated");
    expect(counter("Updated")).toBe(1);
    expect(screen.getByTestId("decision")).toHaveTextContent("NumberTrace did not check this on the service");

    await user.click(within(screen.getByTestId("decision")).getByRole("button", { name: /undo/i }));
    await waitFor(() => expect(be.accounts[0].migration_status).toBe("needs_update"));
    expect(counter("Updated")).toBe(0);
  });

  it("the 'new number works' tick belongs to one account only", async () => {
    const user = userEvent.setup();
    page();
    await screen.findByRole("heading", { name: "Google" });
    await user.click(screen.getByRole("checkbox", { name: /confirmed it works/i }));
    await user.click(screen.getByTestId("queue-Sparkasse"));
    await screen.findByRole("heading", { name: "Sparkasse" });
    expect(screen.getByRole("checkbox", { name: /confirmed it works/i })).not.toBeChecked();
    expect(screen.getByRole("button", { name: "Mark as updated" })).toBeDisabled();
    await user.click(screen.getByTestId("queue-Google"));
    await screen.findByRole("heading", { name: "Google" });
    expect(screen.getByRole("checkbox", { name: /confirmed it works/i })).toBeChecked();
  });
});

describe("duplicate vendor rows", () => {
  it("shows one queue entry for PayPal, names both addresses, and applies the decision to the untouched sibling", async () => {
    const user = userEvent.setup();
    page("/migration?account=4");
    await screen.findByRole("heading", { name: "PayPal" });
    expect(screen.getAllByTestId("queue-PayPal")).toHaveLength(1);
    expect(screen.getByTestId("queue-PayPal")).toHaveTextContent("paypal.de + paypal.com");
    expect(screen.getByTestId("group-note")).toHaveTextContent("paypal.com");
    await user.click(radio(/set here/i));
    await waitFor(() => expect(patches()).toHaveLength(1));
    expect(patches()[0].body).toMatchObject({ migration_status: "needs_update", apply_to_group: true });
    expect(be.accounts.find((a) => a.id === 5)!.migration_status).toBe("needs_update");
    expect(counter("To do")).toBe(4); // PayPal counted once
  });
});
