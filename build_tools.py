#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""澎湖旅遊資訊工具：抓天氣、海況（免金鑰），有 CWA_API_KEY 時再補潮汐。

    .venv/bin/python build_tools.py        # 產出 data/tools.json

資料來源：
- 天氣／海況：Open-Meteo（馬公 23.57N, 119.58E，免費、免金鑰）
- 潮汐：中央氣象署開放資料 F-A0021-001（需環境變數 CWA_API_KEY）
- 航班／船班：官方即時查詢頁（本工具提供連結，不代抓，避免延誤資訊誤導）
"""
import json
import os
import re
import time
import urllib.parse
from datetime import datetime, date, timedelta, timezone

try:
    import requests
except ImportError:
    requests = None

TW_TZ = timezone(timedelta(hours=8))


def _now():
    """統一用台灣時間，避免在 UTC 機器（如 GitHub Actions）產出錯誤時戳。"""
    return datetime.now(TW_TZ)


ENV_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), ".env")


def load_env(path=None):
    """讀專案根目錄的 .env（KEY=VALUE）；已存在的環境變數優先，不會被覆蓋。"""
    path = path or ENV_FILE
    if not os.path.exists(path):
        return
    for line in open(path, encoding="utf-8"):
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k, v = k.strip(), v.strip().strip('"').strip("'")
        if k and v and not os.getenv(k):
            os.environ[k] = v


load_env()

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "data", "tools.json")
LAT, LON = 23.5667, 119.5833          # 馬公
TZ = "Asia%2FTaipei"

WX = {0: "晴", 1: "晴時多雲", 2: "多雲", 3: "陰", 45: "有霧", 48: "霧淞",
      51: "毛毛雨", 53: "小雨", 55: "雨", 61: "小雨", 63: "雨", 65: "大雨",
      66: "凍雨", 67: "凍雨", 71: "小雪", 73: "雪", 75: "大雪", 77: "雪粒",
      80: "陣雨", 81: "陣雨", 82: "強陣雨", 85: "陣雪", 86: "陣雪",
      95: "雷雨", 96: "雷雨冰雹", 99: "強雷雨"}

WD = "一二三四五六日"

LINKS = [
    ("澎湖機場 即時航班", "https://www.mkport.gov.tw/"),
    ("布袋／高雄—馬公船班（航港局）", "https://www.mkport.gov.tw/PassengerShip/Schedule?SiteId=1&NodeId=610"),
    ("中央氣象署 澎湖潮汐預報", "https://www.cwa.gov.tw/V8/C/M/tide.html"),
    ("澎湖縣政府 開放資料", "https://opendata.penghu.gov.tw/"),
]


UA = ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")


def get(url, **kw):
    if requests is None:
        return None
    try:
        hdr = {"User-Agent": UA}
        hdr.update(kw.pop("headers", {}) or {})
        r = requests.get(url, timeout=20, headers=hdr, **kw)
        return r.json()
    except (requests.RequestException, ValueError):
        return None


def weather():
    d = get("https://api.open-meteo.com/v1/forecast?latitude=%s&longitude=%s"
            "&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max,"
            "wind_speed_10m_max,wind_gusts_10m_max,weather_code&timezone=%s&forecast_days=7"
            % (LAT, LON, TZ))
    if not d or "daily" not in d:
        return {}
    out = {}
    dl = d["daily"]
    for i, day in enumerate(dl["time"]):
        out[day] = {
            "tmax": dl["temperature_2m_max"][i],
            "tmin": dl["temperature_2m_min"][i],
            "pop": dl["precipitation_probability_max"][i],
            "wind": dl["wind_speed_10m_max"][i],
            "gust": dl["wind_gusts_10m_max"][i],
            "code": dl["weather_code"][i],
            "text": WX.get(dl["weather_code"][i], "—"),
        }
    return out


def marine():
    d = get("https://marine-api.open-meteo.com/v1/marine?latitude=%s&longitude=%s"
            "&daily=wave_height_max,wave_period_max&timezone=%s&forecast_days=7"
            % (LAT, LON, TZ))
    if not d or "daily" not in d:
        return {}
    out = {}
    dl = d["daily"]
    for i, day in enumerate(dl["time"]):
        out[day] = {"wave": dl["wave_height_max"][i], "period": dl["wave_period_max"][i]}
    return out


def tide():
    """中央氣象署 F-A0021-001：澎湖馬公滿潮／乾潮。需要 CWA_API_KEY。"""
    key = os.getenv("CWA_API_KEY")
    if not key:
        return {"ok": False, "reason": "未設定 CWA_API_KEY（中央氣象署開放資料金鑰）", "items": [], "days": []}
    q = urllib.parse.urlencode({"Authorization": key, "format": "JSON",
                                "LocationName": "澎湖縣馬公市"})
    d = get("https://opendata.cwa.gov.tw/api/v1/rest/datastore/F-A0021-001?" + q)
    if not d or str(d.get("success")).lower() != "true":
        return {"ok": False, "reason": "潮汐資料暫時取不到", "items": [], "days": []}

    flat = {}
    try:
        for fc in d["records"]["TideForecasts"]:
            loc = fc["Location"]
            name = loc.get("LocationName", "")
            if "馬公" not in name and "澎湖" not in name:
                continue
            for daily in loc.get("TimePeriods", {}).get("Daily", []):
                day = daily["Date"]
                for t in daily.get("Time", []):
                    hhmm = str(t["DateTime"])[11:16]
                    big = str(daily.get("TideRange", "")) == "大"
                    flat.setdefault(day, {"date": day, "range": "大潮" if big else "小潮",
                                          "times": []})["times"].append({
                        "time": hhmm,
                        "type": str(t.get("Tide", "")),
                        "height": (t.get("TideHeights") or {}).get("AboveLocalMSL"),
                    })
    except (KeyError, IndexError, TypeError):
        return {"ok": False, "reason": "潮汐資料格式不符", "items": [], "days": []}

    days = []
    for day in sorted(flat):
        row = flat[day]
        row["times"].sort(key=lambda x: x["time"])
        days.append(row)
    today = date.today().isoformat()
    days = [d for d in days if d["date"] >= today][:3]
    items = []
    for row in days:
        for t in row["times"]:
            items.append({"date": row["date"], "time": t["time"], "type": t["type"],
                          "height": t["height"]})
    return {"ok": bool(days), "reason": "" if days else "查無澎湖測站資料",
            "site": "澎湖縣馬公市", "days": days, "items": items}


TDX_TOKEN = "https://tdx.transportdata.tw/auth/realms/TDXConnect/protocol/openid-connect/token"
TDX_BOARD = "https://tdx.transportdata.tw/api/basic/v3/Ship/ShipLiveBoard"
TDX_SCHED = "https://tdx.transportdata.tw/api/basic/v3/Ship/DailySchedule/%s"
PIERS = ("布袋", "馬公", "澎湖")
MAIN_ROUTES = ("BDMG-1", "BDMG-2", "KHMG")     # 布袋—馬公、布袋—馬公第三漁港、高雄—馬公


def _tdx_token():
    cid, sec = os.getenv("TDX_CLIENT_ID"), os.getenv("TDX_CLIENT_SECRET")
    if not cid or not sec or requests is None:
        return None
    try:
        r = requests.post(TDX_TOKEN, timeout=20, data={
            "grant_type": "client_credentials", "client_id": cid, "client_secret": sec})
        return r.json().get("access_token")
    except (requests.RequestException, ValueError):
        return None


def _zh(node, *keys):
    if isinstance(node, dict):
        for k in keys or ("Zh_tw", "ZhTw"):
            if node.get(k):
                return str(node[k])
        return ""
    return str(node or "")


def _is_main(port):
    return "馬公" in port or "澎湖" in port


def _tdx_get(url, tok, tries=3, wait=12):
    """TDX 免費方案有限流，遇到 message 就退避重試"""
    for i in range(tries):
        d = get(url, headers={"Authorization": "Bearer " + tok})
        if isinstance(d, dict) and not d.get("message"):
            return d
        if i < tries - 1:
            time.sleep(wait * (i + 1))
    return {}


def _live_rows(tok):
    """即時到離港：只留本島（布袋／高雄）與馬公之間的班次"""
    d = _tdx_get(TDX_BOARD + "?$format=JSON", tok)
    rows = d.get("ShipLiveBoardses") or d.get("ShipLiveBoards") or []
    out = []
    for port in rows if isinstance(rows, list) else []:
        pname = _zh(port.get("PortName"), "ZhTw", "Zh_tw")
        for kind, key in (("DepartureLiveBoards", "dep"), ("ArrivalLiveBoards", "arr")):
            for b in port.get(key) or []:
                other = (_zh(b.get("ArrivalPortName"), "ZhTw", "Zh_tw") if key == "dep"
                         else _zh(b.get("DeparturePortName"), "ZhTw", "Zh_tw"))
                origin, dest = (pname, other) if key == "dep" else (other, pname)
                if "馬公" not in origin + dest:
                    continue
                if not any(k in origin + dest for k in ("布袋", "高雄")):
                    continue
                dep = str(b.get("ActualDepartureTime") or b.get("EstimateDepartureTime")
                          or b.get("ScheduledDepartureTime") or "")[11:16]
                arr = str(b.get("ActualArrivalTime") or b.get("EstimateArrivalTime")
                          or b.get("ScheduledArrivalTime") or "")[11:16]
                st = _zh(b.get("DepartureRemark") if key == "dep" else b.get("ArrivalRemark")) or "—"
                cancel = _zh(b.get("CancelReason"))
                out.append({
                    "dir": "去程" if any(k in origin for k in ("布袋", "高雄")) else "回程",
                    "route": f"{origin.replace('澎湖港', '')}→{dest.replace('澎湖港', '')}",
                    "dep": dep, "arr": arr,
                    "ship": _zh(b.get("VesselName")),
                    "status": st + (f"（{cancel}）" if cancel else ""),
                    "note": _zh(b.get("ChangeNotice")),
                    "bad": any(k in st + cancel for k in ("取消", "停航", "延誤", "異動")),
                })
    seen, uniq = set(), []
    for r in out:
        k = (r["route"], r["dep"], r["ship"])
        if k in seen:
            continue
        seen.add(k)
        uniq.append(r)
    uniq.sort(key=lambda r: (r["dep"] or "99:99"))
    return uniq


def _schedule(tok, span=6):
    """定期班表：布袋／高雄—馬公（TDX DailySchedule；免費方案常被限流，取不到就略過）"""
    today = date.today().isoformat()
    limit = date.fromordinal(date.today().toordinal() + span).isoformat()
    out = []
    for rid in MAIN_ROUTES:
        d = _tdx_get(TDX_SCHED % rid + "?$format=JSON", tok, tries=2, wait=20)
        time.sleep(4)
        for s in d.get("DailySchedules") or []:
            day = str(s.get("Date") or "")[:10]
            if not (today <= day <= limit):
                continue
            for tt in s.get("TimeTables") or []:
                stops = tt.get("StopTimes") or []
                if len(stops) < 2:
                    continue
                a, b = stops[0], stops[-1]
                pa, pb = _zh(a.get("PortName")), _zh(b.get("PortName"))
                if not any(k in pa + pb for k in ("布袋", "高雄")) or "馬公" not in pa + pb:
                    continue
                out.append({"date": day,
                            "route": f"{pa.replace('澎湖港', '')}→{pb.replace('澎湖港', '')}",
                            "dep": a.get("DepartureTime") or a.get("ArrivalTime") or "",
                            "arr": b.get("ArrivalTime") or b.get("DepartureTime") or "",
                            "ship": _zh(s.get("ShipName"))})
    seen, uniq = set(), []
    for r in out:
        key = (r["date"], r["route"], r["dep"], r["arr"], r["ship"])
        if key in seen:
            continue
        seen.add(key)
        uniq.append(r)
    uniq.sort(key=lambda r: (r["date"], r["dep"]))
    return uniq[:20]


def ships():
    """TDX 即時船班＋定期班表：布袋／高雄—馬公。需要 TDX_CLIENT_ID / TDX_CLIENT_SECRET。"""
    tok = _tdx_token()
    if not tok:
        return {"ok": False, "reason": "未設定 TDX_CLIENT_ID／TDX_CLIENT_SECRET",
                "items": [], "schedule": []}
    live = _live_rows(tok)
    sched = _schedule(tok)
    if not live:                     # 限流時補抓一次即時看板
        time.sleep(6)
        live = _live_rows(tok)
    return {"ok": bool(live or sched),
            "reason": "" if (live or sched) else "TDX 查無澎湖航線資料",
            "updated_at": _now().strftime("%m-%d %H:%M"),
            "items": live[:12], "schedule": sched,
            "official": "https://www.motcmpb.gov.tw/ShipLane?SiteId=1&NodeId=611"}


TDX_AIR_DEP = ("https://tdx.transportdata.tw/api/basic/v2/Air/FIDS/Airport/"
               "Departure?AirportID=MZG&$format=JSON")
TDX_AIR_ARR = ("https://tdx.transportdata.tw/api/basic/v2/Air/FIDS/Airport/"
               "Arrival?AirportID=MZG&$format=JSON")


def _air_rows(tok, url, direction):
    """馬公機場即時航班（TDX FIDS）。免費方案常被限流，抓不到就回空 list。"""
    d = _tdx_get(url, tok, tries=2, wait=15)
    rows = []
    for k in ("Departures", "Arrivals", "FIDS"):
        if isinstance(d.get(k), list):
            rows = d[k]
            break
    out = []
    for r in rows[:10]:
        sched = str(r.get("ScheduleDepartureTime") or r.get("ScheduledTime")
                    or r.get("DepartureTime") or "")[:5]
        actual = str(r.get("ActualDepartureTime") or r.get("ActualTime")
                     or r.get("EstimatedTime") or "")[:5]
        other = (r.get("ArrivalAirportID") if direction == "dep"
                 else r.get("DepartureAirportID")) or ""
        out.append({"no": str(r.get("FlightNumber") or ""),
                    "to": other if isinstance(other, str) else "",
                    "sched": sched, "actual": actual,
                    "status": str(r.get("DepartureRemark") or r.get("ArrivalRemark")
                                  or r.get("Status") or "")})
    return [r for r in out if r["sched"] or r["no"]]


def air():
    """澎湖（馬公）機場即時航班；取不到時 ok=False，頁面改用官網連結。"""
    tok = _tdx_token()
    if not tok:
        return {"ok": False, "reason": "未設定 TDX 金鑰", "departures": [], "arrivals": []}
    dep = _air_rows(tok, TDX_AIR_DEP, "dep")
    time.sleep(3)
    arr = _air_rows(tok, TDX_AIR_ARR, "arr")
    return {"ok": bool(dep or arr),
            "reason": "" if (dep or arr) else "TDX 限流或查無航班資料",
            "updated_at": _now().strftime("%m-%d %H:%M"),
            "departures": dep, "arrivals": arr}


PH_PDF_PAGE = "https://www.phpto.gov.tw/home.jsp?id=29"


def _bus_pdfs():
    """車船處「各線公車時刻表」頁的 PDF 連結，依路線號與方向分類。

    回傳 {"21": {"0": url, "1": url, "total": url}}
    """
    out = {}
    try:
        r = requests.get(PH_PDF_PAGE, timeout=20, headers={"User-Agent": UA}, verify=False)
        html = r.text
    except requests.RequestException:
        return out
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
    except ImportError:
        return out
    for a in soup.find_all("a", href=True):
        href = a["href"]
        if "/userfiles/" not in href or ".pdf" not in href.lower():
            continue
        url = href if href.startswith("http") else "https://www.phpto.gov.tw" + href
        title = a.get_text(" ", strip=True)
        name = urllib.parse.unquote(href.rsplit("/", 1)[-1])
        if "總表" in name or "總表" in title:
            out.setdefault("_all", {})["total"] = url
            continue
        m = re.search(r"線\s*(\d{2})", name)
        if not m:
            continue
        key = m.group(1)
        d = "0" if title.replace(" ", "").startswith("馬公→") else "1"
        out.setdefault(key, {})[d] = url
    return out


TDX_BUS = "https://tdx.transportdata.tw/api/basic/v2/Bus"
BUS_TRIP = re.compile(r"\[(\d{1,2}:\d{2})([^\]]*)\]")


def _tdx_list(url, tok, tries=3, wait=10):
    """TDX 清單型端點（Bus）；429 時退避重試，取不到回空 list"""
    for i in range(tries):
        d = get(url, headers={"Authorization": "Bearer " + tok})
        if isinstance(d, list) and d:
            return d
        if i < tries - 1:
            time.sleep(wait * (i + 1))
    return []


def bus():
    """澎湖縣公車：TDX 路線班次（班次嵌在 Headsign 的 [HH:MM]）＋即時到站。

    注意：澎湖沒有 TDX Schedule／StopOfRoute 的班表資料，但每一趟車都是一個
    SubRoute，Headsign 內含發車時刻，例如「馬公→通梁[06:35]，返程[07:25]」。
    """
    tok = _tdx_token()
    if not tok:
        return {"ok": False, "reason": "未設定 TDX 金鑰", "routes": []}
    routes = _tdx_list(TDX_BUS + "/Route/City/PenghuCounty?$format=JSON", tok)
    if not routes:
        return {"ok": False, "reason": "TDX 限流，取不到澎湖公車路線", "routes": []}
    time.sleep(1.5)
    eta = _tdx_list(TDX_BUS + "/EstimatedTimeOfArrival/City/PenghuCounty?$format=JSON",
                    tok, tries=2, wait=8)

    live = {}
    for e in eta:
        m, st = e.get("StopCountDown"), e.get("StopStatus")
        if not isinstance(m, int) or m < 0 or st not in (0, None):
            continue
        nm = _zh(e.get("StopName"))
        k = (e.get("RouteID"), e.get("Direction"))
        if nm and (k not in live or m < live[k]["m"]):
            live[k] = {"s": nm, "m": m}

    pdfs = _bus_pdfs()
    out = []
    for r in routes:
        rid, name = r.get("RouteID"), _zh(r.get("RouteName"))
        dirs = {}
        for sr in r.get("SubRoutes") or []:
            hz = _zh(sr.get("Headsign"))
            mt = BUS_TRIP.search(hz)
            if not mt:
                continue
            d = sr.get("Direction")
            cur = dirs.setdefault(d, {"d": d,
                                      "from": _zh(sr.get("DepartureStopNameZh")),
                                      "to": _zh(sr.get("DestinationStopNameZh")),
                                      "trips": []})
            note = mt.group(2).strip()
            note = "假日停開" if "停開" in note else ""
            trip = [mt.group(1), note]
            if trip not in cur["trips"]:
                cur["trips"].append(trip)
        ds = []
        for k in sorted(dirs):
            v = dirs[k]
            if not v["trips"]:
                continue
            v["trips"].sort(key=lambda x: x[0])
            ds.append(v)
        if not ds and not pdfs.get(name):
            continue
        out.append({"id": rid, "name": name, "dirs": ds,
                    "pdfs": pdfs.get(name, {}),
                    "live": [live[(rid, d["d"])] for d in ds if (rid, d["d"]) in live][:2]})
    out.sort(key=lambda x: (len(x["name"]), x["name"]))
    return {"ok": bool(out),
            "reason": "" if out else "TDX 查無澎湖公車路線",
            "updated_at": _now().strftime("%m-%d %H:%M"),
            "routes": out,
            "official": "https://www.phpto.gov.tw/home.jsp?id=29"}


TT_BASE = "https://www.taiwantrip.com.tw/Frontend/Bustime/TimeTable/"
TT_ROUTES = [("R0031", "媽宮北環線"), ("R0060", "媽宮湖西線"),
             ("R0106", "媽宮澎南線"), ("R0112", "澎湖空港快線")]
TT_TIME = re.compile(r"^\d{1,2}:\d{2}$")


def twtrip():
    """台灣好行澎湖 4 線時刻表：直接解析官方時刻頁（不用點進『時刻與票價』）。

    時刻頁是伺服器端渲染：每個 tab-pane（平日 weekdays／假日 holiday）內有
    去程／回程各一張 table.t_schedule，欄位為 班次｜備註｜逐站時間。
    這裡只留發車時刻、到終點時刻與備註，足以判斷搭哪一班。
    """
    if requests is None:
        return {"ok": False, "reason": "缺 requests", "routes": []}
    out, errs = [], []
    for rid, name in TT_ROUTES:
        url = TT_BASE + rid
        html = ""
        for _ in range(2):
            try:
                r = requests.get(url, timeout=25, verify=False, headers={
                    "User-Agent": UA,
                    "Accept": "text/html,application/xhtml+xml",
                    "Accept-Language": "zh-TW,zh;q=0.9"})
                if r.status_code == 200 and "t_schedule" in r.text:
                    html = r.text
                    break
                errs.append("%s HTTP %s" % (rid, r.status_code))
            except Exception as e:
                errs.append("%s %s" % (rid, type(e).__name__))
            time.sleep(2)
        if not html:
            continue
        try:
            from bs4 import BeautifulSoup
            soup = BeautifulSoup(html, "html.parser")
        except Exception:
            continue
        dirs = []
        for pane in soup.select("div.tab-pane"):
            day = {"weekdays": "平日", "holiday": "假日"}.get(pane.get("id"))
            if not day:
                continue
            for t in pane.select("table.t_schedule"):
                head = t.find_previous(class_="schedule_head")
                ht = head.get_text(" ", strip=True) if head else ""
                to = ht.split("往", 1)[1].strip() if "往" in ht else ""
                trips = []
                for tr in t.select("tbody tr"):
                    tds = tr.find_all("td")
                    if len(tds) < 4:
                        continue
                    times = [td.get_text(strip=True) for td in tds[2:]]
                    times = [x for x in times if TT_TIME.match(x)]
                    if not times:
                        continue
                    note = "、".join(dict.fromkeys(
                        b["title"] for b in tr.select("[title]") if b.get("title")))
                    trips.append([times[0], times[-1], note])
                if not trips:
                    continue
                dirs.append({"d": 1 if "回程" in ht else 0, "day": day, "to": to,
                             "stops": len(t.select("thead th")) - 2,
                             "trips": trips})
        if not dirs:
            continue
        if {d["day"] for d in dirs} == {"平日"}:          # 只登平日＝每天同一張表
            for d in dirs:
                d["day"] = "每日"
        dirs.sort(key=lambda x: (x["day"], x["d"]))
        out.append({"id": rid, "name": name, "dirs": dirs,
                    "url": url,
                    "fare": "https://www.taiwantrip.com.tw/Frontend/Route/Select_p?RouteID=" + rid})
    return {"ok": bool(out),
            "reason": "" if out else ("台灣好行時刻表取不到" + (
                "（%s）" % "、".join(dict.fromkeys(errs)) if errs else "")),
            "updated_at": _now().strftime("%m-%d %H:%M"),
            "routes": out,
            "official": "https://www.taiwantrip.com.tw/Frontend/Route/Select_p?RouteID=R0031"}


def risk(day_wx, day_sea):
    """一句話的海象風險提示：澎湖的船班、浮潛、跳島都吃風浪"""
    if not day_wx or not day_sea:
        return ""
    wave, gust = day_sea.get("wave") or 0, day_wx.get("gust") or 0
    if wave >= 2.0 or gust >= 60:
        return "風浪偏大，船班可能停航，跳島與浮潛建議改期或先問業者。"
    if wave >= 1.5 or gust >= 45:
        return "風浪稍強，搭船易暈、浮潛能見度受影響，行程留點緩衝。"
    if (day_wx.get("pop") or 0) >= 60:
        return "降雨機率高，戶外行程備雨具，室內景點可先排。"
    return "海況平穩，適合跳島與水上活動。"


def _prev():
    try:
        return json.load(open(OUT, encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def main():
    wx, sea, td, sh = weather(), marine(), tide(), ships()
    fl = air()
    bs = bus()
    tt = twtrip()
    old = _prev()
    # TDX 免費方案限流很緊：這次抓不到就沿用上一次成功的船班，不要讓頁面空掉
    if not bs.get("ok"):
        prev = old.get("bus") or {}
        if prev.get("ok") and prev.get("routes"):
            bs = dict(prev, stale=True, reason=bs.get("reason", ""))
    if not sh.get("ok"):
        prev = old.get("ships") or {}
        if prev.get("ok") and (prev.get("items") or prev.get("schedule")):
            sh = dict(prev, stale=True, reason=sh.get("reason", ""))
    if not td.get("ok"):
        prev = old.get("tide") or {}
        if prev.get("ok") and prev.get("days"):
            td = dict(prev, stale=True)
    if not tt.get("ok"):
        pre = ((old.get("bus") or {}).get("trip") or {})
        if pre.get("routes"):
            tt = dict(pre, stale=True, note=tt.get("reason", ""))
    bs["trip"] = tt
    days = []
    for day in wx:
        d = date.fromisoformat(day)
        row = {"date": day, "weekday": "週" + WD[d.weekday()],
               "month_day": f"{d.month}/{d.day}"}
        row.update(wx[day])
        row.update(sea.get(day, {}))
        row["risk"] = risk(wx[day], sea.get(day, {}))
        days.append(row)
    snap = {
        "updated_at": _now().strftime("%Y-%m-%d %H:%M"),
        "place": "澎湖・馬公",
        "days": days,
        "tide": td,
        "ships": sh,
        "air": fl,
        "bus": bs,
        "links": [{"name": n, "url": u} for n, u in LINKS],
    }
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    with open(OUT, "w", encoding="utf-8") as f:
        json.dump(snap, f, ensure_ascii=False, indent=1)
    n_live, n_sched = len(sh.get("items") or []), len(sh.get("schedule") or [])
    print(f"已產出 {OUT}：{len(days)} 天預報、潮汐 {'有' if td['ok'] else '無'}"
          f"、船班 {'即時 %d 筆／班表 %d 班' % (n_live, n_sched) if sh['ok'] else '無（' + str(sh.get('reason')) + '）'}")


if __name__ == "__main__":
    main()