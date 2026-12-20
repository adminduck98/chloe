"""Диалог без сетевого провайдера. Дообучаем Transformer на выборе ответа."""
import datetime
import re
from difflib import SequenceMatcher

from .language import ROOT, WINDOW, load, save, torch

PAIRS = [
("привет|здравствуй|доброе утро|добрый вечер|салют|приветик|добрый день|хай", "Привет! Как проходит твой день?"),
("как дела|как ты|как жизнь|как настроение|как поживаешь|как у тебя дела", "Я на связи и готова пообщаться. А у тебя как дела?"),
("кто ты|как тебя зовут|представься|ты кто такая|расскажи о себе|ты робот", "Я Хлоя, локальная помощница. Могу поддержать короткий разговор на русском."),
("что умеешь|чем поможешь|какие твои возможности|помощь|что ты можешь|что ты умеешь делать", "Могу запомнить имя на время беседы, посчитать, назвать дату и время или помочь обдумать планы. О чём поговорим?"),
("спасибо|благодарю|большое спасибо|спасибо тебе|ты мне помогла", "Пожалуйста! Рада, что пригодилось."),
("пока|до встречи|спокойной ночи|до свидания|увидимся|до завтра", "До встречи! Буду здесь, когда захочешь поговорить."),
("мне грустно|плохое настроение|плохо|тоскливо|мне одиноко|ужасный день|день не задался", "Похоже, день был непростым. Что тебя больше всего расстроило?"),
("хорошо|все отлично|замечательно|хорошее настроение|супер|все прекрасно|отлично", "Здорово! Что тебя сегодня порадовало?"),
("мне скучно|развлеки меня|чем заняться|хочу отвлечься|скучаю", "Давай сыграем в загадки. Что можно увидеть с закрытыми глазами?"),
("расскажи шутку|пошути|расскажи анекдот|рассмеши меня|шутка", "Почему программист перепутал Хеллоуин и Рождество? Потому что 31 в восьмеричной системе — это 25 в десятичной."),
("я устал|устала|сил нет|я вымотался|хочу отдохнуть|устал от работы", "Может, отложим дела на десять минут? Потом выберем одно самое важное."),
("как составить план|помоги с планом|план на день|с чего начать|помоги спланировать день|хочу составить план", "Какой один результат ты хочешь получить к концу дня?"),
("сколько времени|который час|время|сколько сейчас времени|который сейчас час", "{time}"),
("какая сегодня дата|какой сегодня день|какое сегодня число|дата|какое число", "{date}"),
("ты работаешь без интернета|ты офлайн|ты используешь сторонний ии|где ты работаешь|ты локальная", "Диалог работает на этом компьютере. Для ответа я не обращаюсь к сторонним моделям."),
("как меня зовут|помнишь мое имя|назови мое имя|ты знаешь мое имя|кто я", "{name}"),
("давай поговорим|поболтаем|хочу поговорить|поговори со мной|можно с тобой поговорить", "Конечно. Что у тебя сейчас на уме?"),
("мне страшно|я волнуюсь|я переживаю|мне тревожно|я нервничаю", "Я слушаю. Хочешь рассказать, из-за чего ты переживаешь?"),
("ты тут|ты здесь|ты меня слышишь|на связи|слышишь меня", "Да, я здесь. Слушаю тебя."),
("как научиться программировать|хочу изучать python|хочу научиться программировать|как выучить питон", "Начни с маленького проекта, например списка покупок. Сначала научи программу добавлять и показывать записи, затем сохранять их в файл."),
]
PATH = ROOT / "dialogue.pt"


def normalize(text):
    return " ".join(re.findall(r"[а-яa-z0-9]+", text.lower().replace("ё", "е")))


def encode(text):
    data = list(text.encode())[-WINDOW+1:] + [0]
    return data + [0]*(WINDOW-len(data)), len(data)-1


def train():
    torch.manual_seed(17)
    torch.set_num_threads(4)
    model, stats = load(ROOT / "active.pt")
    examples = [(encode(prefix+q+suffix), i) for i, (qs, _) in enumerate(PAIRS)
                for q in qs.split("|") for prefix, suffix in [("", ""), ("хлоя ", ""), ("", " пожалуйста"), ("слушай ", "")]]
    x = torch.tensor([v[0][0] for v in examples])
    pos = torch.tensor([v[0][1] for v in examples])
    y = torch.tensor([v[1] for v in examples])
    opt = torch.optim.AdamW(model.parameters(), lr=.001)
    model.train()
    for epoch in range(26):
        correct = 0
        for ids in torch.randperm(len(y)).split(32):
            logits = model(x[ids, :pos[ids].max()+1])[torch.arange(len(ids)), pos[ids], :len(PAIRS)]
            loss = torch.nn.functional.cross_entropy(logits, y[ids])
            opt.zero_grad()
            loss.backward()
            torch.nn.utils.clip_grad_norm_(model.parameters(), 1.)
            opt.step()
            correct += (logits.argmax(1)==y[ids]).sum().item()
        if epoch % 5 == 0:
            print(epoch+1, correct, len(y), flush=True)
    save(PATH, dict(weights=model.state_dict(), stats=dict(parameters=stats["parameters"], examples=len(y),
                                                            labels=[q for q, _ in PAIRS])))


class Chat:
    def __init__(self, path=PATH):
        torch.set_num_threads(min(4, torch.get_num_threads()))
        self.model, stats = load(path)
        if stats.get("labels") != [q for q, _ in PAIRS]:
            raise ValueError("Нужно переобучить диалоговую модель.")
        self.name = ""
        self.last = None

    @torch.no_grad()
    def classify(self, text):
        data, pos = encode(text)
        p = self.model(torch.tensor([data[:pos+1]]))[0, -1, :len(PAIRS)].softmax(0)
        def similarity(q):
            common = set(q.split()) & set(text.split())
            return max(SequenceMatcher(None, q, text).ratio(), 2*len(common)/(len(set(q.split()))+len(set(text.split()))))
        scores = [max(similarity(q) for q in qs.split("|")) for qs, _ in PAIRS]
        idx = max(range(len(scores)), key=lambda i: scores[i]+.17*float(p[i]))
        return idx if scores[idx] >= .61 or (scores[idx] >= .49 and p[idx] > .88) else None

    def reply(self, raw):
        text = normalize(raw)[:240]
        text = re.sub(r"^(?:(?:хлоя|слушай|скажи|пожалуйста) )+", "", text)
        text = text.removesuffix(" пожалуйста")
        name = re.fullmatch(r"(?:привет )?(?:меня зовут|зови меня|мое имя) ([а-яa-z]{2,32})", text)
        if name:
            self.name = name[1].capitalize()
            self.last = None
            return f"Приятно познакомиться, {self.name}!"
        calc = re.fullmatch(r"(?:сколько будет |посчитай )?(-?\d{1,9})\s*([+*/-])\s*(-?\d{1,9})[?]?", raw.lower().strip())
        if calc:
            a, op, b = calc.groups()
            a, b = int(a), int(b)
            self.last = None
            if op == "/" and not b:
                return "На ноль делить нельзя."
            return str({"+": a+b, "-": a-b, "*": a*b, "/": a/b if b else None}[op])
        prev, self.last = self.last, self.classify(text)
        if prev == 8 and text in ("сон", "сны", "сновидение", "не знаю", "сдаюсь"):
            return "Верно, сон!" if text.startswith(("сон", "сн")) else "Ответ — сон."
        if prev == 11 and self.last is None and text:
            return f"Запишем цель «{text}». Какой первый шаг можно сделать за 15 минут?"
        if self.last is None:
            return "Пока не знаю, как ответить на это локально. Можешь уточнить вопрос?"
        now = datetime.datetime.now()
        return PAIRS[self.last][1].format(time=now.strftime("%H:%M"), date=now.strftime("%d.%m.%Y"),
                                         name=f"Тебя зовут {self.name}." if self.name else "Ты ещё не называл мне имя.")


if __name__ == "__main__":
    train()


def console():
    if not PATH.exists():
        print("Сначала установите dialogue.pt в ~/.chloe/language или выполните python -m chloe.dialogue")
        return
    chat = Chat()
    print("Хлоя · локальный диалог. Для завершения напишите /выход.")
    while True:
        try:
            message = input("Вы: ").strip()
        except (EOFError, KeyboardInterrupt):
            return
        if message == "/выход":
            return
        if message:
            print("Хлоя:", chat.reply(message))
