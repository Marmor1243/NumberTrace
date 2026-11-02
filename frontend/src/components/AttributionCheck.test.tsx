// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import Accounts from "../pages/Accounts";
import { account, finding, installFakeBackend, type Backend } from "../test/fakeBackend";
import type { AttributionPlan } from "../lib/types";

const relayEvidence = finding("r1", {
  subject: "Telefonnummer erfolgreich angegeben und verifiziert", level: "partial", match: "partial_weak", context: "profile_phone", relevance: "medium", sms_security: true,
  explanation: "A masked phone number in an account email from 2026 is consistent with your old number (last 2 digits).",
  attribution: { via: "apple_private_relay", via_label: "Apple Private Relay", via_domain: "privaterelay.appleid.com", display_name: "Vinted-Team", origin_domain: "vinted.de",
    signals: ["encoded_sender", "display_name"], reason: "This email was forwarded by Apple Private Relay, which is only a technical sender, not an account service. NumberTrace filed it under Vinted because the encoded original sender in the relay address and the sender name both point to vinted.de." },
});
const vinted = account({ id: 1, service_name: "Vinted", domain: "vinted.de", migration_status: "needs_update", notes: "mein Konto", evidence: [relayEvidence] });
const appleid = account({ id: 2, service_name: "Appleid", domain: "appleid.com", intermediary: "apple_private_relay", intermediary_label: "Apple Private Relay", evidence: [finding("a1", { subject: "Telefonnummer erfolgreich angegeben und verifiziert" })] });
const apple = account({ id: 3, service_name: "Apple", domain: "apple.com", evidence: [finding("g1")] });

const plan = (over: Partial<AttributionPlan> = {}): AttributionPlan => ({
  service: { id: 2, domain: "appleid.com", service_name: "Appleid", status: "not_reviewed", has_notes: false, emails: 1 },
  items: [{ message_id: "a1", subject: "Telefonnummer erfolgreich angegeben und verifiziert", sent_at: null, outcome: "moves", to_domain: "vinted.de", to_name: "Vinted" }],
  moves: 1, stays: 0, unresolved: 0, unreadable: 0, truncated: false,
  targets: [{ domain: "vinted.de", service_name: "Vinted", exists: true, incoming: 1, id: 1, status: "needs_update", has_notes: true, dismissed: false }],
  conflicts: ["Vinted already exists with your own decisions (status “needs update”, notes). They are kept exactly as they are."],
  source_after: { remaining: 0, will_hide: true, has_decisions: false }, requires_confirmation: true, applied: null, ...over,
});

let be: Backend;
async function open(name: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(<QueryClientProvider client={client}><MemoryRouter initialEntries={["/accounts"]}><Accounts /></MemoryRouter></QueryClientProvider>);
  const user = userEvent.setup();
  await screen.findAllByTestId("account-row");
  await user.click(screen.getByRole("button", { name: `Show details for ${name}` }));
  return user;
}
const row = (id: number) => document.querySelector(`[data-account-id="${id}"]`) as HTMLElement;

beforeEach(() => { sessionStorage.clear(); be = installFakeBackend([vinted, appleid, apple]); be.attribution = plan(); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("evidence transparency for relayed mail", () => {
  it("names the resolved service, the technical relay domain, the sender name and why - and the phone limits", async () => {
    await open("Vinted");
    const note = within(row(1)).getByTestId("attribution");
    expect(within(note).getByTestId("attribution-service")).toHaveTextContent("vinted.de");
    expect(within(note).getByTestId("attribution-via")).toHaveTextContent("Apple Private Relay (privaterelay.appleid.com)");
    expect(within(note).getByTestId("attribution-via")).toHaveTextContent(/not an account/i);
    expect(note).toHaveTextContent("Vinted-Team");
    expect(within(note).getByTestId("attribution-reason")).toHaveTextContent(/both point to vinted\.de/);
    const item = within(row(1)).getByTestId("evidence-item");
    expect(item).toHaveTextContent("Weak partial match");
    expect(item).toHaveTextContent("SMS security mentioned");
    expect(item).toHaveTextContent(/last 2 digits/);
    expect(note.textContent).not.toMatch(/@/); // no email address is ever shown
  });

  it("shows no attribution box for ordinary mail", async () => {
    await open("Apple");
    expect(within(row(3)).queryByTestId("attribution")).not.toBeInTheDocument();
    expect(within(row(3)).queryByTestId("attribution-check")).not.toBeInTheDocument();
  });
});

describe("correcting a wrongly identified service", () => {
  it("is offered only on a relay-domain row, explains itself, and needs an explicit second step", async () => {
    const user = await open("Appleid");
    const panel = within(row(2)).getByTestId("attribution-check");
    expect(panel).toHaveTextContent(/technical address of Apple Private Relay/);
    expect(panel).toHaveTextContent(/read-only, not a scan/);
    expect(be.calls.some((c) => c.path.endsWith("/attribution"))).toBe(false); // opening the details contacts nothing
    await user.click(within(panel).getByRole("button", { name: /check which service/i }));
    const shown = await within(panel).findByTestId("attribution-plan");
    expect(be.calls.filter((c) => c.path.endsWith("/attribution")).map((c) => c.body)).toEqual([{ confirm: false, expect_moves: null }]);
    expect(within(shown).getByTestId("attribution-moves")).toHaveTextContent("Telefonnummer erfolgreich angegeben und verifiziert → Vinted (vinted.de)");
    expect(shown).toHaveTextContent("already in your list (status: Needs phone number update)");
    expect(shown).toHaveTextContent("no duplicate is created");
    expect(within(shown).getByTestId("attribution-conflicts")).toHaveTextContent("Vinted already exists with your own decisions");
    expect(shown).toHaveTextContent(/hidden \(not deleted\)/);
    expect(be.calls.filter((c) => c.method === "PATCH")).toHaveLength(0); // looking changes nothing
  });

  it("applies exactly the confirmed plan (expect_moves) and reports the result", async () => {
    const user = await open("Appleid");
    const panel = within(row(2)).getByTestId("attribution-check");
    await user.click(within(panel).getByRole("button", { name: /check which service/i }));
    await user.click(await within(panel).findByRole("button", { name: /Move 1 email to Vinted/ }));
    await within(panel).findByText("Correction applied");
    expect(be.calls.filter((c) => c.path.endsWith("/attribution")).map((c) => c.body).at(-1)).toEqual({ confirm: true, expect_moves: 1 });
    expect(panel).toHaveTextContent(/1 email moved/);
    expect(panel).toHaveTextContent(/hidden because nothing was left/);
  });

  it("cancelling leaves everything as it was", async () => {
    const user = await open("Appleid");
    const panel = within(row(2)).getByTestId("attribution-check");
    await user.click(within(panel).getByRole("button", { name: /check which service/i }));
    await user.click(await within(panel).findByRole("button", { name: "Cancel" }));
    expect(within(panel).getByRole("button", { name: /check which service/i })).toBeInTheDocument();
    expect(be.calls.filter((c) => c.path.endsWith("/attribution") && (c.body as { confirm: boolean }).confirm)).toHaveLength(0);
  });

  it("when nothing can be attributed it says so and never guesses", async () => {
    be.attribution = plan({ moves: 0, unresolved: 2, items: [], targets: [], conflicts: [], requires_confirmation: false });
    const user = await open("Appleid");
    const panel = within(row(2)).getByTestId("attribution-check");
    await user.click(within(panel).getByRole("button", { name: /check which service/i }));
    await waitFor(() => expect(panel).toHaveTextContent("Nothing to correct"));
    expect(panel).toHaveTextContent(/instead of guessing/);
    expect(within(panel).queryByRole("button", { name: /^Move/ })).not.toBeInTheDocument();
  });

  it("a conflicting decision on the original row is explained, and that row stays", async () => {
    be.attribution = plan({ conflicts: ["Appleid has your own decisions (status “needs update”). They stay on Appleid; nothing is copied to the other service, so decide there separately if needed."],
      source_after: { remaining: 0, will_hide: false, has_decisions: true } });
    const user = await open("Appleid");
    const panel = within(row(2)).getByTestId("attribution-check");
    await user.click(within(panel).getByRole("button", { name: /check which service/i }));
    const shown = await within(panel).findByTestId("attribution-plan");
    expect(shown).toHaveTextContent("Appleid has your own decisions");
    expect(shown).toHaveTextContent("Appleid stays in your list");
  });
});
