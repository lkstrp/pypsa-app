import path from "node:path"
import { configDefaults, defineConfig } from "vitest/config"
import react from "@vitejs/plugin-react"
import tailwindcss from "@tailwindcss/vite"

const GALLERY_TESTS = "tools/chart-gallery/**/*.test.ts"

// Only tests without a document or module state such as a store, since these files share their modules.
const LOGIC_TESTS = [
  "src/features/charts/compilers/!(tooltip).test.ts",
  "src/features/charts/present/**/*.test.ts",
  "src/features/map/layers/**/*.test.ts",
  "src/lib/!(clipboard|document-title|evidence|storage).test.ts",
  "src/lib/{chart-style,directive,geo-core,registry}/**/*.test.ts",
  "src/test/**/*.test.ts",
]

// https://vite.dev/config/
export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: {
      "@": path.resolve(__dirname, "./src"),
      // Hand-written cases shared with the backend's pytest.
      "@fixtures": path.resolve(__dirname, "../../tests/fixtures"),
      // The chart gallery's committed payloads, shared with the backend pytest.
      "@gallery-fixtures": path.resolve(__dirname, "./tools/chart-gallery/fixtures"),
      "@chart-gallery": path.resolve(__dirname, "./tools/chart-gallery"),
      // The allowlist the backend validates echarts patches against.
      "@backend-schemas": path.resolve(__dirname, "../../src/pypsa_app/backend/schemas"),
    },
  },
  server: {
    proxy: {
      "/api": {
        target: "http://localhost:8000",
        changeOrigin: true,
      },
    },
  },
  build: {
    outDir: "../../src/pypsa_app/backend/static/app",
    emptyOutDir: true,
  },
  test: {
    restoreMocks: true,
    projects: [
      {
        extends: true,
        test: {
          name: "dom",
          // Components and localStorage stores need a document.
          environment: "jsdom",
          // The 5s default timed out on a loaded CI runner.
          testTimeout: 20_000,
          setupFiles: ["./src/test/setup.ts"],
          include: ["src/**/*.test.{ts,tsx}"],
          exclude: [...configDefaults.exclude, GALLERY_TESTS, ...LOGIC_TESTS],
        },
      },
      {
        extends: true,
        test: {
          name: "logic",
          environment: "node",
          // Re-importing the modules per file costs far more than these tests.
          isolate: false,
          testTimeout: 20_000,
          include: LOGIC_TESTS,
        },
      },
      {
        extends: true,
        test: {
          name: "gallery",
          // Server-side SVG rendering, no document and no canvas.
          environment: "node",
          include: [GALLERY_TESTS],
        },
      },
      {
        extends: true,
        test: {
          name: "lint",
          // The oxlint plugin's RuleTester, no document.
          environment: "node",
          include: ["lint/**/*.test.ts"],
        },
      },
    ],
    coverage: {
      provider: "v8",
      // text for the CI log, lcov for the Codecov upload.
      reporter: ["text", "lcov"],
      reportsDirectory: "./coverage",
      // Report every source file, not just the ones a test happened to import,
      // so adding untested code shows up as a drop.
      include: ["src/**"],
      exclude: ["src/**/*.d.ts", "src/test/**", "src/**/*.test.{ts,tsx}"],
    },
  },
})
