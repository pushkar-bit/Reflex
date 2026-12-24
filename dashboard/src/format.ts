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
