import type { MigrationStatus } from "./types";

/**
 * The Migration Wizard as a small state machine. The ONLY persisted state is the account's migration status (SQLite);
 * every step's appearance is derived from it, so a refresh, another account or a restart can never disagree with it.
 * Nothing here ever sets "updated" by itself: that requires the explicit confirmation checked by `canMarkUpdated`.
 */
export type Answer = "set" | "not_linked" | "unable";

export interface Step2Option {
  key: Answer;
  label: string;
  status: MigrationStatus;
}

export const STEP2_OPTIONS: Step2Option[] = [
  { key: "set", label: "My old number is set here", status: "needs_update" },
  { key: "not_linked", label: "Old number is not linked", status: "not_linked" },
  { key: "unable", label: "I can't check", status: "unable_to_verify" },
];

export function answerOf(status: MigrationStatus): Answer | null {
  return STEP2_OPTIONS.find((o) => o.status === status)?.key ?? (status === "updated" ? "set" : null);
}

export type StepState = "done" | "current" | "upcoming" | "skipped";

/** State of each of the five steps for a status. `works` is the transient "I confirmed the new number works" tick. */
export function stepStates(status: MigrationStatus, works: boolean): StepState[] {
  switch (status) {
    case "not_reviewed":
      return ["current", "upcoming", "upcoming", "upcoming", "upcoming"];
    case "needs_update":
      return works ? ["done", "done", "done", "done", "current"] : ["done", "done", "current", "upcoming", "upcoming"];
    case "unable_to_verify":
      return ["done", "current", "upcoming", "upcoming", "upcoming"];
    case "not_linked":
      return ["done", "done", "skipped", "skipped", "skipped"];
    case "updated":
      return ["done", "done", "done", "done", "done"];
    case "no_longer_used":
      return ["skipped", "skipped", "skipped", "skipped", "skipped"];
  }
}

export interface Confirmation {
  tone: "success" | "info" | "warning";
  title: string;
  text: string;
  /** where "Undo" takes you; null when there is nothing to undo */
  undoTo: MigrationStatus | null;
  /** the account counts as finished (it leaves the To do queue) */
  finished: boolean;
}

/** What the user is told after each persisted decision. Derived from the status, so it is also right after a reload. */
export function confirmationFor(status: MigrationStatus): Confirmation | null {
  switch (status) {
    case "needs_update":
      return { tone: "warning", finished: false, undoTo: "not_reviewed", title: "Saved: your old number is set here",
        text: "Status: Needs phone number update. Next: replace it with your new number (step 3). It is not marked updated." };
    case "not_linked":
      return { tone: "success", finished: true, undoTo: "not_reviewed", title: "Saved: old number is not linked",
        text: "Reviewed. Nothing to change here, so it moved to Done and counts as finished in your progress. NumberTrace did not verify this; it is your answer." };
    case "unable_to_verify":
      return { tone: "info", finished: false, undoTo: "not_reviewed", title: "Saved: you can't check this right now",
        text: "Status: Unable to verify. It stays in your queue and is not counted as migrated. Come back to it later." };
    case "updated":
      return { tone: "success", finished: true, undoTo: "needs_update", title: "Marked as updated",
        text: "Recorded because you confirmed the new number works. NumberTrace did not check this on the service." };
    case "no_longer_used":
      return { tone: "info", finished: true, undoTo: "not_reviewed", title: "Marked as no longer used",
        text: "It moved to Done. You can undo this at any time." };
    case "not_reviewed":
      return null;
  }
}

/** "Updated" is only offered once you confirm the new number works. NumberTrace never marks anything for you. */
export const canMarkUpdated = (confirmedNewNumberWorks: boolean) => confirmedNewNumberWorks;

/** Actionable text for a failed save. Never blames the user, never loses the choice. */
export function saveErrorText(code: string | undefined, message: string | undefined): string {
  if (code === "backend_unreachable") {
    return "Your choice was not saved: the NumberTrace backend could not be reached (or the browser blocked the request). Check that the backend is running, then try again.";
  }
  return `Your choice was not saved: ${message ?? "the backend rejected the request"}. Try again.`;
}
