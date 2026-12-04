'use strict';

(() => {
  if (typeof HTMLDialogElement !== 'function') return;

  let armed = null;

  function isBackdrop(dialog, event) {
    if (!(dialog instanceof HTMLDialogElement) || !dialog.open || event.target !== dialog) return false;
    if (event.detail === 0 && event.clientX === 0 && event.clientY === 0) return false;
    const rect = dialog.getBoundingClientRect();
    return (
      event.clientX < rect.left ||
      event.clientX > rect.right ||
      event.clientY < rect.top ||
      event.clientY > rect.bottom
    );
  }

  document.addEventListener('pointerdown', event => {
    armed = isBackdrop(event.target, event) ? event.target : null;
  });

  document.addEventListener('click', event => {
    const dialog = event.target;
    const matched = armed && dialog === armed && isBackdrop(dialog, event);
    armed = null;
    if (!matched) return;
    const cancel = new Event('cancel', {cancelable: true});
    if (dialog.dispatchEvent(cancel) && dialog.open) {
      dialog.close();
    }
  });

  const nativeShowModal = HTMLDialogElement.prototype.showModal;
  HTMLDialogElement.prototype.showModal = function showModalWithScrollReset() {
    nativeShowModal.apply(this, arguments);
    this.scrollTop = 0;
  };
})();
