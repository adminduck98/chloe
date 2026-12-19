"""Проверяем чувствительность к вопросу на отложенных парах, без оценки фактической точности."""
import argparse
from pathlib import Path

from .language import load, torch, WINDOW
from .train_conversation import pairs


@torch.no_grad()
def score(model, examples):
    rows, bounds = [], []
    for i, (question, answer) in enumerate(examples):
        target = answer.encode()[:WINDOW//2]
        wrong = next(examples[(i+j) % len(examples)][0] for j in range(len(examples)//2, len(examples)*2)
                     if examples[(i+j) % len(examples)][0] != question)
        for q in (question, wrong):
            prefix = (b"\x01"+q.encode()+b"\x02")[-WINDOW//2:]
            row = list(prefix+target)
            bounds.append((len(prefix)-1, len(row)-1))
            rows.append(row+[0]*(WINDOW-len(row)))
    ids = torch.tensor(rows)
    logp = torch.cat([model(x[:, :-1]).log_softmax(-1).gather(-1, x[:, 1:, None]).squeeze(-1)
                      for x in ids.split(32)])
    values = torch.stack([p[start:end].mean() for p, (start,end) in zip(logp, bounds)])
    diff = values[::2]-values[1::2]
    return dict(pairs=len(examples), preferred=int((diff>0).sum()), mean_log_gain=round(diff.mean().item(), 6))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("validation", type=Path)
    p.add_argument("models", type=Path, nargs="+")
    args = p.parse_args()
    torch.set_num_threads(2)
    examples = list(pairs(args.validation, set()))
    if len({q for q, _ in examples}) < 2:
        p.error("Нужны минимум два примера")
    for path in args.models:
        model, stats = load(path)
        print(path.name, stats["loss"], score(model, examples))
