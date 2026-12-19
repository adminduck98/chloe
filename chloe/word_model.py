"""Частоты переходов и связи между словами вопроса и ответа. Тексты реплик не сохраняются."""
import argparse
from collections import Counter, defaultdict
import gzip
import hashlib
import json
import math
from pathlib import Path
import re

from .train_conversation import pairs


def words(text):
    return re.findall(r"[а-яёa-z]+|[,!?;.]", text.lower().replace("ё", "е"))


def stem(w):
    return w[:5] if len(w) >= 6 else w


def corpus(folder):
    held = {s.casefold() for pair in pairs(folder/"validation.parquet", set()) for s in pair}
    known = set()
    for path in (folder/"train.parquet", folder/"extra.parquet"):
        if not path.exists():
            continue
        for question, answer in pairs(path, set()):
            key = hashlib.sha256(answer.casefold().encode()).digest()
            if key in known or question.casefold() in held or answer.casefold() in held:
                continue
            known.add(key)
            yield question, answer


def fit(samples):
    transitions = defaultdict(Counter)
    topics = defaultdict(Counter)
    freq = Counter()
    docs = Counter()
    n = size = 0
    contextual = defaultdict(Counter)
    questions = Counter()
    for question, answer in samples:
        n += 1
        size += len((question+answer).encode())
        tokens = words(answer)
        freq.update(tokens)
        docs.update(set(tokens))
        keys = set(stem(t) for t in words(question) if len(t) > 3)
        keys = sorted(keys)[:12]
        questions.update(keys)
        edges = set(zip(["@"] + tokens[:55], tokens[:56]))
        for key in keys:
            contextual[key].update(edges)
            topics[key].update(set(w for w in tokens[:80] if len(w) > 2))
        if tokens and tokens[-1] not in ".!?":
            tokens.append(".")
        a, b = "^", "^"
        for i, c in enumerate(tokens):
            if c == ";":
                c = "."
            transitions[b][c] += 1
            transitions[a+" "+b][c] += 1
            if c in ".!?":
                a, b = "^", "^"
            else:
                a, b = b, c
            if i == 0:
                transitions["@"][c] += 1
    # Храним только агрегаты. Единичные тройки не используются.
    links = {}
    for ctx, counts in transitions.items():
        row = {w:k for w,k in counts.most_common(600) if freq[w] >= 2 and (k >= 2 or " " not in ctx)}
        if row:
            links[ctx] = row
    associations = {}
    for key, counts in topics.items():
        relevance = {w:round(math.log1p(k)*math.log((n+1)/(1+docs[w])), 3)
                     for w,k in counts.items() if k >= 2 and docs[w] < n/6}
        if relevance:
            associations[key] = dict(Counter(relevance).most_common(50))
    edges = {}
    for topic, counts in contextual.items():
        if questions[topic] < 2:
            continue
        weights = {}
        for (last, w), cnt in counts.items():
            if cnt < 2 or w not in links.get(last, {}):
                continue
            lift = cnt * n / ((docs[w]+1)*questions[topic])
            weights[last+" "+w] = round(math.log1p(lift)*math.log1p(cnt), 2)
        edges[topic] = dict(Counter(weights).most_common(100))
    return dict(links=links, topics=associations, edges=edges, questions=dict(questions), count=n, size=size)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("folder", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args()
    result = fit(corpus(args.folder))
    print(result["count"], result["size"], len(result["topics"]), len(result["links"]))
    args.output.write_bytes(gzip.compress(json.dumps(result, ensure_ascii=False).encode(), mtime=0))
