"""Дополнительное обучение начала ответа с маской вопроса."""
import argparse
from pathlib import Path

from .language import WINDOW, load, save, torch
from .train_conversation import pairs, evaluate, prepare
from .word_model import corpus
from .evaluate_conversation import score


def batch(samples):
    rows, masks = [], []
    for q, a in samples:
        prompt = (b"\x01"+q.encode()+b"\x02")[-WINDOW//2:]
        target = (a.encode()+b"\x03")[:WINDOW-len(prompt)]
        pad = WINDOW-len(target)-len(prompt)
        rows.append(list(prompt+target)+[0]*pad)
        masks.append([-100]*(len(prompt)-1)+list(target)+[-100]*pad)
    return torch.tensor(rows), torch.tensor(masks)


def tune(folder, base, output):
    torch.set_num_threads(2)
    torch.manual_seed(43)
    model, stats = load(base)
    samples = list(corpus(folder))
    questions = list(pairs(folder/"validation.parquet", set()))
    _, (val, _, _) = prepare(folder)
    inputs, targets = batch(samples)
    opt = torch.optim.AdamW(model.parameters(), lr=.00035)
    baseline = score(model, questions)
    print("До настройки", baseline, flush=True)
    best = baseline["mean_log_gain"]
    for epoch in range(3):
        model.train()
        for ids in torch.randperm(len(samples)).split(48):
            opt.zero_grad(set_to_none=True)
            logits = model(inputs[ids, :-1])
            error = torch.nn.functional.cross_entropy(logits.flatten(0, 1), targets[ids].flatten())
            error.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1., error_if_nonfinite=True)
            opt.step()
        value = evaluate(model, val)
        metrics = score(model, questions)
        print(epoch+1, value, metrics, flush=True)
        if value <= stats["loss"]*1.03 and metrics["mean_log_gain"] > best:
            best = metrics["mean_log_gain"]
            updated = dict(stats, loss=value, answer_epochs=epoch+1, answer_pairs=len(samples), metrics=metrics)
            save(output, dict(weights=model.state_dict(), stats=updated))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("base", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    if args.output.exists():
        parser.error("Задайте новый файл для кандидата.")
    tune(args.folder, args.base, args.output)
