"""Локальная байтовая авторегрессионная модель. Только явно указанный UTF-8 корпус."""
import argparse
import copy
import hashlib
import math
import os
from pathlib import Path
import tempfile

import torch
from torch import nn
from torch.nn import functional as F

ROOT = Path.home() / ".chloe" / "language"
WINDOW = 96


class LanguageModel(nn.Module):
    def __init__(self):
        super().__init__()
        self.tokens = nn.Embedding(256, 96)
        self.position = nn.Embedding(WINDOW, 96)
        self.blocks = nn.ModuleList(nn.TransformerEncoderLayer(
            96, 4, 256, dropout=0.05, batch_first=True, norm_first=True) for _ in range(2))
        self.output = nn.Sequential(nn.LayerNorm(96), nn.Linear(96, 256))

    def forward(self, ids):
        n = ids.shape[1]
        x = self.tokens(ids) + self.position(torch.arange(n, device=ids.device))
        mask = torch.ones(n, n, dtype=torch.bool, device=ids.device).triu(1)
        for layer in self.blocks:
            x = layer(x, src_mask=mask)
        return self.output(x)


def load(path):
    saved = torch.load(path, weights_only=True, map_location="cpu")
    model = LanguageModel()
    model.load_state_dict(saved["weights"])
    return model.eval(), saved["stats"]


def install(source, root=ROOT):
    model, stats = load(source)
    if not isinstance(stats, dict) or not all(torch.isfinite(p).all() for p in model.parameters()):
        raise ValueError("Некорректные веса модели.")
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    active = root / "active.pt"
    if active.exists():
        save(root / "previous.pt", torch.load(active, weights_only=True, map_location="cpu"))
    save(active, dict(weights=model.state_dict(), stats=stats))


def save(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        tmp = Path(file.name)
    try:
        torch.save(data, tmp)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def blocks(data):
    n = (len(data)-1) // WINDOW
    return data[:n*WINDOW+1].unfold(0, WINDOW+1, WINDOW)


def loss(model, batch):
    return F.cross_entropy(model(batch[:, :-1]).flatten(0, 1), batch[:, 1:].reshape(-1))


@torch.no_grad()
def evaluate(model, data):
    model.eval()
    return sum(float(loss(model, b))*len(b) for b in data.split(16)) / len(data)


def train(corpus, epochs, root=ROOT, fresh=False):
    raw = corpus.read_bytes()
    raw.decode("utf-8")
    if len(raw) < 4096 or epochs < 1:
        raise ValueError("Нужно минимум 4096 байт UTF-8 и одна эпоха.")
    torch.manual_seed(42)
    data = torch.frombuffer(bytearray(raw), dtype=torch.uint8).long()
    split = int(len(data)*.9)
    train_set, validation = blocks(data[:split]), blocks(data[split:])
    path = root / "active.pt"
    previous = load(path)[0] if path.exists() else None
    model = LanguageModel() if fresh or previous is None else previous
    initial = evaluate(model, validation)
    best = min(initial, evaluate(previous, validation)) if previous is not None else initial
    optimizer = torch.optim.AdamW(model.parameters(), lr=.002)
    checkpoint = None
    for epoch in range(epochs):
        model.train()
        for ids in torch.randperm(len(train_set)).split(16):
            optimizer.zero_grad(set_to_none=True)
            error = loss(model, train_set[ids])
            error.backward()
            nn.utils.clip_grad_norm_(model.parameters(), 1., error_if_nonfinite=True)
            optimizer.step()
        score = evaluate(model, validation)
        print(f"Эпоха {epoch+1}, ошибка на контрольной выборке {score:.4f}", flush=True)
        if math.isfinite(score) and score < best:
            best = score
            checkpoint = dict(weights=copy.deepcopy(model.state_dict()), stats=dict(
                epoch=epoch+1, initial=initial, loss=score, sha256=hashlib.sha256(raw).hexdigest(),
                train_blocks=len(train_set), validation_blocks=len(validation),
                parameters=sum(p.numel() for p in model.parameters())))
    if checkpoint is None:
        return "Улучшения нет, модель сохранена без изменений."
    root.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.exists():
        save(root / "previous.pt", torch.load(path, weights_only=True, map_location="cpu"))
    save(path, checkpoint)
    return checkpoint["stats"]


@torch.no_grad()
def generate(prompt, length=300, root=ROOT):
    model, _ = load(root / "active.pt")
    data = bytearray(prompt.encode() or b"\n")
    start = len(data)
    for _ in range(length):
        logits = model(torch.tensor([list(data[-WINDOW:])]))[0, -1]
        top, indices = logits.topk(12)
        token = indices[torch.multinomial((top/.7).softmax(0), 1)].item()
        data.append(token)
    return bytes(data[start:]).decode(errors="replace")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=["train", "generate", "rollback", "stats", "install"])
    parser.add_argument("value", nargs="?")
    parser.add_argument("--epochs", type=int, default=5)
    parser.add_argument("--fresh", action="store_true")
    args = parser.parse_args()
    torch.set_num_threads(min(4, torch.get_num_threads()))
    try:
        if args.action == "install":
            if not args.value:
                parser.error("Укажите файл весов.")
            install(Path(args.value))
            print("Веса установлены.")
        elif args.action == "train":
            if not args.value:
                parser.error("Укажите файл корпуса.")
            print(train(Path(args.value), args.epochs, fresh=args.fresh))
        elif args.action == "rollback":
            load(ROOT / "previous.pt")
            os.replace(ROOT / "previous.pt", ROOT / "active.pt")
            print("Предыдущая версия восстановлена.")
        elif args.action == "stats":
            print(load(ROOT / "active.pt")[1])
        else:
            print(generate(args.value or ""))
    except (OSError, ValueError, RuntimeError) as exc:
        parser.error(str(exc))


if __name__ == "__main__":
    main()
