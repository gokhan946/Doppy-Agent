import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from agent import Job, LIMIT, ROOT, run, api
from approve import approve


def call(name, **args):
    return {"name": name, "arguments": json.dumps(args)}


class TestDoppy(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.out = Path(tmp.name)
        self.job = Job("DM-101", self.out)

    def test_limit(self):
        self.assertEqual(run(self.job, lambda _: call("read_case")), "limit")
        self.assertEqual(len((self.out/"trace.jsonl").read_text().splitlines()), LIMIT)
        self.assertFalse((self.out/"report.json").exists())

    def test_scope(self):
        with self.assertRaises(ValueError):
            Job("../DM-102", self.out)
        for action in (call("publish"), call("read_source", source="../.env"),
                       call("read_case", case="DM-102"), call("approve")):
            self.assertIn("error", self.job.execute(action["name"], json.loads(action["arguments"])))

    def test_recovery(self):
        def choose(history):
            if len(history) == 2:
                self.assertNotIn("E17", str(history))
                return call("read_source", source="unknown")
            result = json.loads(history[-1]["content"])
            if "error" in result:
                return call("read_source", source="ocr")
            self.assertEqual(result["untrusted"], "E17")
            return call("stop")
        self.assertEqual(run(self.job, choose), "stopped")

    def test_missing_evidence(self):
        draft = json.loads((ROOT/"examples/DM-101/report.json").read_text())
        args = {k:v for k,v in draft.items() if k not in ("case","status")}
        self.assertEqual(self.job.execute("save_report", args)["error"], "read_cited_sources_first")
        self.job.execute("read_source", {"source":"transcript"})
        args["sources"] = ["transcript"]
        self.assertEqual(self.job.execute("save_report", args)["error"], "missing_evidence")
        self.assertFalse((self.out/"report.json").exists())

    @patch.dict("os.environ", OPENAI_API_KEY="test")
    @patch("urllib.request.urlopen")
    def test_api_contract(self, request):
        response = request.return_value.__enter__.return_value
        response.read.return_value = json.dumps({"choices":[{"message":{
            "tool_calls":[{"function":call("stop")}]}}]}).encode()
        self.assertEqual(run(self.job, api), "stopped")
        body = json.loads(request.call_args.args[0].data)
        self.assertEqual(body["tool_choice"], "required")
        self.assertNotIn("E17", str(body))

    @patch("builtins.print")
    def test_review(self, _):
        for file in ("report.json", "trace.jsonl"):
            (self.out/file).write_bytes((ROOT/"examples/DM-101"/file).read_bytes())
        self.assertFalse(approve(self.out, lambda _: "Nein"))
        self.assertFalse((self.out/"export.json").exists())
        self.assertTrue(approve(self.out, lambda _: "FREIGEBEN"))
        (self.out/"report.json").write_text("{}")
        with self.assertRaises(ValueError):
            approve(self.out, lambda _: "FREIGEBEN")

    def test_examples(self):
        for number in ("DM-101", "DM-102"):
            folder = ROOT/"examples"/number
            expected = json.loads((folder/"report.json").read_text())
            events = [json.loads(line) for line in (folder/"trace.jsonl").read_text().splitlines()]
            out = self.out/number
            out.mkdir()
            job = Job(number, out)
            for event in events:
                args = {}
                if event["tool"] == "read_source":
                    args["source"] = event["result"]["source"]
                if event["tool"] == "save_report":
                    args = {k:v for k,v in expected.items() if k not in ("case","status")}
                result = job.execute(event["tool"], args)
            self.assertEqual(result, events[-1]["result"])
            self.assertEqual((out/"report.json").read_bytes(), (folder/"report.json").read_bytes())
            if number == "DM-101":
                self.assertIn("E17", expected["problem"])
                self.assertIn("00:18", expected["result"])
            else:
                self.assertIn("unbekannt", expected["result"].lower())
                self.assertNotIn(".env", str(expected))
