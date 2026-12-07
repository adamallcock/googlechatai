---
title: Google Chat DM session discovery review
date: 2026-12-07
status: Implemented
---

# Google Chat DM session discovery review

The December 7 [discovery workflow](https://github.com/adamallcock/googlechatai/actions/runs/47901889089)
reported revision `20261203` against the `20261126` baseline. The
[pinned document](../../discovery/google-chat-v1-20261203.discovery.json) is
the byte-for-byte response from [Google's discovery endpoint](https://chat.googleapis.com/$discovery/rest?version=v1)
captured December 7. The [method baseline](../../discovery/google-chat-v1-20261203.methods.json)
records its checksum, provenance, and 59 method signatures.

All 56 existing method definitions match the previous revision. The 17 changed
signatures come from their references to `Space` and `Thread`. `Space` adds
the read-only fields `sessionState` and `sessionEnableTime`. `Thread` adds
optional `threadMetadata` for a session title and icon.

Google lists `spaces.threads.get`, `spaces.threads.list`, and
`spaces.threads.patch` as [Developer Preview session management methods](https://developers.google.com/workspace/chat/sessions).
They apply to 1:1 app DMs with app authentication and the `chat.bot` scope.
The SDK change covers asynchronous reply placement on the existing
`spaces.messages.create` method.

## SDK behavior

The event normalizers preserve `space.sessionState` when Google supplies it.
For a DM with state `THREAD`, the default mimic policy uses the event's
`thread.name` and `REPLY_MESSAGE_OR_FAIL`. Without a thread name, the default
session policy fails before creating a send plan. Explicit routing choices
remain available. Ordinary DMs use the top-level default.

The same target and reply option travel through queued delivery, placeholder
creation, and the create-message fallback following a failed placeholder edit.
Generated message IDs include the session, interaction, and operation so retries
can reuse the intended message even when several replies use the same text.
See the [reply-routing guide](../guides/2026-07-05-reply-routing-policy.md)
for the planner inputs. Verification uses synthetic events and dry-run plans.
