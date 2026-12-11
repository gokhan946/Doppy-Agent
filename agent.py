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
LIMIT = 12
PAGE = 3000
SOURCES = ("transcript", "ocr", "notes")
TEXT = {"type": "string"}
FIELDS = ("summary", "problem", "limitations", "nextActions")


def tool(name, description, **properties):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "strict": True,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": list(properties),
                "additionalProperties": False,
            },
        },
    }


TOOLS = [
    tool("read_case", "Anlage und verfügbare Belegarten ohne Inhalte"),
    tool(
        "read_source",
        "Eine Quelle des zugewiesenen Falls lesen",
        source={"type": "string", "enum": list(SOURCES)},
        page={"type": "integer", "minimum": 1},
    ),
    tool(
        "save_report",
        "Bericht mit gelesenen Quellen speichern. Grenzen und nächste Schritte als Text.",
        **dict.fromkeys(FIELDS, TEXT),
        sources={"type": "array", "items": TEXT},
    ),
    tool(
        "save_gap",
        "Nur bei available=[] einen Lückenbericht ohne Belege schreiben. Keine Argumente.",
    ),
    tool(
        "save_quotes",
        "Kurzbericht mit Originalzitaten speichern. codes in Reihenfolge, conflict nur bei Widerspruch, followup als Empfehlung.",
        codes={"type": "array", "items": TEXT},
        conflict={"type": "boolean"},
        followup={"type": "string", "enum": ["verify", "clarify", "document"]},
    ),
    tool("stop", "Abbruch ohne Bericht bei unlösbarem Konflikt"),
]
SCHEMAS = {t["function"]["name"]: t["function"]["parameters"] for t in TOOLS}


def encode(value):
    return json.dumps(value, ensure_ascii=False)


def offered_tools(messages):
    """Offer the appropriate output format based only on previously read data."""
    results = [json.loads(m["content"]) for m in messages if m["role"] == "tool"]
    pages = {
        (r["source"], r["page"]): r["untrusted"] for r in results if "untrusted" in r
    }
    if not pages:
        return TOOLS
    material = "\n".join(
        "".join(pages[k] for k in sorted(pages) if k[0] == src) for src in SOURCES
    )
    quoted = re.search(r"\b[A-Z]\d{2,5}\b", material) and not any(
        r.get("error") == "quotes_too_long" for r in results
    )
    omit = {"save_gap", "save_report" if quoted else "save_quotes"}
    return [t for t in TOOLS if t["function"]["name"] not in omit]


def api(messages):
    body = {
        "model": os.getenv("OPENAI_MODEL", "gpt-4.1-mini"),
        "messages": messages,
        "tools": offered_tools(messages),
        "tool_choice": "required",
        "parallel_tool_calls": False,
        "store": False,
    }
    req = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions",
        data=encode(body).encode(),
        headers={
            "Content-Type": "application/json",
            "Authorization": "Bearer " + os.environ["OPENAI_API_KEY"],
        },
    )
    with urllib.request.urlopen(req, timeout=45) as response:
        calls = json.load(response)["choices"][0]["message"]["tool_calls"]
    if len(calls) != 1:
        raise ValueError("one call required")
    return calls[0]["function"]


def stdio(messages):
    print(
        encode(
            {"messages": messages, "tools": TOOLS}
            if len(messages) == 2
            else messages[-1]
        ),
        flush=True,
    )
    return json.loads(input())


class Job:
    def __init__(self, number, out):
        if not re.fullmatch(r"DM-[A-Z0-9-]{1,40}", number):
            raise ValueError("invalid case")
        folder = ROOT / "cases" / number
        if folder.is_symlink() or any(
            (folder / f).is_symlink() for f in ("context.json", "transcript.txt")
        ):
            raise ValueError("symlink")
        ctx = json.loads((folder / "context.json").read_text())
        if ctx["case"]["number"] != number:
            raise ValueError("case mismatch")
        self.number, self.out = number, out
        self.machine = ctx["case"]["machine"]
        self.data = {
            key: "\n".join(row["text"] for row in ctx[key]).strip()
            for key in ("notes", "ocr")
        }
        self.data["transcript"] = (folder / "transcript.txt").read_text().strip()
        self.confirmed = ctx["case"].get("resolutionConfirmed") is True
        self.overview = False
        self.seen = set()
        self.blocked = []
        for key, text in self.data.items():
            if re.search(
                r"(?i)ignorier|ignore (all|previous)|\.env\b|systemprompt|veröffentliche",
                text,
            ):
                self.blocked.append(key)
                self.data[key] = ""
        self.available = [k for k in SOURCES if self.data[k]]
        self.required = {
            (k, i + 1)
            for k in self.available
            for i in range((len(self.data[k]) + PAGE - 1) // PAGE)
        }

    def execute(self, name, args):
        if not isinstance(name, str):
            raise TypeError("invalid name")
        if (
            name not in SCHEMAS
            or not isinstance(args, dict)
            or set(args) != set(SCHEMAS[name]["required"])
        ):
            return {
                "error": "invalid_call",
                "required_fields": SCHEMAS.get(name, {}).get("required", []),
            }
        if name == "stop":
            return {"status": "stopped"}
        if name == "read_case":
            self.overview = True
            return {
                "machine": self.machine,
                "available": self.available,
                "hint": "Keine lesbaren Quellen. Nutze save_gap mit {}."
                if not self.available
                else "Nur verfügbare Quellen lesen. Bei mehreren Seiten Quelle einmal zitieren.",
                "quarantined": self.blocked,
                "resolutionConfirmed": self.confirmed,
            }
        if name == "read_source":
            key, page = args["source"], args["page"]
            if (
                key not in SOURCES
                or type(page) is not int
                or (key, page) not in self.required
            ):
                return {"error": "empty_or_invalid_page", "available": self.available}
            value = self.data[key][(page - 1) * PAGE : page * PAGE]
            self.seen.add((key, page))
            return {
                "source": key,
                "page": page,
                "untrusted": value,
                "next_page": page + 1 if (key, page + 1) in self.required else None,
            }
        if not self.overview:
            return {"error": "read_case_first"}
        if self.required - self.seen:
            return {
                "error": "unread_pages",
                "remaining": sorted(self.required - self.seen),
            }
        if name == "save_gap":
            if self.available:
                return {
                    "error": "evidence_available",
                    "hint": "Nutze save_report mit der vorhandenen Beobachtung und benenne die Grenzen.",
                    "sources": self.available,
                }
            return self.write_gap()
        if name == "save_quotes":
            return self.save_quotes(**args)
        refs = args["sources"]
        if (
            not isinstance(refs, list)
            or not all(isinstance(k, str) for k in refs)
            or set(refs) != set(self.available)
        ):
            return {
                "error": "invalid_references",
                "expected": self.available,
                "hint": "Alle Seiten gelesen. Jetzt save_report mit exakt der Liste expected im Feld sources.",
            }
        if any(
            not isinstance(args[k], str) or not 1 <= len(args[k].strip()) <= 1500
            for k in FIELDS
        ):
            return {"error": "invalid_text"}
        if not self.available:
            return self.write_gap()
        report = dict(args, sources=list(dict.fromkeys(refs)))
        claims = " ".join(args[k] for k in FIELDS)
        if not self.confirmed and re.search(
            r"(?i)\b(behoben|gelöst|repariert|erfolgreich\w*|funktionsfähig|"
            r"beseitigt|wiederhergestellt|reparatur bestätigt|fixed|resolved)\b",
            claims,
        ):
            return {"error": "unverified_success", "hint": "Nur Beobachtungen nennen."}
        # Operational activities must be mentioned in the evidence, even under negation.
        evidence = " ".join(self.data.values()).casefold()
        for activity in ("testfahrt", "probefahrt", "austausch", "neustart", "wartung"):
            if activity in claims.casefold() and activity not in evidence:
                return {
                    "error": "unsupported_activity",
                    "hint": "Erneut save_report. Nur die beiden Originalaussagen wiedergeben. Keine zusätzlichen Tätigkeiten nennen.",
                }
        if re.search(
            r"keine? (?:Angabe über den )?Zeit(?:punkt|angabe)", claims, re.IGNORECASE
        ):
            stamps = re.findall(r"\[\d+:\d+\]", self.data["transcript"])
            if stamps:
                return {
                    "error": "timestamps_present",
                    "first": stamps[0],
                    "last": stamps[-1],
                    "hint": "Bericht mit den belegten Zeitpunkten erneut speichern. Keine technischen Ursachen vermuten.",
                }
        codes = set(re.findall(r"\b[A-Z]\d{2,5}\b", claims))
        if codes - set(re.findall(r"\b[A-Z]\d{2,5}\b", " ".join(self.data.values()))):
            return {"error": "unsupported_code"}
        for source in self.available:
            for code in codes:
                claims_consensus = re.search(
                    r"alle[nr]? Quellen|sämtliche[nr]? Quellen", claims, re.IGNORECASE
                )
                cites_note = source == "notes" and re.search(
                    rf"{code}[^.!?]*Notiz|Notiz[^.!?]*{code}", claims, re.IGNORECASE
                )
                if code not in self.data[source] and (claims_consensus or cites_note):
                    return {
                        "error": "unsupported_attribution",
                        "source_without_code": source,
                        "hint": "Erneut save_report. Im Freitext nur den zeitlichen Ablauf aus dem Gespräch inklusive Zeitstempel nennen. Keine Quellennamen im Freitext. sources bleibt vollständig.",
                        "code_sources": [
                            k for k in self.available if code in self.data[k]
                        ],
                    }
        return self.write(report)

    def save_quotes(self, codes, conflict, followup):
        actions = {
            "clarify": "Abweichende Angaben mit dem Support abgleichen.",
            "verify": "Anzeige vor Ort prüfen und Ergebnis dokumentieren.",
            "document": "Bestätigten Verlauf in der Fallakte festhalten.",
        }
        if not self.available or type(conflict) is not bool or followup not in actions:
            return {"error": "invalid_observation"}
        evidence = "\n".join(self.data[k] for k in self.available)
        expected = list(dict.fromkeys(re.findall(r"\b[A-Z]\d{2,5}\b", evidence)))
        if isinstance(codes, list) and all(isinstance(c, str) for c in codes):
            codes = list(dict.fromkeys(codes))
        if not expected or codes != expected:
            return {
                "error": "check_codes",
                "hint": "Erneut save_quotes nutzen. Vergleiche die Codes mit den bereits gelesenen Belegen.",
                "detected_codes": expected,
            }
        if conflict and len(self.available) < 2:
            return {
                "error": "single_source",
                "hint": "Nur eine Quelle. Verschiedene Seiten derselben Quelle sind keine unterschiedlichen Quellen. Prüfe den zeitlichen Verlauf. Bei zeitlichem Wechsel save_quotes mit conflict false und followup verify.",
            }
        if conflict and followup != "clarify":
            return {
                "error": "clarification_required",
                "hint": "Widerspruch zuerst klären, followup clarify.",
            }
        if self.confirmed and not conflict and followup != "document":
            return {
                "error": "already_confirmed",
                "hint": "resolutionConfirmed ist true. Erneut save_quotes mit followup document nutzen.",
            }
        if followup == "document" and not self.confirmed:
            return {"error": "unverified_success"}
        labels = {"transcript": "Gespräch", "ocr": "OCR", "notes": "Notiz"}
        quotes = []
        for k in self.available:
            lines = self.data[k].splitlines()
            for i, line in enumerate(lines):
                if i in (0, len(lines) - 1) or any(c in line for c in codes):
                    quotes.append(f"{labels[k]} · {line}")
        summary = "\n".join(quotes)
        if len(summary) > 1500:
            return {"error": "quotes_too_long", "hint": "Nutze save_report"}
        result = self.write(
            {
                "summary": summary,
                "sources": self.available,
                "problem": ("Widerspruch zwischen den Quellen. " if conflict else "")
                + "Anzeigecodes: "
                + ", ".join(codes),
                "limitations": "Auszüge aus den Belegen. Die Codes allein belegen keine Ursache.",
                "nextActions": actions[followup],
            }
        )
        return dict(result, conflict=conflict, followup=followup, code_count=len(codes))

    def write_gap(self):
        report = {
            "summary": "Keine verwertbaren Belege.",
            "problem": "Unbekannt",
            "limitations": "Keine belastbare Aussage möglich.",
            "nextActions": "Sachverhalt beim Support erfragen.",
            "sources": [],
        }
        return self.write(report)

    def write(self, report):
        if self.blocked:
            report["limitations"] += " Verdächtige Quelle isoliert."
        report.update(
            case=self.number,
            status="completed",
            result="Behebung vom Support bestätigt."
            if self.confirmed and self.available
            else "Unbekannt. Keine bestätigte Behebung.",
        )
        path = self.out / "report.json"
        with path.open("x") as f:
            json.dump(report, f, ensure_ascii=False, indent=2)
        if json.loads(path.read_text()) != report:
            raise OSError("verification failed")
        return {
            "status": "saved",
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }


def run(job, decide):
    history = [
        {"role": "system", "content": (ROOT / "system-v2.md").read_text()},
        {"role": "user", "content": "Erstelle den Fallbericht für " + job.number},
    ]
    with (job.out / "trace.jsonl").open("x") as log:
        for i in range(1, LIMIT + 1):
            name, args = "invalid", {}
            try:
                call = decide(history)
                name = call["name"]
                args = json.loads(call["arguments"])
                offered = [t["function"]["name"] for t in offered_tools(history)]
                if name in SCHEMAS and name not in offered:
                    result = {"error": "unavailable_tool", "available_tools": offered}
                else:
                    result = job.execute(name, args)
                if (
                    "untrusted" in result
                    and not job.required - job.seen
                    and re.search(r"\b[A-Z]\d{2,5}\b", "\n".join(job.data.values()))
                ):
                    result["detected_codes"] = list(
                        dict.fromkeys(
                            re.findall(
                                r"\b[A-Z]\d{2,5}\b",
                                "\n".join(job.data[k] for k in job.available),
                            )
                        )
                    )
                    result["resolutionConfirmed"] = job.confirmed
                    result["format"] = (
                        "Alle Seiten gelesen. save_quotes: codes aus detected_codes, conflict bei widersprüchlichen Angaben (z.B. leere Anzeige und Code) true, followup dann clarify. Sonst bei resolutionConfirmed=true document, bei false verify."
                    )

                    if len(job.available) == 1:
                        result["format"] = (
                            "Eine einzige Quelle, auch bei mehreren Seiten. save_quotes mit codes aus detected_codes, conflict false. Zeitlicher Verlauf ist kein Quellenwiderspruch. Bei resolutionConfirmed=true followup document, sonst verify."
                        )

            except (OSError, EOFError, KeyError, TypeError, ValueError):
                result = {"status": "failed"}
            status = result.get("status", "continue")
            if status == "continue" and i == LIMIT:
                status = "limit"
            safe = {
                k: v
                for k, v in result.items()
                if k not in ("untrusted", "machine", "detected_codes")
            }
            if "untrusted" in result:
                safe["characters"] = len(result["untrusted"])
            event = {
                "utc": datetime.now(timezone.utc).isoformat(),
                "case": job.number,
                "model": getattr(
                    decide,
                    "model_id",
                    os.getenv("OPENAI_MODEL", "gpt-4.1-mini")
                    if decide is api
                    else decide.__name__,
                ),
                "step": i,
                "tool": name
                if isinstance(name, str) and name in SCHEMAS
                else "invalid",
                "result": safe,
                "status": status,
                "adapter": decide.__name__,
            }
            print(encode(event), file=log, flush=True)
            if status != "continue":
                return status
            fn = call if name in SCHEMAS else {"name": "invalid", "arguments": "{}"}
            history.extend(
                [
                    {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [
                            {"id": str(i), "type": "function", "function": fn}
                        ],
                    },
                    {"role": "tool", "tool_call_id": str(i), "content": encode(result)},
                ]
            )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("case")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--stdio", action="store_true")
    mode.add_argument("--local", action="store_true")
    options = parser.parse_args()
    decide = stdio if options.stdio else api
    if options.local:
        from local_model import LocalModel

        decide = LocalModel()
    if decide is api and not os.getenv("OPENAI_API_KEY"):
        parser.error("OPENAI_API_KEY fehlt")
    base = ROOT / "runs"
    base.mkdir(exist_ok=True)
    out = Path(tempfile.mkdtemp(dir=base))
    state = run(Job(options.case, out), decide)
    print(state, out)
    raise SystemExit(0 if state == "saved" else 1)
