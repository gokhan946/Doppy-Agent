"""Generate new, isolated model runs. Expected answers stay outside the prompt."""

import argparse
import tempfile
from pathlib import Path

from agent import ROOT, SOURCES, Job, api, run


class RetryCase(Job):
    """Inject exactly one read failure, never a model decision."""

    failed = False

    def execute(self, name, args):
        if name == "read_source" and not self.failed:
            self.failed = True
            source = args.get("source") if isinstance(args, dict) else None
            return {
                "error": "transient_error",
                "injected": True,
                "retry_source": source if source in SOURCES else None,
            }
        return super().execute(name, args)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--local", action="store_true")
    parser.add_argument("numbers", nargs="*", type=int)
    args = parser.parse_args()
    decide = api
    if args.local:
        from local_model import LocalModel

        decide = LocalModel()
    (ROOT / "runs").mkdir(exist_ok=True)
    directory = Path(tempfile.mkdtemp(dir=ROOT / "runs"))
    print(directory, flush=True)
    success = True
    for i in args.numbers or range(101, 109):
        folder = directory / f"DM-{i}"
        folder.mkdir()
        job = (RetryCase if i == 107 else Job)(folder.name, folder)
        status = run(job, decide)
        print(folder.name, status, flush=True)
        success = success and status == "saved"
    raise SystemExit(0 if success else 1)
