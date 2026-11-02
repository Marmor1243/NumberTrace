import { useCallback, useState } from "react";

/**
 * useState that survives navigation and a browser refresh for the current tab (sessionStorage). Used for transient UI choices
 * (Accounts filters, "I confirmed the new number works") so moving between pages never loses them. Storage can be
 * unavailable or hold garbage; every access is guarded and falls back to the initial value.
 */
export function useSessionState<T>(key: string, initial: T, revive: (raw: unknown) => T = (raw) => raw as T) {
  const [value, setValue] = useState<T>(() => {
    try {
      const raw = sessionStorage.getItem(key);
      return raw === null ? initial : revive(JSON.parse(raw));
    } catch {
      return initial;
    }
  });
  const set = useCallback(
    (next: T | ((prev: T) => T)) => {
      setValue((prev) => {
        const resolved = typeof next === "function" ? (next as (p: T) => T)(prev) : next;
        try {
          sessionStorage.setItem(key, JSON.stringify(resolved));
        } catch {
          /* private mode / quota: keep working without persistence */
        }
        return resolved;
      });
    },
    [key],
  );
  return [value, set] as const;
}
