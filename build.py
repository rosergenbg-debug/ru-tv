#!/usr/bin/env python3
"""Собирает плейлист российских каналов, которые открываются снаружи РФ.

Что делает:
  1. Берёт официальный список каналов iptv-org для России.
  2. Выбрасывает записи с пометками [Geo-blocked] и [Not 24/7].
  3. Выбрасывает записи, которым нужны особые заголовки (EXTVLCOPT/KODIPROP) —
     телевизор их не отправит.
  4. Проверяет каждый поток запросом: жив ли он и отдаёт ли видео снаружи РФ.
  5. Оставляет по одному (лучшему по качеству) адресу на канал.
  6. Пишет ru.m3u с логотипами каналов.
"""

import concurrent.futures as cf
import re
import urllib.error
import urllib.request

SRC = "https://iptv-org.github.io/iptv/countries/ru.m3u"
LOGOS = "https://iptv-org.github.io/api/logos.json"
UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
)
BAD = ("[Geo-blocked]", "[Not 24/7]")
OUT = "ru.m3u"


def get(url, timeout=10, limit=1 << 20):
    req = urllib.request.Request(
        url, headers={"User-Agent": UA, "Accept": "*/*"}
    )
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
    """Возвращает высоту кадра из названия, 0 если не указана."""
    m = re.search(r"\((\d{3,4})[pi]\)", name)
    return int(m.group(1)) if m else 0


def channel_id(item):
    tvg = item["attrs"].get("tvg-id", "")
    if tvg:
        return tvg.split("@")[0].strip().lower()
    base = re.sub(r"\(\d{3,4}[pi]\)", "", item["name"])
    return base.strip().lower()


def alive(item):
    """Проверяет, что поток отвечает 200 и отдаёт HLS/видео."""
    try:
        status, ctype, data = get(item["url"], timeout=8, limit=65536)
    except Exception:
        return None
    if status != 200:
        return None
    if b"#EXTM3U" in data:
        return item
    if ("video" in ctype or "octet-stream" in ctype) and len(data) > 2000:
        return item
    return None


def main():
    _, _, raw = get(SRC, timeout=30, limit=16 << 20)
    text = raw.decode("utf-8", "replace")

    cands = [
        e
        for e in parse(text)
        if not any(b in e["name"] for b in BAD) and not e["needs_headers"]
    ]
    print(f"кандидатов после фильтра: {len(cands)}")

    with cf.ThreadPoolExecutor(max_workers=24) as ex:
        good = [r for r in ex.map(alive, cands) if r]
    print(f"из них отвечают: {len(good)}")

    best = {}
    for item in good:
        key = channel_id(item)
        cur = best.get(key)
        if cur is None or quality(item["name"]) > quality(cur["name"]):
            best[key] = item

    print(f"каналов в итоге: {len(best)}")

    logos = {}
    try:
        _, _, data = get(LOGOS, timeout=30, limit=64 << 20)
        import json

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

    lines = [
        '#EXTM3U',
    ]
    for key in sorted(best, key=lambda k: best[k]["name"].lower()):
        item = best[key]
        logo = logos.get(key, ("", 0))[0]
        tvg = item["attrs"].get("tvg-id") or key
        lines.append(
            f'#EXTINF:-1 tvg-id="{tvg}" tvg-logo="{logo}" group-title="Русские", {item["name"]}'
        )
        lines.append(item["url"])

    with open(OUT, "w", encoding="utf-8") as fh:
        fh.write("\n".join(lines) + "\n")
    print(f"записано в {OUT}")


if __name__ == "__main__":
    main()
