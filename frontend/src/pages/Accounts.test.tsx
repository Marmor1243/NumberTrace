// @vitest-environment jsdom
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { cleanup, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Link, MemoryRouter, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { account, finding, installFakeBackend, type Backend } from "../test/fakeBackend";
import Accounts from "./Accounts";
import Migration from "./Migration";

let be: Backend;
const google = account({ id: 1, service_name: "Google", domain: "google.com", evidence: [finding("g1", { subject: "Welcome to Google" })] });
const sparkasse = account({ id: 2, service_name: "Sparkasse", domain: "sparkasse.de", evidence: [finding("s1")] });
const paypalDe = account({
  id: 4, service_name: "PayPal", domain: "paypal.de", group_members: [{ id: 5, domain: "paypal.com", migration_status: "not_reviewed" }],
  evidence: [finding("p1", { subject: "Ihr PayPal-Bestätigungscode", relevance: "high", match: "partial_strong", context: "security_2fa" }), finding("p2", { subject: "Du hast eine andere Möglichkeit hinzugefügt" })],
});
const paypalCom = account({
  id: 5, service_name: "PayPal", domain: "paypal.com", in_queue: false, grouped_under: 4, group_members: [{ id: 4, domain: "paypal.de", migration_status: "not_reviewed" }],
  evidence: [finding("p3", { subject: "Schön, dass du dabei bist" }), finding("p1", { subject: "Ihr PayPal-Bestätigungscode" })], // p1 also stored on this row: must not be shown twice
});
const longName = "Gesellschaft für Zahlungsdienste und Finanzdienstleistungen Europa GmbH Online-Banking Kundenportal";
const long = account({ id: 6, service_name: longName, domain: "kunden-portal.gesellschaft-fuer-zahlungsdienste.example-corporation-international.co.uk", importance: "medium", evidence: [finding("l1")] });

function app(entry: string) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const Where = () => {
    const l = useLocation();
    const go = useNavigate();
    return (
      <>
        <p data-testid="where">{l.pathname + l.search}</p>
        <button onClick={() => go(-1)}>history-back</button>
        <button onClick={() => go(1)}>history-forward</button>
        <Link to="/accounts">sidebar-accounts</Link>
      </>
    );
  };
  return render(
    <QueryClientProvider client={client}>
      <MemoryRouter initialEntries={[entry]}>
        <Where />
        <Routes><Route path="/accounts" element={<Accounts />} /><Route path="/migration" element={<Migration />} /></Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
}
const row = (id: number) => document.querySelector(`[data-account-id="${id}"]`) as HTMLElement;

beforeEach(() => { sessionStorage.clear(); be = installFakeBackend([google, sparkasse, paypalDe, paypalCom, long]); });
afterEach(() => { cleanup(); vi.unstubAllGlobals(); });

describe("row layout contract", () => {
  it("shows every full service name, its domain, priority and status in the primary row", async () => {
    app("/accounts");
    await screen.findByText("Sparkasse");
    for (const a of be.accounts) {
      const r = row(a.id);
      expect(within(r).getByTestId("account-name")).toHaveTextContent(a.service_name);
      expect(within(r).getByTestId("account-name")).toHaveAttribute("title", a.service_name); // the full name is always reachable
      expect(within(r).getByTestId("account-domain")).toHaveAttribute("title", a.domain);
      expect(within(r).getByLabelText(`Migration status for ${a.service_name}`)).toBeInTheDocument();
    }
    expect(within(row(6)).getByTestId("account-name").className).toMatch(/line-clamp-2/); // long names wrap, they do not disappear
  });

  it("keeps the toolbar controls in an auto-fit grid and the search field full width", async () => {
    app("/accounts");
    await screen.findByText("Sparkasse");
    expect(screen.getByTestId("filters").className).toMatch(/auto-fit/);
    expect(screen.getByTestId("search").className).toMatch(/w-full/);
    expect(within(screen.getByTestId("filters")).getAllByRole("combobox")).toHaveLength(5);
  });
});

describe("deep link from Migration", () => {
  it("opens and highlights the right account with its stored evidence, and offers a way back", async () => {
    app("/accounts?account=2&from=2");
    await waitFor(() => expect(row(2)).toHaveAttribute("data-focused", "true"));
    expect(within(row(2)).getAllByTestId("evidence-item")).toHaveLength(1);
    expect(within(row(2)).getByTestId("evidence-subject")).toHaveTextContent("Subject s1");
    expect(row(1)).toHaveAttribute("data-focused", "false");
    expect(within(row(1)).queryAllByTestId("evidence-item")).toHaveLength(0); // other rows stay collapsed
    expect(within(screen.getByTestId("focus-banner")).getByRole("link", { name: /back to migration/i })).toHaveAttribute("href", "/migration?account=2");
    expect(be.calls.filter((c) => c.method !== "GET")).toHaveLength(0);
    expect(be.calls.some((c) => /\/api\/gmail\/(verify|authorize)/.test(c.path))).toBe(false); // opening the view never contacts Gmail
  });

  it("evidence shows subject, date, match, context, relevance, explanation, Gmail link and feedback controls", async () => {
    app("/accounts?account=4&from=4");
    await waitFor(() => expect(row(4)).toHaveAttribute("data-focused", "true"));
    const item = within(row(4)).getAllByTestId("evidence-item")[0];
    expect(item).toHaveTextContent("Ihr PayPal-Bestätigungscode");
    expect(item).toHaveTextContent("Strong partial match");
    expect(item).toHaveTextContent("Security / SMS 2FA");
    expect(item).toHaveTextContent("High relevance");
    expect(item).toHaveTextContent("Explanation p1");
    expect(within(item).getByRole("link", { name: /open message in gmail/i })).toHaveAttribute("href", expect.stringContaining("https://mail.google.com/"));
    expect(within(item).getByRole("group", { name: /your feedback/i })).toBeInTheDocument();
    expect(within(row(4)).getByText(/does not confirm what the service has stored today/i)).toBeInTheDocument();
  });

  it("grouped vendor: combines the evidence of every domain, names each email's domain and shows nothing twice", async () => {
    app("/accounts?account=4&from=4");
    await waitFor(() => expect(row(4)).toHaveAttribute("data-focused", "true"));
    const items = within(row(4)).getAllByTestId("evidence-item");
    expect(items).toHaveLength(3); // p1 (stored on both rows) + p2 (.de) + p3 (.com)
    const byId = Object.fromEntries(items.map((i) => [within(i).getByTestId("evidence-subject").textContent, within(i).getByTestId("evidence-domain").textContent]));
    expect(byId["Ihr PayPal-Bestätigungscode"]).toBe("paypal.de");
    expect(byId["Du hast eine andere Möglichkeit hinzugefügt"]).toBe("paypal.de");
    expect(byId["Schön, dass du dabei bist"]).toBe("paypal.com");
    expect(be.accounts.find((a) => a.id === 4)!.evidence).toHaveLength(2); // the stored rows stay separate records
    expect(be.accounts.find((a) => a.id === 5)!.evidence).toHaveLength(2);
  });

  it("opening the sibling row directly shows the same combined vendor evidence", async () => {
    app("/accounts?account=5");
    await waitFor(() => expect(row(5)).toHaveAttribute("data-focused", "true"));
    expect(within(row(5)).getAllByTestId("evidence-item")).toHaveLength(3);
  });

  it("an unrelated service is never merged into a vendor group", async () => {
    app("/accounts?account=1");
    await waitFor(() => expect(row(1)).toHaveAttribute("data-focused", "true"));
    expect(within(row(1)).getAllByTestId("evidence-item")).toHaveLength(1);
    expect(within(row(1)).queryByTestId("evidence-domain")).not.toBeInTheDocument();
  });

  it("an unknown or malformed id is handled without breaking the page or changing anything", async () => {
    app("/accounts?account=9999&from=1");
    expect(await screen.findByText("That service could not be found")).toBeInTheDocument();
    expect(screen.getAllByTestId("account-row").length).toBeGreaterThan(0); // the list still works
    expect(within(screen.getByTestId("focus-banner")).getByRole("link", { name: /back to migration/i })).toHaveAttribute("href", "/migration?account=1");
    cleanup();
    app("/accounts?account=abc&from=-3");
    await screen.findByText("Sparkasse");
    expect(screen.queryByTestId("focus-banner")).not.toBeInTheDocument(); // ignored, not an error
    expect(be.calls.filter((c) => c.method !== "GET")).toHaveLength(0);
  });

  it("shows the opened account even when the saved filters would hide it, and leaves the filters alone", async () => {
    sessionStorage.setItem("nt-accounts-filters", JSON.stringify({ status: "updated" }));
    app("/accounts?account=2");
    await waitFor(() => expect(row(2)).toHaveAttribute("data-focused", "true"));
    expect(screen.getByText(/even though your current filters would hide it/i)).toBeInTheDocument();
    expect(row(1)).toBeNull(); // the filter still applies to everything else
    expect(JSON.parse(sessionStorage.getItem("nt-accounts-filters") ?? "{}")).toEqual({ status: "updated" });
  });

  it("filters persist across navigation within the tab", async () => {
    const user = userEvent.setup();
    const first = app("/accounts");
    await screen.findByText("Sparkasse");
    await user.selectOptions(screen.getByLabelText("Priority filter"), "medium");
    expect(screen.getAllByTestId("account-row")).toHaveLength(1);
    first.unmount();
    app("/accounts");
    await screen.findByText(longName);
    expect(screen.getByLabelText("Priority filter")).toHaveValue("medium");
    expect(screen.getAllByTestId("account-row")).toHaveLength(1);
  });
});

describe("one contextual navigation action per expanded account", () => {
  const back = (el: HTMLElement) => within(el).queryByRole("link", { name: /back to migration/i });
  const wizard = (el: HTMLElement) => within(el).queryByRole("link", { name: /open in migration wizard/i });
  const expand = async (user: ReturnType<typeof userEvent.setup>, name: string) => user.click(screen.getByRole("button", { name: `Show details for ${name}` }));

  it("arriving from Migration: the originating account offers only 'Back to migration'", async () => {
    app("/accounts?account=2&from=2");
    await waitFor(() => expect(row(2)).toHaveAttribute("data-focused", "true"));
    await within(row(2)).findByTestId("evidence-item");
    expect(back(row(2))).toHaveAttribute("href", "/migration?account=2");
    expect(wizard(row(2))).toBeNull();
  });

  it("opening Accounts normally: only 'Open in Migration Wizard', never a way back", async () => {
    const user = userEvent.setup();
    app("/accounts");
    await screen.findByText("Sparkasse");
    await expand(user, "Sparkasse");
    expect(wizard(row(2))).toHaveAttribute("href", "/migration?account=2");
    expect(back(row(2))).toBeNull();
    expect(screen.queryByTestId("focus-banner")).not.toBeInTheDocument();
  });

  it("a direct link without a Migration origin offers the wizard, not a way back", async () => {
    app("/accounts?account=2");
    await waitFor(() => expect(row(2)).toHaveAttribute("data-focused", "true"));
    expect(wizard(row(2))).not.toBeNull();
    expect(back(row(2))).toBeNull();
  });

  it("a stale 'from' without an account is ignored", async () => {
    app("/accounts?from=2");
    await screen.findByText("Sparkasse");
    expect(screen.queryByTestId("focus-banner")).not.toBeInTheDocument();
  });

  it("after a deep link, other expanded accounts offer the wizard for themselves and no way back", async () => {
    const user = userEvent.setup();
    app("/accounts?account=2&from=2");
    await waitFor(() => expect(row(2)).toHaveAttribute("data-focused", "true"));
    await expand(user, "Google");
    expect(wizard(row(1))).toHaveAttribute("href", "/migration?account=1");
    expect(back(row(1))).toBeNull();
    expect(back(row(2))).not.toBeNull(); // the origin keeps its own action
    expect(wizard(row(2))).toBeNull();
    for (const r of [row(1), row(2)]) expect(within(r).queryAllByRole("link", { name: /back to migration|open in migration wizard/i })).toHaveLength(1);
  });

  it("a grouped vendor opened from Migration shows one action; the wizard link selects the representative", async () => {
    const user = userEvent.setup();
    app("/accounts?account=4&from=4");
    await waitFor(() => expect(row(4)).toHaveAttribute("data-focused", "true"));
    expect(back(row(4))).toHaveAttribute("href", "/migration?account=4");
    expect(wizard(row(4))).toBeNull();
    await expand(user, "Google"); // unrelated account is never tied to PayPal's origin
    expect(back(row(1))).toBeNull();
    cleanup();
    app("/accounts");
    await screen.findByText("Sparkasse");
    await user.click(screen.getAllByRole("button", { name: "Show details for PayPal" })[0]);
    expect(wizard(row(4))).toHaveAttribute("href", "/migration?account=4");
    expect(back(row(4))).toBeNull();
  });

  it("browser history: Back and Forward keep the actions consistent with the URL", async () => {
    const user = userEvent.setup();
    app("/migration?account=2");
    await screen.findByRole("heading", { name: "Sparkasse" });
    await user.click(screen.getByTestId("view-emails"));
    await waitFor(() => expect(row(2)).toHaveAttribute("data-focused", "true"));
    expect(back(row(2))).not.toBeNull();
    await user.click(screen.getByText("history-back"));
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/migration?account=2"));
    await screen.findByRole("heading", { name: "Sparkasse" });
    await user.click(screen.getByText("history-forward"));
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/accounts?account=2&from=2"));
    await waitFor(() => expect(row(2)).toHaveAttribute("data-focused", "true"));
    expect(back(row(2))).not.toBeNull();
    expect(wizard(row(2))).toBeNull();
    // leaving through the sidebar drops the context completely
    await user.click(screen.getByText("sidebar-accounts"));
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent(/^\/accounts$/));
    expect(screen.queryByTestId("focus-banner")).not.toBeInTheDocument();
    expect(row(2)).toHaveAttribute("data-focused", "false"); // the row may stay open, but it is no longer the origin
    expect(back(row(2))).toBeNull();
    expect(wizard(row(2))).not.toBeNull();
  });

  it("a refresh of a deep link (a fresh mount of the same URL) rebuilds the same view; nothing is written", async () => {
    app("/accounts?account=2&from=2");
    await waitFor(() => expect(row(2)).toHaveAttribute("data-focused", "true"));
    cleanup();
    app("/accounts?account=2&from=2");
    await waitFor(() => expect(row(2)).toHaveAttribute("data-focused", "true"));
    expect(back(row(2))).toHaveAttribute("href", "/migration?account=2");
    expect(wizard(row(2))).toBeNull();
    expect(be.calls.filter((c) => c.method !== "GET")).toHaveLength(0);
  });

  it("wizard link from Accounts opens exactly that account and keeps saved progress", async () => {
    const user = userEvent.setup();
    app("/accounts");
    await screen.findByText("Sparkasse");
    await user.selectOptions(screen.getByLabelText("Migration status for Sparkasse"), "needs_update");
    await waitFor(() => expect(be.accounts[1].migration_status).toBe("needs_update"));
    await expand(user, "Sparkasse");
    await user.click(wizard(row(2))!);
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/migration?account=2"));
    await screen.findByRole("heading", { name: "Sparkasse" });
    expect(screen.getByRole("radio", { name: /set here/i })).toHaveAttribute("aria-checked", "true");
    expect(be.calls.filter((c) => c.method === "PATCH")).toHaveLength(1);
  });
});

describe("Migration <-> Accounts round trip", () => {
  it("View analyzed emails opens the account; Back to migration restores the selection, the saved status and the pending tick", async () => {
    const user = userEvent.setup();
    app("/migration?account=2");
    await screen.findByRole("heading", { name: "Sparkasse" });
    await user.click(screen.getByRole("radio", { name: /set here/i }));
    await waitFor(() => expect(be.accounts[1].migration_status).toBe("needs_update"));
    await user.click(screen.getByRole("checkbox", { name: /confirmed it works/i })); // a pending, unsaved decision

    expect(screen.getByTestId("view-emails")).toHaveTextContent("View analyzed emails (1)");
    await user.click(screen.getByTestId("view-emails"));
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/accounts?account=2&from=2"));
    await waitFor(() => expect(row(2)).toHaveAttribute("data-focused", "true"));
    expect(within(row(2)).getByLabelText("Migration status for Sparkasse")).toHaveValue("needs_update");

    await user.click(within(screen.getByTestId("focus-banner")).getByRole("link", { name: /back to migration/i }));
    await waitFor(() => expect(screen.getByTestId("where")).toHaveTextContent("/migration?account=2"));
    await screen.findByRole("heading", { name: "Sparkasse" });
    expect(screen.getByRole("radio", { name: /set here/i })).toHaveAttribute("aria-checked", "true"); // saved decision intact
    expect(screen.getByRole("checkbox", { name: /confirmed it works/i })).toBeChecked(); // pending tick restored
    expect(be.calls.filter((c) => c.method === "PATCH")).toHaveLength(1); // navigating changed nothing
  });

  it("the wizard preview shows the latest findings, names the domain for a grouped vendor and links to the full list", async () => {
    const user = userEvent.setup();
    app("/migration?account=4");
    await screen.findByRole("heading", { name: "PayPal" });
    expect(screen.queryByTestId("evidence-preview")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /show latest findings/i }));
    const preview = screen.getByTestId("evidence-preview");
    expect(within(preview).getAllByTestId("evidence-item")).toHaveLength(3);
    expect(within(preview).getAllByTestId("evidence-domain").map((d) => d.textContent).sort()).toEqual(["paypal.com", "paypal.de", "paypal.de"]);
    expect(within(preview).queryByRole("group", { name: /your feedback/i })).not.toBeInTheDocument(); // compact: no controls
    expect(screen.getByTestId("view-emails").closest("a")).toHaveAttribute("href", "/accounts?account=4&from=4");
  });
});
