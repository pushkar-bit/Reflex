import test from "node:test";
import assert from "node:assert/strict";

// Mirror pure formatting contract tested independently of Vite bundler.
function fmtMs(val) {
  if (val === null || val === undefined || Number.isNaN(val)) return "—";
  return `${val.toFixed(1)} ms`;
}

function stateBadgeClass(state) {
  if (state === "STOPPED") return "danger";
  if (state === "PAUSED" || state === "AWAITING_APPROVAL") return "warn";
  return "ok";
}

function filterEvents(events, category) {
  return category === "all" ? events : events.filter((e) => e.category === category);
}

function appendEventPerCategory(events, incoming, perceptionCap = 60, defaultCap = 100) {
  if (incoming.event_id && events.some((e) => e.event_id === incoming.event_id)) {
    return events;
  }
  const byCat = new Map();
  for (const evt of events) {
    const bucket = byCat.get(evt.category) ?? [];
    bucket.push(evt);
    byCat.set(evt.category, bucket);
  }
  const target = byCat.get(incoming.category) ?? [];
  target.push(incoming);
  byCat.set(incoming.category, target);

  const merged = [];
  for (const [cat, bucket] of byCat.entries()) {
    const cap = cat === "perception" ? perceptionCap : defaultCap;
    merged.push(...(bucket.length > cap ? bucket.slice(bucket.length - cap) : bucket));
  }
  merged.sort((a, b) => (a.monotonic_ns ?? 0) - (b.monotonic_ns ?? 0));
  return merged;
}

test("fmtMs formats valid latencies and handles missing values", () => {
  assert.equal(fmtMs(null), "—");
  assert.equal(fmtMs(undefined), "—");
  assert.equal(fmtMs(12.34), "12.3 ms");
});

test("stateBadgeClass maps critical states accurately", () => {
  assert.equal(stateBadgeClass("STOPPED"), "danger");
  assert.equal(stateBadgeClass("PAUSED"), "warn");
  assert.equal(stateBadgeClass("AWAITING_APPROVAL"), "warn");
  assert.equal(stateBadgeClass("PLANNING"), "ok");
});

test("filterEvents isolates requested category", () => {
  const sample = [
    { category: "state", id: 1 },
    { category: "voice", id: 2 },
  ];
  assert.equal(filterEvents(sample, "all").length, 2);
  assert.deepEqual(filterEvents(sample, "voice"), [{ category: "voice", id: 2 }]);
});

test("appendEventPerCategory protects inference events from perception flood", () => {
  let events = appendEventPerCategory([], {
    event_id: "inf-1",
    category: "inference",
    monotonic_ns: 1,
  });
  for (let i = 0; i < 300; i++) {
    events = appendEventPerCategory(events, {
      event_id: `p-${i}`,
      category: "perception",
      monotonic_ns: i + 2,
    });
  }
  const inf = filterEvents(events, "inference");
  const perc = filterEvents(events, "perception");
  assert.equal(inf.length, 1);
  assert.equal(inf[0].event_id, "inf-1");
  assert.equal(perc.length, 60);
});
