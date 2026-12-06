#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""只更新人氣池（影片 + 部落格），不動每日檔。適合影片/部落格來源補抓。

    .venv/bin/python build_pool.py            # 影片與部落格都補
    .venv/bin/python build_pool.py --only video
    .venv/bin/python build_pool.py --only blog
"""
import argparse
import collections
import json
import os

import penghu_daily as p

DATA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--only", choices=["video", "blog"])
    ap.add_argument("--enrich", action="store_true",
                    help="補抓影片時長與精確發佈日（只抓缺資料的，較慢）")
    ap.add_argument("--classify-only", action="store_true",
                    help="不重抓，只把現有 pool.json 的影片補上分類／時長")
    ap.add_argument("--days", type=int, default=None, help="影片回溯天數（預設 CFG）")
    a = ap.parse_args()

    if a.enrich:
        path = os.path.join(DATA, "pool.json")
        doc = json.load(open(path, encoding="utf-8"))
        todo = [i for i in doc.get("items", []) if i["source_type"] == "video"
                and (i.get("extra") or {}).get("duration") is None]
        print(f"待補 {len(todo)} 支", flush=True)
        for n, it in enumerate(todo, 1):
            vid = (it.get("extra") or {}).get("video_id")
            if not vid:
                continue
            m = p.safe(p.yt_watch_meta, vid)
            if m:
                ex = it.setdefault("extra", {})
                if m.get("duration"):
                    ex["duration"] = m["duration"]
                if m.get("pub"):
                    it["published_at"] = m["pub"].isoformat(timespec="seconds")
                    ex["date_prec"] = "exact"
                if m.get("views"):
                    ex["views"] = m["views"]
            if n % 10 == 0:
                print(f"  {n}/{len(todo)}", flush=True)
            p.time.sleep(0.4)
        p.write_pool(path, doc.get("items", []))
        print("補完，接著分類", flush=True)

    if a.classify_only:
        doc = json.load(open(os.path.join(DATA, "pool.json"), encoding="utf-8"))
        pool = p.write_pool(os.path.join(DATA, "pool.json"), doc.get("items", []))
        print("分類完成：", pool["stats"]["video"], flush=True)
        return

    items = []
    if a.only in (None, "video"):
        seed = p.collect_seed_video()
        print(f"種子影片 {len(seed)} 支", flush=True)
        pop = p.collect_popular_video(a.days)
        print(f"熱門搜尋影片 {len(pop)} 支", flush=True)
        ch = p.collect_channel_video()
        print(f"頻道白名單影片 {len(ch)} 支", flush=True)
        items += seed + pop + ch
    if a.only in (None, "blog"):
        blogs = p.collect_popular_blog()
        print(f"部落格 {len(blogs)} 篇", flush=True)
        items += blogs

    pool = p.write_pool(os.path.join(DATA, "pool.json"), items)
    c = collections.Counter(i["source_type"] for i in pool["items"])
    print(f"人氣池：影片 {c['video']} 支、部落格 {c['blog']} 篇（合計 {len(pool['items'])}）", flush=True)
    if p.ERRORS:
        print(f"有 {len(p.ERRORS)} 次請求失敗，最後一筆：{p.ERRORS[-1][:120]}", flush=True)


if __name__ == "__main__":
    main()