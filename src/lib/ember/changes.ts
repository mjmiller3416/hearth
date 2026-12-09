// What Ember changed WITHOUT a screen's own turn to tell it. SERVER-ONLY.
//
// A write made during a screen's turn reaches that screen as a `changed` event
// on the turn's stream. A write from a Voice PE puck has no such stream: the
// hub never saw the turn (docs/ember-satellite.md). So the areas it touched
// are stamped here, every screen reads the stamps along with its timers poll
// (every 20 seconds), and a screen refetches the areas whose stamp moved.
//
// In memory only. A restart forgets the stamps, which costs nothing: each
// source's own poll catches up.

const store = globalThis as unknown as { __hearthEmberChanged?: Record<string, number> };

/** Stamp these areas ("shopping", "calendar", ...) as changed just now. */
export function noteChanged(areas: string[]): void {
  const stamps = (store.__hearthEmberChanged ??= {});
  const now = Date.now();
  // Never the same stamp twice, or two writes in one millisecond would look like one.
  for (const area of areas) stamps[area] = Math.max(now, (stamps[area] ?? 0) + 1);
}

/** When each area was last changed that way (ms since the epoch); areas never changed are absent. */
export function changedStamps(): Record<string, number> {
  return { ...(store.__hearthEmberChanged ?? {}) };
}
