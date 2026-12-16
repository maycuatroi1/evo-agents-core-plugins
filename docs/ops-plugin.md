# The core plugin ops: alerts of a site as incidents, with mail and an on-call agent

The plugin **ops** takes the alerts a site's Alertmanager sends to a public webhook of the hub and keeps each incident
as a ticket, `OPS-<n>`, with a timeline in its own tables. The project's admins get a notice of the hub, the operators
of the site get a mail through Mailgun, and a new critical incident goes to the plugin's own agent type `oncall`, which
diagnoses it by the project's runbook. A job checks every minute that each site still sends its Watchdog and that the
URLs it lists answer. Its code is `evo_core_plugins/ops`; it asks for API 1.12 of `core_plugin_api` and does nothing in
a project until an admin of the project enables it there.

## The webhook (seam ops-alert-webhook)

The harness that runs the sites owns this contract; the plugin consumes it and does not change it.

- `POST {hub}/v1/hooks/ops/{project}/alertmanager/{site}`, `Authorization: Bearer <token>`, where token = lowercase
  hex of HMAC-SHA256(key = the config's `webhook_secret` as UTF-8, message = f"{project}:{site}" as UTF-8). Compare in
  constant time. Any refusal (no/bad token, project not enabling ops, site not in config `sites`, secret unset)
  answers 404 and writes nothing. Body at most 1 MiB (413), at most 120 requests per minute per project+site (429,
  in-process counter is fine). Success: 202 `{"accepted": <alerts read>, "incidents": [<refs touched>]}`.
- Body is Alertmanager's webhook JSON, `version` "4": `status`, `groupKey`, `commonLabels`, `commonAnnotations`,
  `externalURL`, `alerts[]` each with `status` (firing|resolved), `labels`, `annotations`, `startsAt`, `endsAt`,
  `fingerprint`. Labels the school stack sets: `alertname`, `severity` (warning|critical|none), `service`,
  `instance`, `school`; annotations `summary`, `level`.
- An alert with alertname `Watchdog` only records the site's heartbeat (time it arrived); it never makes an incident.

A body that is no JSON object is a 422, also with nothing written. The rate counter lives in each api process of the
hub. The route is outside the hub's OpenAPI document (`include_in_schema=False`).

An Alertmanager receiver for a site:

```yaml
receivers:
  - name: hub
    webhook_configs:
      - url: https://hub.example.org/v1/hooks/ops/northwind/alertmanager/lumen
        send_resolved: true
        http_config:
          authorization:
            type: Bearer
            credentials_file: /etc/alertmanager/hub-token
```

## Incidents

An incident's key is site, alertname, service and instance; the level is left out, so a warning that turns critical
escalates the same ticket. A firing alert opens the incident of its key or updates it, keeping each fingerprint with
its status, level, start, end and summary. The incident's level is the highest of its firing alerts, and it resolves
when none of them fires. The same key firing again within 30 minutes of the incident resolving reopens it; later, it
opens a new one. An alert that resolves after a person or the agent resolved its incident stops firing on that
incident and reopens nothing.

| Field | What it holds |
| --- | --- |
| ref | `OPS-<n>`, the next number of the project, never given again |
| `state` | `open`, `acknowledged`, `mitigated` or `resolved` |
| `severity` | `critical`, `warning` or `none`; an unknown or missing level counts as `warning`, `info` as `none` |
| `agent_runs` | the runs of the on-call agent handed the incident |
| timeline | each event with its time, kind, actor and words: `opened`, `escalated`, `firing`, `resolved`, `reopened`, `note`, `ack`, `agent_handed`, `agent_result`, `email`, `notice`, `probe`; the actor a member's login, `alertmanager`, `hub` or `agent` |

A level that rises sets an acknowledged or mitigated incident back to open. An incident of level `none` is kept but
tells nobody and goes to no agent.

## The job watch

Every minute (`* * * * *`), for each project that enables the plugin and each site of its config:

- **Silence.** Once a site has sent a Watchdog, a last one older than the site's `heartbeat_minutes` (5 by default)
  opens a critical incident `OpsSiteSilent` (service `monitoring`). The next Watchdog resolves it, through the webhook
  or the next tick.
- **Probes.** Each URL of the site's `probes` is fetched, all of them at once, with its `timeout` (10 seconds by
  default, 30 at most) and no redirect followed. A status other than `status` (200 by default), or no answer, twice in
  a row opens a critical `OpsProbeFailed` whose instance is the URL; the next success resolves it.
- **Reminders.** A critical incident still `open` (nobody acknowledged it) is told again every 30 minutes.
- **Mail.** The mail left due is sent, the tick stopping after 90 seconds so the job ends well within its 120.

## Notices and mail

The project's admins get the notice `ops_incident` when an incident opens, escalates, reopens, resolves or waits
(reminder), and `ops_needs_human` when the on-call agent cannot take it, its run fails, or a note asks for a person.
Each links to the incident's page; its words are Vietnamese, such as `OPS-3 [Nghiêm trọng] lumen: EvoDiskFull
(django-web)`.

Mail goes through the Mailgun HTTP API (`POST {mailgun_base_url}/v3/{mailgun_domain}/messages`, basic auth
`api:<key>`, the fields `from`, `to`, `subject` and `text`) to `mail_to` and the site's `emails`. The subject reads
`[Nghiêm trọng] lumen: EvoDiskFull (django-web)`, `[Cảnh báo] ...`, or `[Đã hết] ...` once it resolves. The body
names the ref, alertname, level, site, instance, service, summary, times and the link of the ticket, and nothing else:
no other label value, no other annotation.

- An incident gets at most one mail every 30 minutes, unless its level changed since the last one or it resolved.
- A site gets at most 20 mails in an hour.
- A mail that waits on either rule, or that Mailgun refused, stays due: the next tick of the job sends it. A failure
  is logged and never reaches the webhook's answer.
- A project without `mailgun_api_key` and `mailgun_domain`, or a site with nobody to mail, sends none.

## The on-call agent

The agent type `oncall` (profile handle `oncall`, title On-call) handles one incident of a production site: it reads
it with `ops__incident`, follows the project's runbook skill `ops-incident` in its harness repo, diagnoses first, does
only the safe actions the runbook lists, records every command it ran and what it found with `ops__note`, and sets the
state mitigated or resolved when it is done. Anything else (a deploy, a config change, data, a deletion) it asks a
person with `evo-agents worker ask` and waits.

A new critical incident is handed to it once with `hand_task` and 30 minutes of agent time; a warning one too when
`auto_warning` is true; none when `auto_agent` is false. A hand the hub refuses (the type is not enabled, its daily
cap is spent) goes on the timeline and sends `ops_needs_human`. The end of a run (`task.result`) goes on the timeline,
once per run; a failed run sends `ops_needs_human`. A core plugin hands its own type tasks without `runs:dispatch`, so
the plugin asks for no permission.

```sh
evo-agents hub plugin agent-type enable ops oncall --project northwind --run-as ada --daily-usd 20
```

The tools on the hub's `/mcp` act for the caller, as editorial's do: `ops__incidents` (the incidents not resolved, of
a site or in a state; `all` for every one), `ops__incident` (one, with its alerts and timeline), `ops__note` (a note,
with an optional state `acknowledged`, `mitigated` or `resolved` and `needs_human`; writer) and `ops__resolve`
(writer). A note from the on-call agent's own run carries the actor `agent`.

## Config

Secrets are top-level fields, as the hub seals them.

| Field | Meaning |
| --- | --- |
| `webhook_secret` | x-secret; the key each site's token is derived from |
| `sites` | each `{code, title, emails[], heartbeat_minutes, probes[{url, status, timeout}]}` |
| `mailgun_api_key` | x-secret |
| `mailgun_domain` | the sending domain |
| `mailgun_base_url` | `https://api.mailgun.net` by default; `https://api.eu.mailgun.net` for an EU account |
| `mail_from` | the sender; `ops@<mailgun_domain>` when unset |
| `mail_to` | who gets every site's mail |
| `auto_agent` | true by default |
| `auto_warning` | false by default |

```sh
evo-agents hub plugin enable ops --project northwind
evo-agents hub plugin config ops --project northwind --secret webhook_secret < webhook-secret
evo-agents hub plugin config ops --project northwind \
  --set 'sites=[{"code": "lumen", "title": "Lumen College", "emails": ["it@lumen.example.org"],
                "probes": [{"url": "https://lms.lumen.example.org/healthz"}]}]'
evo-agents hub plugin config ops --project northwind --secret mailgun_api_key < mailgun-key
evo-agents hub plugin config ops --project northwind --set mailgun_domain=mg.northwind.example.org \
  --set 'mail_to=["oncall@northwind.example.org"]'
```

## A site's token

An admin of the project reads it, with the webhook's URL, and puts it on the site's machine (the file Alertmanager's
`credentials_file` names). Each read is audited as `ops.site_token`.

```sh
evo-agents hub ops site-token lumen --project northwind
```

Changing `webhook_secret` changes every site's token.

## Page, routes and CLI

The page Ops (`/p/<project>/x/ops/incidents`) lists the sites with the age of their Watchdog and their probes, and the
incidents; `/p/<project>/x/ops/incidents/OPS-<n>` shows one with its timeline, where a writer acknowledges it or adds a
note that moves its state.

| Route under `/v1/x/ops/{project}/` | Who | What |
| --- | --- | --- |
| `GET incidents?site=&state=&all=true` | reader | the incidents not resolved, newest first; every one with `all=true` |
| `GET incidents/{ref}` | reader | one incident with its alerts and timeline |
| `POST incidents/{ref}/ack` | writer | acknowledge an open incident, which stops its reminders |
| `POST incidents/{ref}/notes` `{body, state?, needs_human?}` | writer | a note, moving the incident to a state |
| `POST incidents/{ref}/resolve` `{body?}` | writer | resolve it by hand |
| `GET sites` | reader | each site: its Watchdog's age, probes and incidents not resolved |
| `GET sites/{site}/token` | admin | the site's token and the webhook's URL |

```sh
evo-agents hub ops incidents --project northwind [--site lumen] [--all] [--json]
evo-agents hub ops show OPS-3 --project northwind
evo-agents hub ops ack OPS-3 --project northwind [--note TEXT]
evo-agents hub ops note OPS-3 "df -h: / at 93%" --project northwind [--state mitigated] [--needs-human]
evo-agents hub ops resolve OPS-3 "rotated the logs" --project northwind
evo-agents hub ops sites --project northwind
evo-agents hub ops site-token lumen --project northwind
```

## Tables

Its own chain of migrations (`evo_core_plugins/ops/migrations`, first revision `ops_0001`, version table
`alembic_version_ops`):

| Table | What it holds |
| --- | --- |
| `ops_sites` | each site of a project: when its last Watchdog arrived, and how each probe fared |
| `ops_incidents` | the incidents: ref number, key, level, state, times, the agent's runs, and what mail is due |
| `ops_alerts` | the alerts of an incident, by fingerprint |
| `ops_incident_events` | the timeline |

## Turning it off

- `evo-agents hub plugin agent-type disable ops oncall --project northwind` stops handing incidents to the agent;
  `--set auto_agent=false` does the same from the config.
- `evo-agents hub plugin disable ops --project northwind` turns the whole plugin off: the webhook answers 404 to every
  site, the job skips the project, and the tables keep their rows for when it is on again.
- Removing a site from `sites` refuses its alerts; removing `webhook_secret` refuses every site's.

## Tests

`plugin_tests/test_ops_webhook.py` (the contract), `test_ops_notify.py` (notices and mail against a fake Mailgun),
`test_ops_watch.py` (silence and probes), `test_ops_agent.py` (the agent, its events and tools), `test_ops_cli.py`
(the commands and their `--json` keys) and `plugin_tests/ui/ops.test.cjs` (the page).
