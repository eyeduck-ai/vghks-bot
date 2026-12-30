"use strict";

// Backdrop clicks are retargeted to the dialog. Require the pointer to start
// and finish outside its rectangle so dragging from content does not dismiss it.
(() => {
  let outsideStart = null;
  const outside = (dialog, event) => {
    const box = dialog.getBoundingClientRect();
    return event.clientX < box.left || event.clientX > box.right ||
      event.clientY < box.top || event.clientY > box.bottom;
  };
  document.addEventListener("pointerdown", event => {
    const dialog = event.target;
    outsideStart = !event.defaultPrevented && event.button === 0 && event.isPrimary &&
      dialog instanceof HTMLDialogElement && dialog.open && dialog.dataset.backdrop !== "keep" &&
      outside(dialog, event) ? dialog : null;
  });
  document.addEventListener("click", event => {
    const dialog = outsideStart;
    outsideStart = null;
    if (!dialog?.open || event.defaultPrevented || event.target !== dialog || !outside(dialog, event)) return;
    // Give a busy or protected dialog the same veto as a keyboard dismissal.
    if (dialog.requestClose) dialog.requestClose();
    else if (dialog.dispatchEvent(new Event("cancel",{cancelable:true})) && dialog.open) dialog.close();
  });
  document.addEventListener("pointercancel", () => { outsideStart = null; });
})();
