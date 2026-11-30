---
title: Google Chat thread read-state discovery review
date: 2026-11-30
status: Implemented
---

# Google Chat thread read-state discovery review

The November 30 [weekly drift job](https://github.com/adamallcock/googlechatai/actions/runs/46493555932/job/142112264463)
reported one new method. The full comparison of revision `20261107` against
`20261126` found 55 → 56 methods, zero removals, and zero changed existing
method signatures. The only other change to the parsed document besides the
revision was a wording edit to `spaces.patch`'s `space_details` update-mask
description. It still calls for both the description and guidelines in the
request.

The [pinned discovery document](../../discovery/google-chat-v1-20261126.discovery.json)
is the response captured from [Google's public Discovery API](https://www.googleapis.com/discovery/v1/apis/chat/v1/rest)
on November 30. The [reviewed baseline](../../discovery/google-chat-v1-20261126.methods.json)
records the capture date and SHA-256 of the bundled bytes. The upstream
discovery-artifact-manager mirror still served revision `20261113` at the
[November 30 commit](https://github.com/googleapis/discovery-artifact-manager/blob/4f226a8e4878e8a4a8dbb4a64b5c1d80b64aa3ae/discoveries/chat.v1.json).
CI validates the pinned bytes offline. The weekly job still compares against
Google's live discovery document.

## SDK contract

Google made the [thread read-state update](https://developers.google.com/workspace/chat/release-notes#November_16_2026)
generally available on November 16. The SDK uses
`users/me/spaces/{space}/threads/{thread}/threadReadState` for the calling user.
The GET plan advertises `chat.users.readstate.readonly`. The PATCH plan
advertises `chat.users.readstate` and sets `updateMask=lastReadTime` with a
`ThreadReadState` body. Configure the user OAuth token source for the required
scope before executing a plan. The helpers default to a dry run. They require
explicit live execution and user credentials to send a request.

| Operation | Node.js | Python |
| --- | --- | --- |
| Read | `getThreadReadState({ thread }, options)` | `get_thread_read_state(thread, **options)` |
| Update | `updateThreadReadState({ thread, lastReadTime }, options)` | `update_thread_read_state(thread, last_read_time=..., **options)` |
| Inspect a plan | `planGetThreadReadState` / `planUpdateThreadReadState` | `plan_get_thread_read_state` / `plan_update_thread_read_state` |

Pass `mode: "live"` in Node.js or `mode="live"` in Python along with the
configured user auth source. Read the Google response from the execution
result's first step. The helpers use the existing executor result and token
source contracts.

`lastReadTime` represents the user's read position. A timestamp before the
latest message marks the thread unread. A timestamp at or after the latest
message marks it read. Google rejects timestamps before the Unix epoch and
clamps future timestamps to request time. A read or a read-state event can
therefore report an older position than previously observed. The SDK preserves
the server's timestamps, including fractional precision, and disables transient
PATCH retries that could overwrite a newer cursor after an ambiguous failure.
See [Google's thread read-state guide](https://developers.google.com/workspace/chat/update-thread-read-state).

Both packages exercise the same backward-cursor fixture through their normal
execution path with mocked REST responses. Live authenticated thread read-state
writes have yet to be exercised.
