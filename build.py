#!/usr/bin/env python3
"""Собирает плейлист российских каналов, которые открываются снаружи РФ.

Что делает:
  1. Берёт списки каналов из двух источников: iptv-org (RU) и Famelack (RU).
  2. Выбрасывает записи с пометками [Geo-blocked] и [Not 24/7].
  3. Выбрасывает записи, которым нужны особые заголовки (EXTVLCOPT/KODIPROP),
     потому что телевизор их не отправит.
  4. Проверяет каждый поток запросом: жив ли он и отдаёт ли видео снаружи РФ.
  5. Оставляет по одному (лучшему по качеству) адресу на канал.
  6. Главным каналам даёт русские названия и ставит их в отдельную группу.
  7. Пишет ru.m3u с логотипами каналов.
"""

import concurrent.futures as cf
import json
import re
import urllib.request

SOURCES = [
    "https://iptv-org.github.io/iptv/countries/ru.m3u",
    "https://raw.githubusercontent.com/DEvmIb/famelack-channels-m3u/main/m3u/ru.m3u",
]
LOGOS = "https://iptv-org.github.io/api/logos.json"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
BAD = ("[Geo-blocked]", "[Not 24/7]")
OUT = "ru.m3u"
GROUP_MAIN = "Русские — основные"
GROUP_OTHER = "Русские — прочие"

# Главные каналы: нормализованное название -> русское название.
# Порядок значений задаёт порядок каналов в группе «основные».
MAIN = {
    "channel one": "Первый канал",
    "первый канал": "Первый канал",
    "channel one europa": "Первый канал Европа",
    "первый канал европа": "Первый канал Европа",
    "russia-1": "Россия 1",
    "россия 1": "Россия 1",
    "russia-24": "Россия 24",
    "россия 24": "Россия 24",
    "russia-k": "Россия К",
    "россия к": "Россия К",
    "ntv": "НТВ",
    "нтв": "НТВ",
    "tnt": "ТНТ",
    "тнт": "ТНТ",
    "sts": "СТС",
    "стс": "СТС",
    "ren tv": "РЕН ТВ",
    "рен тв": "РЕН ТВ",
    "tv-3": "ТВ-3",
    "тв-3": "ТВ-3",
    "friday!": "Пятница!",
    "пятница!": "Пятница!",
    "zvezda": "Звезда",
    "звезда": "Звезда",
    "tv centr": "ТВ Центр",
    "тв центр": "ТВ Центр",
    "rbk-tv": "РБК",
    "рбк": "РБК",
    "rbk": "РБК",
    "mir": "Мир",
    "мир": "Мир",
    "mir 24": "Мир 24",
    "мир 24": "Мир 24",
    "carousel": "Карусель",
    "карусель": "Карусель",
    "spas": "Спас",
    "спас": "Спас",
    "subbota!": "Суббота!",
    "суббота!": "Суббота!",
    "moscow 24": "Москва 24",
    "moskva 24": "Москва 24",
    "москва 24": "Москва 24",
    "360°": "360°",
    "360": "360°",
    "match! premier": "Матч! Премьер",
    "match! ultra": "Матч! Ультра",
    "domashniy": "Домашний",
    "домашний": "Домашний",
    "telecafe": "Телекафе",
    "телекафе": "Телекафе",
    "nauka": "Наука",
    "наука": "Наука",
    "che": "Че",
    "че": "Че",
    "otr": "ОТР",
}
MAIN_ORDER = list(dict.fromkeys(MAIN.values()))


def get(url, timeout=10, limit=1 << 20):
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.status, r.headers.get("Content-Type", ""), r.read(limit)


def parse(text):
    """Разбирает M3U в список записей."""
    name = None
    attrs = {}
    needs_headers = False
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.startswith("#EXTINF"):
            head, _, title = line.partition(",")
            name = title.strip()
            attrs = dict(re.findall(r'([\w-]+)="([^"]*)"', head))
            needs_headers = False
        elif line.startswith("#EXTVLCOPT") or line.startswith("#KODIPROP"):
            needs_headers = True
        elif line.startswith("#"):
            continue
        elif name is not None:
            yield {
                "name": name,
                "url": line,
                "attrs": attrs,
                "needs_headers": needs_headers,
            }
            name = None


def quality(name):
    """Высота кадра из названия, 0 если не указана."""
    m = re.search(r"\((\d{3,4})[pi]\)", name)
    return int(m.group(1)) if m else 0


def title_key(name):
    """Название без качества и служебных слов, в нижнем регистре."""
    t = re.sub(r"\(\d{3,4}[pi]\)", " ", name)
    t = re.sub(r"\b(uhd|fhd|hd|sd|4k|hq)\b", " ", t, flags=re.I)
    t = t.replace("(Russia)", " ").replace("(Россия)", " ")
    t = re.sub(r"\s+", " ", t).strip(" -–—")
    return t.lower()


def dedupe_key(item):
    key = title_key(item["name"])
    if key in MAIN:
        return MAIN[key]
    tvg = item["attrs"].get("tvg-id", "")
    return tvg.split("@")[0].strip().lower() or key


def display_name(item):
    key = title_key(item["name"])
    return MAIN.get(key, item["name"])


def alive(item):
    """Проверяет, что поток отвечает 200 и отдаёт HLS/видео. Две попытки."""
    for _ in range(2):
        try:
            status, ctype, data = get(item["url"], timeout=9, limit=65536)
        except Exception:
            continue
        if status != 200:
            continue
        if b"#EXTM3U" in data:
            return item
        if ("video" in ctype or "octet-stream" in ctype) and len(data) > 2000:
            return item
    return None


def main():
    cands = []
    for src in SOURCES:
        try:
            _, _, raw = get(src, timeout=30, limit=16 << 20)
        except Exception as exc:  # noqa: BLE001
            print(f"источник недоступен: {src}: {exc}")
            continue
        text = raw.decode("utf-8", "replace")
        items = [
            e
            for e in parse(text)
            if not any(b in e["name"] for b in BAD) and not e["needs_headers"]
        ]
        print(f"{src}: {len(items)} кандидатов")
        cands.extend(items)

    with cf.ThreadPoolExecutor(max_workers=32) as ex:
        good = [r for r in ex.map(alive, cands) if r]
    print(f"отвечают: {len(good)}")

    best = {}
    for item in good:
        key = dedupe_key(item)
        cur = best.get(key)
        if cur is None or quality(item["name"]) > quality(cur["name"]):
            best[key] = item

    print(f"каналов в итоге: {len(best)}")

    logos = {}
    try:
        _, _, data = get(LOGOS, timeout=30, limit=64 << 20)
        for entry in json.loads(data.decode("utf-8", "replace")):
            cid = entry.get("channel")
            url = entry.get("url")
            if not cid or not url:
                continue
            score = 0
            if "1080" in url:
                score = 3
            elif "720" in url:
                score = 2
            elif "480" in url or "576" in url:
                score = 1
            if cid not in logos or score > logos[cid][1]:
                logos[cid] = (url, score)
    except Exception as exc:  # noqa: BLE001
        print(f"логотипы не загрузились: {exc}")

    def logo_for(item):
        cid = item["attrs"].get("tvg-id", "").split("@")[0].lower()
        if cid in logos:
            return logos[cid][0]
        return item["attrs"].get("tvg-logo", "")

    def order(key):
        name = display_name(best[key])
        if name in MAIN_ORDER:
            return (0, MAIN_ORDER.index(name), name)
        return (1, 0, name.lower())

    lines = ["#EXTM3U"]
    for key in sorted(best, key=order):
        item = best[key]
        name = display_name(item)
        group = GROUP_MAIN if name in MAIN_ORDER else GROUP_OTHER
        tvg = item["attrs"].get("tvg-id") or key
        lines.append(
            f'#EXTINF:-1 tvg-id="{tvg}" tvg-logo="{logo_for(item)}" '
            f'group-title="{group}", {name}'
        )
        lines.append(item["url"])

    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"записано в {OUT}")


if __name__ == "__main__":
    main()
