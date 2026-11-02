import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  plugins: [react(), tailwindcss()],
  // Bind to loopback only; the dev server is not meant to be reachable from the network.
  server: { host: "localhost", port: 5173, strictPort: true },
});
