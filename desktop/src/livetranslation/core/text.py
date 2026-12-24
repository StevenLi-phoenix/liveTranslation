from __future__ import annotations

import re

CONFUSABLE = str.maketrans({"0": "O", "5": "S", "8": "B", "1": "I", "2": "Z", "6": "G"})
_CODE_MARKS = set("{}()[];=<>|&$`\\/_~\"'“”（）")
_CODE_STRONG = set(";=|&${}~`_<>")


def is_han(c: str) -> bool:
    return "一" <= c <= "鿿" or "㐀" <= c <= "䶿"


def is_kana(c: str) -> bool:
    return "぀" <= c <= "ヿ"


def is_hangul(c: str) -> bool:
    return "가" <= c <= "힣"


def is_cjk(c: str) -> bool:
    return is_han(c) or is_kana(c) or is_hangul(c)


def letters(s: str) -> int:
    return sum(c.isalpha() for c in s)


def ink(s: str) -> int:
    return sum(not c.isspace() for c in s)


def normalize(s: str) -> str:
    """OCR 抖动不该算“文字变了”：统一大小写、去标点、合并易混字符。"""
    return "".join(c for c in s.upper() if c.isalpha() or c.isnumeric()).translate(CONFUSABLE)


def similarity(a: str, b: str) -> float:
    x, y = normalize(a), normalize(b)
    if x == y:
        return 1.0
    if not x or not y:
        return 0.0
    row = list(range(len(y) + 1))
    for i, cx in enumerate(x, 1):
        prev, row[0] = row[0], i
        for j, cy in enumerate(y, 1):
            cur = row[j]
            row[j] = min(cur + 1, row[j - 1] + 1, prev + (cx != cy))
            prev = cur
    return 1 - row[-1] / max(len(x), len(y))


def numbers(s: str) -> list[str]:
    return re.findall("[0-9]+", s)


def numbers_changed(a: str, b: str) -> bool:
    """金币、弹药、倒计时：只差一位数字也是新内容。0 认成 O 这类易混字符仍算抖动。"""
    return numbers(a) != numbers(b) and normalize(a) != normalize(b)


def number_form(s: str) -> str:
    """只有数字不同的句子归为同一个样式。"""
    return re.sub("[0-9]+", "0", s)


def renumber(source: str, translation: str, new: str) -> str | None:
    """同一句话只变了数字：把新数字填进旧译文，不必再请求一次。数字对不上号时返回 None。"""
    a, b, v = numbers(source), numbers(new), numbers(translation)
    if not a or number_form(source) != number_form(new) or sorted(a) != sorted(v):
        return None
    if a == v:
        order = iter(b)
    elif len(set(a)) == len(a):
        order = iter([b[a.index(x)] for x in v])
    else:
        return None
    return re.sub("[0-9]+", lambda _: next(order), translation)


def language(s: str) -> str:
    """粗判语种：假名→ja，谚文→ko，汉字→zh，西里尔→ru，其余按拉丁处理。"""
    han = kana = hangul = cyr = latin = 0
    for c in s:
        if not c.isalpha():
            continue
        if is_kana(c):
            kana += 1
        elif is_hangul(c):
            hangul += 1
        elif is_han(c):
            han += 1
        elif "Ѐ" <= c <= "ӿ":
            cyr += 1
        else:
            latin += 1
    if kana and kana + han >= latin:
        return "ja"
    if hangul and hangul >= latin:
        return "ko"
    if han and han * 2 >= latin:
        return "zh"
    return "ru" if cyr > latin else "en"


def looks_like_code(s: str) -> bool:
    """命令、代码、路径串。宁可放过也不误伤：符号多、密度高，并且带有自然语言里不会出现的符号。"""
    marks = sum(c in _CODE_MARKS for c in s)
    return marks >= 4 and marks > 0.1 * ink(s) and any(c in _CODE_STRONG for c in s)


def is_redundant(translation: str, source: str) -> bool:
    """译文没有带来新信息（原样返回，或只是改了改 OCR 错字）：贴上去只会比原画面差。"""
    a, b = sum(map(is_han, translation)), sum(map(is_han, source))
    return similarity(translation, source) > 0.85 and abs(a - b) <= max(2, b // 5)


def needs_translation(s: str, target: str) -> bool:
    """数字、单字符、代码、已经是目标语言的文字都不翻。"""
    n = letters(s)
    if n < 2 and not any(c.isalpha() and is_cjk(c) for c in s):
        return False
    if n * 3 < ink(s) or looks_like_code(s):
        return False
    return not target.startswith(language(s))


def spot_query(s: str, max_len: int) -> str | None:
    """给 QTS 的查询串：不超过 max_len，西文在词边界截断。太短的串会到处误匹配，返回 None。"""
    t = s.strip()
    q = t
    if len(t) > max_len:
        q = t[:max_len]
        sp = q.rfind(" ")
        if not is_cjk(t[max_len]) and sp >= max_len // 2:
            q = q[:sp]
    return q if ink(q) >= (3 if any(map(is_cjk, q)) else 4) else None
