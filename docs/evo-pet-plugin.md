# The core plugin evo-pet: a member's pet as a channel, and the chat bridge

The plugin **evo-pet** (package `evo_core_plugins/evo_pet`, entry point `evo_pet`) makes a member's own evo-pet relay a
channel of the hub, kind `evo-pet`. It imports `evo_agents.hub.server.core_plugin_api` alone and needs API 1.12, the
first that bridges direct chats. It does three things:

- **Notes.** Decisions, proposals and notices go to the member's relay as evo-pet/1 notes
  (`evo-pet/protocol/`), so their desktop and phone pets show them.
- **Answers.** The relay delivers an answer to a signed webhook. The hub keeps it as the decision's answer, with
  `answered_via` set to `evo-pet`.
- **The chat bridge.** A group chat of the hub, or the member's own direct chat, is bridged to a chat of their pet.
  The bridge works both ways.

## Linking a pet

1. On the hub, from a web session, the member asks for a code: `POST /v1/me/evo-pet/link` returns `{code,
   expires_at}`. A token, an API key or a worker cannot ask: the route answers 403.
2. The pet's setup, or the member by hand, sends the code with the relay's address and the source the relay made for
   the hub: `POST /v1/hooks/evo-pet/link {code, relay_url, token, secret}`. The route is public, because the code
   is the proof.
   - `relay_url` is https, or http for a loopback host only. It has no user, query or fragment (`BAD_RELAY`, 422).
   - The hub reads `GET /v1/source` with the token. If the relay refuses the token, the answer is 422
     (`RELAY_REFUSED`).
   - The hub then sets the source's `inbound_url` to its webhook, `/v1/hooks/evo-pet/webhook/<hook>`.
   - The channel keeps the relay's address, the source id, the token, the webhook secret and a random `hook`. A
     relay source links to one member: linking it again moves it.
3. `GET /v1/me/evo-pet` shows the link without the token or the secret, and `DELETE /v1/me/evo-pet` takes it off.

## What a note carries

The note of a decision has the key `hub-decision-<id>`. A proposal's has `hub-proposal-<id>` and a notice's has
`hub-notice-<id>`, so the hub sends again under the same key and the relay updates the note.

- **An open decision** becomes a `decide` note, urgent, with its question, its options (at most 8), the option the
  decision recommends, and a `reply` URL, the webhook. A decision with no option the protocol can carry becomes a
  `do` note.
- **A notice** becomes `do` when it asks the member to act. These are `author_waiting`, `run_failed`,
  `merge_paused`, `machine_stopped`, `browser_needs_login` and `chat_mention`. Any other notice becomes `fyi`. Every
  notice is urgent except the digest (`channel_digest`).
- **Label and clearance hold as on telegram.** The channel declares `clearance` customer, domestic-only, below. A
  project whose hub sink does not clear the decision's label, or a project restricted by default, sends the minimal
  note: a title that names the project and a body that says to open it on the hub (`KEPT_OFF`). It sends no question,
  option or body.

## Answers, and decisions that settle

The relay signs each delivery: `x-evo-pet-signature: sha256=<hex HMAC-SHA256(secret, "<timestamp>.<body>")>`, with
`x-evo-pet-timestamp` and `x-evo-pet-event`.

- **Webhook checks.** The webhook takes at most 64 KiB. It refuses with 401 a timestamp more than 300 seconds off, and
  a signature that does not match. An unknown hook gets 404.
- **An `answer` event** with `option`, or `text`, or both, calls `answer_decision`. The hub keeps the answer with
  `answered_via` `evo-pet`, and the run gets it as from any channel.
- **Words that hold a secret** keep the hub's refusal (422). The note closes with reason `closed` and a text that says
  so. The words are not repeated.
- **A decision answered elsewhere, cancelled or expired.** The hub edits the channel's message (API 1.7). The plugin
  closes the note under its key with the reason `answered_elsewhere`, `cancelled` or `expired`, and a line that says
  who answered and on which channel. An answer from the pet to such a decision gets the hub's 409, and its note is
  closed the same way.
- **The owner's chat messages** come to the same webhook as the event `message`. They go to the bridge.

## The chat bridge

`POST /v1/me/evo-pet/bridges {chat_id}`, from a web session, bridges a chat of the hub to a new chat of the caller's
pet. `DELETE /v1/me/evo-pet/bridges/<id>` takes the bridge off.

- **Who may bridge.** The project enables evo-pet with `chats:read` and `chats:write` and declares a sink of kind
  `channel` named `evo-pet`. That sink's clearance bounds what goes out.
- **A group chat** is bridged by an admin of every project of its agents, as on telegram.
- **A direct chat** is bridged only by its person. Anyone else gets the hub's refusal (403 or 404). A message that
  comes in on a direct chat's bridge from another member's pet is ignored.
- **A member with no linked pet** gets 409 (`NOT_LINKED`).
- **Out.** A message of the hub's chat goes out from the member's source (`from: source`) with the author's login as
  the name, and its files and link appended. It goes once, under the id `hub-<message id>`. A relay that asks to
  slow down (429) holds the event until its `Retry-After`.
- **In.** The owner's message on the pet's chat comes in as the member's, with `via` `evo-pet`, once per relay
  message id, and does not echo back.
- Run, worker, branch and turn progress do not go to the pet's chat.

## Relay errors

- 429 becomes `RetryAfter`, with the relay's `Retry-After`.
- 401 and 403 become `ChannelGone`: the hub turns the channel off, and the member links the pet again.
- Another 4xx, except 408 and 425, becomes `Undeliverable`.
- A network error or a 5xx is tried again on the hub's schedule.

## Tests

- `plugin_tests/test_evo_pet.py` covers linking, notes, answers, label and clearance, settling and relay errors.
- `plugin_tests/test_evo_pet_bridge.py` covers group and direct chats both ways.
- Both run against a fake relay (`plugin_tests/fake_evo_pet.py`) that checks each note and message against the
  evo-pet/1 schema.
