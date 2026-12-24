export function fmtMs(val: number | null | undefined): string {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  return `${val.toFixed(1)} ms`;
}

export function fmtCost(usd: number | null | undefined): string {
  if (usd === null || usd === undefined || Number.isNaN(usd)) return "—";
  return `$${usd.toFixed(5)}`;
}

export function stateBadgeClass(state: string | undefined): string {
  if (state === "STOPPED") return "danger";
  if (state === "PAUSED" || state === "AWAITING_APPROVAL") return "warn";
  return "ok";
}

export function filterEventsByCategory<T extends { category: string }>(
  events: T[],
  category: string
): T[] {
  if (category === "all") return events;
  return events.filter((e) => e.category === category);
}

export function appendEventPerCategory<
  T extends { category: string; event_id?: string; monotonic_ns?: number }
>(
  events: T[],
  incoming: T,
  perceptionCap = 60,
  defaultCap = 100
): T[] {
  if (incoming.event_id && events.some((e) => e.event_id === incoming.event_id)) {
    return events;
  }
  const byCat = new Map<string, T[]>();
  for (const evt of events) {
    const bucket = byCat.get(evt.category) ?? [];
    bucket.push(evt);
    byCat.set(evt.category, bucket);
  }
  const target = byCat.get(incoming.category) ?? [];
  target.push(incoming);
  byCat.set(incoming.category, target);

  const merged: T[] = [];
  for (const [cat, bucket] of byCat.entries()) {
    const cap = cat === "perception" ? perceptionCap : defaultCap;
    const trimmed = bucket.length > cap ? bucket.slice(bucket.length - cap) : bucket;
    merged.push(...trimmed);
  }
  merged.sort((a, b) => (a.monotonic_ns ?? 0) - (b.monotonic_ns ?? 0));
  return merged;
}

export function turnStatusBadgeClass(status: string | undefined): string {
  if (status === "error") return "danger";
  if (
    status === "paused" ||
    status === "stale_rejected" ||
    status === "awaiting_approval" ||
    status === "awaiting_model"
  ) {
    return "warn";
  }
  return "ok";
}
