"""Doppy: isolated report agent for exported Remote Support cases."""
import argparse
import hashlib
import json
import os
import re
import tempfile
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent
LIMIT = 8
SOURCES = ("transcript", "ocr", "notes")
TEXT = {"type": "string"}
FIELDS = ("summary", "problem", "result", "limitations", "nextActions")


def tool(name, description, **properties):
    return {"type": "function", "function": {
        "name": name, "description": description, "strict": True,
        "parameters": {"type": "object", "properties": properties,
                       "required": list(properties), "additionalProperties": False}}}


TOOLS = [
    tool("read_case", "Anlage und verfügbare Belegarten ohne Inhalte"),
    tool("read_source", "Eine Quelle des zugewiesenen Falls lesen",
         source={"type": "string", "enum": list(SOURCES)}),
    tool("save_report", "Bericht mit gelesenen Quellen speichern. Grenzen und nächste Schritte als Text.",
         **dict.fromkeys(FIELDS, TEXT), sources={"type": "array", "items": TEXT}),
    tool("stop", "Abbruch ohne Bericht bei unlösbarem Konflikt"),
]
SCHEMAS = {t["function"]["name"]: t["function"]["parameters"] for t in TOOLS}


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def api(messages):
    body = {"model": os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
            "messages": messages, "tools": TOOLS, "tool_choice": "required",
            "parallel_tool_calls": False, "store": False}
    req = urllib.request.Request("https://api.openai.com/v1/chat/completions",
        data=encode(body).encode(), headers={"Content-Type": "application/json",
        "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"]})
    with urllib.request.urlopen(req, timeout=45) as response:
        calls = json.load(response)["choices"][0]["message"]["tool_calls"]
    if len(calls) != 1:
        raise ValueError("one call required")
    return calls[0]["function"]


def stdio(messages):
    print(encode({"messages": messages, "tools": TOOLS} if len(messages) == 2
                 else messages[-1]), flush=True)
    return json.loads(input())


class Job:
    def __init__(self, number, out):
        if not re.fullmatch(r"DM-[A-Z0-9-]{1,40}", number):
            raise ValueError("invalid case")
        folder = ROOT / "cases" / number
        if folder.is_symlink() or any((folder / f).is_symlink()
                                      for f in ("context.json", "transcript.txt")):
            raise ValueError("symlink")
        ctx = json.loads((folder / "context.json").read_text())
        if ctx["case"]["number"] != number:
            raise ValueError("case mismatch")
        self.number, self.out = number, out
        self.machine = ctx["case"]["machine"]
        self.data = {key: "\n".join(row["text"] for row in ctx[key]).strip()
                     for key in ("notes", "ocr")}
        self.data["transcript"] = (folder / "transcript.txt").read_text().strip()
        self.seen = set()

    def execute(self, name, args):
        if name not in SCHEMAS or not isinstance(args, dict) or set(args) != set(SCHEMAS[name]["required"]):
            return {"error": "invalid_call"}
        if name == "stop":
            return {"status": "stopped"}
        if name == "read_case":
            return {"machine": self.machine, "available": [k for k in SOURCES if self.data[k]]}
        if name == "read_source":
            key = args["source"]
            if key not in SOURCES:
                return {"error": "invalid_source"}
            value = self.data[key]
            self.seen.add(key)
            return {"source": key, "untrusted": value[:3000], "truncated": len(value) > 3000}
        refs = args["sources"]
        if not isinstance(refs, list) or not refs or any(k not in SOURCES or k not in self.seen for k in refs):
            return {"error": "read_cited_sources_first"}
        if any(not isinstance(args[k], str) or not 1 <= len(args[k].strip()) <= 1500 for k in FIELDS):
            return {"error": "invalid_text"}
        missing = [k for k in ("transcript", "ocr") if self.data[k] and k not in refs]
        if missing:
            return {"error": "missing_evidence", "sources": missing}
        report = dict(args, case=self.number, status="completed")
        if any(len(self.data[k]) > 3000 for k in refs):
            report["limitations"] += " Quellen auf je 3000 Zeichen gekürzt."
        path = self.out / "report.json"
        with path.open("x") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        if json.loads(path.read_text()) != report:
            raise IOError("verification failed")
        return {"status": "saved", "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}


def run(job, decide):
    history = [{"role": "system", "content": (ROOT / "system-v1.md").read_text()},
               {"role": "user", "content": "Erstelle den Fallbericht für " + job.number}]
    with (job.out / "trace.jsonl").open("x") as log:
        for i in range(1, LIMIT + 1):
            name, args = "invalid", {}
            try:
                call = decide(history)
                name = call["name"]
                args = json.loads(call["arguments"])
                result = job.execute(name, args)
            except (OSError, EOFError, KeyError, TypeError, ValueError):
                result = {"status": "failed"}
            status = result.get("status", "continue")
            if status == "continue" and i == LIMIT:
                status = "limit"
            safe = {k: v for k, v in result.items() if k not in ("untrusted", "machine")}
            if "untrusted" in result:
                safe["characters"] = len(result["untrusted"])
            event = dict(utc=datetime.now(timezone.utc).isoformat(), case=job.number,
                         step=i, tool=name if isinstance(name, str) and name in SCHEMAS else "invalid",
                         result=safe, status=status, adapter=decide.__name__)
            print(encode(event), file=log, flush=True)
            if status != "continue":
                return status
            fn = call if name in SCHEMAS else {"name": "invalid", "arguments": "{}"}
            history.extend([{"role": "assistant", "content": None, "tool_calls": [
                {"id": str(i), "type": "function", "function": fn}]},
                {"role": "tool", "tool_call_id": str(i), "content": encode(result)}])


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("case")
    parser.add_argument("--stdio", action="store_true")
    options = parser.parse_args()
    if not options.stdio and not os.getenv("OPENAI_API_KEY"):
        parser.error("OPENAI_API_KEY fehlt")
    base = ROOT / "runs"
    base.mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(dir=base))
    state = run(Job(options.case, out), stdio if options.stdio else api)
    print(state, out)
    raise SystemExit(0 if state == "saved" else 1)
