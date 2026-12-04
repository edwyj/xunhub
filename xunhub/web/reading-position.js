(() => {
  function viewport(scroller) {
    return scroller === document.scrollingElement
      ? {top: 0, bottom: window.innerHeight} : scroller.getBoundingClientRect();
  }

  function capture(list, scroller, keyAttribute) {
    const scroll = scroller.scrollTop;
    const offsets = [];
    if (scroll > 0) {
      const {top, bottom} = viewport(scroller);
      for (const row of list.querySelectorAll(`[${keyAttribute}]`)) {
        const bounds = row.getBoundingClientRect();
        if (bounds.top >= bottom) break;
        if (bounds.bottom > top) offsets.push([row.getAttribute(keyAttribute), bounds.top - top]);
      }
    }
    return {scroll, offsets};
  }

  function restore(list, scroller, keyAttribute, position) {
    if (!Number.isFinite(position?.scroll) || !Array.isArray(position.offsets)) return;
    let {scroll} = position;
    if (position.offsets.length) {
      const rows = new Map(Array.from(list.querySelectorAll(`[${keyAttribute}]`), row => [row.getAttribute(keyAttribute), row]));
      const {top} = viewport(scroller);
      for (const [key, offset] of position.offsets) {
        const row = rows.get(key);
        if (!row) continue;
        scroll = scroller.scrollTop + row.getBoundingClientRect().top - top - offset;
        break;
      }
    }
    scroller.scrollTop = scroll;
  }

  function replace(list, children, scroller, keyAttribute) {
    const position = capture(list, scroller, keyAttribute);
    list.replaceChildren(...children);
    restore(list, scroller, keyAttribute, position);
  }

  window.XunhubReadingPosition = {capture, restore, replace};
})();
