const { test } = require("node:test");
const assert = require("node:assert/strict");
const { readFileSync } = require("node:fs");
const path = require("node:path");
const { JSDOM } = require("jsdom");
const dir = path.resolve(__dirname, "../../evo_core_plugins/ops/ui/pages");
const tick = () => new Promise((resolve) => setImmediate(resolve));
const plain = (value) => JSON.parse(JSON.stringify(value));

const summary = {
  ref: "OPS-3",
  site: "lumen",
  alertname: "EvoDiskFull",
  service: "django-web",
  instance: "web-1:9100",
  severity: "critical",
  state: "open",
  summary: "Disk / is 93% full",
  opened_at: "2026-12-16T08:33:00Z",
  updated_at: "2026-12-16T08:33:00Z",
  resolved_at: null,
  acknowledged_at: null,
  acknowledged_by: null,
  agent_runs: [4812],
};
const incident = {
  ...summary,
  link: "/p/northwind/x/ops/incidents/OPS-3",
  alerts: [
    {
      fingerprint: "a1b2c3",
      status: "firing",
      severity: "critical",
      summary: "Disk / is 93% full",
      starts_at: null,
      ends_at: null,
    },
  ],
  timeline: [
    { id: 1, at: "2026-12-16T08:33:00Z", kind: "opened", actor: "alertmanager", body: "Nghiêm trọng", state: "open", run_id: null },
    { id: 2, at: "2026-12-16T08:33:01Z", kind: "agent_handed", actor: "hub", body: "run 4812", state: null, run_id: 4812 },
  ],
};
const sites = [
  {
    code: "lumen",
    title: "Lumen College",
    heartbeat_at: "2026-12-16T08:32:00Z",
    heartbeat_age_seconds: 400,
    heartbeat_minutes: 5,
    silent: true,
    probes: [{ url: "https://lms.lumen.example.org/healthz", expected: 200, ok: false, failures: 2, status: 502, error: null, checked_at: null }],
    open_incidents: ["OPS-3"],
  },
];

async function boot({ role = "writer", location = { path: "", query: {} }, locale = "en" } = {}) {
  const dom = new JSDOM('<main id="page"></main>', { runScripts: "outside-only", url: "https://hub.example.org" });
  const { window } = dom;
  const calls = [];
  const words = {};
  window.evo = {
    context: { project: "northwind", viewer: { role }, locale, location },
    ready: Promise.resolve(),
    messages(lang, value) {
      words[lang] = value;
    },
    t(key, vars) {
      let value = key.split(".").reduce((o, k) => o?.[k], words[locale]) || key;
      for (const [name, val] of Object.entries(vars || {})) value = value.replaceAll("{" + name + "}", val);
      return value;
    },
    on() {},
    navigate() {
      return Promise.resolve();
    },
    toast() {
      return Promise.resolve();
    },
    route(url, options) {
      calls.push({ url, options });
      if (/[?#]/.test(url)) return Promise.reject(new Error("route query belongs in options.query"));
      if (url === "sites") return Promise.resolve({ status: 200, body: sites });
      if (url === "incidents") return Promise.resolve({ status: 200, body: [summary] });
      if (url.endsWith("/notes")) return Promise.resolve({ status: 200, body: { ...incident, state: options.body.state || "open" } });
      return Promise.resolve({ status: 200, body: incident });
    },
  };
  for (const file of ["i18n/en.js", "i18n/vi.js", "common.js", "incidents.js"]) {
    window.eval(readFileSync(path.join(dir, file), "utf8"));
  }
  await tick();
  await tick();
  return { window, doc: window.document, calls };
}

test("the list shows the sites with their heartbeat and probes, and the open incidents", async () => {
  const { doc, calls } = await boot();
  assert.deepEqual(
    calls.map((call) => call.url),
    ["sites", "incidents"],
  );
  const site = doc.querySelector('[data-testid="ops-site"]').textContent;
  assert.match(site, /Lumen College \(lumen\)/);
  assert.match(site, /Silent/);
  assert.match(site, /healthz: HTTP 502/);
  const row = doc.querySelector('[data-testid="ops-incident"]').textContent;
  assert.match(row, /OPS-3/);
  assert.match(row, /lumen: EvoDiskFull \(django-web\)/);
  assert.equal(doc.querySelector('[data-testid="ops-ref"]').getAttribute("href"), "/p/northwind/x/ops/incidents/OPS-3");
});

test("the resolved switch asks for every incident", async () => {
  const { doc, calls, window } = await boot();
  const box = doc.querySelector('[data-testid="ops-all"]');
  box.checked = true;
  box.dispatchEvent(new window.Event("change"));
  await tick();
  assert.deepEqual(plain(calls.at(-1).options.query), { all: "true" });
});

test("an incident shows its facts and timeline, and a writer acknowledges it or adds a note", async () => {
  const { doc, calls, window } = await boot({ location: { path: "/ops-3", query: {} } });
  assert.equal(calls[0].url, "incidents/OPS-3");
  assert.equal(doc.querySelectorAll('[data-testid="ops-event"]').length, 2);
  assert.match(doc.body.textContent, /Handed to the agent/);
  assert.ok(doc.querySelector('[data-testid="ops-ack"]'));
  doc.querySelector('[data-testid="ops-note-text"]').value = "df -h: / at 93%";
  doc.querySelector('[data-testid="ops-note-state"]').value = "mitigated";
  doc.querySelector('[data-testid="ops-note-form"]').dispatchEvent(new window.Event("submit", { cancelable: true }));
  await tick();
  const sent = calls.at(-1);
  assert.equal(sent.url, "incidents/OPS-3/notes");
  assert.deepEqual(plain(sent.options), { method: "POST", body: { body: "df -h: / at 93%", needs_human: false, state: "mitigated" } });
});

test("a reader reads an incident without the writer's actions, in Vietnamese too", async () => {
  const { doc } = await boot({ role: "reader", location: { path: "/OPS-3", query: {} }, locale: "vi" });
  assert.equal(doc.querySelector('[data-testid="ops-ack"]'), null);
  assert.equal(doc.querySelector('[data-testid="ops-note-form"]'), null);
  assert.match(doc.body.textContent, /Nghiêm trọng/);
  assert.match(doc.body.textContent, /Dòng thời gian/);
});
