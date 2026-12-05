#!/usr/bin/env python3
"""
topics.py — 澎湖資訊的主題分類（以標題關鍵詞歸類，一則可屬多類）。

分類沿用「澎湖觀察」儀表板的 9 個主題名稱；關鍵詞是重新擬定的（原本的規則已找不到），
所以跟舊儀表板的歷史數字不能直接相加或比較。規則改了就改 RULES_VERSION，
重跑 apply 會整批覆寫，不會殘留舊標籤。

用法：
  python topics.py --apply data/            # 幫 data/*.json 每一筆加上 topics / topics_ver
  python topics.py --report data/           # 只看各主題的分布，不寫檔
"""
import argparse, glob, json, os, re, sys
from collections import Counter

RULES_VERSION = "2026-12-04.v2"

RULES = {
    "交通運輸": ["航班", "班機", "機位", "訂位", "船班", "交通船", "客輪", "渡輪", "航線", "臺華輪", "台華輪",
               "公車", "機場", "航空", "立榮", "華信", "遠航", "加班機", "加開", "碼頭", "客運", "接駁",
               "租車", "機車出租", "跨海大橋", "停航", "封閉", "改降",
               # 2026-12-04 補充
               "道路", "施工", "路平", "路面", "停車", "車禍", "肇事", "壅塞", "交通管制", "航廈", "船席"],
    "節慶活動": ["花火節", "馬拉松", "音樂節", "嘉年華", "慶典", "燈會", "路跑", "跨年", "藝術節", "文化節",
               "海上花火", "鐵人", "賽事", "市集", "演唱會", "開幕", "園遊會", "春節", "中元", "普渡", "廟會",
               # 2026-12-04 補充
               "花火", "元宵", "展演", "音樂會", "成果展", "寫生", "競賽", "選拔", "報名", "節慶", "遶境"],
    "餐飲美食": ["美食", "餐廳", "小吃", "海鮮", "仙人掌冰", "黑糖糕", "鮮魚湯", "早餐", "咖啡", "甜點", "伴手禮",
               "名產", "火鍋", "手搖", "必吃", "餐酒", "冰品", "麵店", "料理", "魚丸", "海產",
               # 2026-12-04 補充
               "干貝醬", "花生酥", "風茹茶", "攤商", "夜市"],
    "政策補助": ["補助", "津貼", "補貼", "獎勵", "優惠", "減免", "預算", "條例", "修法", "核銷", "獎助", "振興",
               "申請", "公告", "徵件", "招標", "徵求", "財劃法", "國旅", "旅遊補助", "住宿補助",
               # 2026-12-04 補充
               "縣府", "縣政府", "自治條例", "標案", "採購", "決算", "租金", "貸款"],
    "景點地景": ["景點", "景觀", "地景", "玄武岩", "雙心", "石滬", "燈塔", "夕陽", "沙灘", "古蹟", "步道", "海灘",
               "賞鳥", "觀光", "遊客", "旅遊", "古厝", "天后宮", "廣場", "公園", "路廊", "牌匾", "世界最美",
               # 2026-12-04 補充
               "國家風景區", "風景區", "澎管處", "海灣", "海岸", "潮間帶", "秘境", "聚落"],
    "地方治理": ["縣長", "議會", "議員", "選舉", "立委", "里長", "鄉長", "施政", "治安", "詐騙", "阻詐", "消防",
               "毒品", "查獲", "衛生局", "稅務", "停水", "停電", "副縣長",
               # 2026-12-04 補充
               "市長", "鄉公所", "市公所", "公所", "代表會", "議長", "候選人", "投票", "開票", "當選", "連任",
               "警察局", "環保局", "文化局", "教育處", "工務處", "社會處", "判決", "起訴", "聲押"],
    "海上活動": ["潛水", "水上摩托車", "獨木舟", "SUP", "衝浪", "帆船", "遊艇", "海釣", "夜釣", "立槳", "出海",
               "賞鯨", "浮潛", "漁船", "漁業", "漁民", "漁港", "刺網", "捕撈", "海域", "海巡", "海上",
               # 2026-12-04 補充
               "跳島", "浮具", "水上活動", "救生", "溺"],
    "氣候季節": ["颱風", "強風", "季風", "大浪", "浪高", "豪雨", "寒流", "氣象", "低溫", "海象", "濃霧", "高溫",
               "梅雨", "風力", "特報", "大潮", "颱風假",
               # 2026-12-04 補充
               "東北季風", "降雨", "停班停課", "紫外線"],
    "住宿": ["民宿", "旅館", "飯店", "住宿", "訂房", "房價", "旅宿", "露營", "客房", "旅宿業",
               # 2026-12-04 補充
               "入住", "房型", "空房", "歇業", "星級"],
}

# 儀表板「步調」圖用的三組關鍵詞（交通運輸／中斷事件／住宿）
DISRUPT = ["停航", "取消", "延誤", "延航", "停飛", "中斷", "改降", "停駛", "受天候影響"]

_COMPILED = {t: re.compile("|".join(re.escape(k) for k in ks), re.I) for t, ks in RULES.items()}
_DISRUPT = re.compile("|".join(re.escape(k) for k in DISRUPT))


def classify(title, summary=""):
    """回傳命中的主題清單（可多個，可為空）。
    標題命中一律算；只在摘要命中的，要命中 2 個詞以上才算，避免摘要的無關字把文章拉走。"""
    title = title or ""
    hit = [t for t, rx in _COMPILED.items() if rx.search(title)]
    if summary:
        for t, rx in _COMPILED.items():
            if t not in hit and len(rx.findall(summary)) >= 2:
                hit.append(t)
    return hit


def is_disruption(title):
    return bool(_DISRUPT.search(title or ""))


def _day_files(d):
    return sorted(glob.glob(os.path.join(d, "[0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9].json")))


def apply(data_dir):
    n = 0
    for f in _day_files(data_dir):
        doc = json.load(open(f, encoding="utf-8"))
        for it in doc["items"]:
            it["topics"] = classify(it["title"], it.get("summary", ""))
            it["topics_ver"] = RULES_VERSION
            n += 1
        tmp = f + ".tmp"
        json.dump(doc, open(tmp, "w", encoding="utf-8"), ensure_ascii=False, indent=2)
        os.replace(tmp, f)
    return n


def report(items):
    for st in sorted({i["source_type"] for i in items}):
        sub = [i for i in items if i["source_type"] == st]
        c = Counter(t for i in sub for t in classify(i["title"]))
        hit = sum(1 for i in sub if classify(i["title"], i.get("summary", "")))
        print(f"{st}：{len(sub)} 筆，至少命中一個主題 {hit}（{hit / len(sub):.0%}）")
        print("   ", dict(c.most_common()))


def main():
    ap = argparse.ArgumentParser()
    g = ap.add_mutually_exclusive_group(required=True)
    g.add_argument("--apply", metavar="DIR")
    g.add_argument("--report", metavar="DIR")
    a = ap.parse_args()
    if a.apply:
        print(f"已標註 {apply(a.apply)} 筆（規則版本 {RULES_VERSION}）")
    else:
        items = []
        for f in _day_files(a.report):
            items += json.load(open(f, encoding="utf-8"))["items"]
        report(items)


if __name__ == "__main__":
    sys.exit(main())
