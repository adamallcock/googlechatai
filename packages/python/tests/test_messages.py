import json
import pathlib
import unittest

from googlechatai.messages import plan_replace_cards, plan_search_messages
from googlechatai import (
    build_buffered_stream_patches,
    build_conversation_context,
    build_conversation_context_with_identity,
    build_search_messages_context,
    build_search_messages_filter,
    build_update_mask,
    generate_client_message_id,
    generate_request_id,
    hydrate_placeholder_response_handle,
    InMemoryAsyncResponseQueue,
    InMemoryIdentityCache,
    normalize_event,
    normalize_search_messages_response,
    plan_buffered_placeholder_completion,
    plan_buffered_stream_message,
    plan_async_response,
    plan_complete_placeholder_response,
    plan_delete_app_message,
    plan_edit_message,
    plan_find_or_setup_dm,
    plan_placeholder_response,
    plan_reply_to_event,
    plan_read_space_context,
    plan_read_thread_context,
    plan_reply_in_thread,
    project_model_context,
    plan_send_to_space,
    plan_send_to_user,
    plan_start_thread,
    plan_stream_message,
    resolve_reply_target,
    select_placeholder_text,
    sync_directory_users_to_cache,
)


ROOT = pathlib.Path(__file__).resolve().parents[3]


def read_json(relative_path: str):
    return json.loads((ROOT / relative_path).read_text(encoding="utf-8"))


PLANNERS = {
    "messages.sendToSpace": plan_send_to_space,
    "messages.sendToUser": plan_send_to_user,
    "messages.findOrSetupDm": plan_find_or_setup_dm,
    "messages.replyInThread": plan_reply_in_thread,
    "messages.replyToEvent": plan_reply_to_event,
    "messages.startThread": plan_start_thread,
    "messages.edit": plan_edit_message,
    "messages.deleteAppMessage": plan_delete_app_message,
    "messages.stream": plan_stream_message,
    "messages.placeholder.create": plan_placeholder_response,
    "messages.placeholder.complete": plan_complete_placeholder_response,
    "messages.placeholder.bufferedComplete": plan_buffered_placeholder_completion,
    "messages.async.plan": plan_async_response,
}


class MessageCallPlanTests(unittest.TestCase):
    def test_matches_shared_call_plan_cases(self) -> None:
        for test_case in read_json("conformance/cases/messages.call-plans.json"):
            with self.subTest(test_case["id"]):
                self.assertEqual(
                    PLANNERS[test_case["operation"]](test_case["input"]),
                    test_case["expect"],
                )

    def test_generates_stable_ids_from_seeds(self) -> None:
        self.assertEqual(generate_request_id("W9 Stream #1"), "req-w9-stream-1")
        self.assertEqual(
            generate_client_message_id("W9 Stream #1"), "client-w9-stream-1"
        )

    def test_generates_update_masks_in_google_chat_patch_field_order(self) -> None:
        self.assertEqual(
            build_update_mask(
                {"accessoryWidgets": [], "text": "hi", "cardsV2": []}
            ),
            "text,cardsV2,accessoryWidgets",
        )

    def test_uses_the_incoming_dm_session_thread_for_async_replies(self) -> None:
        raw = read_json("fixtures/events/message-created/dm-session.json")
        event = normalize_event(raw)
        self.assertEqual(event["space"]["sessionState"], "THREAD")

        def check_request(request):
            self.assertEqual(request["path"], "/v1/spaces/DM1/messages")
            self.assertEqual(request["query"]["messageReplyOption"], "REPLY_MESSAGE_OR_FAIL")
            self.assertEqual(request["body"]["thread"], {"name": "spaces/DM1/threads/SESSION"})

        reply = plan_reply_to_event({"event": event, "text": "The rollout is complete."})
        check_request(reply["requests"][0])
        self.assertEqual(reply["replyTarget"]["reason"], "dm_session_thread")
        nested_space_reply = plan_reply_to_event(
            {"event": {**raw, "space": None}, "text": "The rollout is complete."}
        )
        check_request(nested_space_reply["requests"][0])

        async_input = {"event": event, "eventId": event["eventId"], "now": event["receivedAt"]}
        queued = plan_async_response(
            {**async_input, "respondWithPlaceholder": False, "expectedWorkMs": 60_000}
        )
        self.assertEqual(queued["strategy"], "queue_only")
        queued_target = queued["queue"]["task"]["replyTarget"]
        self.assertEqual(queued_target, reply["replyTarget"])
        delivered = plan_reply_to_event(
            {"replyTarget": queued_target, "text": "The rollout is complete."}
        )
        self.assertEqual(delivered["requests"][0], reply["requests"][0])

        placeholder = plan_async_response(
            {**async_input, "createdMessage": {"name": "spaces/DM1/messages/PLACEHOLDER"}}
        )
        check_request(placeholder["placeholderPlan"]["requests"][0])
        completion = plan_complete_placeholder_response(
            {
                "handle": placeholder["replyHandle"],
                "text": "The rollout is complete.",
                "onPatchFailure": "createNewMessage",
            }
        )
        check_request(completion["placeholder"]["fallback"]["request"])

    def test_session_message_ids_are_scoped_to_the_interaction_and_thread(self) -> None:
        raw = read_json("fixtures/events/message-created/dm-session.json")
        event = normalize_event(raw)
        next_event = {**event, "eventId": "next-event"}
        other_session = {
            **event,
            "message": None,
            "thread": {"name": "spaces/DM1/threads/OTHER"},
        }
        for plan, fields in (
            (plan_reply_to_event, {"text": "The rollout is complete. " * 10}),
            (plan_placeholder_response, {}),
        ):
            original = plan({"event": event, **fields})["idempotency"]
            self.assertEqual(plan({"event": event, **fields})["idempotency"], original)
            for other in (next_event, other_session):
                other_ids = plan({"event": other, **fields})["idempotency"]
                self.assertNotEqual(other_ids["requestId"], original["requestId"])
                self.assertNotEqual(other_ids["clientMessageId"], original["clientMessageId"])
            self.assertRegex(original["clientMessageId"], r"^client-[a-z0-9-]{1,56}$")

    def test_dm_session_reply_honors_overrides_and_requires_a_thread_name(self) -> None:
        raw = read_json("fixtures/events/message-created/dm-session.json")
        event = normalize_event(raw)
        ordinary_dm = normalize_event(
            {**raw, "space": {**raw["space"], "sessionState": "NOT_SUPPORTED"}}
        )
        self.assertEqual(ordinary_dm["space"]["sessionState"], "NOT_SUPPORTED")
        self.assertEqual(resolve_reply_target({"event": ordinary_dm})["reason"], "dm_top_level")
        self.assertEqual(
            resolve_reply_target({"event": event, "replyRouting": {"dm": "topLevel"}})["route"],
            "topLevel",
        )
        explicit_target = resolve_reply_target({"event": event, "threadKey": "new-session"})
        self.assertEqual(explicit_target["threadKey"], "new-session")
        self.assertEqual(
            explicit_target["messageReplyOption"], "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"
        )

        missing_thread = normalize_event({**raw, "message": {**raw["message"], "thread": None}})
        with self.assertRaisesRegex(TypeError, "did not include a thread name"):
            plan_reply_to_event({"event": missing_thread, "text": "The rollout is complete."})

    def test_resolves_reply_targets_by_mimicking_chat_context(self) -> None:
        self.assertEqual(
            {
                key: resolve_reply_target(
                    {
                        "event": {
                            "kind": "message.direct",
                            "space": {"name": "spaces/DM1", "type": "DM"},
                            "message": {
                                "state": {
                                    "directMessage": True,
                                    "threadReply": False,
                                }
                            },
                        }
                    }
                )[key]
                for key in ("conversation", "route", "space", "threadName", "threadKey", "reason")
            },
            {
                "conversation": "dm",
                "route": "topLevel",
                "space": "spaces/DM1",
                "threadName": None,
                "threadKey": None,
                "reason": "dm_top_level",
            },
        )

        thread_target = resolve_reply_target(
            {
                "event": {
                    "kind": "message.thread_reply",
                    "space": {"name": "spaces/AAA", "type": "ROOM"},
                    "message": {
                        "thread": {"name": "spaces/AAA/threads/T1"},
                        "state": {"threadReply": True, "directMessage": False},
                    },
                }
            }
        )
        self.assertEqual(thread_target["route"], "thread")
        self.assertEqual(thread_target["threadName"], "spaces/AAA/threads/T1")
        self.assertEqual(
            thread_target["messageReplyOption"], "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD"
        )
        self.assertEqual(thread_target["reason"], "room_thread_reply")

        top_level_target = resolve_reply_target(
            {
                "event": {
                    "kind": "message.mentioned_app",
                    "space": {"name": "spaces/AAA", "type": "ROOM"},
                    "message": {
                        "ref": {"name": "spaces/AAA/messages/ROOT"},
                        "state": {"threadReply": False, "directMessage": False},
                    },
                }
            }
        )
        self.assertEqual(top_level_target["route"], "thread")
        self.assertEqual(
            top_level_target["threadKey"], "chat-ai-sdk-reply-spaces-aaa-messages-root"
        )
        self.assertEqual(top_level_target["reason"], "room_top_level_thread_key")

    def test_reply_routing_can_force_top_level(self) -> None:
        target = resolve_reply_target(
            {
                "event": {
                    "kind": "message.thread_reply",
                    "space": {"name": "spaces/AAA", "type": "ROOM"},
                    "message": {
                        "thread": {"name": "spaces/AAA/threads/T1"},
                        "state": {"threadReply": True, "directMessage": False},
                    },
                },
                "replyRouting": {"strategy": "topLevel"},
            }
        )

        self.assertEqual(target["route"], "topLevel")
        self.assertIsNone(target["threadName"])
        self.assertIsNone(target["threadKey"])
        self.assertIsNone(target["messageReplyOption"])
        self.assertEqual(target["reason"], "forced_top_level")

    def test_invalid_reply_routing_options_are_rejected(self) -> None:
        with self.assertRaisesRegex(TypeError, "replyRouting.messageReplyOption"):
            resolve_reply_target(
                {
                    "event": {
                        "kind": "message.mentioned_app",
                        "space": {"name": "spaces/AAA", "type": "ROOM"},
                        "message": {
                            "state": {
                                "threadReply": False,
                                "directMessage": False,
                            }
                        },
                    },
                    "replyRouting": {
                        "messageReplyOption": "REPLY_SOMEWHERE_MAYBE",
                    },
                }
            )

    def test_top_level_room_messages_with_thread_names_are_top_level_invocations(self) -> None:
        target = resolve_reply_target(
            {
                "event": {
                    "kind": "message.mentioned_app",
                    "space": {"name": "spaces/AAA", "type": "ROOM"},
                    "message": {
                        "thread": {"name": "spaces/AAA/threads/ROOT"},
                        "state": {"threadReply": False, "directMessage": False},
                    },
                },
                "replyRouting": {
                    "roomTopLevel": "topLevel",
                    "roomThreadReply": "thread",
                },
            }
        )

        self.assertEqual(target["conversation"], "space")
        self.assertEqual(target["route"], "topLevel")
        self.assertIsNone(target["threadName"])
        self.assertIsNone(target["threadKey"])
        self.assertEqual(target["reason"], "room_top_level_top_level")

    def test_plans_reply_to_event_sends_using_resolved_target(self) -> None:
        plan = plan_reply_to_event(
            {
                "event": {
                    "kind": "message.thread_reply",
                    "space": {"name": "spaces/AAA", "type": "ROOM"},
                    "message": {
                        "thread": {"name": "spaces/AAA/threads/T1"},
                        "state": {"threadReply": True, "directMessage": False},
                    },
                },
                "text": "Answer in the same thread.",
                "requestId": "req-reply-route",
                "clientMessageId": "client-reply-route",
            }
        )

        self.assertEqual(
            plan["requests"],
            [
                {
                    "resource": "spaces.messages.create",
                    "method": "POST",
                    "path": "/v1/spaces/AAA/messages",
                    "query": {
                        "requestId": "req-reply-route",
                        "messageId": "client-reply-route",
                        "messageReplyOption": "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD",
                    },
                    "body": {
                        "text": "Answer in the same thread.",
                        "thread": {"name": "spaces/AAA/threads/T1"},
                    },
                }
            ],
        )
        self.assertEqual(plan["replyTarget"]["route"], "thread")
        self.assertEqual(plan["replyTarget"]["threadName"], "spaces/AAA/threads/T1")

    def test_plans_placeholders_from_event_reply_routing_metadata(self) -> None:
        plan = plan_placeholder_response(
            {
                "event": {
                    "kind": "message.mentioned_app",
                    "space": {"name": "spaces/AAA", "type": "ROOM"},
                    "message": {
                        "ref": {"name": "spaces/AAA/messages/ROOT"},
                        "state": {"threadReply": False, "directMessage": False},
                    },
                },
                "placeholderText": "Thinking...",
                "requestId": "req-event-placeholder",
                "clientMessageId": "client-event-placeholder",
                "correlationId": "event-root",
            }
        )

        self.assertEqual(plan["requests"][0]["path"], "/v1/spaces/AAA/messages")
        self.assertEqual(
            plan["requests"][0]["query"],
            {
                "requestId": "req-event-placeholder",
                "messageId": "client-event-placeholder",
                "messageReplyOption": "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD",
            },
        )
        self.assertEqual(
            plan["requests"][0]["body"]["thread"],
            {"threadKey": "chat-ai-sdk-reply-spaces-aaa-messages-root"},
        )
        self.assertEqual(plan["placeholder"]["replyTarget"]["route"], "thread")
        self.assertEqual(
            plan["placeholder"]["replyTarget"]["threadKey"],
            "chat-ai-sdk-reply-spaces-aaa-messages-root",
        )
        self.assertEqual(
            plan["placeholder"]["handle"]["replyTarget"]["threadKey"],
            "chat-ai-sdk-reply-spaces-aaa-messages-root",
        )

    def test_buffers_model_chunks_into_bounded_edit_stream_patches(self) -> None:
        input_payload = read_json("fixtures/messages/buffered-stream.json")
        expected = read_json("fixtures/expected/messages/buffered-stream.json")

        self.assertEqual(
            build_buffered_stream_patches(input_payload),
            expected["streaming"]["buffering"],
        )
        self.assertEqual(plan_buffered_stream_message(input_payload), expected)
        self.assertEqual(
            build_buffered_stream_patches({**input_payload, "throttleMs": 0})["cadence"][
                "throttleMs"
            ],
            0,
        )

    def test_selects_placeholder_text_from_configurable_defaults_and_modes(self) -> None:
        self.assertEqual(
            select_placeholder_text({}),
            {
                "kind": "chat.placeholder_text_selection",
                "text": "Thinking...",
                "mode": "first",
                "index": 0,
                "count": 3,
                "source": "default",
                "nextCursor": None,
                "randomSeed": None,
                "warnings": [],
            },
        )
        self.assertEqual(
            select_placeholder_text(
                {
                    "placeholderTexts": ["One", "Two", "Three"],
                    "placeholderMode": "roundRobin",
                    "placeholderCursor": 4,
                }
            ),
            {
                "kind": "chat.placeholder_text_selection",
                "text": "Two",
                "mode": "roundRobin",
                "index": 1,
                "count": 3,
                "source": "placeholderTexts",
                "nextCursor": 5,
                "randomSeed": None,
                "warnings": [],
            },
        )
        self.assertEqual(
            select_placeholder_text(
                {
                    "placeholderTexts": ["One", "Two", "Three"],
                    "placeholderMode": "random",
                    "placeholderRandomSeed": "abc",
                }
            ),
            {
                "kind": "chat.placeholder_text_selection",
                "text": "Three",
                "mode": "random",
                "index": 2,
                "count": 3,
                "source": "placeholderTexts",
                "nextCursor": None,
                "randomSeed": "abc",
                "warnings": [],
            },
        )

    def test_parses_admin_placeholder_configs_from_json_and_csv_strings(self) -> None:
        self.assertEqual(
            select_placeholder_text(
                {
                    "placeholderConfigJson": json.dumps(
                        {
                            "texts": [
                                "Thinking...",
                                "Checking the thread...",
                                "Reviewing attachments...",
                            ],
                            "mode": "roundRobin",
                            "cursor": 2,
                        }
                    )
                }
            )["text"],
            "Reviewing attachments...",
        )
        csv_selection = select_placeholder_text(
            {
                "placeholderConfigCsv": "Thinking...,Checking context...,Reviewing files...",
                "placeholderMode": "roundRobin",
                "placeholderCursor": 1,
            }
        )
        self.assertEqual(csv_selection["text"], "Checking context...")
        self.assertEqual(csv_selection["source"], "placeholderConfigCsv")
        self.assertEqual(csv_selection["nextCursor"], 2)

    def test_refuses_empty_placeholder_pools_and_unknown_modes(self) -> None:
        with self.assertRaisesRegex(TypeError, "at least one non-empty placeholder"):
            select_placeholder_text({"placeholderTexts": ["", "   "]})
        with self.assertRaisesRegex(TypeError, "placeholderMode"):
            select_placeholder_text(
                {
                    "placeholderTexts": ["Thinking..."],
                    "placeholderMode": "shuffle",
                }
            )

    def test_hydrates_placeholder_response_handle_from_created_message(self) -> None:
        plan = plan_placeholder_response(
            {
                "space": "spaces/AAA",
                "thread": "spaces/AAA/threads/T1",
                "placeholderConfigJson": json.dumps(
                    {
                        "texts": [
                            "Thinking...",
                            "Checking recent context...",
                            "Reviewing files...",
                        ],
                        "mode": "roundRobin",
                        "cursor": 1,
                    }
                ),
                "authMode": "user",
                "requestId": "req-placeholder",
                "clientMessageId": "client-placeholder",
                "correlationId": "event-123",
            }
        )
        seed = plan["placeholder"]["handle"]

        self.assertEqual(
            hydrate_placeholder_response_handle(
                seed,
                {
                    "name": "spaces/AAA/messages/created-placeholder",
                    "createTime": "2026-07-04T00:00:00Z",
                    "thread": {"name": "spaces/AAA/threads/T1"},
                },
            ),
            {
                "kind": "chat.placeholder_response_handle",
                "space": "spaces/AAA",
                "messageName": "spaces/AAA/messages/created-placeholder",
                "threadName": "spaces/AAA/threads/T1",
                "threadKey": None,
                "requestId": "req-placeholder",
                "clientMessageId": "client-placeholder",
                "correlationId": "event-123",
                "authMode": "user",
                "createdAt": "2026-07-04T00:00:00Z",
                "editable": True,
                "allowedUpdateMasks": ["text", "cardsV2", "accessoryWidgets"],
            },
        )
        self.assertEqual(
            plan["placeholder"]["textSelection"]["text"],
            "Checking recent context...",
        )
        self.assertEqual(plan["placeholder"]["textSelection"]["nextCursor"], 2)

    def test_plans_placeholder_completion_as_patch_only_with_explicit_fallback(
        self,
    ) -> None:
        handle = {
            "kind": "chat.placeholder_response_handle",
            "space": "spaces/AAA",
            "messageName": "spaces/AAA/messages/placeholder",
            "threadName": "spaces/AAA/threads/T1",
            "threadKey": None,
            "requestId": "req-placeholder",
            "clientMessageId": "client-placeholder",
            "correlationId": "event-123",
            "authMode": "app",
            "createdAt": "2026-07-04T00:00:00Z",
            "editable": True,
            "allowedUpdateMasks": ["text", "cardsV2", "accessoryWidgets"],
        }

        plan = plan_complete_placeholder_response(
            {
                "handle": handle,
                "text": "Final answer",
                "onPatchFailure": "createNewMessage",
                "fallbackRequestId": "req-fallback",
                "fallbackClientMessageId": "client-fallback",
            }
        )

        self.assertEqual(
            plan["requests"],
            [
                {
                    "resource": "spaces.messages.patch",
                    "method": "PATCH",
                    "path": "/v1/spaces/AAA/messages/placeholder",
                    "query": {"updateMask": "text"},
                    "body": {"text": "Final answer"},
                }
            ],
        )
        self.assertEqual(plan["placeholder"]["strategy"], "edit-placeholder")
        self.assertEqual(plan["placeholder"]["state"], "complete")
        self.assertEqual(plan["placeholder"]["updateMask"], "text")
        self.assertEqual(
            plan["placeholder"]["fallback"],
            {
                "onPatchFailure": "createNewMessage",
                "request": {
                    "resource": "spaces.messages.create",
                    "method": "POST",
                    "path": "/v1/spaces/AAA/messages",
                    "query": {
                        "requestId": "req-fallback",
                        "messageId": "client-fallback",
                        "messageReplyOption": "REPLY_MESSAGE_FALLBACK_TO_NEW_THREAD",
                    },
                    "body": {
                        "text": "Final answer",
                        "thread": {"name": "spaces/AAA/threads/T1"},
                    },
                },
            },
        )

    def test_refuses_to_complete_uneditable_placeholder_handles(self) -> None:
        with self.assertRaisesRegex(TypeError, "editable placeholder response handle"):
            plan_complete_placeholder_response(
                {
                    "handle": {
                        "kind": "chat.placeholder_response_handle",
                        "space": "spaces/AAA",
                        "messageName": None,
                        "editable": False,
                    },
                    "text": "Final answer",
                }
            )

    def test_refuses_ambiguous_placeholder_thread_targets(self) -> None:
        with self.assertRaisesRegex(TypeError, "only one of thread or threadKey"):
            plan_placeholder_response(
                {
                    "space": "spaces/AAA",
                    "thread": "spaces/AAA/threads/T1",
                    "threadKey": "same-turn",
                }
            )

    def test_refuses_placeholder_completion_outside_update_mask(self) -> None:
        with self.assertRaisesRegex(TypeError, "does not allow updating cardsV2"):
            plan_complete_placeholder_response(
                {
                    "handle": {
                        "kind": "chat.placeholder_response_handle",
                        "space": "spaces/AAA",
                        "messageName": "spaces/AAA/messages/placeholder",
                        "threadName": None,
                        "threadKey": None,
                        "requestId": "req-placeholder",
                        "clientMessageId": "client-placeholder",
                        "correlationId": "event-123",
                        "authMode": "app",
                        "createdAt": "2026-07-04T00:00:00Z",
                        "editable": True,
                        "allowedUpdateMasks": ["text"],
                    },
                    "cardsV2": [{"cardId": "blocked"}],
                }
            )

    def test_buffers_placeholder_completion_without_creating_second_message(self) -> None:
        plan = plan_buffered_placeholder_completion(
            {
                "handle": {
                    "kind": "chat.placeholder_response_handle",
                    "space": "spaces/AAA",
                    "messageName": "spaces/AAA/messages/placeholder",
                    "threadName": "spaces/AAA/threads/T1",
                    "threadKey": None,
                    "requestId": "req-placeholder",
                    "clientMessageId": "client-placeholder",
                    "correlationId": "event-123",
                    "authMode": "app",
                    "createdAt": "2026-07-04T00:00:00Z",
                    "editable": True,
                    "allowedUpdateMasks": ["text", "cardsV2", "accessoryWidgets"],
                },
                "chunks": ["One. ", "Two. ", "Three."],
                "maxPatches": 2,
                "minPatchChars": 1,
                "throttleMs": 250,
            }
        )

        self.assertEqual(plan["operation"], "messages.placeholder.bufferedComplete")
        self.assertEqual(len(plan["requests"]), 2)
        self.assertTrue(
            all(request["method"] == "PATCH" for request in plan["requests"])
        )
        self.assertTrue(
            all(
                request["resource"] == "spaces.messages.patch"
                for request in plan["requests"]
            )
        )
        self.assertEqual(plan["streaming"]["strategy"], "edit-placeholder-buffered")

    def test_plans_async_placeholder_handoff_and_local_queue(self) -> None:
        plan = plan_async_response(
            {
                "space": "spaces/AAA",
                "thread": "spaces/AAA/threads/T1",
                "eventId": "event-123",
                "correlationId": "event-123",
                "authMode": "app",
                "expectedWorkMs": 45_000,
                "receivedAt": "2026-07-04T00:00:00.000Z",
                "now": "2026-07-04T00:00:03.000Z",
                "respondWithPlaceholder": True,
                "placeholderText": "Thinking...",
                "requestId": "req-async-placeholder",
                "clientMessageId": "client-async-placeholder",
                "createdMessage": {
                    "name": "spaces/AAA/messages/placeholder",
                    "createTime": "2026-07-04T00:00:03.500Z",
                    "thread": {"name": "spaces/AAA/threads/T1"},
                },
                "queue": {
                    "adapter": "cloudTasks",
                    "target": "projects/p/locations/us-central1/queues/chat-ai",
                },
                "payloadRef": "gs://chat-ai-sdk/tasks/event-123.json",
            }
        )

        self.assertEqual(plan["kind"], "chat.async_response_plan")
        self.assertEqual(plan["status"], "defer")
        self.assertEqual(plan["strategy"], "placeholder_then_queue")
        self.assertEqual(
            plan["deadline"],
            {
                "syncDeadlineMs": 30000,
                "safetyMarginMs": 5000,
                "elapsedMs": 3000,
                "remainingMs": 27000,
                "workBudgetMs": 22000,
                "expectedWorkMs": 45000,
                "shouldDefer": True,
                "reason": "expected_work_exceeds_sync_budget",
            },
        )
        self.assertEqual(plan["idempotency"]["idempotencyKey"], "chat-event:event-123")
        self.assertTrue(plan["replyHandle"]["editable"])
        self.assertEqual(
            plan["replyHandle"]["messageName"],
            "spaces/AAA/messages/placeholder",
        )
        self.assertEqual(len(plan["placeholderPlan"]["requests"]), 1)
        self.assertEqual(plan["queue"]["adapter"], "cloudTasks")
        self.assertEqual(plan["queue"]["task"]["taskId"], "task-event-123")
        self.assertEqual(plan["queue"]["task"]["replyHandle"], plan["replyHandle"])
        self.assertEqual(
            plan["queue"]["task"]["finalDelivery"],
            {
                "strategy": "edit_placeholder",
                "successOperation": "messages.placeholder.complete",
                "errorOperation": "messages.placeholder.complete",
                "onPatchFailure": "createNewMessage",
            },
        )

        queue = InMemoryAsyncResponseQueue()
        self.assertEqual(
            queue.enqueue(plan["queue"]["task"]),
            {
                "kind": "chat.async_queue_enqueue_result",
                "status": "enqueued",
                "depth": 1,
                "taskId": "task-event-123",
            },
        )
        self.assertEqual(queue.dequeue(), plan["queue"]["task"])
        self.assertIsNone(queue.dequeue())

    def test_async_placeholder_handoff_carries_event_reply_routing_metadata(self) -> None:
        plan = plan_async_response(
            {
                "event": {
                    "kind": "message.mentioned_app",
                    "space": {"name": "spaces/AAA", "type": "ROOM"},
                    "message": {
                        "ref": {"name": "spaces/AAA/messages/ROOT"},
                        "state": {"threadReply": False, "directMessage": False},
                    },
                },
                "eventId": "event-root",
                "correlationId": "event-root",
                "expectedWorkMs": 45_000,
                "receivedAt": "2026-07-04T00:00:00.000Z",
                "now": "2026-07-04T00:00:03.000Z",
                "respondWithPlaceholder": True,
                "placeholderText": "Thinking...",
                "requestId": "req-async-route",
                "clientMessageId": "client-async-route",
                "createdMessage": {
                    "name": "spaces/AAA/messages/placeholder",
                    "createTime": "2026-07-04T00:00:03.500Z",
                    "thread": {"name": "spaces/AAA/threads/generated"},
                },
                "queue": {
                    "adapter": "cloudTasks",
                    "target": "projects/p/locations/us-central1/queues/chat-ai",
                },
                "payloadRef": "gs://chat-ai-sdk/tasks/event-root.json",
            }
        )

        self.assertEqual(plan["replyTarget"]["route"], "thread")
        self.assertEqual(
            plan["replyTarget"]["threadKey"],
            "chat-ai-sdk-reply-spaces-aaa-messages-root",
        )
        self.assertEqual(
            plan["placeholderPlan"]["requests"][0]["body"]["thread"],
            {"threadKey": "chat-ai-sdk-reply-spaces-aaa-messages-root"},
        )
        self.assertEqual(
            plan["replyHandle"]["threadName"],
            "spaces/AAA/threads/generated",
        )
        self.assertEqual(
            plan["replyHandle"]["replyTarget"]["threadKey"],
            "chat-ai-sdk-reply-spaces-aaa-messages-root",
        )
        self.assertEqual(plan["queue"]["task"]["space"], "spaces/AAA")
        self.assertEqual(
            plan["queue"]["task"]["replyTarget"]["threadKey"],
            "chat-ai-sdk-reply-spaces-aaa-messages-root",
        )
        self.assertIn(
            "System Note: Reply routing selected a thread reply target.",
            plan["systemNotes"],
        )

    def test_async_response_chooses_sync_or_queue_only_without_placeholder(self) -> None:
        self.assertEqual(
            plan_async_response(
                {
                    "space": "spaces/AAA",
                    "eventId": "event-fast",
                    "expectedWorkMs": 1000,
                    "respondWithPlaceholder": False,
                    "receivedAt": "2026-07-04T00:00:00.000Z",
                    "now": "2026-07-04T00:00:01.000Z",
                }
            )["strategy"],
            "sync_response",
        )

        slow = plan_async_response(
            {
                "space": "spaces/AAA",
                "eventId": "event-slow",
                "expectedWorkMs": 45_000,
                "respondWithPlaceholder": False,
                "receivedAt": "2026-07-04T00:00:00.000Z",
                "now": "2026-07-04T00:00:03.000Z",
                "payloadRef": "gs://chat-ai-sdk/tasks/event-slow.json",
            }
        )

        self.assertEqual(slow["status"], "defer")
        self.assertEqual(slow["strategy"], "queue_only")
        self.assertIsNone(slow["placeholderPlan"])
        self.assertIsNone(slow["replyHandle"])
        self.assertEqual(slow["queue"]["adapter"], "localMemory")
        self.assertEqual(slow["queue"]["task"]["taskId"], "task-event-slow")
        self.assertEqual(
            slow["queue"]["task"]["finalDelivery"]["strategy"],
            "create_message",
        )

    def test_queue_only_async_work_uses_reply_to_event_final_delivery(self) -> None:
        plan = plan_async_response(
            {
                "event": {
                    "kind": "message.thread_reply",
                    "space": {"name": "spaces/AAA", "type": "ROOM"},
                    "message": {
                        "thread": {"name": "spaces/AAA/threads/T1"},
                        "state": {"threadReply": True, "directMessage": False},
                    },
                },
                "eventId": "event-thread",
                "expectedWorkMs": 45_000,
                "respondWithPlaceholder": False,
                "receivedAt": "2026-07-04T00:00:00.000Z",
                "now": "2026-07-04T00:00:03.000Z",
                "payloadRef": "gs://chat-ai-sdk/tasks/event-thread.json",
            }
        )

        self.assertEqual(plan["status"], "defer")
        self.assertEqual(plan["strategy"], "queue_only")
        self.assertEqual(plan["replyTarget"]["threadName"], "spaces/AAA/threads/T1")
        self.assertEqual(
            plan["queue"]["task"]["finalDelivery"],
            {
                "strategy": "create_reply_to_event",
                "successOperation": "messages.replyToEvent",
                "errorOperation": "messages.replyToEvent",
                "onPatchFailure": "createNewMessage",
            },
        )
        self.assertEqual(
            plan["completion"]["finalDeliveryStrategy"],
            "create_reply_to_event",
        )


class ContextReaderTests(unittest.TestCase):
    def test_matches_shared_context_cases(self) -> None:
        for test_case in read_json("conformance/cases/messages.context.json"):
            with self.subTest(test_case["id"]):
                responses = [
                    read_json(response["fixture"])
                    for response in test_case["apiResponses"]
                ]
                if test_case["operation"] == "threads.readContext":
                    plan = plan_read_thread_context(test_case["input"])
                else:
                    plan = plan_read_space_context(test_case["input"])

                self.assertEqual(plan, test_case["expect"]["plan"])
                self.assertEqual(
                    build_conversation_context(test_case["input"], responses),
                    test_case["expect"]["context"],
                )

    def test_reader_requests_markdown_message_syntax_when_selected(self) -> None:
        plan = plan_read_space_context(
            {"space": "spaces/AAA", "markupSyntax": "MARKUP_SYNTAX_MARKDOWN"}
        )
        self.assertEqual(
            plan["requests"][0]["query"]["markupSyntax"],
            "MARKUP_SYNTAX_MARKDOWN",
        )
        self.assertEqual(plan["reader"]["markupSyntax"], "MARKUP_SYNTAX_MARKDOWN")
        with self.assertRaises(TypeError):
            plan_read_space_context({"space": "spaces/AAA", "markupSyntax": "HTML"})

    def test_model_projection_bounds_deeply_nested_quotes_iteratively(self) -> None:
        message: dict[str, object] = {
            "plainTextForModel": "leaf",
            "attachments": [],
            "quotedMessages": [],
        }
        for index in range(1_100):
            message = {
                "plainTextForModel": f"quote-{index}",
                "attachments": [],
                "quotedMessages": [message],
            }

        projected = project_model_context(
            {"kind": "chat.context", "messages": [message]},
            max_quote_depth=8,
        )

        self.assertTrue(projected["projection"]["quoteDepthLimited"])
        self.assertEqual(len(projected["fragments"]), 10)  # policy plus root and eight quotes

    def test_trims_model_context_by_estimated_token_budget(self) -> None:
        input_payload = {
            "space": "spaces/AAA",
            "authMode": "user",
            "limit": 5,
            "pageSize": 5,
            "order": "desc",
            "maxContextTokens": 45,
            "reserveOutputTokens": 5,
            "charsPerToken": 10,
        }
        responses = [
            read_json("fixtures/api-responses/messages/context-budget-page.json")
        ]
        plan = plan_read_space_context(input_payload)
        context = build_conversation_context(input_payload, responses)
        budget = context["modelTokenBudget"]

        self.assertEqual(
            plan["reader"]["modelTokenBudget"],
            {
                "maxTokens": 45,
                "reserveOutputTokens": 5,
                "availableTokens": 40,
                "strategy": "preserve_order",
                "estimator": {
                    "strategy": "chars_per_token",
                    "charsPerToken": 10,
                },
            },
        )
        self.assertEqual(budget["maxTokens"], 45)
        self.assertEqual(budget["reserveOutputTokens"], 5)
        self.assertEqual(budget["availableTokens"], 40)
        self.assertEqual(budget["includedMessages"], context["returnedMessages"])
        self.assertTrue(budget["truncated"])
        self.assertLessEqual(budget["estimatedTokensAfter"], 40)
        self.assertGreater(
            budget["estimatedTokensBefore"],
            budget["estimatedTokensAfter"],
        )
        self.assertGreater(budget["droppedMessages"], 0)
        self.assertTrue(context["partial"])
        self.assertTrue(context["truncated"])
        self.assertIn(
            "System Note: 3 message(s) were omitted to fit the model context budget of 40 estimated tokens.",
            context["systemNotes"],
        )
        self.assertEqual(
            [message["ref"]["name"] for message in context["messages"]],
            ["spaces/AAA/messages/budget-5", "spaces/AAA/messages/budget-4"],
        )

    def test_renders_custom_emoji_annotations_as_ai_facing_context_notes(self) -> None:
        context = build_conversation_context(
            {
                "space": "spaces/AAA",
                "authMode": "user",
                "limit": 1,
                "pageSize": 1,
                "order": "asc",
            },
            [
                {
                    "messages": [
                        {
                            "name": "spaces/AAA/messages/custom-emoji",
                            "text": "ship it :party_blob:",
                            "createTime": "2026-07-03T15:00:00Z",
                            "sender": {
                                "name": "users/ada",
                                "displayName": "Ada Lovelace",
                                "email": "ada@example.com",
                                "type": "HUMAN",
                            },
                            "annotations": [
                                {
                                    "type": "CUSTOM_EMOJI",
                                    "startIndex": 8,
                                    "length": 12,
                                    "customEmojiMetadata": {
                                        "customEmoji": {
                                            "name": "customEmojis/party_blob",
                                            "emojiName": ":party_blob:",
                                        },
                                    },
                                },
                            ],
                        }
                    ]
                }
            ],
        )

        self.assertIn(
            "System Note: Custom emoji :party_blob: (customEmojis/party_blob) appears in this message.",
            context["messages"][0]["systemNotes"],
        )

    def test_enriches_context_sender_identities_from_directory_cache_recursively(
        self,
    ) -> None:
        cache = InMemoryIdentityCache()
        sync_directory_users_to_cache(
            [
                {
                    "id": "ada",
                    "primaryEmail": "ada@example.com",
                    "name": {"fullName": "Ada Lovelace"},
                },
                {
                    "id": "grace",
                    "primaryEmail": "grace@example.com",
                    "name": {"fullName": "Grace Hopper"},
                },
            ],
            cache=cache,
            now_ms=1_782_930_000_000,
        )
        sync_directory_users_to_cache(
            [
                {
                    "id": "ada",
                    "primaryEmail": "ada@example.com",
                    "name": {"fullName": "Ada Lovelace"},
                }
            ],
            cache=cache,
            now_ms=1_782_933_600_000,
            mark_missing_stale=True,
        )

        context = build_conversation_context_with_identity(
            {
                "space": "spaces/AAA",
                "authMode": "user",
                "limit": 1,
                "pageSize": 1,
                "order": "asc",
                "maxQuoteDepth": 2,
            },
            [
                {
                    "messages": [
                        {
                            "name": "spaces/AAA/messages/root",
                            "text": "See quoted message",
                            "createTime": "2026-07-03T15:00:00Z",
                            "sender": {
                                "name": "users/ada",
                                "displayName": "users/ada",
                                "type": "HUMAN",
                            },
                            "quotedMessages": [
                                {
                                    "name": "spaces/AAA/messages/quote",
                                    "text": "Older context",
                                    "createTime": "2026-07-02T12:00:00Z",
                                    "sender": {
                                        "name": "users/grace",
                                        "displayName": "users/grace",
                                        "type": "HUMAN",
                                    },
                                }
                            ],
                        }
                    ]
                }
            ],
            identity_cache=cache,
        )

        message = context["messages"][0]
        quoted = message["quotedMessages"][0]

        self.assertEqual(
            message["sender"],
            {
                "name": "users/ada",
                "displayName": "Ada Lovelace",
                "email": "ada@example.com",
                "type": "HUMAN",
                "access": "available",
                "directoryStatus": "active",
                "source": "directory_cache",
                "stale": False,
                "lastDirectorySyncAt": "2026-07-01T19:20:00.000Z",
            },
        )
        self.assertIn(
            "System Note: The sender is Ada Lovelace <ada@example.com>.",
            message["systemNotes"],
        )
        self.assertEqual(
            quoted["sender"],
            {
                "name": "users/grace",
                "displayName": "Grace Hopper",
                "email": "grace@example.com",
                "type": "HUMAN",
                "access": "available",
                "directoryStatus": "stale",
                "source": "directory_cache",
                "stale": True,
                "lastDirectorySyncAt": "2026-07-01T18:20:00.000Z",
            },
        )
        self.assertIn(
            "System Note: The sender is Grace Hopper <grace@example.com>. This directory record is stale and may be out of date.",
            quoted["systemNotes"],
        )

    def test_keeps_context_handling_available_when_identity_enrichment_fails(
        self,
    ) -> None:
        class FailingCache:
            def get_by_id(self, user_id: str):
                raise RuntimeError("cache unavailable")

            def get_by_email(self, email: str):
                raise RuntimeError("cache unavailable")

        context = build_conversation_context_with_identity(
            {
                "space": "spaces/AAA",
                "authMode": "user",
                "limit": 1,
                "pageSize": 1,
            },
            [
                {
                    "messages": [
                        {
                            "name": "spaces/AAA/messages/root",
                            "text": "hello",
                            "createTime": "2026-07-03T15:00:00Z",
                            "sender": {
                                "name": "users/ada",
                                "displayName": "users/ada",
                                "type": "HUMAN",
                            },
                        }
                    ]
                }
            ],
            identity_cache=FailingCache(),
        )

        self.assertEqual(
            context["messages"][0]["sender"],
            {
                "name": "users/ada",
                "displayName": "users/ada",
                "email": None,
                "type": "HUMAN",
                "access": "available",
            },
        )
        self.assertIn(
            "System Note: Identity enrichment was skipped because the identity cache was unavailable.",
            context["systemNotes"],
        )


if __name__ == "__main__":
    unittest.main()


class DeveloperPreviewMessageSearchTest(unittest.TestCase):
    def test_search_plans_live_post_contract_with_user_auth(self) -> None:
        plan = plan_search_messages(
            {"space": "spaces/AAA", "query": "hello", "pageSize": 5000}
        )
        self.assertEqual(
            plan["requests"][0],
            {
                "resource": "spaces.messages.search",
                "method": "POST",
                "path": "/v1/spaces/-/messages:search",
                "query": {},
                "body": {
                    "filter": '(hello) AND space.name = "spaces/AAA"',
                    "pageSize": 100,
                    "view": "SEARCH_MESSAGES_VIEW_BASIC",
                },
            },
        )
        self.assertEqual(
            plan["capability"],
            {
                "ok": True,
                "authMode": "user",
                "requiredScopes": [
                    "https://www.googleapis.com/auth/chat.messages.readonly"
                ],
                "reasons": [],
            },
        )
        self.assertIn("Developer Preview", "\n".join(plan["warnings"]))
        self.assertIn("compatibility alias", "\n".join(plan["warnings"]))

    def test_search_builds_safe_semantic_filters_and_full_view_scopes(self) -> None:
        input_value = {
            "filters": {
                "text": "roadmap review",
                "spaces": ["spaces/AAA", "spaces/BBB"],
                "senders": ["users/123", "users/456"],
                "startTime": "2026-08-01T00:00:00Z",
                "endTime": "2026-08-11T00:00:00Z",
                "unread": True,
                "hasAttachments": True,
                "mentions": ["users/me"],
                "hasLinks": True,
            },
            "orderBy": "relevance desc",
            "view": "SEARCH_MESSAGES_VIEW_FULL",
        }
        search_filter = build_search_messages_filter(input_value)
        plan = plan_search_messages(input_value)

        self.assertIn('"roadmap review"', search_filter)
        self.assertIn('create_time >= "2026-08-01T00:00:00Z"', search_filter)
        self.assertIn(
            'space.name = "spaces/AAA" OR space.name = "spaces/BBB"',
            search_filter,
        )
        self.assertIn("attachment:*", search_filter)
        self.assertIn("is_unread()", search_filter)
        self.assertEqual(plan["requests"][0]["body"]["filter"], search_filter)
        self.assertEqual(
            plan["capability"]["requiredScopes"],
            [
                "https://www.googleapis.com/auth/chat.messages.readonly",
                "https://www.googleapis.com/auth/chat.users.readstate.readonly",
                "https://www.googleapis.com/auth/chat.users.spacesettings",
            ],
        )

    def test_search_rejects_ambiguous_unsafe_and_unsupported_inputs(self) -> None:
        with self.assertRaises(TypeError):
            plan_search_messages({})
        with self.assertRaises(TypeError):
            plan_search_messages({"filter": "hello", "query": "world"})
        with self.assertRaises(TypeError):
            plan_search_messages(
                {"filters": {"spaces": ['spaces/AAA" OR true']}}
            )
        with self.assertRaises(TypeError):
            plan_search_messages(
                {
                    "filter": "hello",
                    "filters": {
                        "startTime": "2026-08-11T00:00:00Z",
                        "endTime": "2026-08-10T00:00:00Z",
                    },
                }
            )
        with self.assertRaises(TypeError):
            plan_search_messages(
                {
                    "filters": {
                        "text": "hello",
                        "startTime": "2026-02-30T12:00:00Z",
                    }
                }
            )
        with self.assertRaises(TypeError):
            plan_search_messages({"filter": "hello", "orderBy": "create_time asc"})
        with self.assertRaises(TypeError):
            plan_search_messages(
                {"filters": {"text": "hello", "unread": "yes"}}
            )
        with self.assertRaises(TypeError):
            plan_search_messages({"filter": "x" * 1001})
        self.assertEqual(
            plan_search_messages({"filter": "x" * 1000})["requests"][0]["body"][
                "filter"
            ],
            "x" * 1000,
        )
        with self.assertRaises(TypeError):
            plan_search_messages(
                {
                    "filters": {
                        "text": "hello",
                        "startTime": "2026-08-10T12:00:00",
                    }
                }
            )

    def test_search_reports_filter_dependent_scopes_for_basic_view(self) -> None:
        self.assertEqual(
            plan_search_messages(
                {"filters": {"text": "hello", "unread": True}}
            )["capability"]["requiredScopes"],
            [
                "https://www.googleapis.com/auth/chat.messages.readonly",
                "https://www.googleapis.com/auth/chat.users.readstate.readonly",
            ],
        )
        self.assertEqual(
            plan_search_messages({"filter": "space.display_name:Project"})[
                "capability"
            ]["requiredScopes"],
            [
                "https://www.googleapis.com/auth/chat.messages.readonly",
                "https://www.googleapis.com/auth/chat.spaces.readonly",
            ],
        )
        self.assertEqual(
            plan_search_messages({"filter": 'space.space_type = "DIRECT_MESSAGE"'})[
                "capability"
            ]["requiredScopes"],
            [
                "https://www.googleapis.com/auth/chat.messages.readonly",
                "https://www.googleapis.com/auth/chat.spaces.readonly",
            ],
        )

    def test_search_composes_validated_space_types(self) -> None:
        input_value = {
            "filters": {
                "text": "update",
                "spaceTypes": ["DIRECT_MESSAGE", "GROUP_CHAT", "DIRECT_MESSAGE"],
            }
        }
        self.assertEqual(
            build_search_messages_filter(input_value),
            '"update" AND (space.space_type = "DIRECT_MESSAGE" OR space.space_type = "GROUP_CHAT")',
        )
        self.assertEqual(
            plan_search_messages(input_value)["capability"]["requiredScopes"],
            [
                "https://www.googleapis.com/auth/chat.messages.readonly",
                "https://www.googleapis.com/auth/chat.spaces.readonly",
            ],
        )
        with self.assertRaisesRegex(TypeError, r"filters.spaceTypes\[0\]"):
            build_search_messages_filter({"filters": {"spaceTypes": ["EVERYTHING"]}})

    def test_search_reports_app_auth_as_unavailable(self) -> None:
        plan = plan_search_messages({"filter": "hello", "authMode": "app"})
        self.assertFalse(plan["capability"]["ok"])
        self.assertIn(
            "spaces.messages.search requires user authentication.",
            plan["capability"]["reasons"],
        )

    def test_search_normalizes_and_bounds_results_without_raw_payloads(self) -> None:
        response = read_json("fixtures/api-responses/messages/search-page.json")
        normalized = normalize_search_messages_response(response, max_results=1)
        context = build_search_messages_context(response, max_results=1)

        self.assertEqual(normalized["returnedResults"], 1)
        self.assertEqual(normalized["omittedResults"], 1)
        self.assertEqual(normalized["nextPageToken"], "search-page-2")
        self.assertTrue(normalized["partial"])
        self.assertTrue(normalized["truncated"])
        self.assertFalse(normalized["inaccessible"])
        self.assertEqual(
            normalized["privacy"], {"maxResults": 1, "rawIncluded": False}
        )
        self.assertEqual(normalized["results"][0]["read"], False)
        self.assertEqual(normalized["results"][0]["spaceMuteSetting"], "MUTED")
        self.assertEqual(
            normalized["results"][0]["message"]["markupSyntax"],
            "MARKUP_SYNTAX_MARKDOWN",
        )
        self.assertIn(
            "System Note: Message spaces/AAA/messages/search-1",
            normalized["results"][0]["plainTextForModel"],
        )
        self.assertTrue(
            normalized["results"][0]["plainTextForModel"].endswith(
                "Roadmap review is ready."
            )
        )
        self.assertNotIn("raw", normalized["results"][0])
        self.assertEqual(
            normalized["results"][0]["message"]["sender"]["avatarUrl"],
            "https://example.invalid/ada.png",
        )
        self.assertEqual(context["kind"], "chat.message_search_context")
        self.assertTrue(context["truncated"])
        self.assertEqual(
            context["privacy"],
            {
                "maxResults": 1,
                "rawIncluded": False,
                "emailRedacted": True,
            },
        )
        self.assertNotIn("ada@example.com", json.dumps(context))
        self.assertIn("[redacted-email]", json.dumps(context))
        self.assertNotIn("avatarUrl", json.dumps(context))
        self.assertNotIn(
            "avatarUrl",
            json.dumps(build_search_messages_context(response, redact_emails=False)),
        )

    def test_search_handles_malformed_results_and_raw_opt_in(self) -> None:
        normalized = normalize_search_messages_response(
            {"results": [{"read": True}]}, include_raw=True
        )
        self.assertIsNone(normalized["results"][0]["message"])
        self.assertEqual(normalized["results"][0]["raw"], {"read": True})
        self.assertIn(
            "did not include an accessible Message",
            "\n".join(normalized["results"][0]["systemNotes"]),
        )
        with self.assertRaises(TypeError):
            normalize_search_messages_response({}, max_results=0)

    def test_anonymous_sender_does_not_use_directory_cache(self) -> None:
        cache = InMemoryIdentityCache()
        sync_directory_users_to_cache(
            [
                {
                    "id": "hidden",
                    "primaryEmail": "hidden@example.com",
                    "name": {"fullName": "Hidden Person"},
                }
            ],
            cache=cache,
        )
        context = build_conversation_context_with_identity(
            {"space": "spaces/AAA", "authMode": "user"},
            [{"messages": [read_json("fixtures/messages/identity/anonymous-user.json")]}],
            identity_cache=cache,
        )
        sender = context["messages"][0]["sender"]
        self.assertEqual(sender["displayName"], "Unknown sender")
        self.assertIsNone(sender["email"])
        self.assertEqual(sender["access"], "inaccessible")
        self.assertTrue(sender["anonymous"])
        self.assertNotIn("hidden@example.com", json.dumps(context))
        self.assertNotIn("Hidden Person", json.dumps(context))

    def test_replace_cards_plans_and_validates(self) -> None:
        plan = plan_replace_cards(
            {
                "message": "spaces/AAA/messages/BBB",
                "cardsV2": [{"cardId": "x", "card": {}}],
            }
        )
        self.assertEqual(
            plan["requests"][0]["path"], "/v1/spaces/AAA/messages/BBB:replaceCards"
        )
        self.assertEqual(
            plan["requests"][0]["body"], {"cardsV2": [{"cardId": "x", "card": {}}]}
        )
        self.assertEqual(plan["warnings"], [])
        clear_plan = plan_replace_cards({"message": "spaces/AAA/messages/BBB", "cardsV2": []})
        self.assertEqual(clear_plan["requests"][0]["body"], {"cardsV2": []})
        self.assertEqual(
            clear_plan["replaceCards"], {"message": "spaces/AAA/messages/BBB", "cardCount": 0}
        )
        self.assertIn("cannot add cards back", clear_plan["warnings"][0])
        self.assertTrue(clear_plan["dryRun"])
        self.assertTrue(clear_plan["capability"]["ok"])
        self.assertEqual(clear_plan["capability"]["authMode"], "app")

    def test_replace_cards_does_not_clear_missing_or_malformed_cards(self) -> None:
        with self.assertRaisesRegex(TypeError, "Expected cardsV2 to be an array"):
            plan_replace_cards({"message": "spaces/AAA/messages/BBB"})
        for cards in [None, {}, "", False, 0, ()]:
            with self.subTest(cards=cards):
                with self.assertRaisesRegex(TypeError, "Expected cardsV2 to be an array"):
                    plan_replace_cards({
                        "message": "spaces/AAA/messages/BBB", "cardsV2": cards
                    })

    def test_replace_cards_requires_app_authentication(self) -> None:
        plan = plan_replace_cards({
            "message": "spaces/AAA/messages/BBB", "cardsV2": [], "authMode": "user"
        })
        self.assertEqual(plan["capability"], {
            "ok": False,
            "authMode": "user",
            "requiredScopes": ["https://www.googleapis.com/auth/chat.bot"],
            "reasons": ["spaces.messages.replaceCards requires app authentication."],
        })
