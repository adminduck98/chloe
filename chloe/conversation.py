"""Локальная генерация. Нет обращений к провайдерам и выбора из списка реплик."""
import gzip
import json
import math
import random
import re

from .language import ROOT, WINDOW, load, torch
from .word_model import stem, words

END = ".!?"
PUNCT = END+","
DEFAULT = ROOT/"chloe-ru.pt"


class Conversation:
    def __init__(self, path=DEFAULT, seed=None):
        torch.set_num_threads(min(3, torch.get_num_threads()))
        self.model, stats = load(path)
        if stats.get("format") != "chloe-ru-1":
            raise ValueError("Нужны веса chloe-ru.pt.")
        counts = json.loads(gzip.decompress(stats["lexicon"]))
        self.links = counts["links"]
        self.topics = counts["topics"]
        self.edges = counts["edges"]
        self.frequency = counts["questions"]
        self.rng = random.Random(seed)
        self.clear()

    def clear(self):
        self.previous = ""
        self.turn = b""

    def associations(self, prompt):
        result, edges = {}, {}
        for text, scale in ((self.previous, .32), (prompt, 1.)):
            for w in words(text):
                if len(w) < 4:
                    continue
                if w in {"такое", "можно", "такой", "какой", "когда", "почему", "зачем", "расскажи", "меня", "тебя", "который", "какие", "прошу"}:
                    continue
                weight = scale * min(1., 7/math.sqrt(1+self.frequency.get(stem(w), 0)))
                for edge, importance in self.edges.get(stem(w), {}).items():
                    edges[edge] = max(edges.get(edge, 0), weight*min(6., importance))
                for token, importance in self.topics.get(stem(w), {}).items():
                    result[token] = max(result.get(token, 0), weight*min(5., importance/2))
                if w in self.links:
                    result[w] = max(result.get(w, 0), weight*6.0)
        # Слова, ведущие к тематическим сочетаниям, тоже полезны.
        for edge, value in edges.items():
            first, _ = edge.split(" ")
            if len(first) >= 4:
                result[first] = max(result.get(first, 0), .8*value)
        return result, edges

    @torch.no_grad()
    def probabilities(self, prefix, candidates):
        """Вероятности слов с одним общим контекстом. Байты дополнения не учитываются."""
        suffixes = [list(w.encode()) for w in candidates]
        size = max(map(len, suffixes))
        start = list(prefix[-(WINDOW-size):])
        ids = torch.tensor([start+s+[0]*(size-len(s)) for s in suffixes])
        logits = self.model(ids[:, :-1])[:, len(start)-1:]
        logp = logits.log_softmax(-1).gather(-1, ids[:, len(start):, None]).squeeze(-1)
        lengths = torch.tensor(list(map(len, suffixes)))
        valid = torch.arange(size)[None, :] < lengths[:, None]
        return ((logp*valid).sum(1)/lengths.float()).tolist()

    def next_word(self, prefix, tokens, bias):
        bias, edges = bias
        a, b = (["^", "^"]+tokens)[-2:]
        row = self.links.get(b, {})
        pair = self.links.get(a+" "+b, {}) if tokens else self.links["@"]
        if not tokens:
            pair = dict(pair)
            for w in bias:
                if w in self.links and w not in pair:
                    pair[w] = 1
        if not row and not pair:
            return "."
        repeated = set(zip(tokens, tokens[1:]))
        scores = {}
        for w in row.keys() | pair.keys():
            if len(w)>28 or (b,w) in repeated or w==b:
                continue
            if w in PUNCT and (not tokens or b in PUNCT or (len(tokens)<3 and w not in "!?" and row.get(w,0)<10)):
                continue
            if w not in PUNCT and w not in self.links:
                continue
            score = .48*math.log1p(row.get(w,0)) + .9*math.log1p(pair.get(w,0))
            if w in pair and tokens:
                score += 1.
            if w in tokens:
                score -= 2.8
            score += bias.get(w, 0) + edges.get((b if tokens else "@")+" "+w, 0)
            if tokens and w not in PUNCT and w in tokens:
                score -= bias.get(w, 0)
            if w in END:
                if b in {"и", "в", "с", "из", "за", "под", "для", "или", "это", "от", "на", "о", "к", "то", "не", "но", "по", "что"}:
                    continue
                score += min(11., 2.2+len(tokens)*.53)
            if w == ",":
                score += .8
            scores[w] = score
        if not scores:
            return "."
        options = sorted(scores, key=lambda w:(-scores[w], w))[:24]
        values = [w.capitalize() if not tokens else w if w in PUNCT else " "+w for w in options]
        likelihoods = self.probabilities(prefix, values)
        ranks = [scores[w]+1.45*prob for w,prob in zip(options,likelihoods)]
        weights = [math.exp((r-max(ranks))/.67) for r in ranks]
        return self.rng.choices(options, weights)[0]

    def candidate(self, prefix, bias, limit):
        output, tokens = "", []
        for _ in range(limit):
            w = self.next_word(prefix+output.encode(), tokens, bias)
            if w in END:
                break
            output += w.capitalize() if not tokens else w if w in PUNCT else " "+w
            tokens.append(w)
        relevance, edges = bias
        quality = sum(relevance.get(t, 0) for t in set(tokens))
        quality += sum(edges.get(a+" "+b, 0) for a,b in zip(["@"]+tokens, tokens))
        quality -= 3*(len(tokens)-len(set(tokens)))
        quality -= 9 if w not in END else 0
        quality -= 2*sum(t.isascii() and t.isalpha() for t in tokens)
        return quality / (len(tokens)+2)**.55, output.rstrip(",")+(w if w in END else ".")

    def reply(self, text, limit=20):
        if limit < 1:
            raise ValueError("Слишком короткий ответ")
        question = " ".join(re.sub(r"[\x00-\x1f]", " ", text).split())[:1000]
        if not question:
            raise ValueError("Пустой вопрос")
        prefix = self.turn+b"\x01"+question.encode()+b"\x02"
        bias = self.associations(question)
        candidates = [self.candidate(prefix, bias, limit) for _ in range(3)]
        _, output = max(candidates, key=lambda item: item[0])
        self.turn = (prefix+output.encode()+b"\x03")[-WINDOW:]
        self.previous = question
        return output


def console(path=DEFAULT):
    if not path.is_file():
        print("Укажите путь к файлу chloe-ru.pt после --local-chat.")
        return
    chat = Conversation(path)
    print("Хлоя · экспериментальная генерация. /сброс очищает контекст, /выход завершает диалог.")
    while True:
        try:
            text = input("Вы: ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if text == "/выход":
            return
        if text == "/сброс":
            chat.clear()
        elif text:
            print("Хлоя:", chat.reply(text))
