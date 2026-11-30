import json
import unittest
from pathlib import Path
from unittest.mock import Mock

from googlechatai import (
    explain_chat_capability,
    get_thread_read_state,
    plan_get_thread_read_state,
    plan_update_thread_read_state,
    update_thread_read_state,
)

ROOT = Path(__file__).resolve().parents[3]
FIXTURE = json.loads(
    (ROOT / "fixtures/expected/threads/read-state-transition.json").read_text(
        encoding="utf-8"
    )
)
THREAD = FIXTURE["thread"]
CURSOR = FIXTURE["updated"]["lastReadTime"]
URL = f'https://chat.googleapis.com/v1/{FIXTURE["requestName"]}'


def get_access_token(*, force_refresh=False):
    return {"accessToken": "test-token", "refreshed": force_refresh}


class ThreadReadStateTest(unittest.TestCase):
    def test_uses_user_consent_and_separate_write_scope(self):
        read = plan_get_thread_read_state(THREAD)
        write = plan_update_thread_read_state(THREAD, last_read_time=CURSOR)
        self.assertEqual(read["capability"]["requiredScopes"], [FIXTURE["readScope"]])
        self.assertEqual(write["capability"]["requiredScopes"], [FIXTURE["writeScope"]])
        read_cap = explain_chat_capability(read["requests"][0]["resource"])
        write_cap = explain_chat_capability(
            write["requests"][0]["resource"], {"principal": "app"}
        )
        self.assertEqual(read_cap["principal"], "user")
        self.assertEqual(read_cap["requiredScopes"], [FIXTURE["readScope"]])
        self.assertEqual(read_cap["readWriteRisk"], "read")
        self.assertFalse(write_cap["ok"])
        self.assertEqual(write_cap["requiredScopes"], [FIXTURE["writeScope"]])
        self.assertEqual(write_cap["readWriteRisk"], "write")
        self.assertFalse(write["requests"][0]["idempotent"])

    def test_preserves_a_write_and_subsequent_read_that_move_cursor_backward(self):
        state = FIXTURE["initial"]

        def respond(request):
            nonlocal state
            if request["method"] == "PATCH":
                self.assertEqual(request["url"], f"{URL}?updateMask=lastReadTime")
                self.assertEqual(
                    request["body"],
                    {"name": FIXTURE["requestName"], "lastReadTime": CURSOR},
                )
                state = FIXTURE["updated"]
            else:
                self.assertEqual(request["method"], "GET")
                self.assertEqual(request["url"], URL)
                self.assertIsNone(request.get("body"))
            return {"ok": True, "status": 200, "headers": {}, "json": state}

        send = Mock(side_effect=respond)
        options = {"mode": "live", "auth": {"user": get_access_token}, "send": send}
        before = get_thread_read_state(THREAD, **options)
        patched = update_thread_read_state(THREAD, last_read_time=CURSOR, **options)
        after = get_thread_read_state(THREAD, **options)
        self.assertEqual(
            [result["steps"][0]["response"] for result in (before, patched, after)],
            [FIXTURE["initial"], FIXTURE["updated"], FIXTURE["updated"]],
        )
        self.assertEqual(send.call_count, 3)

    def test_keeps_writes_opt_in_and_blocks_app_authentication(self):
        send = Mock()
        auth = {"user": get_access_token}
        dry_run = update_thread_read_state(
            THREAD, last_read_time=CURSOR, auth=auth, send=send
        )
        self.assertEqual(dry_run["mode"], "dryRun")
        self.assertTrue(dry_run["ok"])
        app = update_thread_read_state(
            THREAD, last_read_time=CURSOR, auth_mode="app", mode="live", auth=auth, send=send
        )
        self.assertEqual(app["blocked"]["reason"], "capability")
        missing = update_thread_read_state(
            THREAD, last_read_time=CURSOR, mode="live",
            auth={"app": get_access_token}, send=send,
        )
        self.assertEqual(missing["blocked"]["reason"], "missing_auth")
        send.assert_not_called()

    def test_does_not_replay_a_patch_after_an_ambiguous_transient_failure(self):
        send = Mock(return_value={"ok": False, "status": 503, "headers": {}, "json": {}})
        result = update_thread_read_state(
            THREAD, last_read_time=CURSOR, mode="live", auth=get_access_token, send=send
        )
        self.assertFalse(result["ok"])
        self.assertEqual(result["steps"][0]["httpStatus"], 503)
        send.assert_called_once()

    def test_rejects_malformed_thread_names_and_missing_timestamps(self):
        for thread in FIXTURE["invalidThreads"]:
            with self.subTest(thread=thread), self.assertRaisesRegex(TypeError, "resource name"):
                plan_get_thread_read_state(thread)
        with self.assertRaisesRegex(TypeError, "lastReadTime"):
            plan_update_thread_read_state(THREAD, last_read_time="")
