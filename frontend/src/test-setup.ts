// What jsdom doesn't have. A test sets `wide` to false for a small screen.
export const screenSize = { wide: true };
const listeners = new Set<() => void>();

/** While the screen is shown. Call it in act(). */
export function resize(wide: boolean) {
  screenSize.wide = wide;
  for (const listener of listeners) listener();
}

window.matchMedia = () =>
  ({
    get matches() {
      return screenSize.wide;
    },
    addEventListener: (_: string, listener: () => void) => listeners.add(listener),
    removeEventListener: (_: string, listener: () => void) => listeners.delete(listener),
  }) as unknown as MediaQueryList;

Element.prototype.scrollIntoView = () => {};

HTMLElement.prototype.hidePopover = function () {
  this.dispatchEvent(Object.assign(new Event("toggle"), { newState: "closed" }));
};

HTMLDialogElement.prototype.showModal = function () {
  this.open = true;
};
HTMLDialogElement.prototype.close = function () {
  this.open = false;
  this.dispatchEvent(new Event("close"));
};
