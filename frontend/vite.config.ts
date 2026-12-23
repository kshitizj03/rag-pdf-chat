import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

const DEFAULTS = {
  VITE_API_URL: "http://localhost:8000",
  VITE_MAX_UPLOAD_MB: "20",
  // only for the link preview, whose image needs a full address
  VITE_SITE_URL: "http://localhost:3000",
};

/** `npm run deploy` would otherwise put a site online that asks the visitor's own computer. */
function refuseDefaults(given: Record<string, string>) {
  for (const key of ["VITE_API_URL", "VITE_SITE_URL"]) {
    if (!/^https:\/\/(?!localhost\b|127\.)/.test(given[key] ?? "")) {
      throw new Error(`Set ${key} to the live address, which starts with https://`);
    }
  }
  if (!given.VITE_MAX_UPLOAD_MB) throw new Error("Set VITE_MAX_UPLOAD_MB to the API's limit");
}

export default defineConfig(({ command, mode }) => {
  const given = loadEnv(mode, ".", "VITE_");
  if (mode === "live") refuseDefaults(given);
  const env = { ...DEFAULTS, ...given };
  const VITE_API_URL = env.VITE_API_URL.replace(/\/+$/, "");
  const VITE_SITE_URL = env.VITE_SITE_URL.replace(/\/+$/, "");
  // a policy with a path would allow that path only
  const VITE_API_ORIGIN = new URL(VITE_API_URL).origin;
  return {
    // as defines, because index.html needs them too and knows no defaults
    define: Object.fromEntries(
      Object.entries({ ...env, VITE_API_URL, VITE_SITE_URL, VITE_API_ORIGIN }).map(
        ([key, value]) => [`import.meta.env.${key}`, JSON.stringify(value)],
      ),
    ),
    plugins: [
      react(),
      tailwindcss(),
      command === "serve" && {
        // the development server injects inline scripts and styles, which the policy forbids
        name: "no-policy-in-development",
        transformIndexHtml: {
          order: "pre",
          handler: (html: string) => html.replace(/<meta\s+http-equiv[^>]*>/, ""),
        },
      },
    ],
    // the only origin the API accepts by default
    server: { port: 3000, strictPort: true },
    test: {
      environment: "jsdom",
      setupFiles: "./src/test-setup.ts",
      css: true, // or contrast.test.ts reads an empty file
      globals: true,
      restoreMocks: true,
      unstubGlobals: true,
    },
  };
});
