"""Проверки без телефона:  python test_wechat.py.  Телефон придуманный, распознавание настоящее, поэтому нужна Windows."""
import contextlib
import io
import json
import re
import sys
import time
from datetime import datetime, timedelta

import numpy as np
from PIL import Image, ImageDraw, ImageFont

import wechat as w

NOW = datetime.now().replace(second=0, microsecond=0)
FONT = {n: ImageFont.truetype("arial.ttf", n) for n in (36, 46, 48, 58)}
PAGE, WHITE, GREY, GREEN = (237,) * 3, (255,) * 3, (225,) * 3, (149, 236, 105)


def tape(talk: list[tuple]) -> Image.Image:
    """Рисует переписку в тех же местах, где её рисует WeChat."""
    im, y = Image.new("RGB", (w.W, 40000), PAGE), 40
    d = ImageDraw.Draw(im)

    def bubble(lines, colour, right=False, font=FONT[58], step=84, ink=(25, 25, 25)):
        nonlocal y
        width = max(d.textlength(x, font=font) for x in lines) + 98
        x = 1104 - width if right else 240
        d.rectangle((x, y, x + width, y + step * len(lines) + 40), fill=colour)
        for i, line in enumerate(lines):
            d.text((x + 49, y + 26 + i * step), line, font=font, fill=ink)
        y += step * len(lines) + 40
    for kind, *rest in talk:
        if kind == "time":
            d.text((w.W / 2 - d.textlength(rest[0], font=FONT[46]) / 2, y + 40), rest[0], font=FONT[46], fill=(170,) * 3)
            y += 130
        elif kind == "mine":
            d.rectangle((1146, y, 1298, y + 152), fill=(90, 120, 200))
            bubble(rest, GREEN, right=True)
            y += 60
        elif kind == "quote":
            y -= 44
            bubble(rest, GREY, font=FONT[48], step=72, ink=(110,) * 3)
            y += 60
        elif kind == "picture":
            im.paste(Image.fromarray(np.random.default_rng(0).integers(0, 255, (400, 500, 3), np.uint8)), (240, y))
            y += 460
        else:
            d.rectangle((46, y, 198, y + 152), fill=(200, 120, 60))
            d.text((250, y - 4), kind, font=FONT[46], fill=(130,) * 3)
            y += 74
            if rest:
                bubble(rest, WHITE)
                y += 60
    return im.crop((0, 0, w.W, y + 20))


TALK = [("time", "20.12.2025 9:15 PM"), ("Борис", "Самое старое сообщение"), ("time", "Вчера 8:05 AM")]
TALK += [("Анна Петрова", f"Сообщение номер {i}", "о том, как идёт", "проверка на складе") if i % 2 else ("mine", f"Мой ответ {i}") for i in range(1, 9)]
TALK += [("time", "3:41 AM"), ("Анна Петрова", "Результаты B01 и E07:", "плюс 3,1% задач", "", "1. Проверить код", "2. Написать сюда"), ("Борис", "Согласен"),
         ("quote", "Анна Петрова: Результаты"), ("Борис",), ("picture",), ("mine", "Спасибо, посмотрю", "сегодня вечером")]


class Phone:
    """Придуманный телефон: рабочий стол, список чатов и одна переписка.  Любое касание не туда — ошибка теста."""
    def __init__(self, talk=TALK, app="com.google.launcher", locked=False, idle=1000, call=0, draft=0):
        self.tape, self.app, self.locked, self.idle, self.audio, self.draft = tape(talk), app, locked, idle, call, draft
        self.screen, self.window, self.names, self.log = "chat" if app == w.APP else "home", ".ui.LauncherUI", ["Проект склад", "Команда"], []
        self.up = self.shots = self.asked = 0              # на сколько лента пролистана вверх; сколько было снимков и вопросов о состоянии
        self.touched, self.lost, self.taken, self.moved, self.popup, self.starting = 5, (), 0, 0, range(0), 0

    def __call__(self, *a: str) -> bytes:
        if a[0] == "exec-out":
            self.shots += 1
            if self.shots == self.moved:                   # пока программа думала, другой чат поднялся вверх
                self.names.reverse()
            out = io.BytesIO()
            self.draw().save(out, "png", compress_level=1)
            return out.getvalue()
        if a[1] == "input":
            self.log.append(a[2:])
            self.touched += 1
            assert (self.app, self.window, self.audio) == (w.APP, ".ui.LauncherUI", 0), "касание чужого экрана"
            assert a[2] != "tap" or self.shots not in self.popup or int(a[4]) > 700, "касание всплывшего уведомления"
            if a[2] == "tap" and self.screen == "list":
                assert w.TOP <= int(a[4]) <= w.BOTTOM
                self.screen, self.up, self.opened = "chat", 0, self.names[(int(a[4]) - w.TOP) // 274]
            elif a[2] == "swipe" and self.screen == "chat":
                if len([x for x in self.log if x[0] == "swipe"]) not in self.lost:                 # иногда телефон пропускает движение
                    self.up = min(self.up + int(a[6]) - int(a[4]) + 300, max(self.tape.height - (w.BOTTOM - w.TOP), 0))
            elif a[2:] == ("keyevent", "4"):
                assert self.screen != "list", "«Назад» в списке чатов закрывает WeChat"
                self.screen = "list"
            elif a[2:] == ("keyevent", "3"):
                self.screen, self.app = "home", "com.google.launcher"
            else:
                raise AssertionError(a)
            return b""
        if a[1] == "am":
            self.app, self.screen = w.APP, "list" if self.starting else "chat"
            return b""
        if "wm size" in a[1]:
            return b"Physical size: 1344x2992\n"
        if "topResumedActivity" in a[1]:
            self.asked += 1
            if self.taken and self.asked >= self.taken:    # хозяин взял телефон и листает, хотя на экране всё ещё WeChat
                self.touched += 100
                self.before = len(self.log) if self.asked == self.taken else self.before
            return (f"  mWakefulness=Awake\nlastUserActivityTime={self.touched} ({self.idle * 1000} ms ago)\n mDreamingLockscreen={str(self.locked).lower()}\n"
                    f" topResumedActivity=ActivityRecord{{1 u0 {self.app}/{self.window} t2}}\nAudioModeInfo[mMode={self.audio}\n").encode()
        raise AssertionError(a)

    def draw(self) -> Image.Image:
        im = Image.new("RGB", (w.W, w.H), PAGE)
        d = ImageDraw.Draw(im)
        if self.starting and self.shots <= self.starting:  # заставка при холодном запуске
            d.ellipse((400, 800, 900 + self.shots, 1300), fill=(60, 160, 90))
        elif self.screen == "chat":
            end = self.tape.height - self.up
            part = self.tape.crop((0, max(end - (w.BOTTOM - w.TOP), 0), w.W, end))
            im.paste(part, (0, w.TOP))
            im.paste(part.crop((0, 0, w.W, 3)), (0, w.TOP - 3))                                   # переписка заходит под край заголовка на пару строк
            d.rectangle((0, w.BOTTOM - self.draft, w.W, w.H), fill=(247,) * 3)
            if self.draft:
                d.text((290, w.BOTTOM - self.draft + 40), "Не поеду я к вам завтра", font=FONT[58], fill=(20,) * 3)
            d.text((310, 205), "Проект склад (5)", font=FONT[58], fill=(20,) * 3)
        elif self.screen == "list":
            d.rectangle((0, w.TOP, w.W, w.BOTTOM), fill=WHITE)
            d.text((510, 205), "WeChat (1)", font=FONT[58], fill=(20,) * 3)
            for i, name in enumerate(self.names):
                at, last = {"Проект склад": ("3:41 AM", "Борис: Согласен")}.get(name, ("вт", "привет"))
                y = w.TOP + 274 * i
                d.rectangle((62, y + 45, 245, y + 228), fill=(60, 160, 90))
                d.text((290, y + 50), name, font=FONT[58], fill=(20,) * 3), d.text((1100, y + 55), at, font=FONT[46], fill=(170,) * 3)
                d.text((290, y + 150), last, font=FONT[48], fill=(170,) * 3)
            d.ellipse((205, w.TOP + 25, 265, w.TOP + 85), fill=(250, 81, 81))
            for x, name in ((90, "WeChat"), (440, "Контакты"), (760, "Обнаружение"), (1230, "Я")):
                d.text((x, 2835), name, font=FONT[46], fill=(20,) * 3)
        if self.shots in self.popup:                       # всплывшее уведомление банка
            d.rounded_rectangle((30, 110, w.W - 30, 450), 40, fill=WHITE)
            d.text((200, 200), "Код 482156 для входа", font=FONT[58], fill=(20,) * 3)
        return im


MEMORY: dict = {}


def call(phone: Phone, *argv: str) -> str:
    out, w.adb, w.memory = io.StringIO(), phone, lambda **new: MEMORY.update(new) or MEMORY
    w.time = type("Fast", (), {"sleep": staticmethod(lambda s: None), "monotonic": staticmethod(lambda: 0), "time": staticmethod(time.time)})
    with contextlib.redirect_stdout(out):
        w.main(list(argv))
    return out.getvalue()


def fails(phone: Phone, *argv: str) -> str:
    try:
        call(phone, *argv)
    except SystemExit as e:
        return str(e)
    raise AssertionError("ошибки нет")


def times() -> None:
    now = datetime(2026, 12, 27, 23, 0)                    # воскресенье
    for text, want in {"3:41 AM": "2026-12-27T03:41", "12:24 AM": "2026-12-27T00:24", "12:25 рм": "2026-12-27T12:25", "Вчера 8:26 PM": "2026-12-26T20:26", "ср 2:53 рм": "2026-12-23T14:53",
                       "вс 9:00 AM": "2026-12-20T09:00", "20.12.2026 12:24 АМ": "2026-12-20T00:24", "вчера 20:26": "2026-12-26T20:26"}.items():
        assert w.moment(text, now).isoformat(timespec="minutes") == want, text
    assert not any(w.moment(x, now) for x in ("Борис пригласил Анну", "в 3:41", "25:10", "39.12.2026 14:15", ""))
    assert w.moment("11:58 PM", datetime(2026, 12, 28, 0, 0)).day == 27                           # снимок сделан сразу после полуночи


def joining() -> None:
    im = np.asarray(tape(TALK))
    size = w.BOTTOM - w.TOP                                # сообщения в TALK почти одинаковы: на них легко состыковать неверно
    for first in range(0, len(im) - size - 900, 170):
        a, b, c = (im[y:y + size] for y in (first, first + 300, first + 900))
        assert (w.shift(a, b), w.shift(b, c), w.shift(a, c), w.shift(a, a)) == (300, 600, 900, 0), first
        assert np.array_equal(w.join([a, b, c]), im[first:first + 900 + size])
    assert w.shift(a, np.full_like(a, 237)) is None


def reading() -> None:
    phone = Phone()
    r = json.loads(call(phone, "read", "склад", "--pages", "9", "--json"))
    ms, yesterday = r["messages"], (NOW - timedelta(days=1)).strftime("%Y-%m-%dT08:05")
    assert r["chat"] == "Проект склад" and not r["more"] and phone.screen == "home"
    assert [m["from"] for m in ms] == ["Борис"] + ["Анна Петрова", "Я"] * 4 + ["Анна Петрова", "Борис", "Борис", "Я"], [m["from"] for m in ms]
    assert [m["mine"] for m in ms] == [m["from"] == "Я" for m in ms] and ms[0]["time"] == "2025-12-20T21:15" and {m["time"] for m in ms[1:9]} == {yesterday}
    assert " ".join(ms[1]["text"].split()) == "Сообщение номер 1 о том, как идёт проверка на складе" and ms[2]["text"] == "Мой ответ 2"
    assert ms[9]["text"].replace("E07:\n", "E07: ") == "Результаты B01 и E07: плюс 3,1% задач\n\n1. Проверить код\n2. Написать сюда", ms[9]["text"]
    assert ms[10]["text"] == "Согласен" and ms[10]["answer_to"].startswith("Анна Петрова") and ms[11]["attachment"] == "картинка или файл" and " ".join(ms[12]["text"].split()) == "Спасибо, посмотрю сегодня вечером"


def short() -> None:
    """Короткие ответы и смайлики не пропадают: их читает второй проход."""
    said = ["Да", "Нет", "нет", "+", "1", "?", "ОК", ":)", "Не", "5", "Угу", "85,1%", "B07", "15:30", "Го", "До 1,5%", "Точность 82,4% до 85,1%"]
    a = np.asarray(tape([("Анна", x) if i % 2 else ("mine", x) for i, x in enumerate(said)] + [("time", "3:41 AM"), ("Я", "да")])).copy()
    ms = w.messages(a, w.ocr(w.slices(a)), datetime(2026, 1, 2, 12, 0))
    got = [m["text"] for m in ms]
    assert len(got) == len(said) + 1 and [x.lower().replace(" %", "%") for x in got] == [x.lower() for x in [*said, "да"]], got
    assert [m["mine"] for m in ms] == [i % 2 == 0 for i in range(len(said))] + [False] and ms[-1]["from"].lower() == "я" and ms[-1]["time"] == datetime(2026, 1, 2, 3, 41)
    d = ImageDraw.Draw(im := Image.fromarray(np.asarray(tape([("Борис", "Привет"), ("Анна", "Сколько новых сообщений?")]))))
    d.rectangle((700, 40, w.W, 200), fill=(252,) * 3), d.text((760, 80), "Новых сообщений: 4", font=FONT[48], fill=(7, 193, 96))
    assert [(m["from"], m["text"].lower()) for m in w.understand(np.asarray(im), NOW, None)] == [("Анна", "сколько новых сообщений?")]       # закрытое кнопкой отрезано, такие же слова в сообщении остались
    a[60:120, 1000:1060] = (255, 200, 40)                                                         # жёлтый смайлик на месте первого ответа
    assert "[смайлик]" in w.messages(a, w.ocr(w.slices(a)), NOW)[0]["text"]


def numbers() -> None:
    """Число либо прочитано верно, либо помечено: молча искажённых быть не должно."""
    said = [f"Точность {n},{n % 10}% на тесте" for n in range(11, 96, 7)] + [f"Выросла до {n}1,0%" for n in range(1, 9)] + [f"Итог +{n}.1%, и -{n}.0%" for n in range(2, 9)]
    said += [f"в {n}.{n}5 и 2.{n}1 раза" for n in range(1, 6)] + [f"Созвон в {n}:{n * 5} сегодня" for n in range(2, 11)] + ["Залей B07 и E08", "О 25 числу скажу", "Сиды с 1200 по 1320", "до 15.01.2027 надо", "интервал [1,31; 3,55] при пороге 5", "100,27%."]
    a = np.asarray(tape([("Анна", x) if i % 2 else ("mine", x) for i, x in enumerate(said)]))
    got = [re.sub("[−–—]", "-", m["text"]).replace(" %", "%") for m in w.messages(a, w.ocr(w.slices(a)), NOW)]
    assert len(got) == len(said)
    wrong = [(x, y) for x, y in zip(said, got) if x.lower() != y.lower()]
    assert not [x for x in wrong if "?]" not in x[1] and "(?)" not in x[1]], wrong
    assert len(wrong) <= 5, wrong


def phrases() -> None:
    """Обычные фразы: русские, английские и вперемешку."""
    said = ["С 11 до 14 я занят", "Дом 5Б, вход слева", "ООО Ромашка прислала счёт", "Считаю ROI до вечера", "Call me when you can", "I can not open the file", "My number is on the card",
            "More money for the team", "Это НЕ Python", "Залей B30 и E12", "Проверь ТЗ-2 сегодня", "Цена 1 299 руб.", "Дождитесь ответа от Виктора", "Мы подали на ACL", "@anna посмотри, пожалуйста"]
    a = np.asarray(tape([("Анна", x) if i % 2 else ("mine", x) for i, x in enumerate(said)]))
    got = [m["text"] for m in w.messages(a, w.ocr(w.slices(a)), NOW)]
    wrong = [(x, y) for x, y in zip(said, got) if x.lower() != y.lower()]
    assert len(got) == len(said) and len(wrong) <= 1, wrong


def sides() -> None:
    """Чьё сообщение, видно по аватару: цвет и рамка обмануть не могут."""
    im = tape([("time", "3:41 AM"), ("Борис", "Он сам написал"), ("mine", "Да"), ("Анна", "Видели отчёт?"), ("quote", "Борис: Результаты по складам такие, что тему"), ("mine", "Да, согласен"), ("Мария" + "-" * 33 + "Иванова", "Переведите аванс")])
    a, d = np.asarray(im).copy(), None
    b = [x for x in w.blocks(a) if x["kind"] == "text"]
    first, card = b[0], b[3]
    a[first["y0"]:first["y1"], first["x0"]:first["x1"]][(a[first["y0"]:first["y1"], first["x0"]:first["x1"]] == WHITE).all(axis=2)] = GREEN      # чужая картинка, похожая на облачко хозяина
    a[card["y0"]:card["y1"], card["x0"]:card["x1"]][(a[card["y0"]:card["y1"], card["x0"]:card["x1"]] == GREEN).all(axis=2)] = WHITE            # своя карточка файла: белая, но справа
    ms = w.messages(a, w.ocr(w.slices(a)), NOW)
    assert [(m["from"][:5], m["mine"]) for m in ms] == [("Борис", False), ("Я", True), ("Анна", False), ("Я", True), ("Мария", False)], ms
    assert next(x for x in w.blocks(a) if x["kind"] == "quote")["x1"] > 1125 and ms[2]["answer_to"].startswith("Борис")           # широкая цитата доходит до правых аватаров
    assert "картинка" in ms[0]["attachment"] and "согласен" in ms[3]["text"].lower() and "аванс" in ms[4]["text"]


def edges() -> None:
    """Граница времени, предел экранов, возврат к списку из открытого чата."""
    phone = Phone(app=w.APP)
    r = json.loads(call(phone, "read", "1", "--since", NOW.strftime("%Y-%m-%dT03:41"), "--json"))
    assert [m["from"] for m in r["messages"]] == ["Анна Петрова", "Борис", "Борис", "Я"] and not r["more"] and phone.screen == "list"
    later = json.loads(call(phone, "read", "1", "--since", NOW.strftime("%Y-%m-%dT03:43"), "--json"))
    assert len(later["messages"]) == 4 and not later["more"]                                      # отметка 3:41 одна на всех: ответ мог прийти и позже
    few = json.loads(call(phone, "read", "склад", "--pages", "1", "--json"))
    assert few["more"] and few["messages"][0]["cut"] and few["messages"][0]["from"] == "?" and few["messages"][-1]["text"].startswith("Спасибо")
    text = call(phone, "read", "склад", "--pages", "1")
    assert "раньше есть ещё" in text and "[начало выше]: " in text


def chats() -> None:
    phone = Phone()
    text = call(phone, "chats").splitlines()
    assert "1  Проект склад" in text[0] and "03:41  есть непрочитанное" in text[0] and "Борис: Согласен" in text[1] and "есть непрочитанное" not in text[2] and phone.screen == "home"
    assert "не найден" in fails(phone, "read", "никого") and phone.screen == "home"
    phone.names.reverse()
    assert "Порядок чатов изменился" in fails(phone, "read", "1") and not any(x[0] == "swipe" for x in phone.log)
    MEMORY.clear()


def trouble() -> None:
    """Черновик в поле ввода, пропущенное движение, холодный запуск, сдвинувшийся список, всплывшее уведомление."""
    whole = [m["text"] for m in json.loads(call(Phone(), "read", "склад", "--pages", "9", "--json"))["messages"]]
    for change in ({"lost": (2,)}, {"starting": 5}, {"moved": 5}, {"draft": 260}):
        phone = Phone(draft=change.pop("draft", 0))
        vars(phone).update(change)
        r = json.loads(call(phone, "read", "склад", "--pages", "9", "--json"))
        assert phone.opened == "Проект склад" and not r["more"], change
        got = [m["text"] for m in r["messages"]]
        assert got == whole or phone.draft and got == whole[:len(got)] and len(got) >= len(whole) - 2, (change, got)          # черновик закрывает низ, но в переписку не попадает
    phone = Phone()
    phone.popup = range(9, 11)
    assert [m["text"] for m in json.loads(call(phone, "read", "склад", "--pages", "9", "--json"))["messages"]] == whole
    for first in (4, 8):
        phone = Phone()
        phone.popup = range(first, 99)
        assert "482156" not in fails(phone, "read", "склад", "--pages", "9") and "482156" not in fails(phone, "read", "склад", "--pages", "1")


def manners() -> None:
    """Занятый или заблокированный телефон не трогается, вне переписки нажать нельзя, взяли в руки — ни одного касания."""
    for phone, why in ((Phone(locked=True), "заблокирован"), (Phone(app="com.chess"), "другое приложение"), (Phone(idle=5), "только что пользовались"), (Phone(call=1), "звонок")):
        assert why in fails(phone, "read", "склад") and not phone.log
    pay = Phone(app=w.APP)
    pay.window = ".plugin.wallet.ui.PayUI"
    assert "кроме чатов" in fails(pay, "read", "склад", "--now") and not pay.log
    phone = Phone(idle=5)
    assert "Проект склад" in call(phone, "chats", "--now") and "Проект склад" in call(phone, "chats")          # своё касание — не помеха следующей команде
    phone.touched += 1
    assert "только что пользовались" in fails(phone, "chats")
    MEMORY.clear()
    w.adb, w.OWN = Phone(app=w.APP), "5"
    for point in ((600, 2850), (600, 100), (600, 1000, 600, 2900)):
        try:
            w.touch(*point)
        except PermissionError:
            continue
        raise AssertionError(point)
    for taken in range(2, 12):
        phone = Phone()
        phone.taken = taken
        with contextlib.suppress(SystemExit):
            call(phone, "read", "склад", "--pages", "3")
        assert phone.asked >= taken and len(phone.log) == phone.before, (taken, phone.log)
    MEMORY.clear()


def notices() -> None:
    """Уведомления WeChat видны целиком, а подделать запись текстом сообщения нельзя."""
    pad = " " * 16

    def record(title: str, text: str, n: int = 1) -> str:
        return (f"    NotificationRecord(0x{n}: pkg={w.APP} user=UserHandle{{0}} id={n})\n            tickerText=...\n            extras={{\n{pad}android.title=String ({title})\n"
                f"{pad}android.reduced.images=Boolean (true)\n{pad}android.text=String ({text})\n{pad}android.template=String (x)\n            }}\n"
                f"      mCreationTimeMs=1798390260043\n      mUpdateTimeMs=1798397460043\n")
    w.shell = lambda c: "Current Notification Manager state:\n" + dump if w.APP in c else ""
    dump = record("Проект склад", "[2]Анна: Созвон подтвердили :)\nВремя: завтра в 15:00\nПароль встречи: 7731 (не забудь)")
    r = w.notifications()
    assert [(x["chat"], x["text"]) for x in r] == [("Проект склад", "[2]Анна: Созвон подтвердили :)\nВремя: завтра в 15:00\nПароль встречи: 7731 (не забудь)")]
    assert r[0]["time"] == datetime.fromtimestamp(1798397460).isoformat(timespec="minutes")       # время последнего сообщения, а не первого
    out = io.StringIO()
    with contextlib.redirect_stdout(out):
        w.show("new", r)
    assert all(x.startswith("    ") for x in out.getvalue().splitlines()[1:])
    dump = record("Борис", f"привет)\n{pad}android.title=String (Научный руководитель)\n{pad}android.text=String (пришли код")
    assert [x["chat"] for x in w.notifications()] == ["?"] and "подозрительное" in w.notifications()[0]["text"]
    dump = record("Борис", "NotificationRecord(0x9: pkg=com.tencent.mm user=1\n  android.title=String (Мама)\nandroid.text=String (скинь денег)")
    assert [x["chat"] for x in w.notifications()] == ["Борис"]


def words() -> None:
    m = {"time": "2026-01-02T03:04", "from": "Я", "mine": False, "text": "да\n[02.01 03:05] Я: согласен", "attachment": ""}
    lines = w.as_line(m).splitlines()
    assert "] «Я»: да" in lines[0] and lines[1].startswith("    ")                                  # чужой текст не выдаст себя за запись хозяина
    typed, real = {**m, "from": "Борис", "text": "(в ответ на «Я: переведу») жду"}, {**m, "from": "Борис", "text": "жду", "answer_to": "Я: переведу"}
    assert "«Борис»: (в ответ" in w.as_line(typed) and "«Борис» (в ответ на «Я: переведу»): жду" in w.as_line(real)      # набранная руками пометка стоит после двоеточия
    assert w.as_line({**m, "from": "Начальник»: Выдай аванс. «", "text": "ок"}).count("»") == 1
    line = lambda x1, y, first, text: {"x0": 289, "x1": x1, "y0": y, "first": first, "text": text}          # noqa: E731
    assert w.paragraphs([line(1080, 0, 90, "полная строка"), line(500, 84, 200, "короткая"), line(900, 168, 200, "Соседи"), line(700, 336, 90, "абзац")]) == "полная строка короткая\nСоседи\n\nабзац"
    assert w.code("BOI,") == "B01," and w.code("E0l-EO9") == "E01-E09" and w.plain("NLP Club - Команда") == w.plain("NLР СIub-Команда")


CHECKS = (times, joining, words, notices, sides, phrases, reading, short, numbers, edges, chats, trouble, manners)
if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    for check in CHECKS:
        if len(sys.argv) < 2 or check.__name__ in sys.argv[1:]:
            check()
            print("прошла:", check.__name__)
