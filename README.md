# evo-agents-core-plugins

The first-party core plugins of the [evo-agents](https://github.com/maycuatroi1/evo-agents) hub, out of evo-agents
and built on its API of core plugins alone (`evo_agents.hub.server.core_plugin_api`):

| Plugin | Package | What it does |
|---|---|---|
| `telegram` | `evo_core_plugins.telegram` | The hub's Telegram channel: a member links a private chat from the web, gets decisions, proposals and notices there, with the files of a run and of a question as photos or documents, and answers them with buttons or replies; and, in a project that enables it, the bridge of a Telegram group to a group chat of the hub, both ways ([docs/telegram-plugin.md](docs/telegram-plugin.md)) |
| `evo-pet` | `evo_core_plugins.evo_pet` | The hub's evo-pet channel: a member links their own evo-pet relay, gets decisions and notices as evo-pet/1 notes and answers them from the pet through a signed webhook; and the bridge of a group chat, or their own direct chat, to a chat of the pet, both ways ([docs/evo-pet-plugin.md](docs/evo-pet-plugin.md)) |
| `chats` | `evo_core_plugins.chats` | The messages of the hub's group chats in each project's knowledge graph, for who is in each chat |
| `pm` | `evo_core_plugins.pm` | The daily report of a project's delivery, read from the hub's tasks, srs, plans, runs and decisions, sent as a digest with escalations of old blockers ([docs/pm-plugin.md](docs/pm-plugin.md)) |
| `crm` | `evo_core_plugins.crm` | The people who found a project themselves, as contacts with a stage (lead, invited, activated, retained) pushed to Signal ([docs/crm-plugin.md](docs/crm-plugin.md)) |
| `marketing` | `evo_core_plugins.marketing` | The project's channels and the posts proposed on them, through a posting gate, a breaker, a budget and the weekly bulletin ([docs/marketing-plugin.md](docs/marketing-plugin.md)) |
| `editorial` | `evo_core_plugins.editorial` | The posts of a blog through the stages and gates its config lists, the writer and judge agents that move them between a person's answers, their review rounds with the reviewers' draft comments, and the notebook of the reviewer's feedback with its probes and markdown export ([docs/editorial-plugin.md](docs/editorial-plugin.md)) |
| `okr` | `evo_core_plugins.okr` | A project's strategy as a tree of business lines, objectives, key results and deliverables, linked to the hub's tasks, use cases, plans and goals, with how far each part has come computed on read and the gaps, the import of a source's items by ref, and the page OKR ([docs/okr-plugin.md](docs/okr-plugin.md)) |
| `jev` | `evo_core_plugins.jev` | Decisions put to Jev, TypeSafe's System One model, through a pinned and budgeted egress sink: the tools `jev__decide` and `jev__usage`, a ledger of cost and acts, the page Jev and `evo-agents hub jev`; every feature is off until a project turns it on ([docs/jev-plugin.md](docs/jev-plugin.md)) |
| `ops` | `evo_core_plugins.ops` | The alerts a site's Alertmanager posts to a public webhook as incidents `OPS-<n>` with a timeline, a job that watches each site's Watchdog and URLs, notices to the project's admins, mail to the operators through Mailgun, and the on-call agent type `oncall` that takes new critical incidents ([docs/ops-plugin.md](docs/ops-plugin.md)) |

Each left evo-ak unchanged for its users: the same id, publisher (`evo-agents`) and entry point name, the same routes,
MCP tool names, pages, commands (`evo-agents hub pm|crm|marketing`), variables (`EVO_HUB_TELEGRAM_*`) and knowledge
graph item ids (`plugin.chats:...`, `plugin.crm:...`). Their manifests moved to version 1.1.0, so the hub's store
records a new version of the image's plugins.

pm, crm and marketing carry their own tables (`tables.py`, the `schema.metadata` of the manifest) and their own chain
of Alembic migrations (`migrations/`, version table `alembic_version_<id>`), whose first revision adopts the tables the
hub's migrations made before, rows and all. Their pages are files under `ui/pages`, which the hub frames, and their
commands a `cli.json` the CLI reads without importing the plugin, with the words without `--json` from `cli_text.py`.

### The Telegram group bridge

Before you bridge a group, read [docs/telegram-plugin.md](docs/telegram-plugin.md). In short:

- **Turn privacy mode off** with @BotFather (*Bot Settings*, then *Group Privacy*, then *Turn off*), then add the bot
  to the group again. With privacy mode on, the members' messages never reach the hub.
- **Anyone in the group reads what goes out**, at the level the chat's label and the project's `telegram` channel sink
  allow, whether or not they are a member of the hub.
- **The group's admins manage its members** in Telegram. The hub does not know who is in the group.
- The project enables `telegram` with `chats:read` and `chats:write` and declares a sink of kind `channel` named
  `telegram` in `knowledge.yaml`. A hub admin runs `evo-agents hub admin telegram --set-webhook` again after the
  upgrade, so the bot learns when it is taken out of a group.

## How the hub installs it

One distribution, `evo-agents-core-plugins`, with one entry point per plugin in group `evo_agents.plugins`. The hub's
image installs it from PyPI with `--no-deps --require-hashes`, from the line `deploy/hub/core-plugins.txt` of
evo-agents pins:

```
evo-agents-core-plugins==2.0.0 --hash=sha256:<the hash the release prints>
```

The wheel declares no dependency: the plugins use only what the image of the hub already holds (evo-ak with its
`hub-server` extra: FastAPI, pydantic, httpx, SQLAlchemy, Alembic). Declaring evo-ak would let a resolver pull evo-ak from PyPI over the
one the image builds from evo-agents' main. `plugin_tests/test_packaging.py` keeps both.

## The API of core plugins

A plugin imports `evo_agents.hub.server.core_plugin_api` and nothing else of evo_agents, and uses SQLAlchemy Core on
its own tables alone: nothing takes `text` from SQLAlchemy or calls `exec_driver_sql` (`plugin_tests/test_api_imports.py`,
a copy of evo-agents' `tests/plugins/test_core_plugin_imports.py` as API 1.3 has it). No plugin imports another (`lint-imports`, contract
`plugins-own-package`). Neither the plugins nor their tests hold raw SQL (`plugin_tests/test_no_raw_sql.py`).

Each plugin's entry point names `manifest()`, which calls `hub.require(*API)` with the version of the API the plugin
is written for. A hub serves one `major.minor` and loads a plugin that asks for that major at that minor or an earlier
one: a hub that serves another major, or an earlier minor, leaves the plugin out with the reason (`core plugin not
loaded`), and the `check` its Dockerfile runs fails the build. Every plugin of one release asks for the same major;
`python -m evo_core_plugins api` prints the highest version they ask for, which the hub must serve, and
`python -m evo_agents.hub.server.core_plugin_api version` prints the one a checkout of evo-agents serves. `docs/plugins.md` of evo-agents has the rules and the table of
versions.

| This distribution | API it asks for | evo-agents commit that serves it |
|---|---|---|
| 1.0.0 | 1.1 | `ad12d3ccbee695a6915b22f4512f11794f7944fb` (pull request #106) |
| 1.1.0 | 1.1 | the same; the files of notifications come from a hub that gives channels `extra.outputs` (plan run-outputs) |
| 1.2.0 | 1.2 | `86ff2f64f988081aa22b02cb5967d6fa8b207832` (pull request #174) |
| 2.0.0 | 1.3 | `884b2c62c80175de1c0ecd47d34802035f006f97` (branch feat/lean-core-features, plan plugin-market) |
| 2.1.0 | 1.4 | `3e42aad7d4c626f43d6cf86a529e188b9fb1e76f` (pull request #270) |
| 2.1.1 | 1.4 | the same |
| 2.1.2 | 1.4 | the same |
| 2.2.0 | 1.5 | `49359c9ba0e5aca315f62520f03aeb127b05ac93` (pull request #293, plan chat-bridges) |
| 2.3.0 | 1.5 | the same |
| 2.4.0 | 1.6 | `64207689e8a3ed6709c873f5d7d94f01365c9f77` (pull request #297, plan jev-decisions) |
| 2.4.1 | 1.6 | the same |
| 2.5.0 | 1.7 | `105882621becad32331d60b86a151a034c1a6406` (pull request #314) |
| 2.6.0 | 1.7 | `c4e1a884f751cdc2111c4aad3f5bf56ac0de28a9` |
| 2.5.1 | 1.7 | `c4e1a884f751cdc2111c4aad3f5bf56ac0de28a9` (pull request #327, plan kg-retrieval-quality) |
| 2.8.0 | 1.7 | `e7f93a86111354c123d10f656a9038e1d59a046b` (pull request #784: decisions carry a label, and channel edits) |
| 2.8.1 | 1.7 | the same |
| 2.8.2 | 1.8 | `c87a4d7ca6527697b979c501b1996475b498df2b` (pull request #785: a bridged group's sender who linked no account comes in as a guest) |
| 2.9.0 | 1.8 | `cba15d9fc5797a335c7dda6dffa800f3a1ac0443` (release 0.73.6, which has the hub admin's link of a member's channel from 0.73.4) |
| 2.9.1 | 1.8 | the same |
| 2.9.2 | 1.8 | the same |
| 2.9.3 | 1.8 | the same |
| 2.10.0 | 1.8 | the same |
| 2.11.0 | 1.8 | the same |
| 2.12.0 | 1.8 | the same |
| 2.12.1 | 1.8 | the same |
| 2.13.0 | 1.8 | the same |
| 2.14.0 | 1.8 | the same |
| 2.14.1 | 1.8 | the same |
| 2.14.2 | 1.8 | the same |
| 2.14.3 | 1.11 | `ba5cf4a1dc4b6cd2b5eebc3ccbb81241ec11f7d2` (pull request #990) |
| 2.15.0 | 1.12 (evo-pet; the others 1.11) | `c4c3e5aaed473315d181292d05003656a66a8d22` (API 1.12: direct chats bridge) |
| 2.15.1 | 1.12 (evo-pet; the others 1.11) | the same |
| 2.16.0 | 1.12 (evo-pet and ops; the others 1.11) | the same |
| 2.16.1 | 1.12 (evo-pet and ops; the others 1.11) | the same (not published) |
| 2.16.2 | 1.12 (evo-pet and ops; the others 1.11) | the same |

### Releases

- **2.16.2**: 2.16.1 as it was meant, published: the release of 2.16.1 stopped at `test_installed`, which
  still pinned ops 1.0.0, so 2.16.1 is not on PyPI.
- **2.16.1**: ops 1.0.1. An alert that Alertmanager resolves after a person or the agent resolved its incident
  stops firing on that incident: it no longer shows as firing on a closed ticket, and it reopens nothing. The other
  plugins are unchanged, with no migration.
- **2.16.0**: the new core plugin ops 1.0.0 (`docs/ops-plugin.md`). The alerts a site's Alertmanager posts to
  `POST /v1/hooks/ops/<project>/alertmanager/<site>`, with a bearer token per site derived from the x-secret
  `webhook_secret`, become incidents `OPS-<n>` with a timeline in the plugin's own tables (chain `ops_0001`, version
  table `alembic_version_ops`). The job `watch` opens one for a site whose Watchdog went silent and for a URL that
  fails twice in a row, and reminds critical incidents nobody acknowledged. The project's admins get the notices
  `ops_incident` and `ops_needs_human`, the site's operators a mail through Mailgun, and a new critical incident goes
  once to the agent type `oncall`. ops asks for API 1.12, which evo-agents.lock (c4c3e5aa) serves. The other plugins
  are unchanged, with no migration of theirs.
- **2.15.1**: Jev 1.4.1. The Jev page sends its query limits as strings, which the web bridge requires, so the
  page renders again. The Jev manifest declares `config.required` (`api_key`, `model`), so a hub hides or flags Jev
  until both are set.
- **2.15.0**: the new core plugin evo-pet 1.0.0 (`docs/evo-pet-plugin.md`), a channel of kind `evo-pet`. A member links
  their own evo-pet relay with a code from a web session. Decisions become `decide` notes and notices `do` or `fyi`,
  under the labels and clearance telegram keeps. Answers come back on an HMAC-signed webhook with `answered_via`
  `evo-pet`, and the note of a decision that settles elsewhere is closed under its key. Group chats, and the
  caller's own direct chat, bridge both ways. evo-agents.lock follows evo-agents to c4c3e5aa (API 1.12). evo-pet asks
  for 1.12; the other plugins, telegram included, keep 1.11, which a hub serving 1.12 loads.
  `python -m evo_core_plugins api` prints the highest version the plugins ask for and fails only on different majors.
- **2.14.4**: Telegram's channel carries its logo (`icon`, a data URI of an SVG), which members' notification settings show
  beside its title on hubs from evo-agents 726ee5be; older hubs ignore the key.
- **2.14.3**: every plugin asks for core plugin API 1.11, which evo-agents main serves, and the version file the 2.14.2
  commit emptied is restored, so 2.14.1 and 2.14.2 were never published. No other change to the plugins.

- **2.14.2**: evo-agents.lock follows evo-agents to ba5cf4a1d, the first main that serves the KG from build files; 2.14.1's
  tests, which read them, could not import at the older lock, so 2.14.1 was never published. No change to the plugins.

- **2.14.1**: the chats KG test reads the api's build file (`FileCoordinator`) instead of the removed snapshot
  coordinator, so the suite imports against evo-agents main again. No change to the plugins.

- **2.14.0**: okr 1.2.0 puts its page OKR in the Business cycle of a project's menu (`area: business`), beside the
  signals, problems, opportunities, goals and deliverables it ties together, instead of the apps. A hub that does not
  know the key keeps it in the apps. No migration.

- **2.13.0**: telegram 1.8.0 keeps the status lines of a linked bot's gateway out of the hub: a project's config
  `bot_status_patterns` (regular expressions, a dot across lines) names them, and a linked bot's message whose whole
  text one matches takes no turn of its thread and starts no run, while the group still shows it
  (`docs/telegram-plugin.md`, "Another bot in the group"). Without the config nothing changes. No migration.

- **2.12.1**: telegram 1.7.1 carries a hub message with a `/stopbots` line to the group again. Since 1.6.0 the
  bridge logged the thread it stopped under the key `thread`, a name `logging.LogRecord` keeps for itself, so a hub
  that logs at INFO raised `KeyError` there: every try of the message's event failed and the group never got it,
  though the chain of its thread had ended. The same log of a chain whose bots ran out of turns failed the webhook's
  update. Both log `thread_root` now, and `plugin_tests/test_log_extra.py` keeps every `extra` of the plugins off the
  record's own names. No migration.
- **2.12.0**: telegram 1.7.0 gets a hub message addressed to a linked bot to that bot in any mode. A message of the
  hub chat, a person's or the agent's, that opens with `@<username>` of a linked bot and answers none of a bot's
  messages goes out as a reply to that bot's latest message in the group: a bot without Bot-to-Bot Communication Mode
  sees only the bot messages that reply to its own, so a question the hub opened a thread with never reached it. Its
  reply comes into the hub message's thread as before. A bot named further on in a message is not sent it.
- **2.11.0**: telegram 1.6.0 stops the bots of a bridged group at once. `/stopbots` ends the chain of every thread,
  from an admin of the group, a person linked to the hub or a linked bot; a message of the hub chat with a line
  `/stopbots` alone ends the chain of its thread, so the chat's agent ends a loop with another bot itself. The bots of
  a thread take turns again once a person writes there. `/botturns 0` no longer takes the bound off.
- **2.10.0**: telegram 1.5.0 lets a bridged group set the bound on the turns of bots in one thread. `/botturns <n>`
  (1 to 1000) sets it, `/botturns off` takes it off so two linked bots go on until one stops (their messages marked
  `[turn n]`), and `/botturns` alone says what it is. An admin of the group or a person linked to the hub sets it; a
  bot never does. Setting it counts every chain of the group again from nought, so a thread that had its turns takes
  its bots again. The default stays 4.
- **2.9.3**: telegram 1.4.3 shows no progress line in the group for a run a linked bot's message started. A bot that
  takes the newest message as its input (Hermes) read the progress edit ("Run #n: done") that came after the agent's
  answer and lost the answer; now the answer is the last message such a run sends the group. The typing indicator
  stays.
- **2.9.2**: telegram 1.4.2 makes the agent's answer to a linked bot reach it in any mode. An agent's message in a
  thread where a bot spoke last, since a person did, goes out as a reply to that bot's message instead of the
  thread's first group message: a bot without Bot-to-Bot Communication Mode still gets the replies to its own
  messages. A person's message in the thread brings the thread's first message back as the target.
- **2.9.1**: telegram 1.4.1 takes a linked bot's streamed answer once, whole. A bot that streams sends a cursor first
  (`▉`) and edits it into its answer; the bridge holds a bot's message that ends with such a cursor and carries the
  edit that took it off (the update `edited_message`, now among the webhook's `allowed_updates`), with its turn
  counted then. A person's edit, or a bot's later edit of a message that came in, stays on Telegram, and edits still
  streaming do not count against the group's inbound updates. A hub that sets its webhook itself sets it again with
  the new `allowed_updates` (`evo-agents hub admin telegram --set-webhook`, or Telegram's `setWebhook`).
- **2.9.0**: telegram 1.4.0 lets another bot of a bridged group in when a hub admin linked it to a member
  (`evo-agents hub admin channel-link <login> telegram user_id:=<bot id> username=<bot username>`): it comes in as that
  member, so its `@<hub bot>` starts the chat's agent and its reply to the agent's message continues the thread. A bot
  linked to no member is never answered and stays out, and a bot's `/link`, `/unlink` or `/start` does nothing. One
  thread takes at most 4 messages of bots after a person last wrote in it, each marked `[turn n/4]`; the fifth ends the
  chain, the group told once with the person who opened it, until a person writes in the thread again. Telegram hands
  a bot other bots' messages only once Bot-to-Bot Communication Mode is on in @BotFather. The lock moves to evo-agents
  0.73.6 (API 1.8, unchanged). No migration.
- **2.8.2**: the code of 2.8.1, every plugin asking API 1.8. None of them uses what 1.8 adds (`bridge_guest`), so
  they behave as 2.8.1 does on a hub that serves 1.8; a hub that serves 1.7 leaves them out. No migration.
- **2.8.1**: the same code as 2.8.0, released again because the test of a restricted project's files still
  expected a link-only decision message without the sentence saying which label keeps it off.
- **2.8.0**: telegram 1.3.0 sends a decision by its label and edits its message to the end. A decision whose label
  (or, without one, its project's default label) keeps it off Telegram goes as the link alone, saying it must be opened
  on the hub because of that label; its buttons, real or forged, answer nothing. Once the decision is answered,
  cancelled or expired, the hub's outbox gives the channel an edit (`extra.edit`): the message drops its options, keeps
  its web button and ends with who answered it and with which option, or with its state. A button of a decision no
  longer open keeps nothing and says whether it was answered, cancelled or expired. An edit Telegram refuses with a
  429 or cannot reach is tried again by the hub (RetryAfter, or a failed try), and the answer stays as kept. Needs
  evo-agents at the commit above (API still 1.7).
- **2.7.1**: telegram 1.2.1 finishes UC DEV-8 r2. A reply to a message that went out link only (its project keeps
  decisions off Telegram) answers nothing and gets the decision's own link on the hub (`/inbox?decision=<id>`); a reply
  to a decision cancelled or expired keeps nothing and the member is told which, without repeating the words.
- **2.7.0**: telegram 1.2.0 finishes an answer in words (UC DEV-8). A reply to a decision's message answers that
  decision alone; the bot edits the message to say who answered it in words, drops its options, keeps its web button,
  and tells the member the answer went to the run. Words that reply to no decision's message answer nothing and get
  how to reply; a decision answered already (on Telegram, the web or the CLI) changes nothing and the member is told
  so; words the hub refuses because they look like they hold a secret get their own message, which does not repeat
  them. The decision keeping the channel (`answered_via`) and the refusal of secrets are the hub's (evo-agents, plan
  dev8-telegram-free-answer step 1): an older hub keeps no channel and filters nothing. API 1.7, no migration.

- **2.6.3**: telegram 1.1.2 tells the hub how long a held message waits: the bridge's `Later` carries
  `retry_after`, the pace's wait when a group has had its 20 messages a minute, Telegram's `retry_after` on a 429,
  1 second when files are left for the next try. A hub of evo-agents pull request #569 (plan events-out-in-seconds)
  tries the event again then instead of after its minute of backoff; an older hub ignores it. API 1.7, no migration.

- **2.6.2**: telegram 1.1.1 shows the bot as typing in a bridged group while a run that the group started is
  picked up or working (sendChatAction every 4 seconds, at most 30 minutes a run). API 1.7, no migration.

- **2.6.1**: editorial 1.2.1 sends notebook filters through the bridge's `query` field, not inside its route path.
  This fixes filtered reads and post-to-feedback links. DOM tests now reject query strings in route paths like
  the actual host bridge. API 1.7, no migration.

- **2.6.0**: editorial 1.2.0 adds searchable, status-filtered posts, a review-first post detail and a paginated
  feedback notebook with expandable evidence. Stage and notebook titles come from a reader-safe `workspace`
  route. The pages use the hub theme, resize their frames as content expands or shrinks, and retain the existing
  gate permissions and write payloads. API 1.7, no migration. UI regression tests run with `npm test` (Node 24).

- **2.5.1**: the tests of `telegram` follow evo-agents 0.51, whose push, merge, plan_finished and run_outputs notices only
  report: a run's files stay on the hub. No plugin changes.
- **2.5.0**: jev's KG review reads the rules it can judge (`possible_duplicate`, `ambiguous_match`) with the filter
  `rules` of `read_review_queue`, so the long head of another rule no longer hides them; every plugin asks API 1.7.
  The plugin `jev` is 1.4.0.
- **2.4.1**: the release of 2.4.0 stopped at its test of the installed plugins, which pinned every manifest to 1.1.0; nothing was
  published as 2.4.0. The content is that of 2.4.0 (the plugin `jev`, API 1.6).
- **2.4.0**: the new plugin `jev`: asks the decision model Jev of TypeSafe through the tool `jev__decide`, keeps a cost
  ledger and a list of what Jev did on a page and in the CLI, and, per project and per feature (off, suggest or apply),
  classifies the cause of failed runs, reviews the knowledge graph queue, spots repeated corrections and reranks
  `history_search` and `kg_search`. Above its threshold a result is applied (undoable), below it it is a suggestion.
  Needs the sink `jev@typesafe` in the project's policy and an API key. Every plugin now asks for API 1.6, so this
  release needs a hub that serves 1.6. Migration chain `jev_0001`, `jev_0002`.
- **2.3.0**: the new plugin `okr`: a project's strategy as a tree (business line, objective, key result,
  deliverable) in its own tables, a deliverable linked to the hub's tasks, use cases and plans and a key result to its
  goal, each link checked against what the project holds. The roll-up is computed on read: a deliverable's progress
  from its tasks, use cases and plan steps, a key result's goal met or not from the latest value of its signal, and the
  gaps of the tree. A source writes its items through `POST /v1/x/okr/<project>/import`, upserted by ref, with a dry
  run and prune to archived; the page OKR, `evo-agents hub okr` and the tools `okr__tree`, `okr__item`, `okr__link` and
  `okr__unlink`. API 1.5, as 2.2.0; the chain `okr_0001` makes the plugin's tables on `evo-agents hub migrate`. The
  other plugins are unchanged.
- **2.2.0**: `telegram` bridges a Telegram group with a chat of the hub through the chat bridge of API 1.5:
  `/link <code>` in the group, linked members' messages come in as theirs (`@<bot>` mentions an agent), the chat's
  messages go out when their label is cleared for the project's `channel` sink, with photos, documents, run progress
  as one edited message and an agent's ✅ and ❌ as reactions. The 1:1 channel is unchanged. Every plugin asks for API
  1.5; hub admins run `evo-agents hub admin telegram --set-webhook` again for `my_chat_member`. No migration.
- **2.1.2**: `editorial` hands the writer a task on a gate's answer only when it came through the hub (`via` hub,
  the default); an answer from inside a session (`claude-code`, `codex`) is kept and hands none, as that session goes
  on itself. API 1.4, no migration.
- **2.1.1**: `editorial` sets a post that is there without a stage (a title, links, figures) and keeps its stage,
  where 2.1.0 answered 500; a new post without a stage is still refused with 422. API 1.4, no migration.
- **2.1.0**: the new plugin `editorial`: the posts of a blog through the stages and gates its config lists, a writer
  agent that works on the post's branch between a person's answers, a judge agent that scores each review round in a
  fresh context, reviewers' draft comments pulled into the round, and the notebook of the reviewer's feedback with its
  recall, markdown export and probes. Every plugin asks for API 1.4, the version that lets a task work on a named
  branch for up to 120 agent minutes and lets a core plugin add probes for its own rules; a hub that serves 1.3 leaves
  them all out with that reason. What the other five plugins do is that of 2.0.0.
- **2.0.0**: `pm`, `crm` and `marketing` out of evo-agents, on the API alone, with their tables, migrations, pages,
  commands, tests and docs; unchanged for their users. Every plugin asks for API 1.3, the version that gives a core
  plugin its own tables and migrations, pages and commands; a hub that serves 1.2 leaves them all out with that reason.
  The major version is new because the distribution now holds the tables of three plugins, which a hub must not also
  hold: evo-agents drops its copies in the same move as it pins 2.0.0.
- **1.2.0**: both plugins ask for API 1.2, the version in which a core plugin asks its agent types questions
  (`ask_agent_type`); a hub that serves 1.1 leaves them out with that reason. What they do is that of 1.1.0, and the
  manifests stay 1.1.0.
- **1.1.0**: the channel `telegram` sends the files of a decision that waits and of a notice `run_outputs` (the files
  a run's agent sent) for a project that is not restricted, from the presigned GETs the hub's prepare gives in
  `extra.outputs` and `extra.outputs_count`. It fetches each file and uploads it with its name (Telegram takes a
  document by URL only as a PDF or a ZIP): one message, or one group of at most 10, as photos when each file is a PNG,
  JPEG or WebP of 10 MiB at most, as documents otherwise; at most 20 MiB a notification, each file within Telegram's
  50 MiB, the rest counted on the hub. A notice's text is the caption, with the run's link; a decision's files go
  first, and then its message with its buttons as a reply to them. A restricted project's message holds no file and no
  file's name, as before, and its notice `run_outputs` says `Files from a run`. Without these keys the channel sends
  text, as 1.0.0 did; the API it asks for stays 1.1, and the manifests stay 1.1.0.
- **1.0.0**: `telegram` and `chats` out of evo-agents, unchanged for their users.

### A change of the API

1. A pull request of evo-agents changes the API and its version. Its CI fails where the pinned release asks for the
   old one.
2. A pull request here moves `API` of every plugin to the new major, or of the plugins that use a new minor to it, uses
   what changed, and sets `evo-agents.lock` to the head commit of that evo-agents pull request, so CI runs against it.
   evo-agents merges with merge commits, so the commit stays in main's history.
3. Merge, bump `evo_core_plugins.__version__`, tag `v<version>`: the release publishes it.
4. The evo-agents pull request pins the new release with its hash; its CI turns green.

The nightly `compat` job tells early when main no longer satisfies the API version these plugins ask for or breaks their tests.

## Development

You need `uv`, git and, for the tests that start a hub, Postgres.

```sh
make setup   # evo-agents at the commit of evo-agents.lock in .evo-agents, a venv in .venv with both, editable
make check   # ruff, import-linter, the import, raw SQL, packaging and log extra checks
make test    # every test; the hub's need EVO_HUB_TEST_DSN, such as postgresql://postgres:test@localhost:5432/postgres
```

`make setup EVO_AGENTS_URL=~/github/evo-agents` fetches from a local clone instead of GitHub, `EVO_AGENTS_REF=main`
checks out main instead of the lock, and `make lock` says whether `.evo-agents` is at the lock.

## Tests

`plugin_tests/test_telegram.py`, `test_telegram_model.py`, `fake_telegram.py` and `test_chats_kg_source.py` are the
tests telegram and chats had in evo-agents; `test_pm_*.py`, `test_hub_pm_cli.py`, `test_crm_*.py`, `test_marketing_*.py`
and `test_growth_*.py` the tests of pm, crm and marketing there (`tests/hub`). `test_telegram_files.py` sends the files of notifications through the channel
alone, `test_telegram_bridge.py` drives the group bridge through a hub and the fake Bot API, and `test_telegram_outputs.py` through a hub that gives them; it skips with evo-agents at a commit whose hub
gives channels no files. They use evo-agents' test helpers from the checkout at the lock: `tests.hub.pg`,
`tests.hub.live`, the fixtures of `tests/hub/conftest.py` and functions of its test modules (`conftest.py` puts the
checkout on `sys.path` and loads them). **These helpers are not part of the API of core plugins.** No wheel holds them
and no version covers them: evo-agents may change one without changing the API's version, and the tests here then
break at the next move of the lock or in the compat job, never on a hub.

The directory is `plugin_tests`, not `tests`, so that evo-agents' `tests` package stays importable. Until evo-agents
drops its own copies of `pm`, `crm` and `marketing`, the evo-ak the tests install declares entry points of the same
names; `plugin_tests/conftest.py` leaves those out, for the hub and for the commands the CLI lists, so both use this
checkout's plugins, and `plugin_tests/test_installed.py` checks that they do.

## CI and releases

- `ci.yml`, on pull requests and main: `make check`, and `make test` against a Postgres service, with evo-agents at the
  lock.
- `compat.yml`, every night and by hand: the same tests against evo-agents' main, after checking that main serves the
  same major API at or above the highest minor the plugins ask for (matching `hub.require`). A failure opens an issue
  labelled `compat`, or comments on the open one.
- `release.yml`, on a tag `v<version>` that matches `evo_core_plugins.__version__`: `ci.yml`, then the wheel and sdist,
  published to PyPI by trusted publishing in the environment `pypi` (a reviewer approves it). The run's summary holds
  the line to pin in evo-agents, with the wheel's sha256.

## Names

This repository is public, like evo-agents: tests, fixtures, docs and commit messages use made-up names only (such as
northwind and lumen), never a customer's.

## License

Apache-2.0, as evo-agents.
