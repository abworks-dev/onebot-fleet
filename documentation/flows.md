# Protected flows

In the [standalone gateway](gateway.md), Fleet admission and dedup precede routing. A durable queue handoff precedes WS delivery, application ACK, execution and optional result reporting. Each reply rechecks the original event and enters the shared sender. A lost ACK never triggers an automatic replay. Only queued work with a confirmed original handoff remains eligible after restart.

In v0.8, two independent Gateway v1 adapters extend this flow without weakening FleetCore or Gateway gates:

- **Orca Bot flow** ([orca-bot.md](orca-bot.md)): Gateway event → static route check → durable `OrcaStore` claim → Gateway ACK & admission recheck → isolated local Orca CLI (`bot list`/`worktree ps`/`bot chats`/`agent launch`/`agent show`/`agent send`/`agent wait`/`agent read`) → deterministic `reply_id` submit → confirmed `sent` + `message_id` → Gateway `completed`. Interruptions or crash/restart mark jobs `uncertain` and quarantine the session.
- **Alma bridge & plugin flow** ([alma.md](alma.md)): Plugin connects to `127.0.0.1` `/v1/alma/events` with independent bridge Bearer token → Bridge opens Gateway WS, authorizes route, persists opaque anchor `obfa_*` and deterministic `reply_id` in `AlmaBridgeStore`, ACKs Gateway and streams event → Plugin invokes Alma `channels.receive` and posts exact `queued`/`waiting`/`ignored`/`busy`/`duplicate`/`unknown` to `/v1/alma/handoffs` (`queued` maps to Gateway `running` only, never delivery) → Alma `send` must match `replyTo`, `chatId`, `kind`, `account`, expiry and handoff with plain text only → Bridge rechecks Gateway task/admission, marks `sending`, submits deterministic `reply_id` (querying the same `reply_id` on lost response), and returns success only when Gateway confirms `sent` with numeric `message_id`. Real Orca/Alma/QQ flows remain unverified; stop/disable adapters to roll back safely.

The flows below retain the Hermes-specific host terminology. Since v0.6, connection, admission, ledger and delivery orchestration lives in `FleetCore`; the Hermes adapter only maps native host events/results and resolves profile credentials. The AstrBot branch instead hands admitted events to its native queue and requires the reply anchoring described in [the AstrBot contract](astrbot.md). Its queue handoff is not model completion, and host `after_sent` is not a delivery receipt. Neither host is enabled or migrated automatically by installing source.

## Owner text -> Agent

Actor: admitted human. Preconditions: a verified NapCat account and owning Hermes profile.
The transport authenticates locally, then matches event self_id; a single account-state snapshot
must be allowed and supplies a durable revision. Normalization checks sender,
group and structured mention. Denied events cause no model call or ledger write. Accepted text
crosses the OneBot -> plugin trust boundary and is saved to the per-profile ledger. A unique
fingerprint suppresses duplicate observations from other bot accounts. The dispatcher constructs
a stable canonical source after rechecking the captured revision and current message policy, then
hands it to native Hermes, where normal gateway admission applies. Old/revoked work becomes denied.
An acknowledgment marks host handoff, not model/task completion. Native approval controls still
require the admitted owner to @ a configured bot in the group.

## Agent reply -> QQ

Actor: native Hermes runtime replying to a correlated inbound message. Preconditions: allowed canonical target
and a reply_to matching an original handed-off inbound with an unchanged allowed account revision.
Contextless cron/notification sends are rejected; inherited INGRESS is not authorization.
The adapter rechecks namespace/target/source admission, preserves a qualified sticky primary, and
checks group membership if applicable. After awaited preflight and again after the sending ledger
claim, source and selected account permits are revalidated before the OneBot side-effect boundary.
A final pre-dispatch revocation preserves a no-send terminal tombstone, not an automatic reroute.
Already-dispatched RPCs cannot be recalled by a concurrent pause.
Text is serialized as a structured text segment; CQ strings are not interpreted. Confirmed remote
message ID marks sent. Unknown delivery is recorded uncertain and is not retried by this transport.
Background jobs must use the optional restricted publisher, not the native proactive-send fallback.
Native conversation recovery itself is not an exactly-once transaction; changing reply text or reply IDs is not a
business publication identity. The publisher freezes both content and target before dispatch and never permits
host-native fallback to mint a new publication.
Explicitly rejected sends mark failed. No arbitrary API calls are exposed to the model.

## Background publication -> QQ

Actor: explicitly allowlisted publisher client, with a separate bearer token and fixed target aliases. The
loopback publisher authenticates every request and stores (client, publication_id, alias, text) before admission
returns 202. Identical duplicates query the same row; differing content or targets conflict. A single worker
uses the running Fleet connection, never a second QQ client. Only a pre-dispatch NoRoute can return pending;
any ambiguous send/restart becomes unknown and requires manual reconciliation. Client scope, rate and expiry
are enforced independently of source content and agent prompts. Status sent requires a validated numeric
remote message ID, not merely a callback or HTTP success.

## Restart/fault

Actor: local Hermes process. Acquire OS-exclusive ledger lock; a second process fails closed.
Recovery keeps queued inbound items dispatchable, but abandoned handoff/send states become uncertain.
Already handed-off events are not reinjected into the host. Operator compares uncertain records
with actual Hermes sessions and QQ before any manual action; there is no automatic requeue button.
The old plugin and the new plugin must NOT be enabled for the same account concurrently.
Account pause/quarantine/observation, revision and sticky preference survive restart. Re-admission
does not revive old replies; downgrading to a pre-P0 plugin loses these gates and requires an
operator-held traffic stop/configuration review. See [P0 lifecycle](account-lifecycle.md).
