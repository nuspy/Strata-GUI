"""serve/test_context_fit.py - the chat's context policies (serve/context_fit.py, POST /chat/fit): stop refuses,
the rolling window leaves the oldest turns out, compaction summarizes the middle once (a mocked model) - and both
keep the system prompt, the first user message and the recent turns verbatim.

    python -m unittest serve.test_context_fit
"""
from __future__ import annotations

import contextlib
import io
import json
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from serve import context_fit as CF
from serve.frontend import ChatTemplate
from serve.server import ByteTokenizer, MockEngine, Service, serve

ROOT = Path(__file__).resolve().parents[1]


def chat(n_turns: int, size: int = 100) -> list[dict]:
    """A system prompt, then n_turns user/assistant pairs, each message `size` characters (1 token per char below)."""
    out = [{"role": "system", "content": "SYSTEM " + "s" * (size - 7)}]
    for i in range(n_turns):
        out.append({"role": "user", "content": f"U{i} " + "u" * (size - 3 - len(str(i)))})
        out.append({"role": "assistant", "content": f"A{i} " + "a" * (size - 3 - len(str(i)))})
    return out


def count(msgs):                                     # one token per character, ten per message of overhead
    return sum(len(CF.text_of(m)) + 10 for m in msgs)


class Policies(unittest.TestCase):
    def test_split(self):
        m = chat(5) + [{"role": "user", "content": "now"}]
        head, tail = CF.split(m, 4)
        self.assertEqual((head, m[head - 1]["content"][:2]), (2, "U0"))
        self.assertEqual(m[tail]["role"], "user")
        self.assertGreaterEqual(len(m) - tail, 4)
        self.assertEqual(CF.split(m, 1)[1], len(m) - 1)    # at least the last user message

    def test_stop_refuses_and_changes_nothing(self):
        m = chat(10)
        r = CF.fit(m, "stop", count, context=1500, reserve=200)
        self.assertFalse(r["fits"])
        self.assertIn("nuova chat", r["error"]["message_it"])
        self.assertIs(r["messages"], m)
        self.assertTrue(CF.fit(chat(2), "stop", count, context=1500, reserve=200)["fits"])

    def test_rolling_keeps_head_and_tail(self):
        m = chat(10) + [{"role": "user", "content": "the question now"}]
        r = CF.fit(m, "rolling", count, context=1000, reserve=200)
        out = r["messages"]
        self.assertTrue(r["fits"])
        self.assertLessEqual(r["tokens"], 800)
        self.assertEqual(out[:2], m[:2])                            # system + first user message, verbatim
        self.assertEqual(out[-1], m[-1])                            # the newest message, verbatim
        self.assertEqual(out[2]["role"], "assistant")               # the note where the turns were
        self.assertIn(f"{r['dropped']} earlier messages", out[2]["content"])
        self.assertEqual(out[3]["role"], "user")                    # ... then a user message: it alternates
        self.assertEqual(out[3:], m[len(m) - len(out) + 3:])         # the recent turns unchanged, in order
        self.assertGreater(r["dropped"], 0)

    def test_rolling_that_cannot_fit(self):
        m = [{"role": "user", "content": "x" * 900}, {"role": "assistant", "content": "y"},
             {"role": "user", "content": "z" * 900}]
        r = CF.fit(m, "rolling", count, context=1000, reserve=200)
        self.assertFalse(r["fits"])
        self.assertIn("non entrano", r["error"]["message_it"])

    def test_compact_summarizes_the_middle_once(self):
        calls = []

        def summarize(system, user):
            calls.append((system, user))
            return "## Goals\n- test the policy\n```\nid=42\n```"
        m = chat(12) + [{"role": "user", "content": "latest question"}]
        r = CF.fit(m, "compact", count, context=3000, reserve=200, summarize=summarize, threshold=0.8, keep_recent=4)
        self.assertEqual(len(calls), 1)
        self.assertIn("VERBATIM", calls[0][0])
        self.assertIn("A0 ", calls[0][1])                           # the middle starts with the first answer
        self.assertNotIn("U0 ", calls[0][1])                        # the first user message is not summarized
        self.assertNotIn("latest question", calls[0][1])            # nor are the recent turns
        out, info = r["messages"], r["compacted"]
        self.assertEqual(out[:2], m[:2])
        self.assertEqual(out[2]["role"], "assistant")
        self.assertTrue(out[2]["content"].startswith(CF.SUMMARY_PREFIX))
        self.assertIn("id=42", out[2]["content"])
        self.assertEqual(out[3:], m[info["end"]:])
        self.assertGreaterEqual(len(m) - info["end"], 4)
        self.assertEqual((info["start"], info["count"]), (2, info["end"] - 2))
        # under the threshold: nothing happens and the model is not asked
        r = CF.fit(chat(2), "compact", count, context=3000, reserve=200, summarize=summarize)
        self.assertIsNone(r["compacted"])
        self.assertEqual(len(calls), 1)

    def test_bad_policy(self):
        with self.assertRaises(ValueError):
            CF.fit(chat(1), "drop-everything", count, 1000, 100)


class Http(unittest.TestCase):
    def setUp(self):
        tok = ByteTokenizer()
        self.svc = Service(MockEngine(tok, "ok", max_context=4096), tok, ChatTemplate(ROOT / "serve/chat_template.jinja"))
        self.sent = []
        self.svc.loader_post = lambda body: (self.sent.append(body), {"choices": [{"message": {
            "content": "- the user tests compaction\n- key: K-7"}}]})[1]
        self.httpd = serve(self.svc, port=0)
        self.host = f"127.0.0.1:{self.httpd.server_address[1]}"

    def tearDown(self):
        self.httpd.shutdown()
        self.httpd.server_close()

    def call(self, body, headers=None):
        req = urllib.request.Request(f"http://{self.host}/chat/fit", method="POST", data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json", **(headers or {})})
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def test_counted_by_the_server_s_tokenizer(self):
        m = chat(3, 50)
        status, r = self.call({"messages": m, "policy": "stop", "reserve": 512})
        self.assertEqual(status, 200, r)
        self.assertTrue(r["fits"])
        self.assertEqual((r["context"], r["limit"]), (4096, 3584))
        self.assertGreater(r["tokens"], sum(len(x["content"]) for x in m))   # the template's tokens are counted too

    def test_compact_through_the_server(self):
        m = chat(30, 120) + [{"role": "user", "content": "and now?"}]
        with contextlib.redirect_stdout(io.StringIO()):
            status, r = self.call({"messages": m, "policy": "compact", "reserve": 256, "threshold": 0.8,
                                   "keep_recent": 4}, {"Origin": f"http://{self.host}"})
        self.assertEqual(status, 200, r)
        self.assertEqual(len(self.sent), 1)
        self.assertEqual(self.sent[0]["reasoning_effort"], "none")
        self.assertTrue(r["fits"])
        self.assertIn("K-7", r["messages"][2]["content"])
        self.assertEqual(r["messages"][:2], m[:2])
        self.assertEqual(r["messages"][-1], m[-1])

    def test_guards(self):
        self.assertEqual(self.call({"messages": chat(1)}, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.call({"messages": []})[0], 400)
        self.assertEqual(self.call({"messages": chat(1), "policy": "nope"})[0], 400)
        self.svc.api_key = "k"
        self.assertEqual(self.call({"messages": chat(1)})[0], 401)


if __name__ == "__main__":
    unittest.main()
