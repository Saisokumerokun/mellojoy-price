"""独自の相場表：買取店のページを読み、商品ごとの平均を data.json に書く

使い方： python make.py
・店のページは、ふつうのブラウザで開いて、画面に見えている文字だけを読む。1回につき数ページだけ
・受付停止中と書いてある商品も、載っている価格を使う（しるしは残す）
・店を読めなかったときは、前に読めた価格を KEEP_DAYS 日まで使う
・data.json に入れるのは平均だけ。店ごとの価格は入れない
"""
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
JST = timezone(timedelta(hours=9))
KEEP_DAYS = 2
MERCARI_DAYS = 3
MIN_ITEMS = 10      # これより少なければ、ページの形が変わったとみなして使わない
SHOPS = {
    "買取ルデヤ": {"url": os.environ.get("RUDEYA_URL", "https://kaitori-rudeya.com/category/detail/258"), "pages": False},
    "買取ホムラ": {"url": os.environ.get("HOMURA_URL", "https://kaitori-homura.com/products?keyword=Mellojoy"), "pages": True},
}
JAN = re.compile(r"(?<![0-9A-Za-z])(4[59]\d{11})(?!\d)")
YEN = re.compile(r"(?<![0-9,.])(?:¥\s*([1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{2,5})|([1-9]\d{0,2}(?:,\d{3})+|[1-9]\d{2,5})\s*円)")
STOP = re.compile(r"一時停止|受付停止|受付終了|買取停止|停止中")


def parse(text):
    """画面の文字から「JAN → その次に出てくる価格」を拾う。戻り値 {JAN: {price, stopped, name}}"""
    text = unicodedata.normalize("NFKC", text or "")
    blocks = []
    for m in JAN.finditer(text):
        last = blocks[-1] if blocks else None
        if last and last["jan"] == m.group(1) and not re.search("円|¥", text[last["start"]:m.start()]):
            last["end"] = m.end()
            continue
        blocks.append({"jan": m.group(1), "start": m.start(), "end": m.end()})
    out = {}
    for i, b in enumerate(blocks):
        stop_at = blocks[i + 1]["start"] if i + 1 < len(blocks) else len(text)
        part = text[b["end"]:min(stop_at, b["end"] + 700)]
        price = tail = None
        for m in YEN.finditer(part):
            if re.search(r"[+\-]\s*$", part[:m.start()]):       # 「店頭買取 +100円」は飛ばす
                continue
            price = int((m.group(1) or m.group(2)).replace(",", ""))
            lines = [s.strip() for s in part[m.end():].split("\n")]
            tail = next((s for s in lines if s and not re.fullmatch(r"\(?税込\)?", s)), "")
            break
        if not price or not 100 <= price <= 300000:
            continue
        stopped = bool(STOP.search(tail))
        if b["jan"] in out:
            out[b["jan"]]["stopped"] = out[b["jan"]]["stopped"] and stopped
            continue
        head = [s.strip() for s in text[max(0, b["start"] - 400):b["start"]].split("\n")]
        head = [s for s in head if re.search("mellojoy|メロジョイ", s, re.I)]
        name = re.sub(r"^(新品\s*)?Mellojoy\s*\(メロジョイ\)\s*", "", head[-1], flags=re.I) if head else ""
        out[b["jan"]] = {"price": price, "stopped": stopped, "name": name}
    return out


def read_shop(browser, shop):
    """店の一覧ページを開いて、見えている文字から価格を拾う。ページが分かれている店は「対象商品：◯件」がそろうまで読む"""
    page = browser.new_page(locale="ja-JP", timezone_id="Asia/Tokyo")
    items, total = {}, None
    try:
        for n in range(1, 11):
            url = shop["url"] + (f"&page={n}" if n > 1 else "")
            res = page.goto(url, wait_until="domcontentloaded", timeout=45000)
            if res and res.status >= 400:
                raise RuntimeError(f"店のサイトの返事 {res.status}")
            if shop["pages"]:     # 件数と商品の両方が出るまで待つ（画面の幅でページ送りの形が変わるので、そこは見ない）
                page.wait_for_function("() => /対象商品[：:]\\s*\\d+\\s*件/.test(document.body.innerText) && /4[59]\\d{11}[\\s\\S]*?\\d\\s*円/.test(document.body.innerText)", timeout=30000)
            else:
                page.wait_for_function("() => /4[59]\\d{11}[\\s\\S]*?\\d\\s*円/.test(document.body.innerText)", timeout=30000)
            text = page.inner_text("body")
            before = len(items)
            items.update({k: v for k, v in parse(text).items() if k not in items})
            if not shop["pages"]:
                break
            total = int(re.search(r"対象商品[：:]\s*(\d+)\s*件", text).group(1))
            if len(items) >= total or len(items) == before:
                break
    finally:
        page.close()
    if total and len(items) < total * 0.8:
        raise RuntimeError(f"{total} 件のうち {len(items)} 件しか読めない")
    return items


def key(s):
    return re.sub(r"\s+", "", unicodedata.normalize("NFKC", s or "")).lower()


def build(table, hand, shops, now, mercari=(), nets=None):
    """平均を出す。shops = {店名: {at, items}}。店の価格がない商品だけ、手書きの予想価格 → メルカリの手取り の順に使う"""
    rows, known, newest = [], set(), None
    fresh = {}
    for name, s in shops.items():
        at = datetime.fromisoformat(s["at"])
        if now - at <= timedelta(days=KEEP_DAYS):
            fresh[name] = s["items"]
            newest = max(newest or at, at)
    for t in table:
        known.update(t["jan"])
        cells = {}
        for name, items in fresh.items():
            found = [items[j] for j in t["jan"] if j in items]
            if t.get("sum"):        # 店では別々に買い取る組（石けん＋スポンジ）は、全部そろったときだけ足す
                if len(found) == len(t["jan"]):
                    cells[name] = {"price": sum(x["price"] for x in found), "stopped": any(x["stopped"] for x in found)}
            elif found:
                cells[name] = next((x for x in found if not x["stopped"]), found[0])
        avg = round(sum(c["price"] for c in cells.values()) / len(cells)) * t.get("times", 1) if cells else None    # times：公式の1つに、買取店の1箱が何箱入っているか
        rows.append({**t, "avg": avg, "cells": cells, "from": "店" if avg else ""})
    count = sum(1 for r in rows if r["avg"])
    for h in hand:
        if not h.get("price"):
            continue
        same = [r for r in rows if (h.get("code") and r["code"] == h["code"]) or (not h.get("code") and not r["code"] and key(r["name"]) == key(h["name"]))]
        for r in same:
            if not r["avg"]:
                r["avg"], r["from"] = h["price"], "手書き"
        if not same:
            rows.append({"code": h.get("code", ""), "name": h["name"], "list": None, "jan": [], "avg": h["price"], "cells": {}, "from": "手書き"})
    for m in mercari:       # mercari.py が1日1回書く手取り（直近3日間に売れた新品の平均 − 10% − 600円）
        v = (nets or {}).get(m["name"])
        if not v or not v.get("net") or v["net"] <= 0 or now - datetime.fromisoformat(v["at"]) > timedelta(days=MERCARI_DAYS):
            continue
        for code in m["code"]:
            same = [r for r in rows if (code and r["code"] == code) or (not code and not r["code"] and key(r["name"]) == key(m["name"]))]
            for r in same:
                if not r["avg"]:
                    r["avg"], r["from"] = v["net"], "メルカリ"
            if not same:
                rows.append({"code": code, "name": m["name"], "list": m["list"], "jan": [], "avg": v["net"], "cells": {}, "from": "メルカリ"})
    unknown = {}
    for name, items in fresh.items():
        for j, x in items.items():
            if j not in known:
                unknown.setdefault(j, x["name"])
    return rows, unknown, count, newest


def to_json(rows, at):
    out = []
    for r in rows:
        if not r["avg"] or (not r["code"] and len(key(r["name"])) < 5):
            continue
        out.append({"sku": r["code"] or None, "series": "", "item": r["name"], "official_price": r["list"],
                    "official_diff": r["avg"] - r["list"] if r["list"] else None, "overall_median": r["avg"], "sold_30d": 0, "cells": {}})
    return {"updated_at": at.astimezone(JST).strftime("%Y-%m-%dT%H:%M:%S"), "rows": out}


def load(name, default):
    p = os.path.join(HERE, name)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else default


def save(name, data):
    p = os.path.join(HERE, name)
    json.dump(data, open(p + ".tmp", "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    os.replace(p + ".tmp", p)


def main():
    from playwright.sync_api import sync_playwright
    now = datetime.now(JST)
    kept, bad = load("shops.json", {}), []
    with sync_playwright() as p:
        exe = os.environ.get("CHROME")
        browser = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch(channel="chrome")
        for name, shop in SHOPS.items():
            try:
                items = read_shop(browser, shop)
                if len(items) < MIN_ITEMS:
                    raise RuntimeError(f"価格が {len(items)} 件しか見つからない")
                kept[name] = {"at": now.isoformat(timespec="seconds"), "items": items}
                print(f"{name}：{len(items)} 件（受付停止中 {sum(x['stopped'] for x in items.values())} 件も価格を使う）")
            except Exception as e:
                bad.append(name)
                print(f"{name}：読めませんでした（{type(e).__name__}: {str(e).splitlines()[0][:120]}）。" + ("前の価格を使います" if name in kept else ""))
        browser.close()
    save("shops.json", kept)
    rows, unknown, count, newest = build(load("table.json", []), load("hand.json", []), kept, now, load("mercari.json", []), load("mercari-avg.json", {}))
    if count:
        save("data.json", to_json(rows, newest))
        print(f"相場表：{sum(1 for r in rows if r['avg'])} 件（うちメルカリの手取り {sum(r['from'] == 'メルカリ' for r in rows)} 件）")
    else:
        print("店の価格が1つもないので、前の相場表を残します")
    for j, n in unknown.items():
        print(f"表にない商品：{j} {n}")
    return 1 if len(bad) == len(SHOPS) else 0


if __name__ == "__main__":
    sys.exit(main())
