"""いま更新するかを決める。GitHub の予定は何時間も遅れて届くので、予定はたくさん入れておき、届いたときに時刻を見て決める。
使い方：python when.py price  /  python when.py mercari   （ボタンや変更で動いたときは、いつでも更新する）"""
import json
import os
import sys
from datetime import datetime, time, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
JST = timezone(timedelta(hours=9))
OPEN, CLOSE = time(8, 0), time(11, 50)          # 相場表をこまめに更新する時間帯
GAP = timedelta(minutes=30)                     # 店のページは、これより短い間隔で読まない
HOLD_FROM, HOLD_TO = time(8, 45), time(10, 45)  # この間に届いた1回が待っていて、並び始める前の 10:45 にもう一度更新する
MERCARI_FROM = time(4, 0)                       # メルカリは、この時刻をすぎて最初に届いた1回だけ


def price(now, last):
    """last = 最後に読んだ（読もうとした）時刻"""
    if OPEN <= now.time() < CLOSE:
        return last is None or now - last >= GAP
    if now.time() >= CLOSE:                     # 朝に1回も更新できなかった日だけ、昼すぎでも更新する
        return last is None or last < datetime.combine(now.date(), OPEN, JST)
    return False


def hold(now, held):
    """10:45 まで待つ秒数。待たないときは 0（1日に1回だけ）"""
    if held == now.date().isoformat() or not HOLD_FROM <= now.time() < HOLD_TO:
        return 0
    return int((datetime.combine(now.date(), HOLD_TO, JST) - now).total_seconds())


def mercari(now, last):
    return now.time() >= MERCARI_FROM and (last is None or last < datetime.combine(now.date(), MERCARI_FROM, JST))


def load(name):
    p = os.path.join(HERE, name)
    return json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}


def main(kind):
    now, tried = datetime.now(JST), load("tried.json")
    times = [datetime.fromisoformat(tried["at"])] if tried.get("at") else []
    wait = 0
    if kind == "price":
        at = load("data.json").get("updated_at")
        times += [datetime.fromisoformat(at).replace(tzinfo=JST)] if at else []
    else:
        times += [datetime.fromisoformat(v["at"]) for v in load("mercari-avg.json").values()]
    last = max(times, default=None)
    if os.environ.get("GITHUB_EVENT_NAME") == "schedule":
        go = price(now, last) if kind == "price" else mercari(now, last)
        wait = hold(now, tried.get("hold")) if kind == "price" else 0
    else:
        go = True
    if go:
        tried["at"] = now.isoformat(timespec="seconds")
    if wait:
        tried["hold"] = now.date().isoformat()
    json.dump(tried, open(os.path.join(HERE, "tried.json"), "w"))
    print(f"いま {now:%H:%M}、前回 {last:%m/%d %H:%M}。" if last else f"いま {now:%H:%M}。", "更新します" if go else "今回は更新しません",
          f"（{wait // 60} 分後にもう一度）" if wait else "")
    if os.environ.get("GITHUB_OUTPUT"):
        with open(os.environ["GITHUB_OUTPUT"], "a") as f:
            f.write(f"go={'true' if go else 'false'}\nhold={wait}\n")


if __name__ == "__main__":
    main(sys.argv[1])
