import { useCallback, useState } from "react";

type Theme = "dark" | "light";

export function useTheme() {
  const [theme, setTheme] = useState<Theme>(() => (document.documentElement.classList.contains("dark") ? "dark" : "light"));
  const toggle = useCallback(() => {
    const next: Theme = theme === "dark" ? "light" : "dark";
    document.documentElement.classList.toggle("dark", next === "dark");
    try {
      localStorage.setItem("nt-theme", next);
    } catch {
      /* storage unavailable: theme just won't persist */
    }
    setTheme(next);
  }, [theme]);
  return { theme, toggle };
}
