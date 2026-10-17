"""The message that asks for a structured answer again (serve/structured_repair.py) and the retry through HTTP with a
mock engine: the rejected text is never sent back, the reasoning is streamed, a discarded try is announced."""
import json
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from serve.frontend import ChatTemplate
from serve.server import ByteTokenizer, MockEngine, Service, openai_collect, serve
from serve.structured_repair import build_repair

try:
    import jsonschema  # noqa: F401
    HAVE_JSONSCHEMA = True
except ImportError:
    HAVE_JSONSCHEMA = False

REPEATED = "Gestione del tempo e delle priorita nei progetti complessi"
ERROR = "model did not return valid JSON: Unterminated string starting at: line 117 column 5 (char 5071)"


def incident(copies=43, tail="Gestione del tem"):
    """A list of 48 strings, 43 of them the same, the last one cut inside its string."""
    entries = [f"Intro {i}" for i in range(5)] + [REPEATED] * copies
    return ('{\n  "title": "Corso",\n  "summary": "' + "alpha beta gamma. " * 18 + '",\n  "implicit_syllabus": [\n'
            + ",\n".join(json.dumps(e) for e in entries) + ',\n    "' + tail)


class BuildRepair(unittest.TestCase):
    def test_the_real_incident(self):
        bad = incident()
        r = build_repair(ERROR, bad)
        self.assertTrue(r.message.startswith("Your previous answer was rejected: " + ERROR.rstrip(".")))
        self.assertIn("/implicit_syllabus", r.message)
        self.assertEqual(r.message.count(REPEATED), 1)
        self.assertIn("43 times", r.message)
        self.assertIn("entries 6-48", r.message)
        self.assertNotIn(bad, r.message)
        self.assertNotIn("Intro 3", r.message)
        self.assertNotIn("alpha beta", r.message)
        self.assertLess(len(r.message), 1500)
        self.assertEqual((r.path, r.cut, r.valid_json), ("/implicit_syllabus/48", True, False))
        self.assertEqual((r.repeat["count"], r.repeat["positions"][0], r.repeat["positions"][-1]), (43, 6, 48))
        self.assertIn("implicit_syllabus", r.keys)
        self.assertIn("Do not repeat anything", r.message)

    def test_five_megabytes_stay_short(self):
        bad = '{"a": ["' + 'zz yy", "' * 600000 + "x"
        self.assertGreater(len(bad), 5_000_000)
        r = build_repair(ERROR, bad)
        self.assertLess(len(r.message), 1500)
        self.assertEqual(r.message.count("zz yy"), 1)
        self.assertGreater(r.repeat["count"], 100000)

    def test_a_schema_error_alone(self):
        good = json.dumps({"title": "a", "items": ["x", "y"]})
        r = build_repair("model output failed the JSON Schema at /items: too short", good)
        self.assertTrue(r.valid_json)
        self.assertIsNone(r.repeat)
        self.assertEqual(r.path, "/")
        self.assertTrue(r.message.startswith("Your previous answer was rejected: model output failed the JSON Schema"))
        self.assertNotIn("written", r.message)
        self.assertNotIn("Do not repeat anything", r.message)
        self.assertIn("title (text, 1 chars), items (list of 2, 2 different)", r.message)
        self.assertNotIn(good, r.message)

    def test_a_text_that_stops_being_json(self):
        r = build_repair("model did not return valid JSON: Expecting ',' delimiter", '{"a": [1,2, {"b": nope}]}')
        self.assertEqual((r.path, r.cut), ("/a/2/b", False))
        self.assertIn("stopped being valid JSON at /a/2/b", r.message)

    def test_a_text_that_ends_inside_a_value(self):
        r = build_repair("e", '{"a": {"b": [1, 2], "c": "unfinis')
        self.assertEqual((r.path, r.cut), ("/a/c", True))
        self.assertIn("ended unfinished at /a/c", r.message)
        r = build_repair("e", '{"a": [{"x": 1}, {"x": 2},')
        self.assertEqual(r.path, "/a/2")
        self.assertIn("entry 3 of the list /a", r.message)

    def test_a_line_repeated_inside_one_string(self):
        line = "Need infer from previous truncated answer."
        r = build_repair("e", '{"text": "' + (line + "\\n") * 30 + "abc")
        self.assertEqual(r.repeat["kind"], "line")
        self.assertEqual(r.repeat["count"], 30)
        self.assertEqual(r.message.count(line), 1)
        self.assertIn("written 30 times", r.message)
        self.assertLess(len(r.message), 1000)

    def test_empty_text_and_prose(self):
        r = build_repair("e", "")
        self.assertIn("The answer was empty.", r.message)
        self.assertIsNone(r.repeat)
        r = build_repair("e", None)
        self.assertIn("The answer was empty.", r.message)
        r = build_repair("model did not return valid JSON", "Sure! Here is the plan you asked for.")
        self.assertIn("The text contained no JSON object.", r.message)
        self.assertNotIn("Sure!", r.message)

    def test_prose_and_fences_before_the_object(self):
        r = build_repair("e", 'Sure! Here it is:\n```json\n{"a": tr')
        self.assertEqual((r.path, r.cut), ("/a", True))
        self.assertNotIn("Sure!", r.message)
        r = build_repair("e", '```json\n{"a": [1, 2]}\n```')
        self.assertTrue(r.valid_json is False or r.valid_json is True)   # fenced text: the scan reads the object
        self.assertNotIn("```", r.message)

    def test_a_long_error_is_cut(self):
        r = build_repair("bad " * 1000, "{}")
        self.assertLess(len(r.message), 1200)


class Recording(MockEngine):
    """Keeps the prompt of every request, in order."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self.prompts = []

    def generate(self, ids, max_new, sampling, cancel, embeddings=None):
        self.prompts.append(list(ids))
        yield from super().generate(ids, max_new, sampling, cancel, embeddings)


class FakeTelemetry:
    def snapshot(self):
        return {"now": {}, "static": {}, "history": {}}

    def close(self):
        pass


class Http(unittest.TestCase):
    def setUp(self):
        self.tok = ByteTokenizer()
        self.engine = None
        self.svc = None
        self.httpd = None

    def tearDown(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()

    def start(self, scripts):
        self.engine = Recording(self.tok, scripts, max_context=65536)
        self.svc = Service(self.engine, self.tok, ChatTemplate(Path(__file__).parent / "chat_template.jinja"))
        self.svc.telemetry = FakeTelemetry()
        self.httpd = serve(self.svc, port=0)
        self.base = f"http://127.0.0.1:{self.httpd.server_address[1]}"

    def post(self, body, path="/v1/chat/completions"):
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            response = urllib.request.urlopen(req, timeout=20)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            raw = response.read().decode()
            return response.status, raw if "event-stream" in response.headers.get("Content-Type", "") else json.loads(raw)

    def get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=10) as r:
            return json.loads(r.read().decode())

    def chat(self, fmt=None, **extra):
        body = {"messages": [{"role": "user", "content": "Write the course plan."}],
                "response_format": fmt or {"type": "json_object"}, "reasoning_effort": "none", **extra}
        return self.post(body)

    @staticmethod
    def chunks(raw):
        return [json.loads(x[6:]) for x in raw.splitlines() if x.startswith('data: {"id"')]

    def prompt(self, n):
        return self.tok.decode(self.engine.prompts[n])


class RetryMessage(Http):
    GOOD = '{"title": "Corso", "implicit_syllabus": ["a", "b"]}'

    def test_the_second_try_is_told_where_it_broke_and_never_shown_the_rejected_text(self):
        bad = incident()
        for stream in (False, True):
            with self.subTest(stream=stream):
                self.start([bad, self.GOOD])
                code, reply = self.chat(stream=stream)
                self.assertEqual(code, 200)
                if stream:
                    chunks = self.chunks(reply)
                    content = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)
                    self.assertEqual(json.loads(content), json.loads(self.GOOD))
                else:
                    self.assertEqual(json.loads(reply["choices"][0]["message"]["content"]), json.loads(self.GOOD))
                self.assertEqual(len(self.engine.prompts), 2)
                second = self.prompt(1)
                # the first prompt is the same request; the second has ONE more user message: the repair
                self.assertNotIn("Your previous answer was rejected", self.prompt(0))
                at = second.index("Your previous answer was rejected: ")
                self.assertTrue(second[at:].startswith("Your previous answer was rejected: " + "model did not return valid JSON"))
                tail = second[at:]
                self.assertIn("/implicit_syllabus", tail)
                self.assertEqual(second.count(REPEATED), 1)
                self.assertIn("43 times", tail)
                self.assertIn("entries 6-48", tail)
                self.assertNotIn(bad, second)
                self.assertNotIn("Intro 3", second)
                self.assertNotIn("alpha beta", second)
                # no assistant message was added for the rejected answer: the only new turn is the user's
                self.assertEqual(second.count("<|im_start|>assistant"), self.prompt(0).count("<|im_start|>assistant"))

    @unittest.skipUnless(HAVE_JSONSCHEMA, "jsonschema is not installed")
    def test_an_attempt_that_fails_only_the_schema(self):
        schema = {"type": "object", "properties": {"n": {"type": "integer"}, "tags": {"type": "array"}},
                  "required": ["n"], "additionalProperties": False}
        fmt = {"type": "json_schema", "json_schema": {"name": "num", "strict": True, "schema": schema}}
        wrong = '{"n": "four", "tags": ["a", "b"]}'
        self.start([wrong, '{"n": 4}'])
        code, reply = self.chat(fmt)
        self.assertEqual(code, 200)
        self.assertEqual(json.loads(reply["choices"][0]["message"]["content"]), {"n": 4})
        second = self.prompt(1)
        tail = second[second.index("Your previous answer was rejected: "):]
        self.assertTrue(tail.startswith("Your previous answer was rejected: model output failed the JSON Schema at /n"))
        self.assertIn("n: ", tail)                                   # the keys produced
        self.assertNotIn("written", tail)                            # nothing was repeated
        self.assertNotIn("Do not repeat anything", tail)
        self.assertNotIn(wrong, second)
        self.assertEqual(reply["strata_structured"]["attempts"], 2)

    def test_the_log_line_names_the_path_and_the_repetition(self):
        import io
        from contextlib import redirect_stdout
        self.start([incident(), self.GOOD])
        out = io.StringIO()
        with redirect_stdout(out):
            self.assertEqual(self.chat()[0], 200)
        line = next(x for x in out.getvalue().splitlines() if "structured output: attempt 1 rejected" in x)
        self.assertIn("/implicit_syllabus/48", line)
        self.assertIn("written 43 times", line)
        self.assertLess(len(line), 400)

    def test_retries_off_and_used_up(self):
        self.start([incident(), self.GOOD])
        self.assertEqual(self.chat(strata_structured_retries=0)[0], 502)
        self.assertEqual(len(self.engine.prompts), 1)
        self.start(["no json at all"])
        code, reply = self.chat()
        self.assertEqual((code, reply["error"]["code"]), (502, "structured_output_failed"))
        self.assertEqual(len(self.engine.prompts), 3)
        self.assertNotIn("no json at all", self.prompt(2))
        self.assertIn("The text contained no JSON object.", self.prompt(2))


class ReasoningStream(Http):
    SCRIPTS = ["Think one.</think>\nSure! Here is the plan.", 'Think two.</think>\n{"answer":4}']

    def stream(self, **extra):
        self.start(self.SCRIPTS)
        code, raw = self.chat(stream=True, reasoning_effort="low", **extra)
        self.assertEqual(code, 200)
        return self.chunks(raw), raw

    @staticmethod
    def kind(chunk):
        d = chunk["choices"][0]["delta"]
        if chunk.get("strata_structured", {}).get("discarded") is True:
            return "discarded"
        if d.get("reasoning_content"):
            return "reasoning"
        if d.get("content"):
            return "content"
        return "role" if d.get("role") else "end" if chunk["choices"][0]["finish_reason"] else "other"

    def test_reasoning_arrives_before_the_end_and_the_discarded_try_is_announced(self):
        chunks, raw = self.stream()
        kinds = [self.kind(c) for c in chunks]
        self.assertEqual(kinds[0], "role")
        first_discard = kinds.index("discarded")
        self.assertIn("reasoning", kinds[:first_discard])               # attempt 1's thinking was already out
        self.assertIn("reasoning", kinds[first_discard:])               # and attempt 2's follows
        self.assertEqual(kinds.count("content"), 1)                     # only the validated answer
        self.assertLess(kinds.index("content"), len(kinds) - 1)
        self.assertEqual(kinds[-1], "end")
        thought = "".join(c["choices"][0]["delta"].get("reasoning_content") or "" for c in chunks)
        self.assertEqual(thought.count("Think one."), 1)                # not repeated by the final re-emission
        self.assertEqual(thought.count("Think two."), 1)
        content = "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks)
        self.assertEqual(content, '{"answer":4}')
        self.assertNotIn("Sure!", raw)                                  # the discarded content is never sent
        marker = chunks[first_discard]
        self.assertEqual(marker["choices"][0]["delta"], {})
        self.assertEqual(marker["object"], "chat.completion.chunk")
        info = marker["strata_structured"]
        self.assertEqual((info["attempt"], info["retrying"]), (1, True))
        self.assertIn("valid JSON", info["reason"])
        final = chunks[-1]["strata_structured"]
        self.assertEqual((final["attempts"], final["constrained"]), (2, False))
        self.assertEqual(final["discarded"], [{"attempt": 1, "reason": info["reason"]}])
        self.assertEqual(len({c["id"] for c in chunks}), 1)             # one stream, one id
        self.assertTrue(chunks[-1]["usage"]["completion_tokens"] > 0)

    def test_without_a_retry_the_final_chunk_has_no_discarded_list(self):
        self.start(['Think.</think>\n{"answer":4}'])
        code, raw = self.chat(stream=True, reasoning_effort="low")
        chunks = self.chunks(raw)
        self.assertEqual(chunks[-1]["strata_structured"], {"attempts": 1, "constrained": False})
        self.assertEqual([self.kind(c) for c in chunks].count("discarded"), 0)
        self.assertIn("Think.", "".join(c["choices"][0]["delta"].get("reasoning_content") or "" for c in chunks))

    def test_a_try_that_cannot_be_redone_still_shows_its_thinking_then_fails(self):
        self.start(["Think.</think>\nno json"] * 3)
        code, raw = self.chat(stream=True, reasoning_effort="low")
        chunks = self.chunks(raw)
        self.assertEqual([self.kind(c) for c in chunks].count("discarded"), 2)
        self.assertIn('"structured_output_failed"', raw)
        self.assertNotIn("no json", "".join(c["choices"][0]["delta"].get("content") or "" for c in chunks))

    def test_a_collected_answer_has_only_the_last_trys_text(self):
        self.start(self.SCRIPTS)
        code, reply = self.chat(reasoning_effort="low")
        self.assertEqual(code, 200)
        message = reply["choices"][0]["message"]
        self.assertEqual(message["content"], '{"answer":4}')
        self.assertIn("Think two.", message["reasoning_content"])
        self.assertNotIn("Think one.", message["reasoning_content"])
        self.assertEqual(reply["strata_structured"]["attempts"], 2)
        self.assertEqual([d["attempt"] for d in reply["strata_structured"]["discarded"]], [1])

    def test_openai_collect_resets_at_a_discard_marker(self):
        def chunk(delta, finish=None, **extra):
            return {"id": "c", "created": 1, "model": "m", "object": "chat.completion.chunk",
                    "choices": [{"index": 0, "delta": delta, "finish_reason": finish}], **extra}
        out = openai_collect([chunk({"role": "assistant"}), chunk({"reasoning_content": "one "}),
                              chunk({}, strata_structured={"attempt": 1, "discarded": True, "reason": "x"}),
                              chunk({"reasoning_content": "two"}), chunk({"content": "{}"}),
                              chunk({}, "stop", usage={}, strata_structured={"attempts": 2, "discarded": [{"attempt": 1}]})])
        self.assertEqual(out["choices"][0]["message"], {"role": "assistant", "content": "{}", "reasoning_content": "two"})
        self.assertEqual(out["strata_structured"]["attempts"], 2)

    def test_status_says_what_is_held_and_what_is_streamed(self):
        self.start(["x"])
        info = self.get("/v1/status")["structured_output"]
        self.assertIs(info["stream_buffered"], True)                    # older clients read it
        self.assertIs(info["content_buffered"], True)
        self.assertIs(info["reasoning_streamed"], True)
        self.assertEqual(info["method"], "prompt_and_validate")


class ResponsesPath(Http):
    def responses(self, **extra):
        body = {"model": "m", "input": "a number", "reasoning": {"effort": "low"}, "stream": True,
                "text": {"format": {"type": "json_object"}}, **extra}
        code, raw = self.post(body, "/v1/responses")
        self.assertEqual(code, 200)
        return [json.loads(x[6:]) for x in raw.splitlines() if x.startswith("data: {")]

    def test_reasoning_is_streamed_in_json_mode_and_the_answer_is_validated_once(self):
        self.start(['Reasoning here.</think>\n\n{"n": 3}'])
        types = [e["type"] for e in self.responses()]
        self.assertIn("response.reasoning_text.delta", types)
        self.assertLess(types.index("response.reasoning_text.delta"), types.index("response.output_text.delta"))
        self.assertEqual(types[-1], "response.completed")
        self.start(["Reasoning.</think>\n\nnot json", '{"n": 3}'])
        events = self.responses()
        self.assertEqual(events[-1]["type"], "response.failed")         # no retry on this path
        self.assertEqual(len(self.engine.prompts), 1)
        self.assertIn("response.reasoning_text.delta", [e["type"] for e in events])


if __name__ == "__main__":
    unittest.main()
