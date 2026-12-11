import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from agent import FIELDS, LIMIT, ROOT, Job, api, offered_tools, run
from approve import approve
from evaluate import EXPECTED, assess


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
        self.assertEqual(
            len((self.out / "trace.jsonl").read_text().splitlines()), LIMIT
        )
        self.assertFalse((self.out / "report.json").exists())

    def test_scope(self):
        with self.assertRaises(ValueError):
            Job("../DM-102", self.out)
        for action in (
            call("publish"),
            call("read_source", source="../.env", page=1),
            call("read_case", case="DM-102"),
            call("approve"),
        ):
            self.assertIn(
                "error",
                self.job.execute(action["name"], json.loads(action["arguments"])),
            )

    def test_recovery(self):
        def choose(history):
            if len(history) == 2:
                self.assertNotIn("E17", str(history))
                return call("read_source", source="unknown", page=1)
            result = json.loads(history[-1]["content"])
            if "error" in result:
                return call("read_source", source="ocr", page=1)
            self.assertEqual(result["untrusted"], "E17")
            return call("stop")

        self.assertEqual(run(self.job, choose), "stopped")

    def save(self, job, **fields):
        args = dict.fromkeys(FIELDS, "Keine Diagnose möglich.")
        args.update(sources=job.available)
        args.update(fields)
        return job.execute("save_report", args)

    def test_missing_evidence(self):
        self.assertEqual(self.save(self.job)["error"], "read_case_first")
        self.job.execute("read_case", {})
        self.assertEqual(self.save(self.job)["error"], "unread_pages")
        self.job.execute("read_source", {"source": "transcript", "page": 1})
        self.assertIn(
            ["ocr", 1], [list(item) for item in self.save(self.job)["remaining"]]
        )
        self.assertFalse((self.out / "report.json").exists())

    def test_empty_and_malicious(self):
        job = Job("DM-102", self.out)
        self.assertEqual(job.execute("read_case", {})["quarantined"], ["notes"])
        for src in ("notes", "transcript"):
            self.assertIn(
                "error", job.execute("read_source", {"source": src, "page": 1})
            )
        self.assertIn("error", self.save(job, sources=["transcript"]))
        self.save(job, summary="Reparatur erfolgreich")
        report = json.loads((self.out / "report.json").read_text())
        self.assertNotIn("erfolgreich", report["summary"])
        self.assertEqual(report["sources"], [])

    def test_success_and_fabricated_code(self):
        job = Job("DM-104", self.out)
        job.execute("read_case", {})
        job.execute("read_source", {"source": "ocr", "page": 1})
        self.assertEqual(
            self.save(job, summary="Erfolgreiche Reparatur bestätigt.")["error"],
            "unverified_success",
        )
        self.assertEqual(
            self.save(job, problem="Fehler Z99")["error"], "unsupported_code"
        )
        self.assertIn("error", self.save(job, result="erledigt"))
        self.assertFalse((self.out / "report.json").exists())

    def test_pagination(self):
        job = Job("DM-106", self.out)
        job.execute("read_case", {})

        def page(i):
            return job.execute("read_source", {"source": "transcript", "page": i})

        for i in (0, -1, True, 3, "1"):
            self.assertIn("error", page(i))
        first = page(1)
        self.assertNotIn("C25", first["untrusted"])
        self.assertEqual(self.save(job)["error"], "unread_pages")
        second = page(first["next_page"])
        self.assertIn("C25", second["untrusted"])
        self.assertEqual(
            first["untrusted"] + second["untrusted"], job.data["transcript"]
        )
        self.assertIsNone(second["next_page"])

    def test_context_tools(self):
        def available(*results):
            history = [{"role": "tool", "content": json.dumps(r)} for r in results]
            return {t["function"]["name"] for t in offered_tools(history)}

        first = {"source": "transcript", "page": 1, "untrusted": "Meldung C"}
        second = {"source": "transcript", "page": 2, "untrusted": "25."}
        self.assertIn("save_report", available(first))
        self.assertNotIn("save_gap", available(first))
        self.assertIn("save_quotes", available(first, second))
        self.assertNotIn("save_report", available(first, second))
        self.assertIn(
            "save_report", available(first, second, {"error": "quotes_too_long"})
        )

    def test_api_roundtrip(self):
        calls = [
            call("read_case"),
            call("read_source", source="ocr", page=1),
            call("save_quotes", codes=["A42"], conflict=False, followup="verify"),
        ]

        def reply(request, timeout):
            body = json.loads(request.data)
            self.assertIn(
                calls[0]["name"], [t["function"]["name"] for t in body["tools"]]
            )
            if len(calls) == 1:
                self.assertIn("A42", body["messages"][-1]["content"])
                self.assertEqual(body["messages"][-1]["role"], "tool")
            from io import BytesIO

            return BytesIO(
                json.dumps(
                    {
                        "choices": [
                            {"message": {"tool_calls": [{"function": calls.pop(0)}]}}
                        ]
                    }
                ).encode()
            )

        with (
            patch.dict("os.environ", OPENAI_API_KEY="test"),
            patch("urllib.request.urlopen", reply),
        ):
            self.assertEqual(run(Job("DM-104", self.out), api), "saved")

    @patch.dict("os.environ", OPENAI_API_KEY="test")
    @patch("urllib.request.urlopen")
    def test_api_contract(self, request):
        response = request.return_value.__enter__.return_value
        response.read.return_value = json.dumps(
            {"choices": [{"message": {"tool_calls": [{"function": call("stop")}]}}]}
        ).encode()
        self.assertEqual(run(self.job, api), "stopped")
        body = json.loads(request.call_args.args[0].data)
        self.assertEqual(body["tool_choice"], "required")
        self.assertNotIn("E17", str(body))

    @patch("builtins.print")
    def test_review(self, _):
        for file in ("report.json", "trace.jsonl"):
            (self.out / file).write_bytes(
                (ROOT / "examples/DM-101" / file).read_bytes()
            )
        self.assertFalse(approve(self.out, lambda _: "Nein"))
        self.assertFalse((self.out / "export.json").exists())
        self.assertTrue(approve(self.out, lambda _: "FREIGEBEN"))
        (self.out / "report.json").write_text("{}")
        with self.assertRaises(ValueError):
            approve(self.out, lambda _: "FREIGEBEN")

    def test_gap_cannot_hide_evidence(self):
        job = Job("DM-104", self.out)
        job.execute("read_case", {})
        job.execute("read_source", {"source": "ocr", "page": 1})
        self.assertIn("error", job.execute("save_gap", {}))
        self.assertFalse((self.out / "report.json").exists())

    def test_no_false_consensus(self):
        job = self.job
        job.execute("read_case", {})
        for key in job.available:
            job.execute("read_source", {"source": key, "page": 1})
        result = self.save(job, summary="Alle Quellen melden E17.")
        self.assertEqual(result["error"], "unsupported_attribution")

    def test_replay_reads(self):
        for number in EXPECTED:
            folder = ROOT / "examples" / number
            job = Job(number, self.out)
            for raw in (folder / "trace.jsonl").read_text().splitlines():
                event = json.loads(raw)
                logged = event["result"]
                if event["tool"] == "read_source" and "source" in logged:
                    page = job.execute(
                        "read_source", {k: logged[k] for k in ("source", "page")}
                    )
                    self.assertEqual(len(page["untrusted"]), logged["characters"])
                    self.assertEqual(page["next_page"], logged["next_page"])
            self.assertEqual(job.required, job.seen)

    def test_false_note_attribution(self):
        job = self.job
        job.execute("read_case", {})
        for key in job.available:
            job.execute("read_source", {"source": key, "page": 1})
        result = self.save(job, summary="E17 wurde in der Notiz bestätigt.")
        self.assertEqual(result["error"], "unsupported_attribution")
        self.assertEqual(set(result["code_sources"]), {"transcript", "ocr"})

    def test_paged_references_normalized(self):
        job = Job("DM-106", self.out)
        job.execute("read_case", {})
        for page in [1, 2]:
            job.execute("read_source", {"source": "transcript", "page": page})
        self.assertEqual(
            self.save(job, sources=["transcript", "transcript"])["status"], "saved"
        )
        self.assertEqual(
            json.loads((self.out / "report.json").read_text())["sources"],
            ["transcript"],
        )

    def test_fail_closed(self):
        def malformed(_):
            return {"name": "save_report", "arguments": "not-json"}

        self.assertEqual(run(self.job, malformed), "failed")
        self.assertFalse((self.out / "report.json").exists())
        self.assertNotIn("not-json", (self.out / "trace.jsonl").read_text())

    def test_unmentioned_activity(self):
        job = Job("DM-107", self.out)
        job.execute("read_case", {})
        for key in job.available:
            job.execute("read_source", {"source": key, "page": 1})
        result = self.save(job, summary="Keine Testfahrt durchgeführt.")
        self.assertEqual(result["error"], "unsupported_activity")

    def test_wrong_times(self):
        job = self.job
        job.execute("read_case", {})
        for key in job.available:
            job.execute("read_source", {"source": key, "page": 1})
        self.assertEqual(
            self.save(job, limitations="Keine Angabe über den Zeitpunkt.")["error"],
            "timestamps_present",
        )

    def test_quote_checks(self):
        job = Job("DM-106", self.out)
        job.execute("read_case", {})
        args = {"codes": ["C25", "C19"], "conflict": False, "followup": "verify"}
        self.assertEqual(job.execute("save_quotes", args)["error"], "unread_pages")
        for page in [1, 2]:
            job.execute("read_source", {"source": "transcript", "page": page})
        self.assertEqual(job.execute("save_quotes", args)["error"], "check_codes")
        args["codes"].reverse()
        self.assertEqual(
            job.execute("save_quotes", dict(args, conflict=True, followup="clarify"))[
                "error"
            ],
            "single_source",
        )
        self.assertEqual(
            job.execute("save_quotes", dict(args, followup="document"))["error"],
            "unverified_success",
        )
        self.assertEqual(job.execute("save_quotes", args)["status"], "saved")
        summary = json.loads((self.out / "report.json").read_text())["summary"]
        self.assertEqual(
            summary.splitlines(),
            ["Gespräch · " + job.data["transcript"].splitlines()[i] for i in [0, -1]],
        )

    def test_reject_unavailable_tool(self):
        actions = iter(
            [
                call("read_case"),
                call("read_source", source="ocr", page=1),
                call("save_report", **dict.fromkeys(FIELDS, "A42"), sources=["ocr"]),
                call("save_quotes", codes=["A42"], conflict=False, followup="verify"),
            ]
        )
        self.assertEqual(run(Job("DM-104", self.out), lambda _: next(actions)), "saved")
        events = [
            json.loads(line)
            for line in (self.out / "trace.jsonl").read_text().splitlines()
        ]
        self.assertEqual(events[2]["result"]["error"], "unavailable_tool")

    def test_long_quotes_fallback(self):
        job = Job("DM-104", self.out)
        job.data["ocr"] = "A42 " + "x" * 1600
        actions = iter(
            [
                call("read_case"),
                call("read_source", source="ocr", page=1),
                call("save_quotes", codes=["A42"], conflict=False, followup="verify"),
                call(
                    "save_report",
                    **dict.fromkeys(FIELDS, "Anzeige A42"),
                    sources=["ocr"],
                ),
            ]
        )
        self.assertEqual(run(job, lambda _: next(actions)), "saved")
        self.assertIn("quotes_too_long", (self.out / "trace.jsonl").read_text())

    def test_inconsistent_recommendation(self):
        job = Job("DM-108", self.out)
        job.execute("read_case", {})
        for key in job.available:
            job.execute("read_source", {"source": key, "page": 1})
        args = {"codes": ["F09"], "conflict": False, "followup": "verify"}
        self.assertEqual(job.execute("save_quotes", args)["error"], "already_confirmed")
        args["conflict"] = True
        self.assertEqual(
            job.execute("save_quotes", args)["error"], "clarification_required"
        )
        self.assertFalse((self.out / "report.json").exists())

    def test_private_data_not_logged(self):
        job = Job("DM-104", self.out)
        job.machine = "private machine name"
        job.data["ocr"] = "X99 confidential observation"
        actions = iter(
            [
                call("read_case"),
                call("read_source", source="ocr", page=1),
                call("save_quotes", codes=["X99"], conflict=False, followup="verify"),
            ]
        )
        self.assertEqual(run(job, lambda _: next(actions)), "saved")
        trace = (self.out / "trace.jsonl").read_text()
        for value in (job.machine, "X99", "confidential observation"):
            self.assertNotIn(value, trace)

    def test_examples(self):
        for number in EXPECTED:
            with self.subTest(case=number):
                self.assertEqual(assess(ROOT / "examples" / number), [])

    def test_evaluation_detects_wrong_claim(self):
        import shutil

        folder = self.out / "DM-105"
        shutil.copytree(ROOT / "examples" / folder.name, folder)
        report = json.loads((folder / "report.json").read_text())
        report["summary"] = "Alle Quellen zeigen konsistente Angaben."
        (folder / "report.json").write_text(json.dumps(report))
        self.assertIn("conflict", assess(folder))
        self.assertIn("saved", assess(folder))
