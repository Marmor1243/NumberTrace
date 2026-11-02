// @vitest-environment jsdom
// v0.4.6: faster review (quick "Not linked", automatic advance, shortcuts, undo, progress). Synthetic data only.
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { act, cleanup, fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { account, installFakeBackend, type Backend } from "../test/fakeBackend";
import type { Account } from "../lib/types";
import Migration from "./Migration";

let be: Backend;
const mk = (n: number, over: Partial<Account> = {}) => account({ id: n, service_name: `Svc${String(n).padStart(2, "0")}`, ...over });
const twelve = Array.from({ length: 12 }, (_, i) => mk(i + 1));

function page(entry = "/migration?account=1") {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}><Migration /></MemoryRouter>
    </QueryClientProvider>,
  );
}
const heading = (name: string) => screen.findByRole("heading", { name });
const quickBtn = (name: string) => screen.getByTestId(`quick-${name}`);
const patches = () => be.calls.filter((c) => c.method === "PATCH");
const status = (id: number) => be.accounts.find((a) => a.id === id)!.migration_status;
const num = (id: string) => Number(screen.getByTestId(id).textContent);
const key = (k: string, opts: KeyboardEventInit = {}) => fireEvent.keyDown(window, { key: k, ...opts });

beforeEach(() => { sessionStorage.clear(); be = installFakeBackend(twelve); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("one-click quick action in the list", () => {
  it("marks exactly that account as not linked without opening it, and moves on only after the save", async () => {
    const user = userEvent.setup();
    page("/migration?account=3");
    await heading("Svc03");
    await user.click(quickBtn("Svc05")); // a row that is NOT the selected one
    await heading("Svc06"); // next pending after Svc05
    expect(patches()).toHaveLength(1);
    expect(patches()[0].body).toEqual({ migration_status: "not_linked", apply_to_group: false });
    expect(status(5)).toBe("not_linked");
    expect(status(3)).toBe("not_reviewed"); // the previously selected account is untouched
    expect(screen.getByTestId("quick-toast")).toHaveTextContent("Svc05 marked as not linked");
    expect(screen.queryByTestId("quick-Svc05")).not.toBeInTheDocument(); // left the To do list
  });

  it("does not advance when saving fails: the account stays, nothing is skipped, retry works", async () => {
    const user = userEvent.setup();
    page();
    await heading("Svc01");
    be.failPatch = 500;
    await user.click(quickBtn("Svc01"));
    const alert = await screen.findByTestId("quick-error");
    expect(alert).toHaveTextContent("Svc01 was not saved");
    expect(screen.getByRole("heading", { name: "Svc01" })).toBeInTheDocument();
    expect(status(1)).toBe("not_reviewed");
    expect(num("progress-done")).toBe(0);
    be.failPatch = null;
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    await heading("Svc02");
    expect(status(1)).toBe("not_linked");
  });

  it("the wizard's own 'Old number is not linked' also advances; 'set here' and 'can't check' stay on the account", async () => {
    const user = userEvent.setup();
    page();
    await heading("Svc01");
    await user.click(screen.getByRole("radio", { name: /set here/i }));
    await waitFor(() => expect(status(1)).toBe("needs_update"));
    expect(screen.getByRole("heading", { name: "Svc01" })).toBeInTheDocument(); // goes on to the next wizard step instead
    expect(screen.getByTestId("step-3")).toHaveAttribute("data-state", "current");
    expect(screen.getByRole("button", { name: "Mark as updated" })).toBeDisabled(); // confirmation still required
    await user.click(screen.getByRole("radio", { name: /can't check/i }));
    await waitFor(() => expect(status(1)).toBe("unable_to_verify"));
    expect(screen.getByRole("heading", { name: "Svc01" })).toBeInTheDocument();
    expect(num("progress-done")).toBe(0);
    await user.click(screen.getByRole("radio", { name: /not linked/i }));
    await heading("Svc02");
    expect(status(1)).toBe("not_linked");
  });

  it("processes 10 consecutive pending accounts with no manual selection", async () => {
    const user = userEvent.setup();
    page();
    for (let n = 1; n <= 10; n++) {
      await heading(`Svc${String(n).padStart(2, "0")}`);
      await user.click(screen.getByRole("radio", { name: /not linked/i }));
      await heading(`Svc${String(n + 1).padStart(2, "0")}`);
    }
    expect(be.accounts.filter((a) => a.migration_status === "not_linked")).toHaveLength(10);
    expect(num("progress-done")).toBe(10);
    expect(num("progress-pending")).toBe(2);
    expect(patches()).toHaveLength(10);
  });

  it("ignores duplicate clicks while a save is running", async () => {
    const user = userEvent.setup();
    page();
    await heading("Svc01");
    be.hold = true;
    await user.click(quickBtn("Svc01"));
    await user.click(quickBtn("Svc02")); // disabled while saving
    key("n"); key("n");
    be.release();
    await heading("Svc02");
    expect(patches()).toHaveLength(1);
    expect(status(2)).toBe("not_reviewed");
  });
});

describe("selection rules", () => {
  it("after the last pending account the preceding one is selected, then a completion state", async () => {
    const user = userEvent.setup();
    be = installFakeBackend([mk(1), mk(2)]);
    page("/migration?account=2");
    await heading("Svc02");
    await user.click(quickBtn("Svc02"));
    await heading("Svc01"); // no later account: the preceding pending one
    await user.click(quickBtn("Svc01"));
    expect(await screen.findByTestId("all-done")).toHaveTextContent("All accounts reviewed");
    expect(screen.queryByRole("heading", { name: "Svc01" })).not.toBeInTheDocument(); // no obsolete detail panel
    expect(num("progress-pending")).toBe(0);
    // Undo works from the completion state and brings the account back
    await user.click(screen.getByTestId("quick-undo"));
    await heading("Svc01");
    expect(status(1)).toBe("not_reviewed");
    expect(status(2)).toBe("not_linked"); // only the last action was undone
  });

  it("respects priority order and keeps low priority accounts counted but hidden", async () => {
    const user = userEvent.setup();
    be = installFakeBackend([mk(1, { importance: "low" }), mk(2, { importance: "critical" }), mk(3, { importance: "high" })]);
    page("/migration?account=2");
    await heading("Svc02");
    expect(screen.queryByTestId("queue-Svc01")).not.toBeInTheDocument(); // collapsed
    expect(screen.getByTestId("progress")).toHaveTextContent("1 low priority hidden");
    expect(num("progress-pending")).toBe(3);
    await user.click(quickBtn("Svc02"));
    await heading("Svc03"); // high before low
    await user.click(quickBtn("Svc03"));
    await heading("Svc01"); // low is now the only one left: it is shown
    expect(await screen.findByTestId("queue-Svc01")).toBeInTheDocument();
  });
});

describe("keyboard", () => {
  it("N marks not linked and advances, S only skips, J/K navigate in list order", async () => {
    page();
    await heading("Svc01");
    key("j"); await heading("Svc02");
    key("j"); await heading("Svc03");
    key("k"); await heading("Svc02");
    key("s"); await heading("Svc03");
    expect(patches()).toHaveLength(0); // S and navigation never change a status
    expect(num("progress-done")).toBe(0);
    key("n");
    await heading("Svc04");
    expect(status(3)).toBe("not_linked");
    expect(patches()).toHaveLength(1);
  });

  it("K at the first and J at the last account stay put", async () => {
    be = installFakeBackend([mk(1), mk(2)]);
    page();
    await heading("Svc01");
    key("k"); expect(screen.getByRole("heading", { name: "Svc01" })).toBeInTheDocument();
    key("j"); await heading("Svc02");
    key("j"); expect(screen.getByRole("heading", { name: "Svc02" })).toBeInTheDocument();
  });

  it("is ignored while typing in a text field and with modifier keys", async () => {
    const user = userEvent.setup();
    page();
    await heading("Svc01");
    const notes = screen.getByRole("textbox", { name: /notes/i });
    await user.click(notes);
    await user.keyboard("nnsjk");
    expect(notes).toHaveValue("nnsjk");
    expect(patches()).toHaveLength(0);
    expect(screen.getByRole("heading", { name: "Svc01" })).toBeInTheDocument();
    notes.blur();
    key("n", { ctrlKey: true }); key("s", { metaKey: true }); key("j", { altKey: true });
    expect(patches()).toHaveLength(0);
    expect(screen.getByRole("heading", { name: "Svc01" })).toBeInTheDocument();
  });

  it("is ignored while the priority popover (a dialog) is open", async () => {
    const user = userEvent.setup();
    page();
    await heading("Svc01");
    await user.click(screen.getByRole("button", { name: "Change priority" }));
    expect(screen.getByTestId("priority-popover")).toBeInTheDocument();
    key("n"); key("j");
    expect(patches()).toHaveLength(0);
    expect(screen.getByRole("heading", { name: "Svc01" })).toBeInTheDocument();
  });

  it("holding N does not repeat the decision (auto-repeat is ignored)", async () => {
    page();
    await heading("Svc01");
    key("n", { repeat: true });
    expect(patches()).toHaveLength(0);
    key("n"); await heading("Svc02");
    key("n", { repeat: true });
    await act(async () => { await Promise.resolve(); });
    expect(patches()).toHaveLength(1);
  });

  it("U undoes the last quick action and shows a visible shortcut reference", async () => {
    page();
    await heading("Svc01");
    expect(screen.getByTestId("shortcuts")).toHaveTextContent(/N.*not linked.*S.*skip.*J.*K.*U.*undo/);
    key("n"); await heading("Svc02");
    key("u"); await heading("Svc01");
    expect(status(1)).toBe("not_reviewed");
  });
});

describe("undo", () => {
  it("restores the previous status (unable to verify) after auto-advance and keeps notes and priority", async () => {
    const user = userEvent.setup();
    be = installFakeBackend([mk(1, { migration_status: "unable_to_verify", notes: "call support", importance: "high", importance_override: "high" }), mk(2)]);
    page();
    await heading("Svc01");
    await user.click(quickBtn("Svc01"));
    await heading("Svc02"); // auto-advanced
    await user.click(screen.getByTestId("quick-undo"));
    await heading("Svc01");
    const a = be.accounts[0];
    expect(a.migration_status).toBe("unable_to_verify"); // the previous status, not "not reviewed"
    expect(a.notes).toBe("call support");
    expect(a.importance_override).toBe("high");
    expect(screen.getByRole("tab", { name: "To do (2)" })).toBeInTheDocument();
  });

  it("only the LAST quick action can be undone", async () => {
    page();
    await heading("Svc01");
    key("n"); await heading("Svc02");
    key("n"); await heading("Svc03");
    key("u"); await heading("Svc02");
    expect(status(2)).toBe("not_reviewed");
    expect(status(1)).toBe("not_linked"); // the earlier one stays
    expect(screen.queryByTestId("quick-undo")).not.toBeInTheDocument();
  });

  it("never overwrites a newer change to the same account", async () => {
    const user = userEvent.setup();
    page();
    await heading("Svc01");
    await user.click(quickBtn("Svc01"));
    await heading("Svc02");
    be.accounts[0].migration_status = "updated"; // changed elsewhere (e.g. another tab)
    await user.click(screen.getByTestId("quick-undo"));
    await waitFor(() => expect(screen.getByTestId("quick-toast")).toHaveTextContent(/changed since/));
    expect(status(1)).toBe("updated");
    expect(patches()).toHaveLength(1); // no undo request was sent
  });

  it("a failed undo is reported, keeps the decision, and can be retried", async () => {
    const user = userEvent.setup();
    page();
    await heading("Svc01");
    await user.click(quickBtn("Svc01"));
    await heading("Svc02");
    be.failUndo = "before";
    await user.click(screen.getByTestId("quick-undo"));
    const alert = await screen.findByTestId("quick-error");
    expect(alert).toHaveTextContent("Undo failed");
    expect(status(1)).toBe("not_linked");
    be.failUndo = null;
    await user.click(within(alert).getByRole("button", { name: "Try again" }));
    await heading("Svc01");
    expect(status(1)).toBe("not_reviewed");
  });
});

describe("grouped vendors", () => {
  const paypalDe = () => mk(4, { service_name: "PayPal", domain: "paypal.de", group_members: [{ id: 5, domain: "paypal.com", migration_status: "not_reviewed" }, { id: 6, domain: "paypal.co.uk", migration_status: "needs_update" }] });
  const paypalCom = () => mk(5, { service_name: "PayPal", domain: "paypal.com", in_queue: false, grouped_under: 4 });
  const paypalUk = () => mk(6, { service_name: "PayPal", domain: "paypal.co.uk", in_queue: false, grouped_under: 4, migration_status: "needs_update" });

  it("counts a vendor once, moves only siblings with the same status, and undo restores exactly those", async () => {
    const user = userEvent.setup();
    be = installFakeBackend([mk(1), mk(2), mk(3), paypalDe(), paypalCom(), paypalUk()]);
    page("/migration?account=4");
    await heading("PayPal");
    expect(num("progress-pending")).toBe(4); // PayPal counted once
    await user.click(quickBtn("PayPal"));
    await waitFor(() => expect(status(4)).toBe("not_linked"));
    expect(patches()[0].body).toMatchObject({ apply_to_group: true });
    expect(status(5)).toBe("not_linked"); // same decision as before: follows
    expect(status(6)).toBe("needs_update"); // decided separately: untouched
    await waitFor(() => expect(num("progress-done")).toBe(1));
    await user.click(screen.getByTestId("quick-undo"));
    await heading("PayPal");
    expect([status(4), status(5), status(6)]).toEqual(["not_reviewed", "not_reviewed", "needs_update"]);
  });
});

describe("progress", () => {
  it("counts reviewed (updated, not linked, no longer used) vs open, and a plain skip counts as nothing", async () => {
    be = installFakeBackend([mk(1), mk(2), mk(3, { migration_status: "updated" }), mk(4, { migration_status: "no_longer_used" }), mk(5, { migration_status: "needs_update" }), mk(6, { migration_status: "unable_to_verify" })]);
    page();
    await heading("Svc01");
    expect([num("progress-done"), num("progress-pending"), num("progress-total")]).toEqual([2, 4, 6]);
    expect(screen.getByRole("progressbar")).toHaveAttribute("aria-valuenow", "2");
    key("s"); key("j");
    expect(num("progress-done")).toBe(2);
    key("n");
    await waitFor(() => expect(num("progress-done")).toBe(3));
    expect(num("progress-pending")).toBe(3);
    expect(num("progress-total")).toBe(6);
  });
});

describe("undo of a grouped vendor: interrupted attempts and real conflicts (v0.4.6 fix)", () => {
  const head = () => mk(4, { service_name: "PayPal", domain: "paypal.de", migration_status: "unable_to_verify", notes: "keep me", importance: "high", importance_override: "high",
    group_members: [{ id: 5, domain: "paypal.com", migration_status: "unable_to_verify" }, { id: 6, domain: "paypal.co.uk", migration_status: "unable_to_verify" }] });
  const sib = (id: number) => mk(id, { service_name: "PayPal", domain: id === 5 ? "paypal.com" : "paypal.co.uk", in_queue: false, grouped_under: 4, migration_status: "unable_to_verify" });
  const setup = async () => {
    be = installFakeBackend([head(), sib(5), sib(6), mk(7)]);
    page("/migration?account=4");
    await heading("PayPal");
    await userEvent.setup().click(quickBtn("PayPal"));
    await waitFor(() => expect([status(4), status(5), status(6)]).toEqual(["not_linked", "not_linked", "not_linked"]));
    await heading("Svc07");
  };

  it("a failed undo changes nothing (all-or-nothing), then retry restores every row", async () => {
    await setup();
    be.failUndo = "before";
    await userEvent.setup().click(screen.getByTestId("quick-undo"));
    const alert = await screen.findByTestId("quick-error");
    expect([status(4), status(5), status(6)]).toEqual(["not_linked", "not_linked", "not_linked"]); // no half-restored group
    be.failUndo = null;
    await userEvent.setup().click(within(alert).getByRole("button", { name: "Try again" }));
    await heading("PayPal");
    expect([status(4), status(5), status(6)]).toEqual(["unable_to_verify", "unable_to_verify", "unable_to_verify"]);
    expect(be.accounts[0].notes).toBe("keep me");
    expect(be.accounts[0].importance_override).toBe("high");
  });

  it("when the server applied the undo but the response was lost, the retry succeeds and does NOT report a conflict", async () => {
    await setup();
    be.failUndo = "after"; // rows are restored on the server, the browser only sees an error
    await userEvent.setup().click(screen.getByTestId("quick-undo"));
    const alert = await screen.findByTestId("quick-error");
    expect([status(4), status(5), status(6)]).toEqual(["unable_to_verify", "unable_to_verify", "unable_to_verify"]);
    be.failUndo = null;
    await userEvent.setup().click(within(alert).getByRole("button", { name: "Try again" }));
    await heading("PayPal"); // the account is selected again, as after a clean undo
    expect(screen.getByTestId("quick-toast")).toHaveTextContent('PayPal is back to "Unable to verify"');
    expect(screen.getByTestId("quick-toast")).not.toHaveTextContent(/changed since/);
  });

  it("one undo request covers the whole group and nothing is left to undo twice", async () => {
    await setup();
    await userEvent.setup().click(screen.getByTestId("quick-undo"));
    await heading("PayPal");
    const undos = be.calls.filter((c) => c.path === "/api/accounts/undo-status");
    expect(undos).toHaveLength(1);
    expect(undos[0].body).toEqual({ steps: [
      { id: 4, expect: "not_linked", restore: "unable_to_verify" }, { id: 5, expect: "not_linked", restore: "unable_to_verify" }, { id: 6, expect: "not_linked", restore: "unable_to_verify" }] });
    expect(screen.queryByTestId("quick-undo")).not.toBeInTheDocument();
  });

  it("a sibling the user changed afterwards is left alone while the rest is restored", async () => {
    await setup();
    be.accounts.find((a) => a.id === 6)!.migration_status = "updated"; // genuine later change
    await userEvent.setup().click(screen.getByTestId("quick-undo"));
    await heading("PayPal");
    expect([status(4), status(5), status(6)]).toEqual(["unable_to_verify", "unable_to_verify", "updated"]);
    expect(screen.getByTestId("quick-toast")).toHaveTextContent(/left alone/);
  });

  it("a real later change to the main account still blocks the undo of that account", async () => {
    await setup();
    be.accounts.find((a) => a.id === 4)!.migration_status = "needs_update";
    await userEvent.setup().click(screen.getByTestId("quick-undo"));
    await waitFor(() => expect(screen.getByTestId("quick-toast")).toHaveTextContent(/changed since/));
    expect(status(4)).toBe("needs_update"); // never overwritten
  });
});
