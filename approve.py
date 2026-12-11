"""Separate human-only review. No external publication."""
import hashlib
import json
import sys
from pathlib import Path


def approve(folder, ask=input):
    data = (folder / "report.json").read_bytes()
    report = json.loads(data)
    last = json.loads((folder / "trace.jsonl").read_text().splitlines()[-1])
    digest = hashlib.sha256(data).hexdigest()
    if last["status"] != "saved" or last["result"]["sha256"] != digest:
        raise ValueError("Bericht stimmt nicht mit Lauf überein")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if ask("Für die lokale Weitergabekopie geprüft? FREIGEBEN eingeben: ") != "FREIGEBEN":
        return False
    report["status"] = "approved"
    with (folder / "export.json").open("x") as output:
        json.dump(report, output, ensure_ascii=False, indent=2)
    return True


if __name__ == "__main__":
    if not sys.stdin.isatty():
        sys.exit("Interaktive Prüfung erforderlich")
    print("Freigegeben" if approve(Path(sys.argv[1])) else "Abgebrochen")
