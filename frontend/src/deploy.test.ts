import { expect, test, vi } from "vitest";
import config from "../vite.config";

const LIVE = {
  VITE_API_URL: "https://api.example",
  VITE_SITE_URL: "https://site.example/",
  VITE_MAX_UPLOAD_MB: "10",
};
const build = (env: Record<string, string>) => {
  for (const [key, value] of Object.entries(env)) vi.stubEnv(key, value);
  return config({ command: "build", mode: "live" });
};

test("the build for the live site takes real addresses", () => {
  expect(build(LIVE).define).toMatchObject({
    "import.meta.env.VITE_SITE_URL": '"https://site.example"',
  });
});

test.each([
  ["VITE_API_URL", ""],
  ["VITE_API_URL", "http://localhost:8000"],
  ["VITE_SITE_URL", ""],
  ["VITE_SITE_URL", "https://localhost:8787"],
  ["VITE_SITE_URL", "http://site.example"],
  ["VITE_MAX_UPLOAD_MB", ""],
])("it refuses %s=%s", (key, value) => {
  expect(() => build({ ...LIVE, [key]: value })).toThrow(key);
});
