"""TaDaMoo: the technical session (the last batch slot, `cache_slot`) and SLEEP / WAKE, behind the real server with a fake engine."""
import json
import threading
import time
import unittest
import urllib.error
import urllib.request
from unittest import mock

from serve import side_slot, test_parallel
from serve.server import engine_args
from serve.test_vram import Route as VramRoute
from serve.test_vram import EngineCommand

SIDE_CONTEXT = 1024
FAKE = test_parallel.FAKE_BATCH.replace('(" slot_read=1" if SR else ""), flush=True)',
                                        f'(" slot_read=1" if SR else "") + f" side_slot={{fit - 1}} side_context={SIDE_CONTEXT}", flush=True)')


class Technical(test_parallel.FakeEngineCase):
    def setUp(self):
        self.assertNotEqual(FAKE, test_parallel.FAKE_BATCH)
        with mock.patch.object(test_parallel, "FAKE_BATCH", FAKE):
            self.start(2, slot_cache=True)

    def ask(self, text, **more):
        body = {"messages": [{"role": "user", "content": text}], "max_tokens": 64, "reasoning_effort": "none", **more}
        req = urllib.request.Request(self.base + "/v1/chat/completions", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                return r.status, json.loads(r.read().decode())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read().decode())

    def sent(self):
        return self.log.read_text(encoding="utf-8")

    def test_a_side_call_runs_in_the_last_slot_and_says_so(self):
        code, r = self.ask("a title", cache_slot="side")
        self.assertEqual((code, r["cache_slot"]), (200, "side"))
        self.assertEqual(r["choices"][0]["message"]["content"], "ok, done.")
        self.assertEqual(self.engine.slot_held[0], [])                      # the conversation's slot was not touched
        self.assertTrue(self.engine.slot_held[1])

    def test_ordinary_requests_never_take_it(self):
        out = []
        ts = [threading.Thread(target=lambda: out.append(self.ask("LONGREPLY please", cache_slot="main"))) for _ in range(3)]
        seen = set()
        for t in ts:
            t.start()
        while any(t.is_alive() for t in ts):
            seen.add(self.engine.slot_busy[1])
            time.sleep(0.005)
        self.assertEqual([(c, r["cache_slot"]) for c, r in out], [(200, "main")] * 3)
        self.assertEqual(seen, {False})

    def test_beside_a_running_conversation(self):
        out = {}
        t = threading.Thread(target=lambda: out.update(main=self.ask("LONGREPLY please")))
        t.start()
        time.sleep(0.15)
        self.assertEqual(self.ask("a title", cache_slot="side")[1]["cache_slot"], "side")
        t.join()
        self.assertEqual(out["main"][0], 200)
        self.assertTrue(out["main"][1]["choices"][0]["message"]["content"].endswith("done."))
        self.assertNotIn("cache_slot", out["main"][1])                       # it did not ask

    def test_too_large_goes_to_a_conversation_slot_or_is_refused(self):
        code, r = self.ask("x" * 1500, cache_slot="side")
        self.assertEqual((code, r["cache_slot"]), (200, "main"))
        code, r = self.ask("x" * 1500, cache_slot="side_only")
        self.assertEqual(code, 400)
        self.assertIn("technical session", r["error"]["message"])
        self.assertEqual(self.ask("hi", cache_slot="left")[0], 400)

    def test_the_model_list_shows_it(self):
        m = self.get("/v1/models")["data"][0]
        self.assertEqual(m["side_slot"], {"slot": 1, "context": SIDE_CONTEXT})
        self.assertEqual(m["meta"]["side_n_ctx"], SIDE_CONTEXT)


class Config(unittest.TestCase):
    def test_one_more_slot_than_the_conversations(self):
        for parallel, slots in ((None, "2"), (1, "2"), (3, "4")):
            args = engine_args({"args": ["--max-context", "8192"], "side_context": 4096, **({"parallel": parallel} if parallel else {})})
            self.assertEqual(args[args.index("--side-context") + 1], "4096")
            self.assertEqual(args[args.index("--batch") + 1], slots)
        self.assertNotIn("--side-context", engine_args({"args": [], "side_context": 0}))

    def test_an_open_ended_answer_is_cut_to_the_room(self):
        e = mock.Mock(side_slot=1, side_context=1024, max_context=8192)
        self.assertEqual(side_slot.route(e, 100, 8084, {"cache_slot": "side"}), (True, 1024 - 16 - 100))
        self.assertEqual(side_slot.route(e, 100, 2000, {"cache_slot": "side"}), (False, 2000))
        self.assertEqual(side_slot.route(e, 100, 200, {}), (False, 200))


class Sleep(VramRoute):
    def setUp(self):
        super().setUp()
        self.engine.asleep, self.engine.can_sleep, self.orders = False, lambda: True, []

        def sleep(wake=False):
            self.orders.append("WAKE" if wake else "SLEEP")
            self.engine.asleep = not wake
            return {"vram_free_mib": 1}
        self.engine.sleep = sleep

    def test_sleep_wake_and_a_request_that_wakes(self):
        self.svc.load()
        self.assertEqual(self.request("/sleep", {})[1]["status"], "asleep")
        self.request("/sleep", {})                                           # asleep already: nothing is sent
        self.assertEqual(self.request("/wake", {})[1]["status"], "awake")
        self.request("/sleep", {})
        self.svc.load()                                                      # what every request does first
        self.assertEqual(self.orders, ["SLEEP", "WAKE", "SLEEP", "WAKE"])

    def test_an_engine_without_it(self):
        self.svc.load()
        self.engine.can_sleep = lambda: False
        self.assertEqual(self.request("/sleep", {})[0], 400)


class SleepLines(EngineCommand):
    def test_the_lines(self):
        e = self.engine(["VRAM reserve_mib=9 expert_slots=10\n", "VRAM reserve_mib=700 expert_slots=3700\n"])
        e.sleep()
        self.assertTrue(e.asleep)
        self.assertEqual(e.sleep(wake=True)["expert_slots"], 3700)
        self.assertFalse(e.asleep)
        self.assertEqual(e.proc.stdin.getvalue(), "SLEEP\nWAKE\n")


if __name__ == "__main__":
    unittest.main()
