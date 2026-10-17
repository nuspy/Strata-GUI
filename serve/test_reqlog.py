"""The request log (serve/reqlog.py) and its endpoints (/api/reqlog, /api/reqlog/export, /api/reqlog/clear) with a mock
engine: what a request leaves in it, in which order, and who may read or clear it."""
import http.client
import io
import json
import socket
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from serve import reqlog as rl
from serve import server
from serve.frontend import ChatTemplate
from serve.server import ByteTokenizer, EngineLogTail, LogTee, MockEngine, Service, reqlog_params, serve

SECRET = "sk-test-secret-key"


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


class Gathering(unittest.TestCase):
    def test_pieces_are_gathered_into_few_events(self):
        clock = Clock()
        log = rl.RequestLog(clock=clock)
        log.add("r1", "request", {"endpoint": "/v1/chat/completions"}, '{"a": 1}')
        for i in range(500):
            log.piece("r1", "reasoning", f"word{i} ")
            clock.t += 0.001
        log.piece("r1", "content", "the answer")
        log.add("r1", "finish", {"finish_reason": "stop"})
        events = log.snapshot()
        thought = [e for e in events if e["kind"] == "reasoning"]
        self.assertLessEqual(len(thought), 3)                      # 500 pieces, a few events
        self.assertEqual("".join(e["text"] for e in thought), "".join(f"word{i} " for i in range(500)))
        self.assertEqual([e["kind"] for e in events if e["kind"] != "reasoning"], ["request", "content", "finish"])
        self.assertEqual([e["id"] for e in events], list(range(1, len(events) + 1)))

    def test_a_piece_is_cut_into_events_by_time_and_size(self):
        clock = Clock()
        log = rl.RequestLog(clock=clock)
        log.piece("r1", "reasoning", "a")
        clock.t += rl.GATHER_S + 0.1
        log.piece("r1", "reasoning", "b")                        # the gathering one was old enough: stored
        log.piece("r1", "reasoning", "c" * rl.GATHER_CHARS)      # big enough: stored at once
        self.assertEqual([e["text"][:2] for e in log.snapshot()], ["ab", "cc"])     # "b" met the old gathering
        log.piece("r1", "reasoning", "d")
        self.assertEqual(len(log.snapshot()), 3)                                    # a snapshot has the gathering one

    def test_attempts_are_kept_apart(self):
        log = rl.RequestLog()
        log.piece("r1", "content", "first", attempt=1)
        log.piece("r1", "content", "second", attempt=2)
        events = log.snapshot()
        self.assertEqual([(e["data"]["attempt"], e["text"]) for e in events], [(1, "first"), (2, "second")])

    def test_a_disabled_log_keeps_nothing(self):
        log = rl.RequestLog(enabled=False)
        self.assertIsNone(log.add("r1", "request", {"a": 1}, "x"))
        log.piece("r1", "content", "x")
        self.assertEqual(log.snapshot(), [])
        view = log.since(0)
        self.assertEqual((view["enabled"], view["events"]), (False, []))


class Budget(unittest.TestCase):
    def test_the_oldest_events_go_and_the_count_is_kept(self):
        log = rl.RequestLog(max_chars=1 << 16)
        for i in range(40):
            log.add("r1", "content", None, f"{i:02d}" + "x" * 5000)
        self.assertLessEqual(log.chars, log.max_chars)
        view = log.since(0)
        self.assertGreater(view["dropped"]["events"], 0)
        self.assertGreater(view["dropped"]["chars"], 0)
        self.assertEqual(view["dropped"]["events"] + len(view["events"]), 40)
        self.assertTrue(view["events"][-1]["text"].startswith("39"))
        self.assertEqual(view["capacity_chars"], 1 << 16)
        self.assertEqual(view["held_chars"], log.chars)
        text = "".join(rl.export_text(log))
        self.assertIn(f"{view['dropped']['events']} older events", text)

    def test_since_returns_newer_events_and_the_newest_when_too_many_wait(self):
        log = rl.RequestLog()
        for i in range(10):
            log.add("r1", "server", None, f"line {i} " + "y" * 1000)
        self.assertEqual([e["id"] for e in log.since(7)["events"]], [8, 9, 10])
        self.assertEqual(log.since(10)["events"], [])
        view = log.since(0, max_chars=3000)
        self.assertEqual(view["events"][-1]["id"], 10)
        self.assertLess(len(view["events"]), 10)
        self.assertEqual(view["skipped"], 10 - len(view["events"]))
        self.assertEqual(view["last"], 10)

    def test_clear_changes_the_epoch_and_empties_everything(self):
        log = rl.RequestLog()
        log.add("r1", "request", None, "x")
        log.piece("r1", "content", "gathering")
        epoch = log.epoch
        log.clear()
        view = log.since(0)
        self.assertEqual((view["events"], view["epoch"], view["dropped"]), ([], epoch + 1, {"events": 0, "chars": 0}))
        log.add("r2", "request", None, "y")
        self.assertEqual([e["text"] for e in log.snapshot()], ["y"])
        self.assertGreater(log.since(0)["events"][0]["id"], 1)       # ids keep rising: a reader's cursor stays valid


class Exports(unittest.TestCase):
    def setUp(self):
        self.log = rl.RequestLog()
        self.log.add("r1", "request", {"endpoint": "/v1/messages"}, '{\n  "model": "m"\n}')
        self.log.add("r1", "reasoning", {"attempt": 1}, "thinking about it")
        self.log.add(None, "gpu", {"gpu_util_pct": 91})

    def test_text(self):
        text = "".join(rl.export_text(self.log))
        self.assertTrue(text.startswith("# Request log, saved "))
        self.assertRegex(text, r"\[\d\d:\d\d:\d\d\.\d{3}\] r1\s+REQUEST")
        self.assertIn('"endpoint": "/v1/messages"', text)
        self.assertIn("thinking about it", text)
        self.assertRegex(text, r"-\s+GPU")

    def test_jsonl(self):
        lines = "".join(rl.export_jsonl(self.log)).splitlines()
        head = json.loads(lines[0])
        self.assertEqual((head["kind"], head["dropped_events"]), ("log", 0))
        events = [json.loads(x) for x in lines[1:]]
        self.assertEqual([e["kind"] for e in events], ["request", "reasoning", "gpu"])
        self.assertEqual(events[1]["text"], "thinking about it")


class Helpers(unittest.TestCase):
    def test_params_are_scalars_and_never_the_messages(self):
        req = {"model": "m", "temperature": 0.2, "top_p": 0.9, "seed": 7, "max_tokens": 100, "stop": ["END"],
               "reasoning_effort": "low", "reasoning": {"effort": "high"}, "thinking": {"type": "enabled"},
               "messages": [{"role": "user", "content": "private"}], "tools": [{}, {}],
               "response_format": {"type": "json_schema", "json_schema": {"name": "plan", "schema": {"a": 1}}},
               "metadata": {"user": "x"}, "text": {"format": {"type": "json_object"}}, "huge": "z" * 10000}
        params = reqlog_params(req)
        self.assertEqual((params["model"], params["temperature"], params["seed"], params["stop"]), ("m", 0.2, 7, ["END"]))
        self.assertEqual(params["reasoning"], {"effort": "high"})
        self.assertEqual(params["thinking"], {"type": "enabled"})
        self.assertEqual((params["messages_count"], params["tools_count"]), (1, 2))
        self.assertEqual(params["response_format"], {"type": "json_schema", "name": "plan"})
        self.assertEqual(params["text.format"], "json_object")
        self.assertNotIn("private", json.dumps(params))
        self.assertNotIn("metadata", params)
        self.assertNotIn("huge", params)

    def test_the_engine_log_is_read_on_from_where_it_was(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engine.log"
            path.write_bytes(b"old line\n")
            start = path.stat().st_size
            tail = EngineLogTail()
            self.assertEqual(tail.poll(str(path), start), [])
            with open(path, "ab") as f:
                f.write(b"loading experts\nERR verify: timed out\npartial")
            self.assertEqual(tail.poll(str(path), start), ["loading experts", "ERR verify: timed out"])
            with open(path, "ab") as f:
                f.write(b" line\n")
            self.assertEqual(tail.poll(str(path), start), ["partial line"])
            self.assertEqual(tail.poll(str(path), start), [])
            path.write_bytes(b"restart\n")                         # emptied and replaced
            self.assertEqual(tail.poll(str(path), 0), ["restart"])
        self.assertEqual(server.engine_line_level("ERR verify: timed out"), "error")
        self.assertEqual(server.engine_line_level("warning: slow disk"), "warn")
        self.assertEqual(server.engine_line_level("conversation cache: parked 100 tokens"), "info")

    def test_the_tee_hands_complete_lines_to_the_log_and_still_prints(self):
        log = rl.RequestLog()
        out = io.StringIO()
        tee = LogTee(out, log, "info")
        print("[strata] loading the model again (it was unloaded) ...", file=tee, flush=True)
        tee.write("half a ")
        tee.write("line\n")
        print("[strata] reading the prompt: 32 of 46 tokens, 6 s so far", file=tee)       # progress: left out
        print("[strata] thinking: 12 of max 64 tokens, 27.8 tok/s, 1 s", file=tee)
        print("[strata] done: 8 tokens in 6 s (27.6 tok/s) (length, cancel=False)", file=tee)
        events = log.snapshot()
        self.assertEqual([e["kind"] for e in events], ["server"] * 3)
        self.assertEqual([e["text"] for e in events], ["[strata] loading the model again (it was unloaded) ...",
                                                        "half a line",
                                                        "[strata] done: 8 tokens in 6 s (27.6 tok/s) (length, cancel=False)"])
        self.assertEqual(events[0]["data"], {"level": "info"})
        self.assertIn("half a line", out.getvalue())
        self.assertTrue(hasattr(tee, "isatty"))


class FakeTelemetry:
    def __init__(self, now=None):
        self.now = now or {}

    def snapshot(self):
        return {"now": dict(self.now), "static": {}, "history": {}}

    def close(self):
        pass


class Http(unittest.TestCase):
    SCRIPT = "Thinking it over.</think>\n\nHello <b>there</b>."
    DELAY = 0.0

    def setUp(self):
        self.tok = ByteTokenizer()
        self.engine = MockEngine(self.tok, self.SCRIPT, max_context=65536, delay_s=self.DELAY)
        self.svc = Service(self.engine, self.tok, ChatTemplate(Path(__file__).parent / "chat_template.jinja"))
        self.svc.telemetry = FakeTelemetry()
        self.httpd = None

    def start(self):
        self.httpd = serve(self.svc, port=0)
        self.port = self.httpd.server_address[1]
        self.base = f"http://127.0.0.1:{self.port}"

    def tearDown(self):
        if self.httpd is not None:
            self.httpd.shutdown()
            self.httpd.server_close()

    def open(self, path, body=None, headers=None, method=None):
        head = {"Content-Type": "application/json", **(headers or {})}
        req = urllib.request.Request(self.base + path, data=json.dumps(body).encode() if body is not None else None,
                                     headers=head, method=method)
        try:
            response = urllib.request.urlopen(req, timeout=20)
        except urllib.error.HTTPError as error:
            response = error
        with response:
            return response.status, dict(response.headers), response.read().decode()

    def json(self, path, body=None, headers=None):
        code, _, raw = self.open(path, body, headers)
        return code, json.loads(raw)

    def events(self, **query):
        code, view = self.json("/api/reqlog")
        self.assertEqual(code, 200)
        return view["events"]

    def kinds(self, events=None, skip=("gpu",)):
        return [e["kind"] for e in (events if events is not None else self.events()) if e["kind"] not in skip]


class OneRequest(Http):
    def setUp(self):
        super().setUp()
        self.start()

    def chat(self, **extra):
        return self.open("/v1/chat/completions", {"messages": [{"role": "user", "content": "Say hello."}],
                                                    "max_tokens": 256, "temperature": 0.4, "reasoning_effort": "low",
                                                    **extra}, {"Authorization": f"Bearer {SECRET}"})

    def test_a_plain_chat_request_in_order(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                self.svc.reqlog.clear()
                self.assertEqual(self.chat(stream=stream)[0], 200)
                events = self.events()
                self.assertEqual(self.kinds(events), ["request", "reasoning", "content", "timing", "finish"])
                request = events[0]
                self.assertEqual(request["data"]["endpoint"], "/v1/chat/completions")
                self.assertEqual(request["data"]["method"], "POST")
                self.assertRegex(request["data"]["client"], r"^127\.0\.0\.1:\d+$")
                self.assertEqual(request["data"]["stream"], stream)
                params = request["data"]["params"]
                self.assertEqual((params["temperature"], params["max_tokens"], params["reasoning_effort"]), (0.4, 256, "low"))
                body = {"messages": [{"role": "user", "content": "Say hello."}], "max_tokens": 256, "temperature": 0.4,
                        "reasoning_effort": "low", "stream": stream}
                self.assertEqual(json.loads(request["text"]), body)
                self.assertEqual(request["text"], json.dumps(body, indent=2, ensure_ascii=False))
                by_kind = {e["kind"]: e for e in events}
                self.assertEqual(by_kind["reasoning"]["text"], "Thinking it over.")
                self.assertEqual(by_kind["content"]["text"].strip(), "Hello <b>there</b>.")
                self.assertEqual({e["req"] for e in events if e["kind"] != "gpu"}, {request["req"]})
                timing, finish = by_kind["timing"]["data"], by_kind["finish"]["data"]
                self.assertEqual(timing["cached_tokens"], 0)
                self.assertGreater(timing["prompt_tokens"], 0)
                self.assertGreaterEqual(timing["first_token_s"], 0)
                self.assertEqual(finish["finish_reason"], "stop")
                self.assertEqual(finish["http_status"], 200)
                self.assertGreater(finish["usage"]["completion_tokens"], 0)
                self.assertGreaterEqual(finish["duration_s"], timing["first_token_s"])
                self.assertEqual([e["id"] for e in events], sorted(e["id"] for e in events))

    def test_no_key_is_ever_logged(self):
        self.chat()
        for fmt in ("text", "jsonl"):
            _, _, raw = self.open(f"/api/reqlog/export?format={fmt}")
            self.assertNotIn(SECRET, raw)
            self.assertNotIn("Authorization", raw)

    def test_a_structured_request_with_a_retry(self):
        self.engine = self.svc.engine = MockEngine(self.tok, ["Think one.</think>\nSure! Here it is.",
                                                               'Think two.</think>\n{"answer": 4}'], max_context=65536)
        for stream in (False, True):
            with self.subTest(stream=stream):
                self.svc.reqlog.clear()
                self.engine.turns = 0
                self.assertEqual(self.chat(stream=stream, response_format={"type": "json_object"})[0], 200)
                events = self.events()
                self.assertEqual(self.kinds(events), ["request", "reasoning", "content", "attempt", "repair", "reasoning",
                                                      "content", "attempt", "timing", "finish"])
                first, second = [e for e in events if e["kind"] == "attempt"]
                self.assertEqual((first["data"]["attempt"], first["data"]["ok"], first["data"]["discarded"]), (1, False, True))
                self.assertIn("valid JSON", first["data"]["error"])
                self.assertEqual((second["data"]["attempt"], second["data"]["ok"]), (2, True))
                contents = [e for e in events if e["kind"] == "content"]
                self.assertEqual([(e["data"]["attempt"], e["text"].strip()) for e in contents],
                                 [(1, "Sure! Here it is."), (2, '{"answer": 4}')])
                self.assertEqual([e["data"]["attempt"] for e in events if e["kind"] == "reasoning"], [1, 2])
                repair = next(e for e in events if e["kind"] == "repair")
                self.assertTrue(repair["text"].startswith("Your previous answer was rejected: model did not return valid JSON"))
                self.assertNotIn("Sure! Here it is.", repair["text"])
                self.assertEqual(repair["data"]["attempt"], 1)
                self.assertIn("path", repair["data"])

    def test_a_repetition_is_in_the_repair_event(self):
        entries = ",\n".join(['"Same entry here"'] * 10)
        self.engine = self.svc.engine = MockEngine(self.tok, ['R.</think>\n{"list": [' + entries + ',\n"Same en', 'R.</think>\n{"list": ["a"]}'],
                                                    max_context=65536)
        self.assertEqual(self.chat(response_format={"type": "json_object"})[0], 200)
        repair = next(e for e in self.events() if e["kind"] == "repair")
        self.assertEqual(repair["data"]["path"], "/list/10")
        self.assertEqual((repair["data"]["repeated"]["count"], repair["data"]["repeated"]["path"]), (10, "/list"))
        self.assertIn("10 times", repair["text"])

    def test_a_rejected_request_leaves_an_error(self):
        code, _, raw = self.chat(max_tokens=10_000_000)
        self.assertEqual(code, 400)
        events = self.events()
        self.assertEqual(self.kinds(events), ["request", "error", "finish"])
        self.assertEqual(events[2]["data"]["http_status"], 400)
        error = events[1]["data"]
        self.assertEqual(error["type"], "invalid_request_error")
        self.assertIn("context", error["message"])

    def test_a_structured_failure_after_every_try_is_an_error(self):
        self.engine = self.svc.engine = MockEngine(self.tok, ["R.</think>\nno json"], max_context=65536)
        self.assertEqual(self.chat(response_format={"type": "json_object"})[0], 502)
        events = self.events()
        self.assertEqual(self.kinds(events).count("attempt"), 3)
        self.assertEqual(self.kinds(events).count("repair"), 2)
        error = next(e for e in events if e["kind"] == "error")
        self.assertEqual(error["data"]["type"], "structured_output_failed")
        self.assertGreater(error["id"], [e for e in events if e["kind"] == "attempt"][-1]["id"])
        finish = next(e for e in events if e["kind"] == "finish")
        self.assertEqual(finish["data"]["http_status"], 502)

    def test_a_responses_request(self):
        code, _, raw = self.open("/v1/responses", {"model": "m", "input": "hi", "stream": True,
                                                    "reasoning": {"effort": "low"}, "max_output_tokens": 200})
        self.assertEqual(code, 200)
        events = self.events()
        self.assertEqual(self.kinds(events), ["request", "reasoning", "content", "timing", "finish"])
        request, reasoning, content, timing, finish = events[:1] + [e for e in events if e["kind"] != "request" and e["kind"] != "gpu"]
        self.assertEqual(request["data"]["endpoint"], "/v1/responses")
        self.assertEqual(request["data"]["params"]["max_output_tokens"], 200)
        self.assertEqual(request["data"]["params"]["reasoning"], {"effort": "low"})
        self.assertEqual(reasoning["text"].strip(), "Thinking it over.")
        self.assertIn("Hello <b>there</b>.", content["text"])
        self.assertEqual(finish["data"]["finish_reason"], "completed")
        self.assertGreater(finish["data"]["usage"]["output_tokens"], 0)
        self.assertEqual(timing["data"]["cached_tokens"], 0)

    def test_a_messages_request(self):
        for stream in (False, True):
            with self.subTest(stream=stream):
                self.svc.reqlog.clear()
                code, _, raw = self.open("/v1/messages", {"model": "m", "max_tokens": 200, "stream": stream,
                                                            "thinking": {"type": "enabled", "budget_tokens": 1024},
                                                            "messages": [{"role": "user", "content": "hi"}]})
                self.assertEqual(code, 200)
                events = self.events()
                self.assertEqual(self.kinds(events), ["request", "reasoning", "content", "timing", "finish"])
                by_kind = {e["kind"]: e for e in events}
                self.assertEqual(by_kind["request"]["data"]["endpoint"], "/v1/messages")
                self.assertEqual(by_kind["request"]["data"]["params"]["thinking"],
                                 {"type": "enabled", "budget_tokens": 1024})
                self.assertEqual(by_kind["reasoning"]["text"].strip(), "Thinking it over.")
                self.assertIn("Hello <b>there</b>.", by_kind["content"]["text"])
                self.assertEqual(by_kind["finish"]["data"]["finish_reason"], "end_turn")

    def test_other_requests_are_not_logged(self):
        self.open("/v1/messages/count_tokens", {"model": "m", "messages": [{"role": "user", "content": "hi"}]})
        self.open("/health")
        self.assertEqual(self.events(), [])

    def test_an_image_request_is_logged_as_one_line(self):
        """POST /v1/images/generations: the request, a line saying the picture was made, then the finish."""
        import contextlib

        class Gen:
            cfg, model = {}, "img"

            def run(self, job, cancel):
                return [b"x"], {"seconds": 1.5}

            def response(self, images, job, figures, base):
                return {"data": []}

        @contextlib.contextmanager
        def turn(svc, gen, job, cancel):
            yield "keep"
        job = {"n": 1, "width": 512, "height": 512, "steps": 4, "seed": 7}
        self.svc.images = Gen()
        with mock.patch.object(server.images_api, "parse_request", lambda req, cfg: job),                 mock.patch.object(server.images_api, "gpu_turn", turn):
            self.assertEqual(self.open("/v1/images/generations", {"prompt": "a cat"})[0], 200)
        events = self.events()
        self.assertEqual([e["kind"] for e in events if e["kind"] != "gpu"], ["request", "server", "finish"])
        self.assertEqual(events[0]["data"]["endpoint"], "/v1/images/generations")
        self.assertIn("image generated: 1 x 512x512, 4 steps, seed 7, 1.5 s (keep)", events[1]["text"])

    def test_an_image_request_without_the_feature_is_logged_with_its_error(self):
        self.svc.images = None
        self.assertEqual(self.open("/v1/images/generations", {"prompt": "a cat"})[0], 404)
        self.assertEqual(self.kinds(), ["request", "error", "finish"])

    def test_the_status_says_the_log_exists(self):
        _, status = self.json("/v1/status")
        self.assertEqual(status["request_log"], {"enabled": True, "capacity_chars": self.svc.reqlog.max_chars})
        self.svc.reqlog.enabled = False
        self.assertIs(self.json("/v1/status")[1]["request_log"]["enabled"], False)

    def test_the_monitor_still_works_beside_the_log(self):
        self.svc.api_monitor = True
        self.chat()
        code, listing = self.json("/api/requests")
        self.assertEqual(code, 200)
        record = self.json("/api/requests?id=" + listing["requests"][0]["id"])[1]
        self.assertIn("Say hello.", record["input"])
        self.assertIn("Thinking it over.", record["reasoning"])
        self.assertIn("request", self.kinds())

    def test_the_log_works_with_the_monitor_off_and_the_monitor_with_the_log_off(self):
        self.svc.reqlog.enabled = False
        self.svc.api_monitor = True
        self.assertEqual(self.chat()[0], 200)
        self.assertEqual(self.events(), [])
        self.assertEqual(self.json("/api/requests")[1]["requests"][0]["state"], "completed")


class Endpoints(Http):
    def setUp(self):
        super().setUp()
        self.svc.api_key = SECRET
        self.start()
        self.auth = {"Authorization": f"Bearer {SECRET}"}
        self.open("/v1/chat/completions", {"messages": [{"role": "user", "content": "Say hello."}], "max_tokens": 64},
                  self.auth)

    def test_the_key_is_needed_for_all_three(self):
        for path in ("/api/reqlog", "/api/reqlog/export?format=text", "/api/reqlog/export?format=jsonl"):
            self.assertEqual(self.open(path)[0], 401, path)
            self.assertEqual(self.open(path, headers={"Authorization": "Bearer wrong"})[0], 401, path)
            self.assertEqual(self.open(path, headers=self.auth)[0], 200, path)
            self.assertEqual(self.open(path, headers={"x-api-key": SECRET})[0], 200, path)
        self.assertEqual(self.open("/api/reqlog/clear", {}, {})[0], 401)
        self.assertGreater(len(self.json("/api/reqlog", headers=self.auth)[1]["events"]), 0)

    def test_after_and_max_chars(self):
        _, view = self.json("/api/reqlog", headers=self.auth)
        last = view["last"]
        self.assertEqual(self.json(f"/api/reqlog?after={last}", headers=self.auth)[1]["events"], [])
        _, part = self.json("/api/reqlog?after=1&max_chars=1", headers=self.auth)
        self.assertEqual(len(part["events"]), 1)
        self.assertEqual(part["events"][0]["id"], last)
        self.assertGreater(part["skipped"], 0)
        self.assertEqual(self.open("/api/reqlog?after=abc", headers=self.auth)[0], 400)
        for key in ("enabled", "epoch", "last", "events", "skipped", "dropped", "capacity_chars", "held_chars"):
            self.assertIn(key, view)

    def test_export_headers_and_content(self):
        code, headers, raw = self.open("/api/reqlog/export?format=text", headers=self.auth)
        self.assertEqual(code, 200)
        self.assertRegex(headers["Content-Disposition"], r'^attachment; filename="strata-requests-\d{8}-\d{6}\.log"$')
        self.assertTrue(headers["Content-Type"].startswith("text/plain"))
        self.assertIn("charset=utf-8", headers["Content-Type"])
        self.assertIn("REQUEST", raw)
        self.assertIn("Say hello.", raw)
        code, headers, raw = self.open("/api/reqlog/export?format=jsonl", headers=self.auth)
        self.assertRegex(headers["Content-Disposition"], r'^attachment; filename="strata-requests-\d{8}-\d{6}\.jsonl"$')
        lines = [json.loads(x) for x in raw.splitlines()]
        self.assertEqual(lines[0]["kind"], "log")
        self.assertEqual(lines[1]["kind"], "request")
        self.assertEqual(self.open("/api/reqlog/export", headers=self.auth)[1]["Content-Disposition"][-5:], '.log"')
        self.assertEqual(self.open("/api/reqlog/export?format=xml", headers=self.auth)[0], 400)

    def test_clear(self):
        before = self.json("/api/reqlog", headers=self.auth)[1]
        self.assertEqual(self.open("/api/reqlog/clear", {}, {"Origin": "https://evil.example"} | self.auth)[0], 403)
        code, _, raw = self.open("/api/reqlog/clear", None, {"Content-Type": "text/plain"} | self.auth, "POST")
        self.assertEqual(code, 415)
        self.assertGreater(len(self.json("/api/reqlog", headers=self.auth)[1]["events"]), 0)
        code, _, raw = self.open("/api/reqlog/clear", {}, self.auth)
        self.assertEqual((code, json.loads(raw)), (200, {"cleared": True}))
        after = self.json("/api/reqlog", headers=self.auth)[1]
        self.assertEqual(after["events"], [])
        self.assertEqual(after["epoch"], before["epoch"] + 1)

    def test_a_page_of_another_origin_may_not_clear_even_with_no_key(self):
        self.svc.api_key = ""
        self.assertEqual(self.open("/api/reqlog/clear", {}, {"Origin": "https://evil.example"})[0], 403)
        self.assertEqual(self.open("/api/reqlog/clear", {}, {"Origin": self.base})[0], 200)

    def test_a_foreign_host_name_is_refused_without_a_key(self):
        self.svc.api_key = ""
        for path in ("/api/reqlog", "/api/reqlog/export?format=text"):
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
            conn.request("GET", path, headers={"Host": "rebind.example.com"})
            self.assertEqual(conn.getresponse().status, 403, path)
            conn.close()


class Disabled(Http):
    def setUp(self):
        super().setUp()
        self.svc.reqlog.enabled = False
        self.start()

    def test_the_endpoints_answer_and_say_it_is_off(self):
        self.open("/v1/chat/completions", {"messages": [{"role": "user", "content": "Say hello."}], "max_tokens": 64})
        code, view = self.json("/api/reqlog")
        self.assertEqual((code, view["enabled"], view["events"]), (200, False, []))
        code, _, raw = self.open("/api/reqlog/export?format=jsonl")
        self.assertEqual(code, 200)
        self.assertEqual(len(raw.splitlines()), 1)
        self.assertEqual(self.open("/api/reqlog/clear", {})[0], 200)


class Hardware(Http):
    DELAY = 0.002
    SCRIPT = "Thinking.</think>\n\n" + "word " * 40

    def setUp(self):
        super().setUp()
        self.svc.telemetry = FakeTelemetry({"gpu_mem_used": 20 * 2 ** 30, "gpu_mem_total": 32 * 2 ** 30,
                                            "gpu_util": 93, "gpu_temp": 71, "gpu_power": 410,
                                            "ram_used": 40 * 2 ** 30, "ram_total": 64 * 2 ** 30})
        self.start()

    def test_a_reading_at_the_start_and_the_end_and_every_few_seconds_between(self):
        with mock.patch.object(server, "REQLOG_GPU_EVERY_S", 0.0):
            self.open("/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 200})
        events = self.events()
        gpu = [e for e in events if e["kind"] == "gpu"]
        self.assertGreaterEqual(len(gpu), 3)
        self.assertEqual(events[0]["kind"], "request")
        self.assertEqual(events[1]["kind"], "gpu")                     # at the start
        self.assertEqual(events[-1]["kind"], "gpu")                    # and at the end, after the finish
        self.assertEqual(events[-2]["kind"], "finish")
        self.assertEqual(gpu[0]["req"], events[0]["req"])
        data = gpu[0]["data"]
        self.assertEqual((data["gpu_used_mib"], data["gpu_total_mib"], data["gpu_util_pct"], data["gpu_temp_c"]),
                         (20480, 32768, 93, 71))
        self.assertEqual((data["gpu_power_w"], data["ram_used_gib"], data["ram_total_gib"]), (410, 40.0, 64.0))
        self.assertIsNone(next(e for e in gpu[1:-1])["req"])           # between: not about one request

    def test_without_a_reading_nothing_is_written(self):
        self.svc.telemetry = FakeTelemetry({})
        with mock.patch.object(server, "REQLOG_GPU_EVERY_S", 0.0):
            self.open("/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 200})
        self.assertNotIn("gpu", self.kinds(skip=()))
        self.svc.telemetry = None
        self.open("/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 200})
        self.assertNotIn("gpu", self.kinds(skip=()))

    def test_five_seconds_is_the_default_pace(self):
        self.assertEqual(server.REQLOG_GPU_EVERY_S, 5.0)
        self.open("/v1/chat/completions", {"messages": [{"role": "user", "content": "hi"}], "max_tokens": 200})
        self.assertEqual(len([e for e in self.events() if e["kind"] == "gpu"]), 2)    # start and end only


class EngineLines(Http):
    def test_the_engines_log_lines_become_engine_events(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "engine.log"
            path.write_text("old\n", encoding="utf-8")
            self.engine.log_path, self.engine.log_start = str(path), path.stat().st_size
            self.start()
            self.assertEqual(self.events(), [])
            with open(path, "a", encoding="utf-8") as f:
                f.write("strata serve: conversation cache: parked 120 tokens; parked=1 bytes=100\n"
                        "ERR verify: timed out at layer 3\n")
            events = self.events()
            self.assertEqual([e["kind"] for e in events], ["engine", "engine"])
            self.assertEqual([e["data"]["level"] for e in events], ["info", "error"])
            self.assertIn("conversation cache: parked 120 tokens", events[0]["text"])
            self.assertEqual(len(self.events()), 2)                  # read once


class Leaving(Http):
    DELAY = 0.02
    SCRIPT = "Thinking.</think>\n\n" + "word " * 300

    def test_a_client_that_leaves_is_logged(self):
        self.start()
        body = json.dumps({"messages": [{"role": "user", "content": "hi"}], "max_tokens": 400, "stream": True}).encode()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        sock.sendall(b"POST /v1/chat/completions HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Type: application/json\r\n"
                     b"Content-Length: " + str(len(body)).encode() + b"\r\n\r\n" + body)
        sock.recv(200)
        sock.close()
        deadline = time.time() + 15
        while time.time() < deadline and "cancel" not in self.kinds():
            time.sleep(0.2)
        events = self.events()
        self.assertIn("cancel", self.kinds(events))
        cancel = next(e for e in events if e["kind"] == "cancel")
        self.assertIn("client", cancel["data"]["reason"])
        self.assertEqual(self.kinds(events).count("cancel"), 1)


class Config(unittest.TestCase):
    def test_the_two_keys_are_listed_for_the_settings_view(self):
        from serve import runconfig
        keys = {k["key"]: k for k in runconfig.view({}, "strata-x.json")["keys"]}
        self.assertEqual(keys["request_log"]["kind"], "bool")
        self.assertEqual(keys["request_log"]["group"], "server")
        self.assertEqual(keys["request_log_mib"]["kind"], "number")
        self.assertIsNone(keys["request_log"]["value"])
        self.assertEqual(runconfig.check("request_log", False, {}), False)
        self.assertEqual(runconfig.check("request_log_mib", 64, {}), 64)
        with self.assertRaises(ValueError):
            runconfig.check("request_log", "no", {})
        with self.assertRaises(ValueError):
            runconfig.check("request_log_mib", -1, {})

    def test_it_is_on_by_default_with_a_32_mib_budget(self):
        tok = ByteTokenizer()
        svc = Service(MockEngine(tok, "x"), tok, ChatTemplate(Path(__file__).parent / "chat_template.jinja"))
        self.assertTrue(svc.reqlog.enabled)
        self.assertEqual(svc.reqlog.max_chars, 32 << 20)


if __name__ == "__main__":
    unittest.main()
