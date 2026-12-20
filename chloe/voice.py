"""Слух и голос. Микрофон открыт всё время (поток записи), фразы распознаются параллельно (поток слуха),
Chloe дослушивает до конца, говорит естественным голосом и замолкает на «стоп»."""
import asyncio
import contextlib
import os
import queue
import re
import tempfile
import threading
import time
import wave
import warnings

with warnings.catch_warnings():   # audioop помечен устаревшим, но им же пользуется speech_recognition
    warnings.simplefilter("ignore", DeprecationWarning)
    import audioop

from . import addressee, config, gigaam, voiceprint, persona, phrase_cache, qwen_audio, speech_stream
from .brain import brain
from .ears import ears, has_wake
from .config import DATA, LANG, NO_WORDS, PAUSE, PHRASE_LIMIT, PIPER_VOICE, STOP_WORDS, TTS, VOICES, VOICES_DIR, YES_WORDS
from .journal import journal
from .secret import redact
from .signals import Heard, audio_q, busy, commands, drain, heard_q, interrupt, is_stop, state, words


@contextlib.contextmanager
def native_quiet():
    """Глушит сообщения ALSA и JACK, которые PyAudio печатает в stderr при каждом открытии микрофона."""
    try:
        saved, null = os.dup(2), os.open(os.devnull, os.O_WRONLY)
    except OSError:
        yield
        return
    os.dup2(null, 2)
    try:
        yield
    finally:
        os.dup2(saved, 2)
        os.close(saved)
        os.close(null)


STREAMING = os.environ.get("CHLOE_STREAM_VOICE", "on") != "off"   # говорить с первого кусочка звука


GAIN_TARGET = 16000      # до какого пика (из 32767) подтягиваем тихую запись
GAIN_MAX = 60            # во сколько раз самое большее: дальше усиливался бы только шум


def boost(audio):
    """Тихую запись (далёкий голос, микрофон на малой громкости) подтягиваем до нормального уровня перед распознаванием:
    на тихой записи Google путает слова, а Qwen обрывает конец фразы. Громкую не трогаем."""
    try:
        peak = audioop.max(audio.frame_data, audio.sample_width)
        top = 2 ** (8 * audio.sample_width - 1) - 1
        goal = top * GAIN_TARGET / 32767
        if peak < 1 or peak >= goal * 0.75:
            return audio
        gain = min(GAIN_MAX, goal / peak)
        return type(audio)(audioop.mul(audio.frame_data, audio.sample_width, gain), audio.sample_rate, audio.sample_width)
    except Exception:
        return audio


ASR_WORDS = {"Хлоя": 4, "Chloe": 3, "стикмен": 4, "Animator vs. Animation": 3, "Telegram": 3, "YouTube": 3, "kinogo": 3, "Brave": 3}


def asr_context(last_said=""):
    """Подсказка Qwen: о чём разговор и как пишутся имена. Помогает узнавать «Хлоя» и редкие слова."""
    text = "Разговор с голосовым ассистентом по имени Хлоя (Chloe), по-русски. Имена и слова: " + ", ".join(ASR_WORDS) + "."
    if last_said.strip():
        text += " Последний ответ ассистента: " + re.sub(r"\s+", " ", last_said.strip())[:400]
    return text


NOISE_GRACE = 2.5   # сек: Google уже сказал «речи нет» — Qwen ждём ещё столько, не все QWEN_ASR_WAIT


def qwen_wait(qwen, google, started, poll=0.05):
    """Сколько ещё ждать Qwen. Если Google быстро ответил «речи нет» (шум, телевизор в окне после ответа),
    долго ждать Qwen незачем: на шуме он думает дольше 4,5 с, а на речи отвечает за ~2 с."""
    while not qwen.done():
        elapsed = time.time() - started
        if elapsed >= QWEN_ASR_WAIT:
            return 0
        if google.done() and elapsed >= NOISE_GRACE:
            try:
                heard = google.result()
            except Exception:
                heard = ""
            if not heard:
                return 0
        time.sleep(poll)
    return 0


def choose(qwen, google):
    """Qwen и Google услышали одну фразу. Берём Qwen, но если он оборвал конец (у Google заметно больше слов) — Google."""
    if not google:
        return qwen
    if len(words(google)) >= len(words(qwen)) + 3:
        return google
    return qwen


class Voice:
    """Слух (распознавание речи) и голос (озвучка)."""

    def __init__(self, enabled):
        self.enabled = enabled
        self.pending = None          # вопрос «да/нет», который сейчас ждёт ответа
        self.recognizer = None
        self.mic = None
        self.tts_engine = None
        self.mixer_ready = False
        self.saying = ""          # что Chloe говорит прямо сейчас
        self.last_said = ""       # её последняя реплика — подсказка для слуха: о чём сейчас разговор
        self.spoke_until = 0.0    # когда она закончила говорить
        self.awaiting = False     # ждёт ответа «да/нет»
        self.voice_down_until = 0.0  # Светлана не ответила (нет интернета) — до этого времени сразу запасной голос
        self.piper = None         # офлайн-голос, загружается один раз
        self.piper_failed = False
        self.piper_lock = threading.Lock()
        self.last_loud = 0.0      # когда в микрофоне последний раз был голос
        self.recognizing = False  # фраза сейчас распознаётся
        self.open_until = 0.0     # до этого времени части начатой просьбы идут на распознавание без слова «Хлоя»
        self.open_origin = 0.0    # когда началась эта просьба
        self.reason = ""          # почему последняя фраза ушла на распознавание
        self.owner_at = 0.0       # когда последний раз узнала голос владельца
        self.enroll_until = 0.0   # до этого времени — «запомни мой голос»: фразы идут в отпечаток, не в работу
        self.asr_down_until = 0.0  # до этого времени распознавание Qwen не трогаем (было недоступно)
        self.qwen_down_until = 0.0  # и голос Qwen

    # --- слух ---
    @contextlib.contextmanager
    def _open_mic(self):
        with native_quiet():
            source = self.mic.__enter__()
        try:
            yield source
        finally:
            self.mic.__exit__(None, None, None)

    def setup_mic(self):
        import speech_recognition as sr

        if self.recognizer is None:
            self.recognizer = sr.Recognizer()
            self.recognizer.dynamic_energy_threshold = True
            # части фразы режутся по короткой паузе, чтобы распознавание начиналось сразу;
            # дослушивает до конца finish_speech — ждёт тишины дольше PAUSE
            self.recognizer.pause_threshold = min(PAUSE, 0.8)
            with native_quiet():
                self.mic = sr.Microphone()
            with self._open_mic() as source:
                self.recognizer.adjust_for_ambient_noise(source, duration=0.8)

    def record(self):
        """Микрофон открыт всё время: пока одна фраза распознаётся, следующая уже записывается — ничего не теряется."""
        import speech_recognition as sr

        self.setup_mic()
        with self._open_mic() as source:
            # следим за громкостью каждого кусочка звука: так видно, что человек ещё говорит,
            # даже если библиотека уже отдала первую часть фразы
            raw_read = source.stream.read

            def read(size):
                data = raw_read(size)
                try:
                    if audioop.rms(data, source.SAMPLE_WIDTH) > self.recognizer.energy_threshold:
                        self.last_loud = time.time()
                except Exception:
                    pass
                return data

            source.stream.read = read
            while True:
                try:
                    audio = self.recognizer.listen(source, timeout=1.0, phrase_time_limit=PHRASE_LIMIT)
                except sr.WaitTimeoutError:
                    continue
                audio = boost(audio)
                # начало фразы = конец записи минус её длина (без паузы в конце и запаса в начале)
                seconds = len(audio.frame_data) / float(audio.sample_rate * audio.sample_width)
                started = time.time() - seconds + self.recognizer.pause_threshold + 0.3
                audio_q.put((audio, started))   # «слушает» мозг покажет, только если фраза обращена к Chloe (см. listener)

    def _google(self, audio):
        import speech_recognition as sr

        try:
            return self.recognizer.recognize_google(audio, language=LANG)
        except sr.UnknownValueError:
            return ""
        except sr.RequestError as e:
            print("[распознавание недоступно: " + str(e) + "]")
            return ""

    def recognize(self, audio):
        import speech_recognition as sr

        if config.ASR == "gigaam" and gigaam.available():
            # слух на компьютере: без сети и оплаты; при сбое — как раньше (Qwen вместе с Google)
            try:
                t0 = time.time()
                text = gigaam.asr(audio.get_wav_data(convert_rate=16000, convert_width=2))
                if text:
                    print("[слух GigaAM · {:.1f} с]".format(time.time() - t0))
                brain.voice(0, "user")
                return text
            except Exception as e:
                print("[слух GigaAM: " + str(e)[:80] + " — распознаю через Google]")
        if config.ASR == "qwen" and qwen_audio.available() and time.time() >= self.asr_down_until:
            # гонка: Qwen точнее (английские названия посреди русской речи), но иногда отвечает 4–7 с.
            # Спрашиваем обоих сразу; ответ Qwen ждём не дольше QWEN_ASR_WAIT, иначе берём Google.
            from concurrent.futures import ThreadPoolExecutor, TimeoutError as Late

            pool = ThreadPoolExecutor(max_workers=2)
            wav = audio.get_wav_data(convert_rate=16000, convert_width=2)
            qwen = pool.submit(qwen_audio.asr, wav, LANG.split("-")[0], 20, asr_context(self.last_said), ASR_WORDS)
            google = pool.submit(self._google, audio)
            pool.shutdown(wait=False)
            try:
                text = qwen.result(timeout=qwen_wait(qwen, google, time.time()))
                if text:
                    try:
                        other = google.result(timeout=0 if google.done() else 0.6)
                    except Exception:
                        other = ""
                    brain.voice(0, "user")
                    return choose(text, other)
            except Late:
                if not (google.done() and not google.exception() and not google.result()):   # шум без речи — не событие
                    print("[слух Qwen не успел за {:.1f} с — беру Google]".format(QWEN_ASR_WAIT))
            except qwen_audio.NoSpeech:
                pass   # обрывок или тишина — Qwen не сломан; что-то услышал Google — возьмём его ответ
            except Exception as e:   # нет связи, кредиты кончились — слушаем через Google, Qwen попробуем через минуту
                print("[слух Qwen: " + str(e)[:80] + " — распознаю через Google]")
                self.asr_down_until = time.time() + 60
            try:
                return google.result(timeout=15)
            finally:
                brain.voice(0, "user")
        try:
            return self.recognizer.recognize_google(audio, language=LANG)
        except sr.UnknownValueError:
            return ""
        except sr.RequestError as e:
            print("[распознавание недоступно: " + str(e) + "]")
            return ""
        finally:
            brain.voice(0, "user")

    # --- голос ---
    def say(self, text):
        text = persona.polish(redact(text))     # одна Chloe, какая бы модель ни отвечала: женский род, без угодливости
        print("Chloe:", text)
        journal.add("said", "Голос", text)
        where = state.get("where", "local")
        brain.reply(text, where)
        self.saying = text
        self.last_said = text
        text = persona.shape(spoken(text) or text)   # без значков разметки, с паузами; в окне и журнале — как есть
        try:
            if where == "phone":
                pass   # просьба была с телефона: он и озвучит ответ, компьютер молчит (текст — в окне)
            elif self.enabled:
                # голоса по очереди: основной (CHLOE_TTS) → второй → системный; svetlana — только Светлана, без запасных
                engines = {"piper": [self._say_piper, self._say_edge], "edge": [self._say_edge, self._say_piper],
                           "svetlana": [self._say_edge], "qwen": [self._say_qwen, self._say_edge]}
                if not any(engine(text) for engine in engines.get(TTS, engines["piper"])) and TTS not in ("svetlana", "qwen"):
                    self._say_pyttsx3(text)
            else:
                time.sleep(min(4, 0.6 + len(text) * 0.03))
        finally:
            self.saying = ""
            self.spoke_until = time.time()
        brain.state("idle")

    def stop_audio(self):
        if self.mixer_ready:
            try:
                import pygame

                pygame.mixer.music.stop()
            except Exception:
                pass

    def _play(self, path):
        """Проигрывает файл; «стоп» обрывает на полуслове."""
        import pygame

        if interrupt.is_set():
            return
        if not self.mixer_ready:
            pygame.mixer.init()
            self.mixer_ready = True
        pygame.mixer.music.load(path)
        pygame.mixer.music.play()
        while pygame.mixer.music.get_busy():
            if interrupt.is_set():
                pygame.mixer.music.stop()
                break
            time.sleep(0.05)
        pygame.mixer.music.unload()

    def load_piper(self):
        """Офлайн-голос Piper. Модель грузится ~3 секунды, поэтому один раз и заранее (в фоне при запуске)."""
        with self.piper_lock:
            if self.piper is None and not self.piper_failed:
                model = VOICES_DIR / (PIPER_VOICE + ".onnx")
                if not model.exists():
                    self.piper_failed = True
                    print("[голос Piper не установлен — python run.py --install-voice; пока говорю голосом Microsoft]")
                    return None
                try:
                    from piper import PiperVoice

                    self.piper = PiperVoice.load(str(model))
                    print("[{} голос Piper ({}, офлайн) готов]".format("основной" if TTS == "piper" else "запасной", PIPER_VOICE))
                except Exception as e:
                    self.piper_failed = True
                    print("[Piper: " + str(e)[:80] + "]")
        return self.piper

    def _say_piper(self, text):
        """Офлайн-голос: озвучка за доли секунды, без интернета и без отправки текста куда-либо."""
        piper = self.load_piper()
        if piper is None:
            return False
        fd, path = tempfile.mkstemp(suffix=".wav", dir=DATA)
        os.close(fd)
        try:
            with wave.open(path, "wb") as wav:
                from piper import SynthesisConfig

                piper.synthesize_wav(text, wav, syn_config=SynthesisConfig(length_scale=persona.piper_length(text)))
            self._play(path)
            return True
        except Exception as e:
            print("[Piper: " + str(e)[:80] + "]")
            return False
        finally:
            os.remove(path)

    def _say_qwen(self, text):
        """Голос Qwen потоком: говорит с первого кусочка (~1 с). Не вышло — False, скажет Светлана."""
        if not qwen_audio.available() or time.time() < self.qwen_down_until:
            return False
        parts = pieces(text)
        if not parts:
            return True
        try:
            if STREAMING and speech_stream.available() and not interrupt.is_set():
                if speech_stream.speak(parts, qwen_audio.VOICE, interrupt, make=speech_stream.QwenDownload):
                    return True
            else:
                for p in parts:
                    if interrupt.is_set():
                        return True
                    fd, path = tempfile.mkstemp(suffix=".mp3", dir=DATA)
                    try:
                        with os.fdopen(fd, "wb") as f:
                            f.write(qwen_audio.tts_mp3(p))
                        self._play(path)
                    finally:
                        os.remove(path)
                return True
        except Exception as e:
            print("[голос Qwen: " + str(e)[:80] + " — говорю Светланой]")
        self.qwen_down_until = time.time() + 60
        return False

    def _say_edge(self, text):
        """Голос Светланы (Microsoft, нужен интернет). Длинный ответ — частями по предложениям: следующая часть
        озвучивается, пока звучит текущая, поэтому даже длинный ответ из поиска говорит Светлана, а не запасной голос."""
        cached = phrase_cache.get(text, cache_voice())          # «Да?», «Остановилась.» — из готового файла, сразу
        if cached:
            self._play(str(cached))
            return True
        if time.time() < self.voice_down_until:
            return False
        if speech_stream.flaky():                               # Светлана сбоит — 10 минут говорит запасная Ирина
            self.voice_down_until = time.time() + 600
            speech_stream.failures.clear()
            print("[голос: Светлана сбоит — 10 минут говорю запасным голосом]")
            return False
        if phrase_cache.worth(text):                            # частая или повторилась: один раз с сервера — и в запас
            data = voice_mp3(text, timeout=15)
            if not data:                                        # voice_mp3 уже пробовал 5 раз — сервер недоступен
                self.voice_down_until = time.time() + 60
                return False
            self._play(str(phrase_cache.put(text, cache_voice(), data)))
            return True
        parts = pieces(text)
        if not parts:
            return True
        if STREAMING and speech_stream.available() and not interrupt.is_set():
            # с первого кусочка звука, не дожидаясь всей фразы
            try:
                if speech_stream.speak(parts, VOICES[0], interrupt):
                    return True
                if speech_stream.no_connection(speech_stream.last_problem):
                    self.voice_down_until = time.time() + 60   # нет связи — минуту не ждём Светлану зря
                return False
            except Exception as e:   # звуковое устройство и т.п. — говорим по-старому, целым файлом
                print("[потоковый голос: " + str(e)[:80] + " — говорю целым файлом]")
        from concurrent.futures import ThreadPoolExecutor

        from contextvars import copy_context

        pool = ThreadPoolExecutor(max_workers=2)
        try:
            jobs = [pool.submit(copy_context().run, voice_mp3, p) for p in parts[:2]]
            for i in range(len(parts)):
                data = jobs[i].result()
                if i + 2 < len(parts):
                    jobs.append(pool.submit(copy_context().run, voice_mp3, parts[i + 2]))
                if interrupt.is_set():
                    return True
                if data is None:
                    self.voice_down_until = time.time() + 60
                    if i == 0:
                        return False          # Светлана недоступна — весь ответ скажет запасной голос
                    return self._say_piper(" ".join(parts[i:])) or True
                fd, path = tempfile.mkstemp(suffix=".mp3", dir=DATA)
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(data)
                    self._play(path)
                finally:
                    os.remove(path)
            return True
        except Exception as e:
            print("[голос Светланы: " + str(e)[:80] + "]")
            return False
        finally:
            pool.shutdown(wait=False, cancel_futures=True)

    def _say_pyttsx3(self, text):
        try:
            import pyttsx3

            if self.tts_engine is None:
                self.tts_engine = pyttsx3.init()
                lang = LANG.split("-")[0].lower()   # ru, uz, en
                for v in self.tts_engine.getProperty("voices"):
                    # точное совпадение языка: подстрока «ru» есть и в «belarusian»
                    tags = {str(x).lower().strip("\x05") for x in v.languages} | {v.id.lower().rsplit("/", 1)[-1], v.name.lower()}
                    if lang in tags or {"ru": "russian", "uz": "uzbek", "en": "english"}.get(lang) in tags:
                        self.tts_engine.setProperty("voice", v.id)
                        break
            self.tts_engine.say(text)
            self.tts_engine.runAndWait()
        except Exception as e:
            print("[озвучка недоступна: " + str(e)[:80] + "]")

    def ask_yes_no(self, question):
        """Подтверждение голосом (или с клавиатуры в текстовом режиме)."""
        self.pending = {"question": question, "since": time.time()}   # Action Center показывает, что ждёт ответа
        self.say(question + " Скажите «да, делай» или «нет».")
        ans = ""
        if self.enabled:
            # ждём до 16 секунд: голосом или ответом в строке ввода окна
            drain(heard_q)
            self.awaiting = True
            deadline = time.time() + 16
            try:
                while not ans and time.time() < deadline and not interrupt.is_set():
                    try:
                        ans = commands.get_nowait().lower()
                    except queue.Empty:
                        try:
                            ans = heard_q.get(timeout=0.5).lower()
                        except queue.Empty:
                            pass
            finally:
                self.awaiting = False
            print("Вы (подтверждение):", ans or "— не услышала ответа")
        else:
            ans = input("(да/нет) > ").lower()
        self.pending = None
        said = set(words(ans))
        return bool(said & YES_WORDS) and not (said & NO_WORDS)


def spoken(text):
    """Текст для озвучки: без Markdown (**жирный**, # заголовки, `код`, - списки, [ссылка](адрес)) — голос не должен читать значки."""
    t = re.sub(r"\[([^\]]+)\]\((?:https?://)?[^)]*\)", r"\1", str(text))
    t = re.sub(r"```.*?```", " ", t, flags=re.S)
    t = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", t)
    t = re.sub(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+", "", t)
    t = re.sub(r"[*_`~]{1,3}([^*_`~\n]+)[*_`~]{1,3}", r"\1", t)
    t = re.sub(r"[*`#]+", "", t)
    return re.sub(r"[ \t]+", " ", re.sub(r"\n{3,}", "\n\n", t)).strip()


def pieces(text, size=300, first=140):
    """Текст — частями по предложениям, не длиннее size; первая часть короче (first) — чтобы Светлана начала говорить
    быстрее, а остальное озвучивалось, пока она говорит."""
    out, cur = [], ""
    for s in re.split(r"(?<=[.!?…])\s+|\n+", str(text).strip()):
        s = s.strip()
        while len(s) > size:   # очень длинное предложение — режем по запятой или пробелу
            cut = max(s.rfind(", ", 0, size), s.rfind(" ", 0, size))
            cut = cut + 1 if cut > size // 2 else size
            if cur:
                out.append(cur)
                cur = ""
            out.append(s[:cut].strip())
            s = s[cut:].strip()
        if not s:
            continue
        if cur and len(cur) + 1 + len(s) > (size if out else first):
            out.append(cur)
            cur = s
        else:
            cur = (cur + " " + s).strip()
    if cur:
        out.append(cur)
    return out


def cache_voice():
    """Чей голос в готовых фразах: сменили голос (CHLOE_VOICE, CHLOE_TTS) — фразы запишутся заново."""
    return "{}:{}:{}".format(TTS, VOICES[0], persona.signature())


def warm_phrases():
    """При запуске, в фоне: частые короткие фразы — заранее, чтобы первое «Да?» прозвучало сразу."""
    try:
        n = phrase_cache.warm(cache_voice(), lambda t: voice_mp3(t, timeout=20))
        if n:
            print("[голос: заготовлено фраз — {}]".format(n))
    except Exception as e:
        print("[голос: заготовки — {}]".format(str(e)[:80]))


def voice_mp3(text, timeout=60):
    """mp3 голосом Светланы (edge-tts) — для колонок компьютера и для телефона. None — Светлана недоступна.
    Медленный сервер — не повод менять голос: ждём до timeout секунд и пробуем ещё раз.
    Запасной голос — только когда до Microsoft не достучаться (нет интернета).
    При CHLOE_TTS=qwen — сначала голос Qwen, чтобы на телефоне звучал тот же голос, что и на компьютере."""
    if TTS == "qwen" and qwen_audio.available():
        try:
            return qwen_audio.tts_mp3(text, timeout=timeout)
        except Exception as e:
            print("[голос Qwen: " + str(e)[:80] + " — Светлана]")
    try:
        import edge_tts
    except ImportError as e:
        print("[edge-tts: " + str(e)[:80] + "]")
        return None

    async def go():
        buf = bytearray()
        async for chunk in edge_tts.Communicate(text, VOICES[0], **persona.edge_args(text)).stream():
            if chunk["type"] == "audio":
                buf += chunk["data"]
        return bytes(buf)

    problem = None
    for _ in range(5):   # сервер иногда отвечает без звука (NoAudioReceived) — следующий запрос обычно проходит
        started = time.time()
        try:
            data = asyncio.run(asyncio.wait_for(go(), timeout))
            if data:
                if time.time() - started > 8:
                    print("[сервер голоса медленный: {:.0f} с на {} символов]".format(time.time() - started, len(text)))
                return data
        except Exception as e:
            problem = e
            if time.time() - started < 3:   # отказ сразу — нет связи; подождём секунду и ещё раз
                time.sleep(1)
    print("[голос {} недоступен ({}) — говорю запасным]".format(VOICES[0], type(problem).__name__ if problem else "пусто"))
    return None

QWEN_ASR_WAIT = float(os.environ.get("CHLOE_QWEN_ASR_WAIT", "4.5"))   # сек: дольше — берём ответ Google

voice = Voice(enabled=True)


LONG_WORDS = 8          # после стольких слов речь считается длинной: ждём паузу дольше — человек может задуматься
LONG_PAUSE_EXTRA = 0.8  # секунды к PAUSE для длинной речи; короткие команды по-прежнему отвечают быстро
NO_NEW_WORDS = 8.0      # секунды: громко, но новых слов нет (играет музыка, телевизор) — человек уже договорил


def finish_speech(text):
    """Ждёт, пока человек договорит: части, сказанные с паузами, склеиваются в одну просьбу.
    Конец — когда тишина длится дольше PAUSE (у длинной речи — чуть дольше) и всё записанное уже распознано."""
    deadline = time.time() + max(PHRASE_LIMIT, CONTINUE_MAX)
    last_words = time.time()
    while time.time() < deadline:
        try:
            text += " " + heard_q.get(timeout=0.2)
            last_words = time.time()
            continue
        except queue.Empty:
            pass
        if time.time() - last_words > NO_NEW_WORDS and not voice.recognizing:
            break   # в микрофоне громко, но слов не прибавляется — это музыка, а не речь
        pause = PAUSE + (LONG_PAUSE_EXTRA if len(words(text)) >= LONG_WORDS else 0)
        still_talking = time.time() - voice.last_loud < pause
        if not still_talking and audio_q.empty() and not voice.recognizing:
            break
    return text


def recorder():
    """Поток записи: держит микрофон открытым и складывает фразы в очередь."""
    while True:
        try:
            voice.record()
        except Exception as e:
            print("[микрофон: " + str(e)[:80] + "]")
            time.sleep(2)


CONTINUE_MAX = float(os.environ.get("CHLOE_CONTINUE", "60"))   # секунды: самая длинная просьба после «Хлоя» (с паузами)
SHORT_PHRASE = 2.5   # секунды: короткую фразу, сказанную пока Chloe работает, проверяем в Google — вдруг это «стоп»


def route_phrase(audio, started):
    """Решает на компьютере, что делать с фразой, ещё до интернета.
    "cloud" — распознать в Google; "stop" — пользователь сказал «стоп»; "skip" — сказано не Хлое, никуда не уходит."""
    overlapped = bool(voice.saying) or started < voice.spoke_until   # могла звучать сама Chloe
    if not config.WAKE_OFFLINE:
        return "cloud"
    if voice.awaiting and not overlapped:
        return "cloud"                                   # ответ «да/нет» на её вопрос
    working = busy.is_set() or overlapped
    if not working and time.time() < voice.enroll_until:
        threading.Thread(target=learn_if_speech, args=(audio,), daemon=True).start()
        return "skip"                                    # «запомни мой голос»: сейчас только слушает и запоминает
    if not working and voiceprint.ready():               # голос владельца — первым: и в окне, и в продолжении
        mine, sc = voiceprint.is_owner(audio)
        if sc is not None:
            print("[голос: {:.2f} — {}]".format(sc, "хозяин" if mine else "не хозяин"))
        if mine:
            voice.reason = "owner"
            voice.owner_at = time.time()                 # фраза из кусков: хватит одного узнанного куска
            # узнанное в отпечаток НЕ добавляем: 16.11.2026 так в него попал шум комнаты, и шум стал «хозяином»
            return "cloud"                               # голос владельца — ей, без «Хлоя»
    if not working and time.time() < state["listen_until"] and addressee.window_open_for(voice.last_said):
        voice.reason = "window"
        return "cloud"                                   # окно после её вопроса: ответ без «Хлоя»
    if not working and started < voice.open_until:
        voice.reason = "continue"
        return "cloud"                                   # продолжение начатой просьбы
    local = ears.hear(audio)
    if local is None:
        return "cloud"                                   # офлайн-слуха нет — как раньше
    if working:
        own = set(words(voice.saying))
        if is_stop(local) and not (set(words(local)) & set(STOP_WORDS) & own):
            return "stop"
        seconds = len(audio.frame_data) / float(audio.sample_rate * audio.sample_width)
        return "cloud" if seconds <= SHORT_PHRASE else "skip"
    if has_wake(local):
        voice.reason = "wake"
        if voiceprint.available() and len(words(local)) >= 2:   # «Хлоя …» — голос владельца: пополнить отпечаток
            threading.Thread(target=voiceprint.learn, args=(audio,), daemon=True).start()
        return "cloud"
    if local:   # шум без слов не печатаем — его слишком много
        print("[не Хлое — не отправлено: {}]".format(local[:60]))
        overheard(local)
    return "skip"


def learn_if_speech(audio):
    """В отпечаток — только речь: офлайн-слух расслышал хотя бы два слова (шум, вентилятор, эхо — нет)."""
    local = ears.hear(audio)
    if local and len(words(local)) >= 2:
        voiceprint.learn(audio)


def overheard(text):
    """Речь в комнате, сказанная не Хлое, — в журнал (только на этом компьютере, в Google не уходит).
    Одиночные слова — обычно шум или обрывки, их не храним."""
    if config.OVERHEAR and len(words(text)) >= 2:
        journal.add("overheard", "Слух", text)


def open_continuation(now=None):
    """Фраза ушла на распознавание: следующая часть той же просьбы тоже уйдёт, но не дольше CONTINUE_MAX от её начала —
    иначе непрерывная речь (телевизор, видео) держала бы окно открытым бесконечно."""
    now = now or time.time()
    if voice.reason in ("wake", "window", "owner"):
        voice.open_origin = now
    voice.open_until = min(now + PAUSE + LONG_PAUSE_EXTRA + 1.5, voice.open_origin + CONTINUE_MAX)
    voice.reason = ""


def interrupt_now(text):
    print("Вы (перебили):", text)
    interrupt.set()
    voice.stop_audio()


def listener():
    """Поток слуха: распознаёт записанные фразы. Работает всегда, даже пока Chloe думает и говорит, — чтобы её можно было перебить."""
    while True:
        audio, started = audio_q.get()
        voice.recognizing = True
        try:
            way = route_phrase(audio, started)
            if way == "stop":
                interrupt_now("стоп (узнала офлайн)")
                continue
            if way == "skip":
                if not busy.is_set() and time.time() > state["listen_until"]:
                    brain.state("idle")
                continue
            owner = voice.reason == "owner"
            open_continuation()
            if not busy.is_set() or voice.awaiting:
                brain.voice(0.7, "user")
                brain.state("listening")
            text = voice.recognize(audio)
        finally:
            voice.recognizing = False
            brain.voice(0, "user")
        if not text:
            if not busy.is_set() and not voice.awaiting and heard_q.empty():
                brain.state("idle")      # шум без слов: «Слушает» не должно висеть (мозг рисовал бы 60 к/с без конца)
            continue
        overlapped = bool(voice.saying) or started < voice.spoke_until
        if voice.awaiting and not overlapped:
            heard_q.put(Heard(text, started))
        elif busy.is_set() or overlapped:
            own = set(words(voice.saying))
            if is_stop(text) and not (set(words(text)) & set(STOP_WORDS) & own):
                interrupt_now(text)
        else:
            heard_q.put(Heard(text, started, owner))


# что спрашивать всегда, даже когда владелец сказал «не переспрашивай»: удаление и ослабление защиты
# и то, где теряются данные или работа: выключение, перезагрузка, «закрыть все окна», «забыть» из памяти
ALWAYS_ASK = re.compile(r"удал|стере|стира|сотр|очист|корзин|снест|снес|уничтож|форматир|delete|remove|\brm\b|"
                        r"ослаб|vault|хранилищ|защит|пароль|выключ|перезагруз|закрыть все|забыть", re.IGNORECASE)


def must_ask(question, force=False):
    if force:
        return True                 # владелец сам поставил «спрашивать» в карте прав — это его настройка безопасности
    if config.CONFIRM == "off":
        return False
    if config.CONFIRM == "delete":
        return bool(ALWAYS_ASK.search(question or ""))
    return True


def confirm(question, force=False):
    if not must_ask(question, force):
        journal.add("confirm", "Подтверждение", question + " — без вопроса: владелец попросил, значит, делаю (CHLOE_CONFIRM={})"
                    .format(config.CONFIRM))
        return True
    yes = voice.ask_yes_no(question)
    state["declined"] = state["declined"] or not yes
    journal.add("confirm", "Подтверждение", question + (" — да" if yes else " — нет"), {"question": question, "yes": yes}, ok=yes)
    return yes
