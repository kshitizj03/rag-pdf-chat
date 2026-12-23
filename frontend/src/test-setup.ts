// What jsdom doesn't have. A test sets `wide` to false for a small screen.
export const screenSize = { wide: true };

window.matchMedia = () =>
  ({
    get matches() {
      return screenSize.wide;
    },
    addEventListener() {},
    removeEventListener() {},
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
