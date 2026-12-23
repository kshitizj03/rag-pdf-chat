import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { loadEnv } from "vite";
import { defineConfig } from "vitest/config";

const DEFAULTS = { VITE_API_URL: "http://localhost:8000", VITE_MAX_UPLOAD_MB: "20" };

export default defineConfig(({ command, mode }) => {
  // as defines, because index.html also needs the API's address and knows no defaults
  const env = Object.entries({ ...DEFAULTS, ...loadEnv(mode, ".", "VITE_") });
  return {
    define: Object.fromEntries(
      env.map(([key, value]) => [`import.meta.env.${key}`, JSON.stringify(value)]),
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
    test: { environment: "jsdom", globals: true, restoreMocks: true, unstubGlobals: true },
  };
});
