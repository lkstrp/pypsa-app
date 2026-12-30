import { createRequire } from "node:module"
import path from "node:path"
import { configDefaults, defineConfig } from "vitest/config"
import react from "@vitejs/plugin-react"
import tailwindcss from "@tailwindcss/vite"

const GALLERY_TESTS = "tools/chart-gallery/**/*.test.ts"
// Tests of plain modules that still need a document or its storage.
const DOM_LOGIC_TESTS = "src/**/*.dom.test.ts"
// The 5s default timed out on a loaded CI runner.
const TEST_TIMEOUT = 20_000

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
      // Proxies a local app's link, whose cookie holds here as cookies ignore ports.
      "^(?!/verify\\?)[^?]*\\?(.*&)?token=": {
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
    // Node needs a second to load the 250 ES modules of date-fns, and every test file
    // loads them again. The same code as CommonJS takes a tenth of that.
    alias: { "date-fns": createRequire(import.meta.url).resolve("date-fns") },
    projects: [
      {
        extends: true,
        test: {
          name: "dom",
          // Components and localStorage stores need a document.
          environment: "jsdom",
          testTimeout: TEST_TIMEOUT,
          setupFiles: ["./src/test/setup.ts"],
          include: ["src/**/*.test.tsx", DOM_LOGIC_TESTS],
          exclude: [...configDefaults.exclude, GALLERY_TESTS],
        },
      },
      {
        extends: true,
        test: {
          name: "logic",
          environment: "node",
          // Re-importing the modules per file costs far more than these tests.
          isolate: false,
          testTimeout: TEST_TIMEOUT,
          include: LOGIC_TESTS,
          exclude: [...configDefaults.exclude, DOM_LOGIC_TESTS],
        },
      },
      {
        extends: true,
        test: {
          name: "node",
          // Plain logic. A document would cost every file more than a second.
          environment: "node",
          testTimeout: TEST_TIMEOUT,
          include: ["src/**/*.test.ts"],
          exclude: [...configDefaults.exclude, DOM_LOGIC_TESTS, ...LOGIC_TESTS],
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
