"""Обучение продолжения реплик на русскоязычной части OASST1 без готовых ответов в модели."""
import argparse
import hashlib
import math
from pathlib import Path
import re
import time

from .language import ROOT, WINDOW, blocks, load, loss, save, torch


def pairs(source, seen):
    import pyarrow.parquet as pq

    messages = {}
    for row in pq.read_table(source, filters=[("lang", "=", "ru")]).to_pylist():
        if row["deleted"] or row["synthetic"] or not row["review_result"] or not row["text"]:
            continue
        labels = row["labels"] or {}
        scores = dict(zip(labels.get("name", []), labels.get("value", [])))
        if any(scores.get(k, 0) > 0 for k in ("pii", "spam", "not_appropriate", "hate_speech", "sexual_content")):
            continue
        text = " ".join(row["text"].split())
        if re.search(r"https?://|\S+@\S+|\d{9,}", text) or not re.search("[А-Яа-я]", text):
            continue
        messages[row["message_id"]] = (row["role"], row["parent_id"], text)
    for role, parent, answer in messages.values():
        if role != "assistant" or parent not in messages or messages[parent][0] != "prompter":
            continue
        question = messages[parent][2]
        if question in seen or answer in seen:
            continue
        yield question, answer


def prepare(folder, extra=False):
    val = list(pairs(folder/"validation.parquet", set()))
    train = list(pairs(folder/"train.parquet", {s for pair in val for s in pair}))
    if extra:
        excluded = {t.casefold() for pair in train + val for t in pair}
        train = [(q, a) for q, a in pairs(folder/"extra.parquet", set())
                 if q.casefold() not in excluded and a.casefold() not in excluded]
    for name, samples in (("train", train), ("validation", val)):
        raw = "".join(f"\x01{q}\x02{a}\x03" for q, a in samples).encode()
        print(name, len(samples), len(raw), flush=True)
        if len(raw) < WINDOW*10:
            raise ValueError("Недостаточно данных")
        yield blocks(torch.frombuffer(bytearray(raw), dtype=torch.uint8).long()), len(samples), hashlib.sha256(raw).hexdigest()


@torch.no_grad()
def evaluate(model, data):
    model.eval()
    return sum(float(loss(model, b))*len(b) for b in data.split(64))/len(data)


def train(folder, epochs, base, output, extra=False, checkpoints=None):
    torch.set_num_threads(3 if extra else 4)
    torch.manual_seed(42)
    (data, count, digest), (val, nval, val_digest) = prepare(folder, extra)
    model, parent = load(base)
    initial = best = evaluate(model, val)
    print("До обучения", initial, flush=True)
    optimizer = torch.optim.AdamW(model.parameters(), lr=.00055 if extra else .0015)
    schedule = torch.optim.lr_scheduler.CosineAnnealingLR(optimizer, epochs*math.ceil(len(data)/48), eta_min=.00025)
    start = time.monotonic()
    for epoch in range(epochs):
        model.train()
        for step, idx in enumerate(torch.randperm(len(data)).split(48), 1):
            optimizer.zero_grad(set_to_none=True)
            value = loss(model, data[idx])
            value.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1., error_if_nonfinite=True)
            optimizer.step()
            schedule.step()
            if not step % 100:
                print(epoch+1, step, round(value.item(), 4), round(time.monotonic()-start, 1), flush=True)
        score = evaluate(model, val)
        print("Эпоха", epoch+1, "контрольная ошибка", score, flush=True)
        if score < best:
            best = score
            stats = dict(corpus="OpenAssistant/oasst2 ru" if extra else "OpenAssistant/oasst1 ru", sha256=digest, validation_sha256=val_digest,
                         initial=initial, loss=score, epoch=epoch+1, train_pairs=count, validation_pairs=nval,
                         bytes_per_epoch=len(data)*WINDOW, parameters=sum(p.numel() for p in model.parameters()))
            if extra:
                stats["parent"] = parent
            candidate = dict(weights=model.state_dict(), stats=stats)
            save(output, candidate)
            if checkpoints:
                checkpoints.mkdir(parents=True, exist_ok=True)
                save(checkpoints / f"epoch{epoch+1}.pt", candidate)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("folder", type=Path)
    p.add_argument("--checkpoints", type=Path, help="папка улучшенных промежуточных версий")
    p.add_argument("--extra", action="store_true", help="дополнительные диалоги из extra.parquet")
    p.add_argument("--epochs", type=int, default=2)
    p.add_argument("--base", type=Path, default=ROOT/"active.pt")
    p.add_argument("--output", type=Path, default=ROOT/"conversation.pt")
    args = p.parse_args()
    if args.epochs < 1 or args.base.resolve() == args.output.resolve():
        p.error("Укажите положительное число эпох и отдельный выходной файл.")
    args.output.parent.mkdir(parents=True, exist_ok=True)
    train(args.folder, args.epochs, args.base, args.output, args.extra, args.checkpoints)
