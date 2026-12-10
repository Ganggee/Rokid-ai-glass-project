// Use the documented key-up codes. GlobalHook is diagnostic only.
export function stepSelection(index, direction, count) {
  return (Math.min(index, count - 1) + direction + count) % count;
}

export function acceptEnter(page) {
  const now = Date.now();
  if (page.lastEnterAt !== undefined && now - page.lastEnterAt < 350) return false;
  page.lastEnterAt = now;
  return true;
}

// Touchpad menu for a page that lists its choices per view as [label, method, arg] (same model as the
// inventory / agent pages). Up/Down moves the highlighted choice ('› label' on the HUD and the row/button whose
// label matches), Enter runs it. The position is remembered per view so Back can restore it.
export function handleMenuKey(page, event, options) {
  const code = event && event.code;
  if (!['ArrowUp', 'ArrowDown', 'Enter'].includes(code)) return false;
  if (event.preventDefault) event.preventDefault();
  if (!options || !options.length) return true;
  const view = page.data.view;
  const highlighted = page.keyView === view && !!page.data.keySelection;
  const active = highlighted ? page.keyIndex : 0;
  // Nothing highlighted yet: the first Down shows the first choice and the first Up the last one.
  if (code === 'Enter') page.keyIndex = Math.min(active, options.length - 1);
  else if (!highlighted) page.keyIndex = code === 'ArrowUp' ? options.length - 1 : 0;
  else page.keyIndex = stepSelection(active, code === 'ArrowUp' ? -1 : 1, options.length);
  page.keyView = view;
  page.keyMemory = Object.assign({}, page.keyMemory, { [view]: page.keyIndex });
  const [label, method, arg] = options[page.keyIndex];
  page.setData({ keySelection: label });
  // Return the action's promise so callers (and the logic harness) can await async work.
  if (code === 'Enter' && acceptEnter(page)) return Promise.resolve(page[method](arg)).then(() => true);
  return true;
}

// Switch view and put the highlight back where it was the last time this view was shown (or clear it).
export function showView(page, view, patch, options) {
  const remembered = page.keyMemory && page.keyMemory[view];
  page.setData(Object.assign({ view }, patch || {}));
  const opts = options ? options() : [];
  if (remembered !== undefined && opts.length) {
    page.keyView = view;
    page.keyIndex = Math.min(remembered, opts.length - 1);
    page.setData({ keySelection: opts[page.keyIndex][0] });
  } else {
    page.keyView = view;
    page.keyIndex = 0;
    page.setData({ keySelection: '' });
  }
}
