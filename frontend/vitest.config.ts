import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";

// Component tests run under jsdom (opt in per file with `// @vitest-environment jsdom`); the plain logic tests stay in node.
export default defineConfig({
  plugins: [react()],
  test: { setupFiles: ["./src/test/setup.ts"], include: ["src/**/*.test.{ts,tsx}"] },
});
