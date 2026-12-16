// The page Ops of the core plugin ops, framed by the hub at /p/<project>/x/ops/incidents: the sites with their
// heartbeat and probes, the incidents, and at /incidents/OPS-<n> one incident with its timeline, where a writer
// acknowledges it or adds a note that moves its state. Its words are in i18n/<locale>.js.
(function () {
  "use strict";
  var evo = window.evo;
  var page = window.page;
  var el = page.el;
  var t = page.t;

  var STATES = ["open", "acknowledged", "mitigated", "resolved"];
  var NOTE_STATES = ["acknowledged", "mitigated", "resolved"];
  var KINDS = ["opened", "escalated", "firing", "resolved", "reopened", "note", "ack", "agent_handed", "agent_result", "email", "notice", "probe"];
  var SEVERITY_VARIANT = { critical: "danger", warning: "warning", none: "outline" };
  var STATE_VARIANT = { open: "danger", acknowledged: "warning", mitigated: "info", resolved: "success" };

  var root = document.getElementById("page");
  var filters = { site: "", every: false };
  var loading = 0;

  function word(group, key, known) {
    return known.indexOf(key) >= 0 ? t(group + "." + key) : key;
  }

  function severityBadge(severity) {
    return page.badge(word("severity", severity, ["critical", "warning", "none"]), SEVERITY_VARIANT[severity] || "outline", { testid: "ops-severity" });
  }

  function stateBadge(state) {
    return page.badge(word("state", state, STATES), STATE_VARIANT[state] || "outline", { testid: "ops-state" });
  }

  function what(item) {
    return item.site + ": " + item.alertname + (item.service ? " (" + item.service + ")" : "");
  }

  function refOf() {
    var path = (evo.context.location && evo.context.location.path) || "";
    var first = decodeURIComponent(path.replace(/^\/+/, "").split("/")[0] || "");
    return /^OPS-\d+$/i.test(first) ? first.toUpperCase() : null;
  }

  function age(seconds) {
    if (seconds === null || seconds === undefined) return t("sites.never");
    if (seconds < 120) return t("sites.seconds", { count: seconds });
    return t("sites.minutes", { count: Math.floor(seconds / 60) });
  }

  function siteCard(site) {
    var failing = site.probes.filter(function (probe) {
      return probe.ok === false;
    });
    return el("li", { testid: "ops-site" }, [
      el("div", { class: "page-line" }, [
        el("strong", { text: site.title + " (" + site.code + ")" }),
        site.silent ? page.badge(t("sites.silent"), "danger") : null,
        el("span", { class: "evo-small evo-muted", text: t("sites.heartbeat", { age: age(site.heartbeat_age_seconds) }) }),
      ]),
      site.probes.length
        ? el("span", { class: "evo-small evo-muted", text: t("sites.probes", { ok: site.probes.length - failing.length, total: site.probes.length }) })
        : null,
      failing.map(function (probe) {
        return el("span", { class: "evo-small page-wrap", text: probe.url + ": " + (probe.status ? "HTTP " + probe.status : probe.error || "-") });
      }),
      site.open_incidents.length
        ? el(
            "div",
            { class: "page-line" },
            site.open_incidents.map(function (ref) {
              return page.link(page.pagePath("ops", "incidents", ref), { class: "page-link" }, ref);
            }),
          )
        : null,
    ]);
  }

  function siteSection(sites) {
    var body = sites.length
      ? el("ul", { class: "page-list" }, sites.map(siteCard))
      : el("p", { class: "evo-muted", text: t("sites.none") });
    return page.section("ops-sites", t("sites.title"), el("span", { class: "page-count", text: String(sites.length) }), body);
  }

  function filterBar(sites) {
    var options = [el("option", { value: "", selected: !filters.site, text: t("filters.allSites") })].concat(
      sites.map(function (site) {
        return el("option", { value: site.code, selected: filters.site === site.code, text: site.title });
      }),
    );
    var siteSelect = el("select", { id: "ops-site", class: "evo-input", testid: "ops-site-filter", on: { change: function (event) { filters.site = event.target.value; load(); } } }, options);
    var every = el("input", { id: "ops-all", type: "checkbox", checked: filters.every, testid: "ops-all", on: { change: function (event) { filters.every = event.target.checked; load(); } } });
    return el("div", { class: "ops-filters", role: "group", "aria-label": t("filters.label") }, [
      el("label", { for: "ops-site" }, [el("span", { class: "evo-label", text: t("filters.site") }), siteSelect]),
      el("label", { for: "ops-all", class: "ops-check" }, [every, el("span", { text: t("filters.all") })]),
    ]);
  }

  function incidentRow(item) {
    return el("li", { testid: "ops-incident" }, [
      el("div", { class: "page-line" }, [
        page.link(page.pagePath("ops", "incidents", item.ref), { class: "page-link", testid: "ops-ref" }, item.ref),
        severityBadge(item.severity),
        stateBadge(item.state),
        el("span", { class: "page-wrap", text: what(item) }),
        el("span", { class: "page-end" }, page.when(item.opened_at)),
      ]),
      item.instance || item.summary
        ? el("span", { class: "evo-small evo-muted page-wrap", text: [item.instance, item.summary].filter(Boolean).join(" - ") })
        : null,
    ]);
  }

  function showList(token) {
    var query = {};
    if (filters.site) query.site = filters.site;
    if (filters.every) query.all = "true";
    return Promise.all([page.call("sites"), page.call("incidents", { query: query })]).then(
      function (found) {
        if (token !== loading) return;
        var sites = found[0];
        var items = found[1];
        var list = items.length
          ? el("ul", { class: "page-list", testid: "ops-incidents" }, items.map(incidentRow))
          : el("div", { class: "evo-empty", testid: "ops-empty" }, [el("p", { class: "evo-empty-title", text: t(filters.every ? "list.noneAtAll" : "list.none") })]);
        page.fill(root, [
          el("div", { class: "page-head" }, [el("div", null, [el("h1", { text: t("title") }), el("p", { class: "evo-muted", text: t("sub") })])]),
          siteSection(sites),
          filterBar(sites),
          page.section("ops-list", t("list.title"), el("span", { class: "page-count", text: String(items.length) }), list),
        ]);
      },
      function (error) {
        if (token === loading) page.fill(root, page.failed(error, load));
      },
    );
  }

  function noteForm(item) {
    var text = el("textarea", { id: "ops-note", class: "evo-input", rows: 3, testid: "ops-note-text" });
    var state = el(
      "select",
      { id: "ops-note-state", class: "evo-input", testid: "ops-note-state" },
      [el("option", { value: "", text: t("note.keep") })].concat(
        NOTE_STATES.map(function (name) {
          return el("option", { value: name, text: t("state." + name) });
        }),
      ),
    );
    var human = el("input", { id: "ops-note-human", type: "checkbox", testid: "ops-note-human" });
    var error = el("p", { class: "evo-error", role: "alert", hidden: true });
    var send = el("button", { type: "submit", class: "evo-btn evo-btn-primary", testid: "ops-note-send", text: t("note.send") });
    var form = el("form", { class: "evo-stack", testid: "ops-note-form" }, [
      el("label", { for: "ops-note" }, [el("span", { class: "evo-label", text: t("note.label") }), text]),
      el("label", { for: "ops-note-state" }, [el("span", { class: "evo-label", text: t("note.state") }), state]),
      el("label", { for: "ops-note-human", class: "ops-check" }, [human, el("span", { text: t("note.human") })]),
      error,
      el("div", { class: "evo-row evo-row-end" }, [send]),
    ]);
    form.addEventListener("submit", function (event) {
      event.preventDefault();
      if (!text.value.trim()) {
        error.textContent = t("note.empty");
        error.hidden = false;
        return;
      }
      var body = { body: text.value.trim(), needs_human: human.checked };
      if (state.value) body.state = state.value;
      send.disabled = true;
      error.hidden = true;
      page.call("incidents/" + encodeURIComponent(item.ref) + "/notes", { method: "POST", body: body }).then(
        function (shown) {
          evo.toast(t("note.saved"), "success");
          page.fill(root, detail(shown));
        },
        function (cause) {
          send.disabled = false;
          error.textContent = page.failure(cause, { 403: t("note.writer") });
          error.hidden = false;
        },
      );
    });
    return page.section("ops-note-section", t("note.title"), null, form);
  }

  function acknowledge(item) {
    return el("button", {
      type: "button",
      class: "evo-btn",
      testid: "ops-ack",
      text: t("ack.button"),
      on: {
        click: function (event) {
          var button = event.currentTarget;
          button.disabled = true;
          page.call("incidents/" + encodeURIComponent(item.ref) + "/ack", { method: "POST", body: {} }).then(
            function (shown) {
              evo.toast(t("ack.done", { ref: item.ref }), "success");
              page.fill(root, detail(shown));
            },
            function (cause) {
              button.disabled = false;
              evo.toast(page.failure(cause, { 403: t("note.writer") }), "error");
            },
          );
        },
      },
    });
  }

  function facts(item) {
    var rows = [
      [t("facts.site"), item.site],
      [t("facts.service"), item.service || "-"],
      [t("facts.instance"), item.instance || "-"],
      [t("facts.summary"), item.summary || "-"],
      [t("facts.opened"), page.when(item.opened_at)],
      [t("facts.resolved"), item.resolved_at ? page.when(item.resolved_at) : "-"],
      [t("facts.acknowledged"), item.acknowledged_by || "-"],
      [t("facts.runs"), item.agent_runs.length ? item.agent_runs.map(function (run) { return "#" + run; }).join(", ") : "-"],
    ];
    return el(
      "dl",
      { class: "ops-facts" },
      rows.map(function (row) {
        return [el("dt", { class: "evo-small evo-muted", text: row[0] }), el("dd", { class: "page-wrap" }, row[1])];
      }),
    );
  }

  function timeline(events) {
    if (!events.length) return el("p", { class: "evo-muted", text: t("timeline.none") });
    return el(
      "ol",
      { class: "page-list", testid: "ops-timeline" },
      events.map(function (event) {
        return el("li", { testid: "ops-event" }, [
          el("div", { class: "page-line" }, [
            page.badge(word("kind", event.kind, KINDS), "outline"),
            event.state ? stateBadge(event.state) : null,
            el("span", { class: "evo-small", text: event.actor }),
            el("span", { class: "page-end" }, page.when(event.at)),
          ]),
          event.body ? el("span", { class: "page-wrap", text: event.body }) : null,
        ]);
      }),
    );
  }

  function alerts(found) {
    if (!found.length) return null;
    return page.section(
      "ops-alerts",
      t("alerts.title"),
      el("span", { class: "page-count", text: String(found.length) }),
      el(
        "ul",
        { class: "page-list" },
        found.map(function (alert) {
          return el("li", null, [
            el("div", { class: "page-line" }, [
              page.badge(t("alerts." + (alert.status === "firing" ? "firing" : "resolved")), alert.status === "firing" ? "danger" : "success"),
              severityBadge(alert.severity),
              el("code", { class: "evo-small", text: alert.fingerprint }),
            ]),
            alert.summary ? el("span", { class: "evo-small page-wrap", text: alert.summary }) : null,
          ]);
        }),
      ),
    );
  }

  function detail(item) {
    var writer = page.canWrite();
    return [
      page.link(page.pagePath("ops", "incidents"), { class: "page-link evo-small", testid: "ops-back" }, t("back")),
      el("div", { class: "page-head" }, [
        el("div", null, [
          el("h1", null, [el("span", { text: item.ref }), severityBadge(item.severity), stateBadge(item.state)]),
          el("p", { class: "page-wrap", text: what(item) }),
        ]),
        writer && item.state === "open" ? acknowledge(item) : null,
      ]),
      page.section("ops-facts", t("facts.title"), null, facts(item)),
      writer ? noteForm(item) : null,
      page.section("ops-timeline-section", t("timeline.title"), el("span", { class: "page-count", text: String(item.timeline.length) }), timeline(item.timeline)),
      alerts(item.alerts),
    ];
  }

  function showOne(ref, token) {
    return page.call("incidents/" + encodeURIComponent(ref)).then(
      function (item) {
        if (token === loading) page.fill(root, detail(item));
      },
      function (error) {
        if (token === loading) page.fill(root, page.failed(error, load));
      },
    );
  }

  function load() {
    loading += 1;
    var token = loading;
    var ref = refOf();
    root.setAttribute("data-testid", ref ? "ops-incident-page" : "ops-incidents-page");
    root.setAttribute("aria-busy", "true");
    var done = ref ? showOne(ref, token) : showList(token);
    return done.then(function () {
      if (token === loading) root.removeAttribute("aria-busy");
    });
  }

  evo.ready.then(function () {
    document.title = t("title");
    load();
    evo.on("location", function () {
      load();
    });
  });
})();
