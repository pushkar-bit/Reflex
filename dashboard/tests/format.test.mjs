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
