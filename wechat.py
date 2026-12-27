"""wechat-reader: даёт ИИ читать WeChat с телефона хозяина.  Только чтение: текст в поля ввода он не вводит и ничего не отправляет.

    python wechat.py new                                        непрочитанное из уведомлений, экран телефона не трогает
    python wechat.py chats                                      список чатов
    python wechat.py read <часть названия или номер строки> [--since 2026-01-02T03:04] [--pages 3]

У WeChat нет API для личных чатов.  Поэтому программа открывает чат на телефоне, подключённом к компьютеру (adb), листает его, склеивает
снимки экрана и распознаёт текст средствами Windows.  Снимки никуда не отправляются и сразу стираются, --keep <папка> их оставляет.
Если телефоном пользуются, программа не мешает и выходит; --now — читать прямо сейчас.  Ключ --json печатает ответ для программы.
"""
from __future__ import annotations

import argparse
import glob
import io
import json
import math
import msvcrt
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zlib
from contextlib import contextmanager, suppress
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
from PIL import Image, ImageDraw, ImageFont

HERE, APP = Path(__file__).resolve().parent, "com.tencent.mm"
# adb другой версии перезапускает общую службу и обрывает scrcpy, поэтому сначала берётся тот, что лежит рядом со scrcpy
ADB = os.environ.get("ADB") or next(iter(glob.glob(os.path.expandvars(r"%LOCALAPPDATA%\Programs\scrcpy\*\adb.exe"))), None) or shutil.which("adb") or "adb"
W, H = 1344, 2992                                          # экран, на котором измерены числа ниже; другой экран пересчитывается к этому размеру
TOP, BOTTOM = 336, 2690                                    # переписка: ниже заголовка и выше поля ввода
LEFT, RIGHT = 215, 1130                                    # между столбцами аватаров
PILL, USUAL = 230, 1640                                    # высота места под кнопкой «Новых сообщений» и обычный сдвиг ленты за одно движение
IDLE = 60                                                  # столько секунд телефон должен лежать без касаний


class Problem(Exception):
    """Понятная причина, почему команда не выполнена."""


# ---- телефон ----

def adb(*args: str) -> bytes:
    try:
        r = subprocess.run([ADB, *args], capture_output=True, timeout=40)
    except FileNotFoundError:
        raise Problem("Не найден adb. Он лежит в папке scrcpy, путь можно задать переменной ADB") from None
    except subprocess.TimeoutExpired:
        raise Problem("Телефон не отвечает") from None
    if r.returncode:
        why = r.stderr.decode("utf8", "replace").strip()
        raise Problem("Телефон не подключён к компьютеру" if "no devices" in why or "not found" in why else "На телефоне нужно разрешить отладку по USB"
                      if "unauthorized" in why else f"adb: {why[-200:]}")
    return r.stdout


def shell(command: str) -> str:
    return adb("shell", command + "; true").decode("utf8", "replace")


def state() -> dict:
    """Состояние телефона.  Чего телефон не сообщил, считается помехой: лучше не прочитать, чем нажать не туда."""
    t = shell("dumpsys power 2>/dev/null | grep -E 'mWakefulness=|^ *lastUserActivityTime='; dumpsys window 2>/dev/null | grep -m1 mDreamingLockscreen; "
              "dumpsys activity activities 2>/dev/null | grep -m1 topResumedActivity; dumpsys audio 2>/dev/null | grep -m1 -oE 'AudioModeInfo.mMode=[0-9]+'")
    front, last = re.search(r"u\d+ ([\w.]+)/([\w.$]+)", t), re.search(r"lastUserActivityTime=(\d+) \((\d+) ms ago\)", t)
    return {"locked": "mWakefulness=Awake" not in t or "mDreamingLockscreen=false" not in t, "call": "mMode=0" not in t,
            "app": front[1] if front else "", "main": bool(front and front[1] == APP and front[2] == ".ui.LauncherUI"),              # и список чатов, и переписка
            "touched": last[1] if last else "", "idle": int(last[2]) / 1000 if last else 0}


def may_touch(s: dict, now: bool, own: str | None) -> None:
    """own — отметка касания, которое в прошлый раз сделала сама программа."""
    if s["locked"]:
        raise Problem("Телефон заблокирован: разблокируй его и повтори")
    if s["call"]:
        raise Problem("На телефоне идёт звонок")
    if s["app"] == APP and not s["main"]:
        raise Problem("В WeChat открыто что-то кроме чатов. Закрой это и повтори")
    if not now and s["app"] != APP and not re.search("launcher|home", s["app"], re.I):
        raise Problem("На телефоне открыто другое приложение, не мешаю. Повтори позже или с --now")
    if not now and s["idle"] < IDLE and s["touched"] != own:
        raise Problem("Телефоном только что пользовались, не мешаю. Повтори через минуту или с --now")


OWN = ""                                                   # отметка последнего своего касания: если телефон сообщает другую, его взял хозяин


def calm() -> bool:
    """На экране чаты WeChat, никто не звонит и не трогает телефон."""
    s = state()
    return s["main"] and not s["call"] and not s["locked"] and s["touched"] == OWN


def send(*args: str) -> None:
    """Единственное место, откуда телефон получает касания и кнопки."""
    global OWN
    if not calm():
        raise Problem("Телефон взяли в руки, или поверх чатов WeChat что-то появилось. Остановился, чтобы не мешать; повтори позже")
    adb("shell", "input", *args)
    time.sleep(0.4)                                        # телефон записывает касание не сразу
    OWN = state()["touched"]


def shot() -> Image.Image:
    try:
        im = Image.open(io.BytesIO(adb("exec-out", "screencap", "-p"))).convert("RGB")
    except OSError:
        raise Problem("Снимок экрана не получен, проверь кабель") from None
    return im if im.size == (W, H) else im.resize((W, H), Image.LANCZOS)


def size() -> tuple[int, int]:
    n = re.findall(r"(\d+)x(\d+)", shell("wm size"))[-1]   # последняя строка — действующий размер
    return int(n[0]), int(n[1])


def touch(*points: int, ms: int = 0) -> None:
    """Касание в точке или сдвиг пальца от точки к точке.  Поле ввода внизу недоступно."""
    if not all(TOP <= y <= BOTTOM for y in points[1::2]) and points != TAB:
        raise PermissionError("касание вне списка чатов и переписки")
    w, h = size()
    at = [str(round(v * (w / W if i % 2 == 0 else h / H))) for i, v in enumerate(points)]
    send(*(["swipe", *at, str(ms)] if ms else ["tap", *at]))


TAB = (168, 2800)                                          # вкладка «WeChat» внизу главного экрана


def memory(**new) -> dict:
    """Что программа помнит между запусками: своё последнее касание и вид списка чатов."""
    f = Path(tempfile.gettempdir()) / "wechat-reader.json"
    with suppress(OSError, ValueError):
        new = {**json.loads(f.read_text(encoding="utf8")), **new}
    f.write_text(json.dumps(new), encoding="utf8")
    return new


@contextmanager
def alone(wait: float = 120):
    """Две команды не листают телефон одновременно: вторая ждёт первую."""
    with open(Path(tempfile.gettempdir()) / "wechat-reader.lock", "a+b") as lock:
        def hold(mode: int) -> None:
            lock.seek(0)
            msvcrt.locking(lock.fileno(), mode, 1)
        end = time.monotonic() + wait
        while True:
            try:
                hold(msvcrt.LK_NBLCK)
                break
            except OSError:
                if time.monotonic() > end:
                    raise Problem("Другая команда ещё листает телефон. Повтори позже.") from None
                time.sleep(0.3)
        for d in Path(tempfile.gettempdir()).glob("wechat-reader-*"):                              # снимки, оставшиеся от прерванного запуска
            if time.time() - d.stat().st_mtime > 600:
                shutil.rmtree(d, ignore_errors=True)
        try:
            yield
        finally:
            hold(msvcrt.LK_UNLCK)


# ---- текст с картинок ----

def ocr(images: list[Image.Image]) -> list[dict]:
    """Слова со всех картинок, поставленных друг под другом."""
    with tempfile.TemporaryDirectory(prefix="wechat-reader-") as d:
        top, y = [], 0
        for i, im in enumerate(images):
            im.save(Path(d) / f"{i:03d}.png", compress_level=1)
            top.append(y)
            y += im.height
        r = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(HERE / "ocr.ps1"), d], capture_output=True, timeout=300)
    if r.returncode:
        raise Problem("Распознавание текста не сработало: " + r.stderr.decode("utf8", "replace").strip()[-300:])
    out = []
    for line in r.stdout.decode("utf8").splitlines():
        n, lang, angle, *box, word = line.split("\t", 7)
        (x0, y0, x1, y1), im, turn = map(int, box), images[int(n)], math.radians(float(angle))
        dx, dy = (x0 + x1 - im.width) / 2, (y0 + y1 - im.height) / 2                          # рамка возвращается на место поворотом вокруг середины картинки
        sx, sy = round(dx * math.cos(turn) - dy * math.sin(turn) - dx), round(dx * math.sin(turn) + dy * math.cos(turn) - dy) + top[int(n)]
        out.append({"lang": lang, "x0": x0 + sx, "x1": x1 + sx, "y0": y0 + sy, "y1": y1 + sy, "text": word})
    return out


def close(before: str, gap: int, after: str = "0") -> bool:
    """Стоят ли куски вплотную, то есть одно ли это слово.  Единица узкая, поэтому после неё в числе остаётся больше места."""
    return gap < 14 or gap < 22 and after[0] in "0123456789.,:%" and bool(re.fullmatch(r"[(\[+\-−–—~]*[A-ZА-Я]?[\d.,:]*[1lIЛ]", before))


def rows(words: list[dict]) -> list[list[dict]]:
    """Слова, собранные в строки сверху вниз.  Куски, стоящие вплотную, — одно слово."""
    lines: list[list[dict]] = []
    for w in sorted(words, key=lambda w: w["y0"] + w["y1"]):
        mid = (w["y0"] + w["y1"]) / 2
        if lines and abs(mid - sum(x["y0"] + x["y1"] for x in lines[-1]) / 2 / len(lines[-1])) < 26:
            lines[-1].append(w)
        else:
            lines.append([w])
    out = []
    for line in lines:
        out.append([])
        for w in sorted(line, key=lambda w: w["x0"]):
            last = out[-1][-1] if out[-1] else None
            if last and close(last["text"], w["x0"] - last["x1"], w["text"]):
                out[-1][-1] = {**last, "x1": w["x1"], "y0": min(last["y0"], w["y0"]), "y1": max(last["y1"], w["y1"]), "text": last["text"] + w["text"]}
            else:
                out[-1].append(w)
    return out


LATIN = str.maketrans("АВЕКМНОРСТУХЗ", "ABEKMHOPCTYX3")
GLUE = "\u2060"
UNITS = set("кВт мВт гВт кВтч мАч кГц мГц гГц кДж мДж кПа мПа рН дБ мкФ пФ".split())
PERCENT = re.compile(r"(?<=\d)(0/[0ОOоo]|/)(?=[).,;:!?]*$)")                                       # так оба распознавателя видят знак процента
NUMBER = re.compile(r"[(\[+\-−–—~]*\d[\d.,:]*(?:[-–/]\d[\d.,:]*)*%?[)\].,;:!?]*")
SMALL = re.compile(r"[авгежзиклмнопрстухцчшщъыьэюя]{1,4}[.,;:]*")                           # только низкие буквы: у них нет ничего выше строчной «а»


def code(x: str) -> str:
    """Номер опыта: «BOI» → «B01», «E0l-EO9» → «E01-E09»."""
    return re.sub(r"\b([A-Z])([\dOIl]+)\b", lambda m: m[1] + re.sub("[Il]", "1", m[2].replace("O", "0")), x)


def common(colours: np.ndarray) -> tuple[np.ndarray, float]:
    """Самый частый цвет и его доля."""
    packed = colours.reshape(-1, 3).astype(int) @ (65536, 256, 1)
    values, n = np.unique(packed, return_counts=True)
    v = int(values[n.argmax()])
    return np.array((v >> 16, v >> 8 & 255, v & 255)), n.max() / len(packed)


def ink(tape: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> np.ndarray:
    """Где в прямоугольнике есть буквы: точки, заметно отличные от фона."""
    box = tape[max(y0, 0):y1, max(x0, 0):x1].astype(int)
    return np.abs(box - common(box[::2, ::3])[0]).max(axis=2) > 50 if box.size else np.zeros((1, 1), bool)


def unread(tape: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> bool:
    """Есть ли в промежутке что-то нераспознанное: слово или смайлик."""
    return x1 - x0 > 10 and int(ink(tape, y0, y1 + 4, x0, x1).any(axis=0).sum()) > 5


def spot(tape: np.ndarray, spots: list | None, y0: int, y1: int, x0: int, x1: int, guess: tuple = ()) -> str:
    """Метка на месте нераспознанного куска.  Сам кусок запоминается для второго прохода; guess — что прочли в нём с первого раза."""
    if spots is None:
        return f"{guess[0]}(?)" if guess else "[?]"
    x0 = max(x0, 0)
    cols = np.flatnonzero(ink(tape, y0, y1 + 4, x0, x1).any(axis=0))
    left, right = (int(cols[0]), int(cols[-1])) if len(cols) else (0, x1 - x0 - 1)
    spots.append((max(y0 - 12, 0), y1 + 12, max(x0 + left - 6, 0), x0 + right + 7, guess))
    return chr(0xE000 + len(spots) - 1)


def signs(tape: np.ndarray, y0: int, y1: int, x0: int, x1: int) -> list[int]:
    """Ширина каждого знака числа на картинке."""
    box = tape[max(y0 - 6, 0):y1 + 6, max(x0 - 2, 0):x1 + 2].astype(int)
    far = np.abs(box - common(box)[0]).max(axis=2)
    cols = np.flatnonzero((far > 0.4 * far.max()).any(axis=0))
    return [len(g) for g in np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)]


def counted(tape: np.ndarray, spots: list | None, y0: int, y1: int, x0: int, x1: int, word: str) -> str:
    """Сверяет число с картинкой по количеству знаков: «33,0%» оба распознавателя могут прочитать как «33,096»."""
    wide = signs(tape, y0, y1, x0, x1)
    m = re.fullmatch(r"(.*)\d\d([).,;:!?]*)", word)
    if len(wide) == len(word):
        return word
    if m and len(wide) == len(word) - 1 and wide[-1 - len(m[2])] > 1.25 * np.median(wide):
        return f"{m[1]}%{m[2]}"
    return spot(tape, spots, y0, y1, x0 - 4, x1 + 4, (word,))


def tops(tape: np.ndarray, ws: list[dict]) -> list[int]:
    """Верхний край букв каждого слова, по самим точкам картинки: рамка распознавателя неточная."""
    out = []
    for w in ws:
        dark = np.flatnonzero(ink(tape, w["y0"] - 8, w["y1"] + 8, w["x0"], w["x1"]).any(axis=1))
        out.append(max(w["y0"] - 8, 0) + int(dark[0]) if len(dark) else w["y0"])
    return out


LATIN_WORD = re.compile(r"[\"'“(@]*(?:[A-Za-z][a-z’'-]*|[A-Z]+|[\d.,:%+/-]+)[\"'”).,:;!?]*")


def slavic(b: str, c: str) -> bool:
    """Русское ли слово.  Английский распознаватель читает русские буквы как смесь цифр и заглавных: «завтра» — «3aBTpa», «на» — «Ha»."""
    if not re.search(r"[А-Яа-яЁё]", b):
        return False
    if re.search(r"[бёжйлфцчшщъыэюяБЁЖИЙЛПФЦЧШЩЪЫЭЮЯ]", b):                                       # у этих букв нет латинских двойников
        return True
    c = re.sub(r"^0(?=[A-Za-z])", "O", c)
    return not re.fullmatch(r"[\"'“(@]*(?:[A-Za-z][a-z’'-]*|[A-Z]+s?|(?:[A-Z][a-z]+){2,}|[A-Za-z]+[\d.-]+[A-Za-z]*)[\"'”).,:;!?]*", c) or any(y.isupper() and x.islower() for x, y in zip(b, c))


def round_o(tape: np.ndarray, y0: int, y1: int, x0: int, x1: int, c: str) -> bool:
    """Стоит ли в слове круглая буква «О», а не узкий ноль: «ООО», «ВОЗ», «ROI» против «000», «B03», «R01»."""
    box = tape[max(y0 - 6, 0):y1 + 6, max(x0 - 2, 0):x1 + 2].astype(int)
    high, wide = np.flatnonzero((np.abs(box - common(box)[0]).max(axis=2) > 100).any(axis=1)), signs(tape, y0, y1, x0, x1)
    return len(wide) >= len(c) and any(n > 0.72 * len(high) for n, ch in zip(wide, c) if ch in "0O")


def shaped(tape: np.ndarray, y0: int, y1: int, x0: int, x1: int, word: str) -> str:
    """Знаки, похожие на цифры, видны по росту: у «≥» верх ниже, чем у цифр, а «°» вдвое меньше нуля."""
    box = tape[max(y0 - 6, 0):y1 + 6, max(x0 - 2, 0):x1 + 2].astype(int)
    dark = np.abs(box - common(box)[0]).max(axis=2) > 100
    cols = np.flatnonzero(dark.any(axis=0))
    rows_ = [np.flatnonzero(dark[:, g].any(axis=1)) for g in np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)] if len(cols) else []
    if len(rows_) < len(word):
        return word
    top, tall = min(r[0] for r in rows_), max(r[-1] - r[0] for r in rows_)
    low, out, raised = max((r[-1] for r, ch in zip(rows_, word) if ch.isdigit() or ch == "%"), default=0), "", False
    for i, (ch, g) in enumerate(zip(word, rows_)):
        size, up = g[-1] - g[0], g[-1] < low - 0.2 * tall                                         # up — знак висит в верхней половине строки
        if i and up and ch in "0OОoо" and size < 0.6 * tall:
            ch = "°"
        elif i and up and ch.isdigit() and size < 0.75 * tall:                                    # степень
            ch, raised = ch if raised else "^" + ch, True
        elif i == 0 and ch == "2" and g[0] - top > 5:
            ch = "≥"
        elif i == 0 and ch in "-−–" and size > 0.18 * tall:
            ch = "~"
        out += ch
    return out


def cased(tape: np.ndarray, y0: int, y1: int, x0: int, x1: int, word: str, line_top: int) -> str:
    """«цена», у которой высокая только первая буква, — это «Цена», а «вшэ» ростом с заглавные — «ВШЭ»."""
    box = ink(tape, y0 - 8, y1 + 8, x0, x1)
    cols = np.flatnonzero(box.any(axis=0))
    if not len(cols):
        return word
    heads = [int(np.flatnonzero(box[:, g].any(axis=1))[0]) + max(y0 - 8, 0) for g in np.split(cols, np.flatnonzero(np.diff(cols) > 1) + 1)]
    heads = heads[:len(heads) - len(word) + len(word.rstrip(".,;:"))]                             # без точек и запятых
    line_top = max([line_top, *heads]) if heads else line_top                                     # в строке могли быть одни заглавные и цифры: тогда мера — остальные буквы слова
    high = [line_top - h > 8 for h in heads]
    return word.upper() if high and all(high) and (len(high) > 1 or len(word.rstrip(".,;:")) == 1) else word[0].upper() + word[1:] if high and high[0] else word


def tidy(line: str) -> str:
    """Мелочи, видные только в целой строке: «1 .» в начале пункта и знак «№», который распознаватель видит как «NQ»."""
    line = re.sub(r"^(\d{1,2}) \.", r"\1.", line)
    line = re.sub(r"^з\.(?=\s)", "3.", line)
    line = re.sub(r"(\d) ?[еe]([-−–]\d)", r"\1e\2", line)    # «1e-4»
    line = re.sub(r"\bGPT-40\b", "GPT-4o", line)
    line = re.sub(r"(?<=\d)\.?•(?=\d)", ":", line)       # «11:06»
    return re.sub(r"№[Il] ?(?=\d)", "№1", re.sub(r"\bNQ ?(?=[\dIl])", "№", line))


def text_lines(words: list[dict], tape: np.ndarray, spots: list | None = None) -> list[dict]:
    """Строки текста из двух распознавателей.  Русский читает русские слова, английский — латиницу, числа и номера опытов."""
    english, russian, out = rows([w for w in words if w["lang"] == "en"]), rows([w for w in words if w["lang"] == "ru"]), []
    for e in english:                                      # строка, которую русский распознаватель не увидел
        y0, y1 = min(w["y0"] for w in e), max(w["y1"] for w in e)
        if not any(min(w["y0"] for w in r) < (y0 + y1) / 2 < max(w["y1"] for w in r) for r in russian):
            read = [PERCENT.sub("%", w["text"]) for w in e]
            if all(map(NUMBER.fullmatch, read)):           # одни числа: их английский читает хорошо, остаётся сверить количество знаков
                text = " ".join(counted(tape, spots, y0, y1, w["x0"], w["x1"], x) for w, x in zip(e, read))
            else:
                text = " ".join(x if LATIN_WORD.fullmatch(x) else "[?]" for x in read) if spots is None else spot(tape, spots, y0, y1, e[0]["x0"] - 4, e[-1]["x1"] + 4)
            out.append({"y0": y0, "y1": y1, "x0": e[0]["x0"], "x1": e[-1]["x1"], "first": e[0]["x1"] - e[0]["x0"], "text": text, "ru": text})
    for r in russian:
        y0, y1 = min(w["y0"] for w in r), max(w["y1"] for w in r)
        same, top = [w for e in english for w in e if y0 - 12 < (w["y0"] + w["y1"]) / 2 < y1 + 12], tops(tape, r)
        line_top = max((t for w, t in zip(r, top) if re.search(r"\w", w["text"])), default=max(top))                 # верх строчных букв
        groups: list[dict] = []                            # слова обоих распознавателей, стоящие на одном месте
        for lang, w, t in sorted([("ru", w, t) for w, t in zip(r, top)] + [("en", w, 0) for w in same], key=lambda x: x[1]["x0"]):
            g = groups[-1] if groups else None
            if not g or g["x1"] - w["x0"] < 0.3 * min(w["x1"] - w["x0"], g["x1"] - g["x0"]):
                groups.append(g := {"x0": w["x0"], "x1": w["x1"], "ru": [], "en": [], "high": False})
            g["x1"] = max(g["x1"], w["x1"])
            g[lang].append(w["text"])
            g["high"] |= lang == "ru" and line_top - t > 8
        best, foreign = [], [bool(re.search(r"[A-Za-z]{2}", "".join(g["ru"])) and not re.search(r"[А-Яа-яЁё]", "".join(g["ru"]))) for g in groups]
        latin = any(foreign) and not any(slavic("".join(g["ru"]), "".join(g["en"])) for g in groups)               # вся строка английская
        for i, (before, g) in enumerate(zip([None, *groups], groups)):
            if before and unread(tape, y0, y1, before["x1"] + 4, g["x0"] - 4):
                mark = spot(tape, spots, y0, y1, before["x1"] + 4, g["x0"] - 4)
                if spots:                                  # кусок рядом с числом — часть этого числа: перечитать их вместе
                    left = NUMBER.fullmatch(best[-1]) and close(best[-1], spots[-1][2] + 6 - before["x1"], "%")
                    right = g["x0"] - spots[-1][3] + 7 < 30 and re.match(r"\d", "".join(g["ru"] or g["en"]))
                    if left or right:
                        spots.pop()
                        mark = spot(tape, spots, y0, y1, before["x0"] - 4 if left else before["x1"] + 4, g["x1"] + 4 if right else g["x0"] - 4)
                        if left:
                            best.pop()
                        if right:
                            best.append(mark)
                            continue
                    mark += GLUE * (g["x0"] - spots[-1][3] + 7 < 14)                     # GLUE — знак «пробел не нужен»
                best.append(mark)
            a, b, c = (PERCENT.sub("%", x.replace("„", ",").replace("‚", ",")) for x in (" ".join(g["ru"]), "".join(g["ru"]), "".join(g["en"])))
            c = re.sub(r"^([(+\-−–]*)[OО](?=[.,]\d)", r"\g<1>0", c)
            caps = not re.search(r"[а-яё]", b) or bool(g["high"] and SMALL.fullmatch(b))              # «вот» высотой с заглавные — это «B01»
            o = caps and b and not re.search(r"[1-9]", b) and re.fullmatch(r"[A-Z0-9]{2,5}[.,;:!?)]*", c) and re.search("[0O]", c) and round_o(tape, y0, y1, g["x0"], g["x1"], c)
            if b and NUMBER.fullmatch(b) and not NUMBER.fullmatch(c) and re.fullmatch(r"[\dOoIl]+[.,;:!?)]*", c):
                word = b                                   # «100 000» и «10»: английский видит в цифрах буквы
            elif o:
                word = a if re.search(r"[А-Яа-яЁё]", b) else c.replace("0", "O") if re.search("[A-NP-Z]", c) else b.replace("0", "О")
            elif re.fullmatch(r"N\d[\d.,:]*%?[.,;:)]*", c) and not re.search("[A-Za-zА-Яа-я]", b):
                word = "~" + c[1:]                         # «~100»: английский видит «N100»
            elif caps and " " not in a and re.fullmatch(r"[A-Z][\dIlO]{2,3}[.,;:)]*", c) and re.search(r"\d", c):
                word = code(c)                             # «B30»: русский видит «ВЗО»; «E12»: оба видят «El2»
            elif b == "дау":
                word = "Да,"
            elif re.fullmatch(r"\d+ ?[А-ЖИ-НП-Яа-жи-нп-я][.,;:!?)]*", a) and NUMBER.fullmatch(c):
                word = a                                   # «5Б» и «12 я»: английский видит «55» и «129»
            elif not b:
                word = code(c) if re.fullmatch(r"[A-Z][\dOIl]{1,2}[.,;:)]*", c) else c if NUMBER.fullmatch(c) and len(c) > 1 else spot(tape, spots, y0, y1, g["x0"] - 4, g["x1"] + 4)
            elif b.isdecimal() and not c and not g["high"] and len(r) > 1:
                word = "≥?" if b == "2" else a             # знак ниже цифр: распознаватель принимает «≥» за двойку
            elif caps and re.fullmatch(r"[АВЕКМНРСТУХ][\dОЗ]{1,3}(?:[-–][АВЕКМНРСТУХ][\dОЗ]{1,3})?[.,;:)]*", a):
                word = code(b.translate(LATIN))
            elif caps and re.fullmatch(r"[A-Z8][0O][\dOIlS][.,;:)]*", c) and not c.isdecimal() | (c[0] == "8" and b[0] not in "Вв"):
                word = code("B" + c[1:] if c[0] == "8" else c)
            elif caps and c[:1] == "8" and b[0] in "Вв" and re.fullmatch(r"80\d[.,;:)]*", c):
                word = "B" + c[1:]
            elif re.fullmatch(r"[0ОOоo]/[0ОOоo]?", b):         # обломок знака процента
                word = spot(tape, spots, y0, y1, g["x0"] - 4, g["x1"] + 4)
            elif b.rstrip(".,;:!?)") in ("0", "О"):
                word = a                                   # «О 25 числу» и «0 столкновений»: здесь английский распознаватель ошибается чаще
            elif NUMBER.fullmatch(c) and (caps or re.search(r"\d", b)):
                x, y = b.strip("()[].,;:!?"), c.strip("()[].,;:!?")
                if b != c and re.sub(r"[\[\]]", "1", b) == re.sub(r"[\[\]]", "1", c):
                    word = b if re.search(r"[\[\]]", b) else c                                     # «3,55]»: скобку легко принять за единицу, наоборот не бывает
                elif x == y or caps and not NUMBER.fullmatch(b):
                    word = c
                elif NUMBER.fullmatch(b) and (x.startswith(y) or y.startswith(x)):
                    word = max(b, c, key=len)              # один из распознавателей потерял хвост числа
                elif len(fit := [q for q in (b, c) if NUMBER.fullmatch(q) and len(q) == len(signs(tape, y0, y1, g["x0"], g["x1"]))]) == 1:
                    word = fit[0]                          # разошлись в цифрах: верно то, где знаков столько же, сколько на картинке
                else:                                      # не помогло: решит второй проход
                    word = spot(tape, spots, y0, y1, g["x0"] - 4, g["x1"] + 4, (b, c) if "%" in b else (c, b))
            elif re.fullmatch(r"[АВЕКМНОРСТУХ]{2,5}[.,:;)]*", b) and re.fullmatch(r"[A-Z]{2,5}[.,:;)]*", c) and c != b.translate(LATIN) and any(foreign[max(i - 1, 0):i + 2]):
                word = c                                   # «ACL» рядом с «ICML»: буквы одинаковы в обоих алфавитах, решает соседнее слово
            else:
                word = a if re.search(r"[А-Яа-яЁё]", b) or not c.isascii() or not c else " ".join(g["en"])
            if re.fullmatch(r"[A-Z][Il][.,;:)]*", c) and re.fullmatch(r"[A-ZА-Я]1[.,;:)]*", b):
                word = c[0] + "1" + c[2:]                  # «F1»: английский видит «Fl»
            if re.fullmatch(r"@\w+[.,;:!?)]*|(?=\S*\d)(?=\S*[A-Za-z]{2})[\w.-]+[.,;:!?)]*|[A-Za-z]+", c) and re.search(r"[А-Яа-я]{2}", word) and not slavic(b, c) \
                    and (c[0] == "@" or re.search(r"\d", b) or re.search(r"[а-я][А-Я]", b)):
                word = c                                   # «@anna», «Home2024», «YouTube» посреди русской строки
            if re.fullmatch(r"[авгдежзиклмнопрстухцчшщъыьэюя]+[.,;:]*", word):                         # заглавную от строчной распознаватель отличает плохо, а высота видна
                word = cased(tape, y0, y1, g["x0"], g["x1"], word, line_top)
            if latin and re.search(r"[A-Za-z]", c) and not o:
                word = re.sub(r"\b0(?=[A-Za-z])", "O", " ".join(g["en"]))
            if NUMBER.fullmatch(word) and len(word) > 1:
                word = counted(tape, spots, y0, y1, g["x0"], g["x1"], word)
            if re.search(r"\d", word) and re.fullmatch(r"[\d.,:%+\-–−CСcсOОoо°()]+[.,;:!?)]*", word):
                word = shaped(tape, y0, y1, g["x0"], g["x1"], word)
            if c.startswith("@") and not word.startswith("@"):
                word = "@" + re.sub(r"^[оО0©]", "", word)
            word = re.sub(r"\b[а-яё]+[А-ЯЁ]+[а-яё]*\b", lambda m: m[0] if m[0] in UNITS else m[0].lower(), word)      # «неСКОЛЬКО»: заглавные посреди слова — ошибка распознавания
            best.append(re.sub(r"(?<![a-zA-Z])l(?=[A-Z]{2})|(?<=[A-Z])l(?=[A-Z])|\bl(?=v[a-z])", "I", word))
        out.append({"y0": y0, "y1": y1, "x0": min(r[0]["x0"], groups[0]["x0"]), "x1": max(r[-1]["x1"], groups[-1]["x1"]), "last": (groups[-1]["x0"], best[-1]), "first": groups[0]["x1"] - groups[0]["x0"], "text": tidy(" ".join(x for x in best if x)), "ru": " ".join(w["text"] for w in r)})
    return sorted(out, key=lambda l: l["y0"])


# ---- переписка ----

def shift(older: np.ndarray, newer: np.ndarray) -> int | None:
    """На сколько строк ниже стоит то же самое на более раннем снимке.  0 — снимки одинаковы, None — общего нет."""
    def codes(a):
        return np.array([zlib.crc32(r.tobytes()) if (r != r[0]).any() else 0 for r in a[:, 40:1300]], np.int64)
    if np.array_equal(older[PILL:, 40:1300], newer[PILL:, 40:1300]):
        return 0
    old, new, votes, best = codes(older), codes(newer), np.zeros(len(older), int), []
    for c in np.intersect1d(old, new):
        i, j = np.flatnonzero(new == c), np.flatnonzero(old == c)
        if c and len(i) * len(j) < 400:
            d = (j[:, None] - i).ravel()
            np.add.at(votes, d[d > 0], 1)
    for d in [0, *np.flatnonzero(votes >= 20)]:            # 0 — на месте всё, кроме меняющейся картинки; похожие сообщения подряд дают несколько стыков: верен тот, где совпадает вся общая часть
        same = old[d + PILL:] == new[PILL:len(new) - d]
        full = int((same & (old[d + PILL:] != 0)).sum())
        if full >= 40 and same.mean() > 0.6:
            best.append((round(1 - same.mean(), 3), full, int(d)))
    best = [x for x in best if x[0] == min(best)[0]]
    return min((abs(d - USUAL), d) for _, full, d in best if full * 2 >= max(best, key=lambda x: x[1])[1])[1] if best else None


def join(areas: list[np.ndarray]) -> np.ndarray:
    """Одна лента из снимков, идущих от раннего к позднему.  Верх каждого снимка берётся с предыдущего: там его не закрывает кнопка «Новых сообщений»."""
    parts, end, at = [areas[0]], len(areas[0]), 0
    for before, a in zip(areas, areas[1:]):
        at += shift(before, a) or 0
        parts.append(a[end - at:])
        end = at + len(a)
    return np.concatenate(parts)


def blocks(a: np.ndarray) -> list[dict]:
    """Делит ленту на куски между пустыми строками: отметка времени, имя, облачко, цитата, картинка.  Чьё это, видно по аватару: слева чужой, справа свой."""
    page, _ = common(a[:, 4:12])                           # край экрана всегда пустой, там виден цвет фона
    busy = np.flatnonzero((a[:, LEFT:RIGHT] != page).any(axis=(1, 2)))
    out = []
    for run in np.split(busy, np.flatnonzero(np.diff(busy) > 7) + 1) if len(busy) else []:
        y0, y1 = int(run[0]), int(run[-1]) + 1
        cols = np.flatnonzero((a[y0:y1, LEFT:RIGHT] != page).any(axis=(0, 2))) + LEFT
        x0, x1 = int(cols[0]), int(cols[-1]) + 1
        box = a[y0:y1:2, x0:x1:2]
        fill, share = common(box)
        near = a[y0 + 8:y0 + 40] != page                   # аватар отделён от облачка просветом, а широкая цитата доходит до правого края сплошь
        other, own = (near[:, x:x + 100].any(axis=2).mean() > 0.25 and not near[:, gap:gap + 12].any() for x, gap in ((72, 202), (1172, 1130)))
        plain_, green = share >= 0.4 and np.ptp(fill) <= 6, fill[1] - max(fill[0], fill[2]) > 40
        after = busy[np.searchsorted(busy, y1):][:1]
        if other and not own and y1 - y0 < 75 and len(after) and after[0] - y1 < 58:            # подпись стоит у аватара, прямо над облачком: имя бывает и точкой, и смайликом
            kind = "name"
        elif (box == page).all(axis=2).mean() > 0.35 and not own and not other:                 # буквы прямо на фоне, без облачка
            kind = "note"
        elif own or other:                                 # у облачка и картинки рядом есть аватар
            kind = "text" if (green and share >= 0.4 if own else plain_ and fill[0] > page[0]) else "picture"
        elif green and share >= 0.4 or plain_ and fill[0] > page[0]:
            kind = "text"                                  # начало сообщения осталось выше ленты
        else:
            kind = "quote" if plain_ else "picture"
        out.append({"y0": y0, "y1": y1, "x0": x0, "x1": x1, "kind": kind, "mine": bool(own or not other and (green or x0 > 245 and x1 > 1095))})
    return out


def holes(tape: np.ndarray, b: dict, ls: list[dict], spots: list) -> list[dict]:
    """Находит в куске переписки нераспознанное: края строк и целые строки."""
    side = 34 if b["kind"] in ("text", "quote") else -4                                       # в облачке по краям пусто
    if side > 0 and len(ls) == 1 and len(ls[0]["text"]) < 5 and b["y1"] - b["y0"] < 190:
        ls = []                                            # короткий ответ в одиночку читается ненадёжно: сразу второй проход
    x0, x1, out = b["x0"] + side, b["x1"] - side, []
    for l in ls:
        y0, y1 = l["y0"], l["y1"]
        before = spot(tape, spots, y0, y1, x0, l["x0"] - 4) + " " if unread(tape, y0, y1, x0, l["x0"] - 4) else ""
        after, text = " " + spot(tape, spots, y0, y1, l["x1"] + 4, x1) if unread(tape, y0, y1, l["x1"] + 4, x1) else "", l["text"]
        start, word = l.get("last", (0, ""))
        if after and NUMBER.fullmatch(word) and close(word, spots[-1][2] + 6 - l["x1"], "%"):             # у числа в конце строки не прочитан хвост
            spots.pop()
            text, after = text[:-len(word)], spot(tape, spots, y0, y1, start - 4, x1)
        out.append({**l, "text": before + text + after, "ru": before + l["ru"] + after})
    edge = 8 if side > 0 else 0
    dark = ink(tape, b["y0"] + edge, b["y1"] - edge, x0, x1).any(axis=1)
    for l in ls:
        dark[max(l["y0"] - b["y0"] - 20, 0):max(l["y1"] - b["y0"] + 4, 0)] = False
    rest = np.flatnonzero(dark)
    for run in np.split(rest, np.flatnonzero(np.diff(rest) > 20) + 1):
        if len(run) > 3:                                   # «-» и «…» совсем низкие
            y0, y1 = b["y0"] + edge + int(run[0]), b["y0"] + edge + int(run[-1]) + 1
            if len(ls) or side < 0 or b["y1"] - b["y0"] > 190:
                mark = spot(tape, spots, y0, y1, x0, x1)
            else:                                          # облачко из одной строки: её середина и есть середина облачка
                mark = spot(tape, spots, b["y0"] + 26, b["y1"] - 26, x0, x1)
            out.append({"y0": y0, "y1": y1, "x0": x0, "x1": x1, "text": mark, "ru": mark})
    return sorted(out, key=lambda l: l["y0"])


def reread(tape: np.ndarray, spots: list[tuple]) -> list[str]:
    """Второй проход по нераспознанному.  Одинокое «Да», «+» или «1» распознаватель Windows не видит, а между двумя словами читает."""
    font, images, places, out = ImageFont.truetype("arial.ttf", 58), [], [], ["[?]"] * len(spots)
    for i, (y0, y1, x0, x1, guess) in enumerate(spots):
        if y1 - y0 < 30 or x1 - x0 < 4:                    # от картинки на краю ленты осталась полоска
            continue
        box = tape[y0:y1, max(x0, 0):x1].astype(int)
        far = np.abs(box - common(box)[0]).max(axis=2)
        if (far > 50).any() and np.ptp(box[far > 50], axis=1).mean() > 90:
            out[i] = "[смайлик]"
            continue
        crop, left, right = Image.fromarray((255 - 230 * far / max(far.max(), 1)).astype(np.uint8)), "Ответ такой:", "и всё"
        a, h = 40 + int(font.getlength(left)) + 16, max(crop.height, 100) + 40
        im = Image.new("RGB", (a + crop.width + 16 + int(font.getlength(right)) + 40, h), "white")
        d = ImageDraw.Draw(im)
        d.text((40, h // 2), left, font=font, fill=(25, 25, 25), anchor="lm"), d.text((a + crop.width + 16, h // 2), right, font=font, fill=(25, 25, 25), anchor="lm")
        im.paste(crop, (a, (h - crop.height) // 2))
        images.append(im), places.append((i, a, a + crop.width))
    words, top = ocr(images) if images else [], 0
    for im, (i, x0, x1) in zip(images, places):
        mine = [{**w, "y0": w["y0"] - top, "y1": w["y1"] - top} for w in words if top <= w["y0"] < top + im.height and x0 - 6 <= (w["x0"] + w["x1"]) / 2 <= x1 + 6]
        a, guess = np.asarray(im), spots[i][4]
        ls = text_lines(mine, a)
        said = " ".join(l["text"] for l in ls)
        part = bool(ls) and (unread(a, 20, im.height - 24, x0, ls[0]["x0"] - 4) or unread(a, 20, im.height - 24, ls[-1]["x1"] + 4, x1))      # и второй проход прочитал не всё
        part = part or "?" in re.findall(r"[(\[](\?)[)\]]", said) or bool(NUMBER.fullmatch(said)) and len(signs(a, 20, im.height - 20, x0, x1)) > len(said)
        bare = [re.sub(r"[\s().,;:!?]+$|\s", "", x) for x in (said, *guess)]
        if guess:
            out[i] = guess[bare.index(bare[0], 1) - 1] if bare[0] in bare[1:] and not part else f"{guess[0]}(?)"
        else:
            out[i] = said + ("" if not part or "?" in said[-2:] else "(?)" if NUMBER.fullmatch(said) else " [?]") if said else "[?]"
        top += im.height
    return out


DAYS = {d: i for i, d in enumerate("пн вт ср чт пт сб вс".split())} | {d: i for i, d in enumerate("mon tue wed thu fri sat sun".split())}
ALIKE = str.maketrans("аАрРмМсСеЕоО", "aApPmMcCeEoO")


def moment(text: str, now: datetime) -> datetime | None:
    """Отметка WeChat: «3:41 AM», «Вчера 8:26 PM», «ср 2:53 PM», «20.12.2026 12:24 AM» или то же с 24 часами."""
    m = re.fullmatch(r"(.*?)\s*(\d{1,2})[:.](\d{2})\s*([AP]M)?", " ".join(text.split()).translate(ALIKE), re.I)
    if not m:
        return None
    day, hour, minute, half = text[:len(m[1])].strip().lower().rstrip("."), int(m[2]), int(m[3]), (m[4] or "").upper()
    if half:
        hour = hour % 12 + 12 * (half == "PM")
    date = re.fullmatch(r"(\d{1,2})\.(\d{1,2})\.(\d{4})", day)
    try:
        at = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
        if date:
            return at.replace(year=int(date[3]), month=int(date[2]), day=int(date[1]))
    except ValueError:                                     # такого времени или числа не бывает: прочитано неверно
        return None
    if not day:
        return at if at <= now + timedelta(minutes=2) else at - timedelta(days=1)                 # снимок сделан сразу после полуночи
    if day in ("вчера", "yesterday"):
        return at - timedelta(days=1)
    if day[:3] in DAYS or day in DAYS:
        return at - timedelta(days=(now.weekday() - DAYS.get(day, DAYS.get(day[:3]))) % 7 or 7)
    return None


def paragraphs(ls: list[dict]) -> str:
    """Строки облачка подряд.  Перенос остаётся там, где его поставил отправитель: была пустая строка, начался пункт списка или следующее слово влезало в прежнюю строку."""
    out, right = "", min((l["x0"] for l in ls), default=0) + 660                               # полная строка — 820 точек, но короткие слова телефон сам уносит на следующую
    for before, l in zip([None, *ls], ls):
        fits = before and before["x1"] + 20 + l.get("first", 999) < right
        out += "" if not before else "\n\n" if l["y0"] - before["y0"] > 126 else "\n" if fits or re.match(r"\d+[.)](?!\d)|[-–—•*]\s", l["text"]) else " "
        out += l["text"]
    return out


def put(text: str, found: list[str]) -> str:
    """Ставит на места меток то, что прочитал второй проход."""
    text = re.sub("[\ue000-\uf8ff]", lambda m: found[ord(m[0]) - 0xE000], text)
    return re.sub(f" ?{GLUE} ?|(?<=\\d) (?=[.,:]\\d)", "", text)                                  # «71 ,4%» — тоже одно число


def messages(tape: np.ndarray, words: list[dict], now: datetime, partner: str | None = None) -> list[dict]:
    """Сообщения сверху вниз.  Время WeChat пишет не у каждого: у остальных стоит ближайшая отметка выше."""
    out, at, name, note, spots, parts = [], None, partner, None, [], blocks(tape)
    own = [b["y0"] for b in parts if b["mine"]]            # буквы на аватарах не нужны; справа аватар стоит только у своих сообщений, а широкая чужая цитата доходит до края
    ls = text_lines([w for w in words if w["x1"] > LEFT and not (w["x0"] >= RIGHT and any(y - 20 < (w["y0"] + w["y1"]) / 2 < y + 170 for y in own))], tape, spots)
    for b in parts:
        inside = [l for l in ls if b["y0"] - 4 <= (l["y0"] + l["y1"]) / 2 <= b["y1"] + 4]
        b["lines"] = inside if b["kind"] == "picture" else holes(tape, b, inside, spots)
    found = reread(tape, spots)
    for b in parts:
        inside = [{**l, "text": put(l["text"], found), "ru": put(l["ru"], found)} for l in b["lines"]]
        text = paragraphs(inside)
        if b["kind"] == "note":
            t = moment(" ".join(l["text"] for l in inside), now) or moment(" ".join(l["ru"] for l in inside), now)
            if t or re.search(r"\d\s*[:.]\s*\d{2}|\d\s*[AРP][MМ]\b", text) and len(text) < 24:      # отметка времени, пусть и непонятая: прежнее время ниже неё уже неверно
                at = t
            elif text and note is not None and b["y0"] - note < 60:
                out[-1]["text"] += " " + text              # вторая строка той же служебной записи
            elif text:
                out.append({"time": at, "from": None, "mine": False, "text": text, "attachment": ""})
            note = None if t else b["y1"]
            continue
        note = None
        if b["kind"] == "name":
            name = text
        elif b["kind"] == "quote" and out:
            out[-1]["answer_to"] = text
        elif text or b["kind"] == "picture":
            out.append({"time": at, "from": "Я" if b["mine"] else name or "?", "mine": b["mine"], "text": text, "attachment": "картинка или файл" if b["kind"] == "picture" else "",
                        **({"cut": True} if b["y0"] < 2 else {})})                               # облачко упирается в верх ленты: начало осталось выше
    return out


def slices(tape: np.ndarray, most: int = 3000) -> list[Image.Image]:
    """Лента по частям: распознаватель не берёт слишком высокие картинки.  Разрез идёт по строке без букв."""
    plain, out, y = (np.ptp(tape[:, 285:1060].astype(np.int16), axis=1).max(axis=1) < 6), [], 0
    while y < len(tape):
        end = min(y + most, len(tape))
        if end < len(tape):
            free = np.flatnonzero(plain[y + most // 2:end])
            end = y + most // 2 + int(free[-1]) if len(free) else end
        out.append(Image.fromarray(tape[y:end]))
        y = end
    return out


# ---- экран WeChat ----

def look() -> dict:
    """Что сейчас на экране: список чатов (list), другая вкладка (tab), что-то поверх (covered) или что-то ещё, например переписка (other)."""
    im = shot()
    a, words = np.asarray(im), ocr([im])
    part = {k: " ".join(l["text"] for l in text_lines([w for w in words if lo <= w["y0"] < hi and x0 <= w["x0"] < x1], a))
            for k, lo, hi, x0, x1 in (("head", 160, TOP, 230, 1150), ("foot", BOTTOM, H, 0, W))}
    if (common(a[160:TOP, 230:1150])[0] != common(a[160:TOP, 4:12])[0]).any():
        return {"image": a, "words": words, "head": "", "kind": "covered"}                        # заголовок закрыт всплывшим уведомлением
    tabs = re.search(r"Контакты|Contacts", part["foot"]) and re.search(r"Обнаружение|Discover", part["foot"])
    return {"image": a, "words": words, "head": part["head"], "kind": "list" if tabs and re.match(r"(WeChat|Weixin)\b", part["head"]) else "tab" if tabs else "other"}


def to_list(opened: bool) -> dict:
    """Открывает список чатов.  Из переписки выходит кнопкой «Назад»; в самом списке её не нажимает."""
    if not opened:
        adb("shell", "am", "start", "-n", f"{APP}/.ui.LauncherUI")
        before = None
        for _ in range(12):                                # после долгого перерыва WeChat запускается несколько секунд
            time.sleep(0.8)
            now = np.asarray(shot())[160:]
            if before is not None and np.array_equal(now, before) and state()["main"]:
                break
            before = now
    for _ in range(8):
        s = look()
        if s["kind"] == "list":
            return s
        if s["kind"] == "covered":
            time.sleep(3)
            continue
        now = np.asarray(shot())
        if any(not np.array_equal(now[a:b], s["image"][a:b]) for a, b in ((160, TOP - 10), (BOTTOM + 40, H))):                # без середины: там может двигаться смайлик
            continue                                       # экран успел смениться: сначала посмотреть заново
        touch(*TAB) if s["kind"] == "tab" else send("keyevent", "4")
        time.sleep(0.6)
    raise Problem("Не получилось открыть список чатов WeChat. Открой его на телефоне и повтори")


def open_chat(name: str, opened: bool) -> dict:
    """Нажимает на строку чата.  Прямо перед касанием снимок сверяется ещё раз: список мог сдвинуться, а сверху — всплыть уведомление."""
    s = to_list(opened)
    for _ in range(3):
        c = choose(chat_rows(s), name)
        end = c["y"] + 130
        if np.array_equal(np.asarray(shot())[160:end], s["image"][160:end]):
            touch(W // 2, c["y"])
            time.sleep(1.2)
            return c
        time.sleep(2)
        s = to_list(True)
    raise Problem("Список чатов всё время меняется. Повтори позже")


def chat_rows(s: dict) -> list[dict]:
    """Чаты на экране.  Строка списка находится по аватару слева."""
    a, out = s["image"], []
    own = (a[TOP:BOTTOM, 70:235] != a[TOP:BOTTOM, 30:31]).any(axis=(1, 2))
    busy = np.flatnonzero(own) + TOP
    for run in np.split(busy, np.flatnonzero(np.diff(busy) > 7) + 1) if len(busy) else []:
        y0, y1 = int(run[0]), int(run[-1]) + 1
        if y1 - y0 < 120:
            continue
        mid = (y0 + y1) // 2
        cell = lambda lo, hi, x0, x1: " ".join(l["text"] for l in text_lines([w for w in s["words"] if lo <= (w["y0"] + w["y1"]) / 2 < hi and x0 <= w["x0"] < x1], a))      # noqa: E731
        badge = a[y0:mid, 170:262].astype(int)
        latin = " ".join(w["text"] for w in sorted(s["words"], key=lambda w: w["x0"]) if w["lang"] == "en" and y0 - 20 <= (w["y0"] + w["y1"]) / 2 < mid and 270 <= w["x0"] < 1000)
        said = cell(y0 - 20, mid, 1000, W)
        at = moment(said, datetime.now())
        out.append({"n": len(out) + 1, "name": cell(y0 - 20, mid, 270, 1000) or "?", "time": at.isoformat(timespec="minutes") if at else said, "last": cell(mid, y1 + 20, 270, W),
                    "unread": int(((badge[..., 0] > 220) & (badge[..., 1] < 110) & (badge[..., 2] < 110)).sum()) > 300, "y": mid, "latin": latin, "look": zlib.crc32(a[y0:mid, 270:1000].tobytes())})
    return out


def plain(x: str) -> str:
    """Название без пробелов и знаков; похожие русские и латинские буквы считаются одинаковыми."""
    return re.sub(r"[\W_]", "", x.casefold().translate(str.maketrans("авекмнорстухl", "abekmhopctyxi")))


def choose(found: list[dict], key: str) -> dict:
    seen = memory().get("list", [])
    if key.isdecimal() and int(key) <= min(len(seen), len(found)) and found[int(key) - 1]["look"] != seen[int(key) - 1]:
        raise Problem("Порядок чатов изменился. Сейчас:\n" + "\n".join(f"  {c['n']}  {c['name']}" for c in found))
    fit = [c for c in found if c["n"] == int(key)] if key.isdecimal() else [c for c in found if plain(key) and any(plain(key) in plain(c[k]) for k in ("name", "latin"))]
    if len(fit) != 1:
        raise Problem((f"Чат «{key}» не найден" if not fit else "Подходит несколько чатов") + ". На экране, укажи номер:\n" + "\n".join(f"  {c['n']}  {c['name']}" for c in found))
    return fit[0]


def understand(tape: np.ndarray, now: datetime, partner: str | None, keep: str | None = None) -> list[dict]:
    """Сообщения с готовой ленты.  Полоса под кнопкой «Новых сообщений» отрезается: кнопка закрывает часть текста."""
    top = tape[:PILL, 620:1140].astype(int)                # правее — свой аватар, он тоже может быть зелёным
    if ((top[..., 0] < 60) & (top[..., 1] > 150) & (top[..., 2] < 140)).sum() > 150:              # зелёные буквы кнопки
        tape = tape[PILL:]
    parts = slices(tape)
    if keep:
        Path(keep).mkdir(parents=True, exist_ok=True)
        for i, im in enumerate(parts, 1):
            im.save(Path(keep) / f"{i:02d}.png")
    return messages(tape, ocr(parts), now, partner)


def area(im: np.ndarray) -> np.ndarray:
    """Переписка на снимке: ниже заголовка и выше поля ввода.  Неотправленный черновик делает поле выше."""
    a = im[TOP:BOTTOM]
    page, _ = common(a[:600, 4:12])
    clear = np.flatnonzero((a[:, 4:12] == page).all(axis=(1, 2)))
    return a[:int(clear[-1]) + 1] if len(clear) else a


def scroll(since: datetime | None, pages: int) -> dict:
    """Листает открытый чат от новых сообщений к старым, пока не дойдёт до since, до начала чата или до предела."""
    first = look()
    head = first["image"][160:TOP - 10, 230:1150]          # у самого края заголовка уже видна переписка
    if first["kind"] != "other":
        raise Problem("Чат не открылся, или его закрыло уведомление. Повтори")
    title = re.sub(r"\s*\(\d+\)\s*$", "", first["head"])
    got = {"title": title, "partner": title if title == first["head"] else None,                  # число участников есть только у группы: там подписан каждый
           "areas": [area(first["image"])], "start": False, "torn": False, "now": datetime.now()}

    def screen() -> np.ndarray:
        for _ in range(4):
            im = np.asarray(shot())
            if np.array_equal(im[160:TOP - 10, 230:1150], head):
                return area(im)
            time.sleep(3)                                  # переждать всплывшее уведомление
        raise Problem("Поверх чата что-то появилось. Повтори позже")

    def reached() -> bool:
        return any(m["time"] and m["time"] <= since for m in understand(got["areas"][-1], got["now"], None))
    while len(got["areas"]) < pages and not (since and len(got["areas"]) % 2 and reached()):
        touch(W // 2, 1000, W // 2, 2300, ms=400)
        for wait in (0.2, 1.5, 0.6):
            if wait == 0.6:                                # лента не сдвинулась: начало чата или телефон пропустил движение
                touch(W // 2, 1000, W // 2, 2300, ms=400)
            time.sleep(wait)
            older = screen()
            d = shift(older, got["areas"][-1])
            if d or d is None and wait == 1.5:
                break
        if d is None:                                      # меняющаяся картинка закрыла общую часть: вернуться на полэкрана и сверить ещё раз
            touch(W // 2, 1900, W // 2, 1000, ms=900)
            time.sleep(0.6)
            older = screen()
            d = shift(older, got["areas"][-1])
        if not d:
            got["start"], got["torn"] = d == 0, d is None
            break
        got["areas"].append(older)
    return got


def answer(got: dict, since: datetime | None, keep: str | None) -> dict:
    """Сообщения из прочитанной ленты.  more — раньше есть ещё, torn — потому что снимки не состыковались."""
    ms = understand(join(got["areas"][::-1]), got["now"], got["partner"], keep)
    earlier = [m["time"] for m in ms if since and m["time"] and m["time"] <= since]
    whole = got["start"] or bool(earlier)                  # раньше ничего нужного не осталось
    if earlier:                                            # WeChat подписывает время не у каждого: под последней отметкой до since могут стоять и более новые
        ms = ms[next(i for i, m in enumerate(ms) if m["time"] == max(earlier)):]
    return {"chat": got["title"] or "?", "messages": [{**m, "time": m["time"] and m["time"].isoformat(timespec="minutes")} for m in ms], "more": not whole, "torn": got["torn"]}


def notifications() -> list[dict]:
    """Непрочитанное из шторки уведомлений.  Телефон отдаёт только уведомления WeChat, а поля берутся лишь там, где их пишет сам Android."""
    dump, out = shell(f"dumpsys notification --noredact --package {APP}"), []
    starts = [m.start() for m in re.finditer(rf"^    NotificationRecord\(0x[0-9a-f]+: pkg={re.escape(APP)} user=", dump, re.M)]
    for a, b in zip(starts, [*starts[1:], len(dump)]):
        extras = re.search(r"^( *)extras=\{\n(( *).*?)\n\1\}", dump[a:b], re.M | re.S)
        if not extras:
            continue
        pad, when_ = extras[3], re.search(r"^ +mUpdateTimeMs=(\d+)", dump[a:b], re.M) or re.search(r"^ +mCreationTimeMs=(\d+)", dump[a:b], re.M)
        title, text = (re.findall(rf"^{pad}android\.{k}=\w+ \((.*?)\)(?=\n{pad}[\w.]+=|\Z)", extras[2], re.M | re.S) for k in ("title", "text"))
        if len(title) > 1 or len(text) > 1:                # в тексте сообщения набрано подобие служебных полей
            title, text = ["?"], ["[подозрительное уведомление, посмотри на телефоне]"]
        if title or text:
            out.append({"time": datetime.fromtimestamp(int(when_[1]) / 1000).isoformat(timespec="minutes") if when_ else None, "chat": "".join(title), "text": "".join(text)})
    return sorted(out, key=lambda x: x["time"] or "")


def run(a) -> object:
    global OWN
    s, inside = state(), False
    may_touch(s, a.now, memory().get("touched"))
    OWN, opened = s["touched"], s["app"] == APP
    try:
        if a.command == "chats":
            found = chat_rows(to_list(opened))
            memory(list=[c["look"] for c in found])
            return [{k: v for k, v in c.items() if k not in ("y", "look", "latin")} for c in found]
        open_chat(a.chat, opened)
        inside = True
        got = scroll(a.since, a.pages or (15 if a.since else 3))
    finally:
        with suppress(Problem):                            # не спрятать прочитанное и настоящую ошибку
            if inside:
                send("keyevent", "4")                      # выйти в список: в открытом чате новые сообщения сразу считаются прочитанными
            if not opened:
                send("keyevent", "3")                      # вернуть рабочий стол, как было
        with suppress(Problem):
            memory(touched=OWN)
    return answer(got, a.since, a.keep)


# ---- вывод ----

def flat(x: str | None) -> str:
    return " ".join((x or "").split())


def name(x: str | None) -> str:
    """Чужое имя или цитата в кавычках.  Свои «ёлочки» внутри заменяются, чтобы их нельзя было закрыть раньше времени."""
    return "«" + flat(x).replace("«", '"').replace("»", '"') + "»"


def when(x: str | None) -> str:
    return "время не видно" if not x else f"{x[8:10]}.{x[5:7]}" + ("" if x[:4] == str(datetime.now().year) else "." + x[:4]) + " " + x[11:]


def as_line(m: dict) -> str:
    """Одна запись.  Всё, что после первого двоеточия за именем, написал отправитель; его строки идут с отступом, поэтому за другую запись он себя не выдаст."""
    who = "Я" if m["mine"] else name(m["from"]) if m["from"] else "служебное"
    marks = (f" (в ответ на {name(m['answer_to'])})" if "answer_to" in m else "") + (f" [{m['attachment']}]" if m["attachment"] else "") + (" [начало выше]" if m.get("cut") else "")
    return f"[{when(m['time'])}] {who}{marks}: " + "\n    ".join((m["text"] or "—").splitlines())


def show(command: str, r) -> None:
    if command == "new":
        print("\n".join(f"[{when(x['time'])}] {name(x['chat'])}: " + "\n    ".join(x["text"].splitlines()) for x in r) or
              "Уведомлений WeChat нет. То, что уже открывали на телефоне, сюда не попадает: проверь командой read")
    elif command == "chats":
        for c in r:
            print(f"{c['n']:>3}  {flat(c['name'])}  {when(c['time']) if re.match(r'[0-9]{4}-[0-9]{2}-[0-9]{2}T', c['time']) else flat(c['time'])}" + ("  есть непрочитанное" if c["unread"] else "") + f"\n     {flat(c['last'])}")
    else:
        print(f"## {flat(r['chat'])}: сообщений {len(r['messages'])}" + ("; раньше есть ещё, но снимки не состыковались: повтори команду" if r["torn"] else "; раньше есть ещё, увеличь --pages или дай --since" if r["more"] else ""))
        print("\n".join(map(as_line, r["messages"])))


def since(x: str) -> datetime:
    try:
        return datetime.fromisoformat(x).replace(tzinfo=None)
    except ValueError:
        raise argparse.ArgumentTypeError("нужна дата вида 2026-01-02 или 2026-01-02T03:04") from None


def count(x: str) -> int:
    if not x.isdecimal() or not 1 <= int(x) <= 40:
        raise argparse.ArgumentTypeError("нужно целое число от 1 до 40")
    return int(x)


def main(argv: list[str] | None = None) -> None:
    p = argparse.ArgumentParser(description="Чтение WeChat с телефона для ИИ. Только чтение.")
    s = p.add_subparsers(dest="command", required=True)
    s.add_parser("new", help="непрочитанное из уведомлений, экран не трогает")
    s.add_parser("chats", help="список чатов")
    q = s.add_parser("read", help="сообщения одного чата")
    q.add_argument("chat", help="часть названия или номер строки из chats"), q.add_argument("--since", type=since, help="не раньше, например 2026-01-02T03:04")
    q.add_argument("--pages", type=count, help="сколько экранов листать: 3, а с --since до 15"), q.add_argument("--keep", help="папка для снимков, если нужно посмотреть картинки")
    for x in s.choices.values():
        x.add_argument("--json", action="store_true"), x.add_argument("--now", action="store_true", help="не ждать, пока телефон освободится")
    a = p.parse_args(argv)
    try:
        if a.command == "new":                             # экран не трогает, ждать других не нужно
            r = notifications()
        else:
            with alone():
                r = run(a)
    except Problem as e:
        sys.exit(str(e))
    print(json.dumps(r, ensure_ascii=False, indent=1)) if a.json else show(a.command, r)


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8"), sys.stderr.reconfigure(encoding="utf-8")
    main()
