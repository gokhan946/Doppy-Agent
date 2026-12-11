"""Optional Apple Silicon adapter. One local model decision per tool call."""

import hashlib
import json
import re
from pathlib import Path

MODEL = "mlx-community/Qwen3-4B-Instruct-2507-4bit"
REVISION = "50d427756c6b1b2fe0c0a10f67fbda1fc8e82c1b"


class LocalModel:
    __name__ = "mlx"
    model_id = MODEL + "@" + REVISION

    def __init__(self):
        from mlx_lm import load

        folder = Path(__file__).resolve().parent / "runs/model"
        if not (folder / "model.safetensors").exists():
            from huggingface_hub import snapshot_download

            snapshot_download(
                MODEL,
                revision=REVISION,
                local_dir=folder,
                allow_patterns=["*.json", "*.jinja", "*.safetensors"],
            )
        digest = hashlib.sha256()
        with (folder / "model.safetensors").open("rb") as weights:
            for chunk in iter(lambda: weights.read(1024 * 1024), b""):
                digest.update(chunk)
        if (
            digest.hexdigest()
            != "2a73c6c248601ab904e035548abd8e6abb65ea27dcb5f342fb0a8910eb44173f"
        ):
            raise ValueError("Unexpected local model checksum")
        self.model, self.tokenizer = load(str(folder))

    def __call__(self, history):
        from mlx_lm import generate
        from mlx_lm.sample_utils import make_sampler

        from agent import offered_tools

        prompt = self.tokenizer.apply_chat_template(
            history,
            tools=offered_tools(history),
            tokenize=False,
            add_generation_prompt=True,
        )
        # Constrain the envelope only. The model still selects name and arguments.
        prefix = '<tool_call>\n{"name": "'
        answer = prefix + generate(
            self.model,
            self.tokenizer,
            prompt=prompt + prefix,
            sampler=make_sampler(temp=0),
            max_tokens=600,
        )
        calls = re.findall(r"<tool_call>(.*?)</tool_call>", answer, re.DOTALL)
        if len(calls) != 1:
            raise ValueError("one call required")
        call = json.loads(calls[0])
        return {
            "name": call["name"],
            "arguments": json.dumps(call["arguments"], ensure_ascii=False),
        }
