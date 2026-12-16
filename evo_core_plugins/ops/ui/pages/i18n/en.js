// The words of the core plugin ops's page in English.
evo.messages("en", {
  "title": "Ops",
  "sub": "The incidents of the project's sites, from their Alertmanager and the hub's own checks.",
  "back": "All incidents",
  "common": { "retry": "Try again" },
  "severity": { "critical": "Critical", "warning": "Warning", "none": "Info" },
  "state": { "open": "Open", "acknowledged": "Acknowledged", "mitigated": "Mitigated", "resolved": "Resolved" },
  "kind": {
    "opened": "Opened",
    "escalated": "Escalated",
    "firing": "Firing",
    "resolved": "Resolved",
    "reopened": "Reopened",
    "note": "Note",
    "ack": "Acknowledged",
    "agent_handed": "Handed to the agent",
    "agent_result": "Agent run",
    "email": "Mail",
    "notice": "Notice",
    "probe": "Probe"
  },
  "sites": {
    "title": "Sites",
    "none": "No site in the config of plugin ops yet.",
    "silent": "Silent",
    "heartbeat": "Last Watchdog {age}",
    "never": "never",
    "seconds": "{count, plural, one {# second ago} other {# seconds ago}}",
    "minutes": "{count, plural, one {# minute ago} other {# minutes ago}}",
    "probes": "Probes {ok} of {total} OK"
  },
  "filters": { "label": "Filter the incidents", "site": "Site", "allSites": "All sites", "all": "Resolved too" },
  "list": { "title": "Incidents", "none": "No open incident.", "noneAtAll": "No incident yet." },
  "facts": {
    "title": "Incident",
    "site": "Site",
    "service": "Service",
    "instance": "Instance",
    "summary": "Summary",
    "opened": "Opened",
    "resolved": "Resolved",
    "acknowledged": "Acknowledged by",
    "runs": "Agent runs"
  },
  "timeline": { "title": "Timeline", "none": "Nothing on the timeline yet." },
  "alerts": { "title": "Alerts", "firing": "Firing", "resolved": "Resolved" },
  "ack": { "button": "Acknowledge", "done": "{ref} acknowledged" },
  "note": {
    "title": "Add a note",
    "label": "What was done or found",
    "state": "Move it to",
    "keep": "Keep its state",
    "human": "Tell the project's admins a person is needed",
    "send": "Add the note",
    "saved": "Note added",
    "empty": "Write the note first.",
    "writer": "Only a writer of the project adds notes."
  }
});
