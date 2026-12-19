"""Единый файл для автономного диалога, без исходных реплик."""
import argparse
import gzip
import hashlib
import json
from pathlib import Path

from .conversation import DEFAULT
from .language import ROOT, load, save


def pack(model_path, lexicon_path, target):
    if target.resolve() in {model_path.resolve(), lexicon_path.resolve()}:
        raise ValueError("Укажите отдельный выходной файл")
    model, stats = load(model_path)
    if not stats.get("train_pairs") or not stats["loss"] < stats["initial"]:
        raise ValueError("Нет проверенного улучшения языковой модели")
    raw = lexicon_path.read_bytes()
    counts = json.loads(gzip.decompress(raw))
    if not counts.get("links", {}).get("@") or not counts.get("topics"):
        raise ValueError("Нужна обученная модель переходов")
    stats.update(format="chloe-ru-1", lexical_pairs=counts["count"], lexical_bytes=counts["size"],
                 lexicon_sha256=hashlib.sha256(raw).hexdigest())
    target.parent.mkdir(parents=True, exist_ok=True)
    save(target, dict(weights=model.state_dict(), stats=dict(stats, lexicon=raw)))
    return stats


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("lexicon", type=Path)
    p.add_argument("--model", type=Path, default=ROOT/"conversation.pt")
    p.add_argument("--output", type=Path, default=DEFAULT)
    args = p.parse_args()
    print(pack(args.model, args.lexicon, args.output))
