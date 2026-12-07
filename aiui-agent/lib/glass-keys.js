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
