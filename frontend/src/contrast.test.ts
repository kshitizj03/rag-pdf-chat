import { expect, test } from "vitest";
import css from "./index.css?raw";

type Colours = Record<string, string>;

const [, light, dark] =
  /@theme \{(.*?)\n\}.*?prefers-color-scheme: dark\) \{\s*:root \{(.*?)\}/s.exec(css) ?? [];
const read = (block = ""): Colours =>
  Object.fromEntries(
    [...block.matchAll(/--color-([\w-]+): (#[0-9a-f]{6});/g)].map(([, name, hex]) => [name, hex]),
  );
const fixed = (name: string) => new RegExp(`--${name}: (#[0-9a-f]{6});`).exec(css)?.[1] ?? "";
const both = { marker: fixed("color-marker"), "on-marker": fixed("on-marker") };
const LIGHT: Colours = { ...read(light), ...both };
const DARK: Colours = { ...read(dark), ...both };

// Text needs 4.5 and the edge of a control or a focus ring 3. Edges only use pairs that are text too.
test.each([
  ["ink", "paper"],
  ["ink", "panel"],
  ["muted", "paper"],
  ["muted", "panel"],
  ["problem", "paper"],
  ["problem", "panel"],
  ["paper", "ink"], // the open citation, light mode's main button
  ["on-marker", "marker"],
  ["desk-ink", "desk"],
  ["desk-muted", "desk"],
])("%s on %s can be read in both modes", (front, back) => {
  expect(contrast(LIGHT[front], LIGHT[back])).toBeGreaterThanOrEqual(4.5);
  expect(contrast(DARK[front], DARK[back])).toBeGreaterThanOrEqual(4.5);
});

test("dark mode's main button stands out from the background", () => {
  expect(contrast(DARK.marker, DARK.paper)).toBeGreaterThanOrEqual(3);
});

test("the line of a highlight stands out from the page", () => {
  expect(contrast(fixed("mark-line"), "#ffffff")).toBeGreaterThanOrEqual(3);
});

/** As WCAG 2 defines it. */
function contrast(a = "", b = ""): number {
  const [bright, dim] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (bright + 0.05) / (dim + 0.05);
}

function luminance(hex: string): number {
  const [r, g, b] = [1, 3, 5].map((at) => {
    const part = Number.parseInt(hex.slice(at, at + 2), 16) / 255;
    return part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
