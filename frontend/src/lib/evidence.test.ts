import { describe, expect, it } from "vitest";
import { evidenceLink, groupAccounts, groupEvidence, parseId } from "./evidence";
import { account, finding } from "../test/fakeBackend";

const de = account({ id: 4, service_name: "PayPal", domain: "paypal.de", group_members: [{ id: 5, domain: "paypal.com", migration_status: "not_reviewed" }],
  evidence: [finding("a", { relevance: "low", sent_at: "2026-01-01T00:00:00Z" }), finding("shared", { relevance: "high", sent_at: "2025-01-01T00:00:00Z" })] });
const com = account({ id: 5, service_name: "PayPal", domain: "paypal.com", grouped_under: 4, in_queue: false, group_members: [{ id: 4, domain: "paypal.de", migration_status: "not_reviewed" }],
  evidence: [finding("b", { relevance: "low", sent_at: "2026-06-01T00:00:00Z" }), finding("shared", { relevance: "high" })] });
const other = account({ id: 9, service_name: "Paypal Fan Club", domain: "paypal-fans.example", evidence: [finding("x")] });
const all = [other, com, de];

describe("grouped vendor evidence", () => {
  it("collects every member row, the account itself first, and never an unrelated service", () => {
    expect(groupAccounts(de, all).map((a) => a.domain)).toEqual(["paypal.de", "paypal.com"]);
    expect(groupAccounts(com, all).map((a) => a.domain)).toEqual(["paypal.com", "paypal.de"]);
    expect(groupAccounts(other, all).map((a) => a.id)).toEqual([9]); // a similar name is not a group
  });
  it("tags each email with its own domain, drops duplicates and orders by relevance then recency", () => {
    const ev = groupEvidence(de, all);
    expect(ev.map((e) => e.message_id)).toEqual(["shared", "b", "a"]);
    expect(Object.fromEntries(ev.map((e) => [e.message_id, e.domain]))).toEqual({ shared: "paypal.de", b: "paypal.com", a: "paypal.de" });
  });
  it("leaves the stored rows untouched", () => {
    groupEvidence(de, all);
    expect(de.evidence).toHaveLength(2);
    expect(com.evidence).toHaveLength(2);
  });
  it("works when a member row is missing from the list (for example removed)", () => {
    expect(groupEvidence(de, [de]).map((e) => e.message_id)).toEqual(["shared", "a"]);
  });
});

describe("deep link helpers", () => {
  it("builds links from stable ids, never names", () => {
    expect(evidenceLink(4, 4)).toBe("/accounts?account=4&from=4");
    expect(evidenceLink(4)).toBe("/accounts?account=4");
  });
  it("accepts only positive integers from the URL", () => {
    expect(parseId("12")).toBe(12);
    for (const bad of [null, "", "abc", "-3", "0", "1.5", "12abc", "99999999999", " 4"]) expect(parseId(bad)).toBeNull();
  });
});
