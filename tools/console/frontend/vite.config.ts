import path from "node:path"
import { defineConfig } from "vitest/config"
import react from "@vitejs/plugin-react"
import tailwindcss from "@tailwindcss/vite"

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    // "@/components/ui" must precede "@" so the shared primitives resolve into frontend/app.
    alias: [
      {
        find: "@/components/ui",
        replacement: path.resolve(__dirname, "../../../frontend/app/src/components/ui"),
      },
      {
        find: "@app/tokens.css",
        replacement: path.resolve(__dirname, "../../../frontend/app/src/tokens.css"),
      },
      { find: "@", replacement: path.resolve(__dirname, "./src") },
    ],
    // Files under frontend/app have no node_modules, and a second React copy breaks hooks.
    dedupe: [
      "react",
      "react-dom",
      "@base-ui/react",
      "class-variance-authority",
      "lucide-react",
      "clsx",
      "tailwind-merge",
    ],
  },
  server: {
    proxy: {
      "/api": {
        target: "http://127.0.0.1:4318",
        changeOrigin: true,
      },
      "/v1": {
        target: "http://127.0.0.1:4318",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "../console/static",
    emptyOutDir: true,
  },
  test: {
    // Components need a document; the pure modules do not care which
    // environment they get.
    environment: "jsdom",
    setupFiles: ["./src/test/setup.ts"],
    restoreMocks: true,
    // The 5s default timed out on a loaded CI runner.
    testTimeout: 20_000,
  },
})
