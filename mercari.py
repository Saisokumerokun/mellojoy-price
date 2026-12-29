"""買取店に価格がない商品だけ、メルカリで直近3日間に売れた新品の平均から手取りを出し、mercari-avg.json に書く

手取り ＝ 平均 − 手数料10% − 送料600円
・ログインはしない。検索ページと商品ページを、1ページずつ間をあけて開き、見えている文字だけを読む。1日1回だけ
・残すのは平均と件数だけ。出品者の名前・写真・文章は残さない
・「◯日前」は最後に動いた時刻。売れた日はメルカリに出ないので、これで直近3日かを決める
・中古・まとめ売り・空箱などは数えない。3件以上あるときは、まん中の値から大きく外れたものも除く
"""
import json
import os
import re
import sys
import unicodedata
from datetime import datetime, timedelta, timezone
from statistics import median
from urllib.parse import quote

HERE = os.path.dirname(os.path.abspath(__file__))
JST = timezone(timedelta(hours=9))
BASE = os.environ.get("MERCARI_URL", "https://jp.mercari.com")
DAYS, FEE, POSTAGE = 3, 0.10, 600
OPEN_MAX = 9        # 1商品につき開くページの上限
SHOW = os.environ.get("SHOW") == "1"
SET = re.compile(r"まとめ|セット|[2-9二三四五]\s*(点|個|種|箱|つ|BOX|box)|\d{2,}\s*(点|個|種)|空き?箱|箱のみ|チャーム|福袋|大量|風|専用|コンプ|全種")
USED = re.compile(r"中古|開封済|開封品|訳あり|汚れ|破れ|ボロ|難あり")


def norm(s):
    return re.sub(r"\s+", " ", unicodedata.normalize("NFKC", s or "")).strip()


def wanted(t, title):
    title = norm(title)
    if not re.search(t["in"], title) or (t.get("out") and re.search(t["out"], title)):
        return False
    return not USED.search(title) and (bool(t.get("set")) or not SET.search(title))


def days_ago(text):
    m = re.search(r"(\d+)\s*(秒|分|時間|日|週間|か月|ヶ月|カ月|年)前", text)
    if not m:
        return None
    return int(m[1]) if m[2] == "日" else 0 if m[2] in ("秒", "分", "時間") else 99


def read_item(text, title):
    """商品ページの文字から（価格, 何日前, 新品か）"""
    text = unicodedata.normalize("NFKC", text)
    text = text.split("この商品を見ている人")[0]
    head = norm(title).split(" ")[0]
    part = text[max(0, text.find(head)):]
    m = re.search(r"¥\s*([\d,]+)", part)
    return (int(m[1].replace(",", "")) if m else None, days_ago(text), bool(re.search(r"商品の状態\s*新品、未使用", text)))


def average(prices):
    """外れた値を除いた平均。戻り値（平均, 使った件数）"""
    if len(prices) >= 3:
        mid = median(prices)
        prices = [p for p in prices if 0.6 * mid <= p <= 1.6 * mid]
    return (sum(prices) / len(prices), len(prices)) if prices else (None, 0)


def net(avg):
    return round(avg * (1 - FEE) - POSTAGE)


def read(page, t):
    q = f"{BASE}/search?keyword={quote(t['q'])}&sort=created_time&order=desc&status=sold_out&item_condition_id=1"
    res = page.goto(q, wait_until="domcontentloaded", timeout=45000)
    if res and res.status >= 400:
        raise RuntimeError(f"サイトの返事 {res.status}")
    try:
        page.wait_for_selector('main a[href^="/item/"]', timeout=15000)
    except Exception:
        if re.search("見つかりません|ありません", page.inner_text("main")):
            return []
        raise RuntimeError("検索結果が出ない")
    page.wait_for_timeout(1200)
    for _ in range(3):
        page.mouse.wheel(0, 1500)
        page.wait_for_timeout(500)
    cards = page.eval_on_selector_all('main a[href^="/item/"]', "a=>a.map(x=>[x.getAttribute('href'), x.textContent+' '+[...x.querySelectorAll('img')].map(y=>y.alt).join(' ')])")
    links = list(dict.fromkeys(h for h, x in cards if wanted(t, x)))
    prices, late = [], 0
    if SHOW:
        print(f"  検索 {len(set(h for h, _ in cards))} 件、名前が合う {len(links)} 件", flush=True)
    for h in links[:OPEN_MAX]:
        page.goto(BASE + h, wait_until="domcontentloaded", timeout=45000)
        try:
            page.wait_for_function("() => document.querySelector('h1') && /商品の状態/.test(document.querySelector('main').innerText)", timeout=15000)
        except Exception:
            continue
        page.wait_for_timeout(1500)
        title = page.inner_text("h1")
        price, days, new = read_item(page.inner_text("main"), title)
        ok = bool(price and 300 <= price <= 100000 and new and days is not None and days <= DAYS and wanted(t, title))
        if SHOW:
            print("  ", "○" if ok else "×", price, days, "新品" if new else "中古", re.sub(r"\S*様", "〇様", norm(title))[:70], flush=True)
        if ok:
            prices.append(price)
        late = 0 if ok or days is None or days <= DAYS else late + 1
        if late >= 5:
            break
    return prices


def main():
    from playwright.sync_api import sync_playwright
    now = datetime.now(JST)
    out_path = os.path.join(HERE, "mercari-avg.json")
    before = json.load(open(out_path, encoding="utf-8")) if os.path.exists(out_path) else {}
    want = json.load(open(os.path.join(HERE, "mercari.json"), encoding="utf-8"))
    only = os.environ.get("ONLY", "").strip()       # 1商品だけ読み直すとき用
    want = [t for t in want if not only or t["name"] == only]
    out, bad = {}, 0
    with sync_playwright() as p:
        exe = os.environ.get("CHROME")
        browser = p.chromium.launch(executable_path=exe) if exe else p.chromium.launch(channel="chrome")
        page = browser.new_page(locale="ja-JP", timezone_id="Asia/Tokyo")
        for t in want:
            if bad >= 4:        # 続けて読めないときは、断られたとみなしてやめる
                break
            try:
                prices = read(page, t)
                bad = 0
            except Exception as e:
                bad += 1
                print(f"{t['name']}：読めませんでした（{type(e).__name__}: {str(e).splitlines()[0][:100]}）", flush=True)
                continue
            avg, n = average(prices)
            out[t["name"]] = {"at": now.isoformat(timespec="seconds"), "net": net(avg) if n else None, "count": n}
            print(f"{t['name']}：" + (f"{n} 件の平均 {round(avg):,} 円 → 手取り {net(avg):,} 円" if n else "直近3日間に新品の売り切れなし"), flush=True)
        browser.close()
    for name, v in before.items():      # 今回読めなかった商品は、3日前までの値を残す
        if name not in out and now - datetime.fromisoformat(v["at"]) <= timedelta(days=DAYS):
            out[name] = v
    json.dump(out, open(out_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    return 1 if bad >= 4 else 0


if __name__ == "__main__":
    sys.exit(main())
