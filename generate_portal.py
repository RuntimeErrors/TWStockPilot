import os
import glob
import re
import shutil
from pathlib import Path
from datetime import datetime, timezone, timedelta
from typing import Optional
import requests
import json
import concurrent.futures
import sys

if hasattr(sys.stdout, 'reconfigure'):
    sys.stdout.reconfigure(encoding='utf-8')

# ==========================================
# 1. Configuration & Initialization
# ==========================================
TW_TZ = timezone(timedelta(hours=8))
now_str = datetime.now(TW_TZ).strftime("%Y-%m-%d %H:%M (UTC+8)")
report_dir = Path("reports")
report_dir.mkdir(exist_ok=True)

# ==========================================
# 2. Macro Data Fetching (FRED)
# ==========================================
def fetch_fred_data(series_id):
    """
    Fetches the latest value for a given FRED series ID.
    Includes a local cache mechanism for robustness.
    """
    cache_dir = Path("cache")
    cache_dir.mkdir(exist_ok=True)
    cache_file = cache_dir / "macro_cache.json"
    
    cache = {}
    if cache_file.exists():
        try:
            cache = json.loads(cache_file.read_text(encoding="utf-8"))
        except:
            pass

    # 1. Try FRED API if API key is provided
    api_key = os.environ.get("FRED_API_KEY")
    if api_key:
        api_url = f"https://api.stlouisfed.org/fred/series/observations?series_id={series_id}&api_key={api_key}&file_type=json&sort_order=desc&limit=1"
        try:
            res = requests.get(api_url, timeout=10)
            if res.status_code == 200:
                data = res.json()
                observations = data.get("observations", [])
                if observations:
                    obs = observations[0]
                    val_str = obs.get("value", "")
                    if val_str != "." and val_str != "":
                        val = float(val_str)
                        cache[series_id] = {"value": val, "date": obs.get("date"), "updated": datetime.now().isoformat()}
                        cache_file.write_text(json.dumps(cache, indent=2), encoding="utf-8")
                        return val
        except Exception as e:
            print(f"⚠️ FRED API error for {series_id}: {e}")

    # 2. Try fetching from FRED .txt link (lightweight scraping)
    url = f"https://fred.stlouisfed.org/data/{series_id}.txt"
    headers = {
        'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
        'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8',
        'Accept-Language': 'en-US,en;q=0.5'
    }
    try:
        res = requests.get(url, headers=headers, timeout=15)
        if res.status_code == 200:
            content = res.text.strip()
            lines = content.split('\n')
            for line in reversed(lines):
                match = re.search(r'(\d{4}-\d{2}-\d{2})\s+([\d\.]+)', line)
                if match:
                    val = float(match.group(2))
                    cache[series_id] = {"value": val, "date": match.group(1), "updated": datetime.now().isoformat()}
                    cache_file.write_text(json.dumps(cache, indent=2), encoding="utf-8")
                    return val
        else:
            print(f"⚠️ FRED HTTP {res.status_code} for {series_id}")
    except Exception as e:
        print(f"⚠️ FRED fetch error for {series_id}: {e}")

    # 3. Fallback to cache
    if series_id in cache:
        print(f"ℹ️ Using cached value for {series_id} (from {cache[series_id]['date']})")
        return cache[series_id]["value"]
    
    return None

# ==========================================
# 3. Market Data Fetching (via Yahoo Finance)
# ==========================================
def fetch_dashboard_data():
    categories = {
        "主要指數": [
            {"name": "台股加權", "id": "^TWII", "unit": "點"},
            {"name": "台股櫃買", "id": "^TWOII", "unit": "點"},
            {"name": "S&P 500", "id": "^GSPC", "unit": "點"},
            {"name": "那斯達克", "id": "^IXIC", "unit": "點"},
            {"name": "道瓊工業", "id": "^DJI", "unit": "點"},
            {"name": "費城半導體", "id": "^SOX", "unit": "點"},
        ],
        "貨幣與資產": [
            {"name": "美元兌台幣", "id": "TWD=X", "unit": "元"},
            {"name": "日圓兌台幣", "id": "JPYTWD=X", "unit": "元"},
            {"name": "比特幣", "id": "BTC-USD", "unit": "USD"},
            {"name": "以太坊", "id": "ETH-USD", "unit": "USD"},
        ],
        "關鍵商品": [
            {"name": "WTI 原油", "id": "CL=F", "unit": "USD/桶"},
            {"name": "布蘭特原油", "id": "BZ=F", "unit": "USD/桶"},
            {"name": "黃金", "id": "GC=F", "unit": "USD/盎司"},
            {"name": "白銀", "id": "SI=F", "unit": "USD/盎司"},
            {"name": "高階銅", "id": "HG=F", "unit": "USD/磅"},
        ],
        "利率與流動性": [
            {"name": "10Y. 美債", "id": "^TNX", "unit": "%"},
            {"name": "5Y. 美債", "id": "^FVX", "unit": "%"},
        ],
        "風險與情緒指標": [
            {"name": "VIX 恐慌指數", "id": "^VIX", "unit": "點"},
            {"name": "美元指數", "id": "DX-Y.NYB", "unit": "點"},
        ]
    }
    
    # Pre-fetch Macro data from FRED
    fred_series = {
        "inflation_10y": "T10YIE",
        "spread_10y2y": "T10Y2Y",
        "high_yield_spread": "BAMLH0A0HYM2",
        "fed_funds": "FEDFUNDS",
        "m2": "WM2NS",
        "sentiment": "UMCSENT"
    }

    macro_data = {}
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as executor:
        future_to_fred = {executor.submit(fetch_fred_data, sid): key for key, sid in fred_series.items()}
        for future in concurrent.futures.as_completed(future_to_fred):
            key = future_to_fred[future]
            try:
                macro_data[key] = future.result()
            except Exception as e:
                print(f"⚠️ FRED Exception for {key}: {e}")
                macro_data[key] = None
    
    dashboard_results = {cat: [] for cat in categories.keys()}
    headers = {'User-Agent': 'Mozilla/5.0'}
    
    def fetch_yahoo(idx):
        try:
            url = f"https://query2.finance.yahoo.com/v8/finance/chart/{idx['id']}"
            res = requests.get(url, headers=headers, timeout=5)
            if res.status_code == 200:
                data = res.json()
                if 'error' in data['chart'] and data['chart']['error']:
                    print(f"⚠️ API Error for {idx['name']}: {data['chart']['error']}")
                    return None
                    
                meta = data['chart']['result'][0]['meta']
                price = float(meta['regularMarketPrice'])
                prev_close = float(meta['chartPreviousClose'])
                
                change = price - prev_close
                change_pct = (change / prev_close) * 100 if prev_close != 0 else 0
                
                return {
                    "name": idx["name"],
                    "price": price,
                    "change": change,
                    "change_pct": change_pct,
                    "unit": idx["unit"]
                }
            else:
                print(f"⚠️ Failed to fetch {idx['name']}: HTTP {res.status_code}")
        except Exception as e:
            print(f"⚠️ Exception fetching {idx['name']}: {e}")
        return None

    def fetch_taifex_night():
        # 1. Try official TAIFEX first
        url = "https://mis.taifex.com.tw/futures/api/getQuoteList"
        payload = {"MarketType":"0", "SymbolType":"F", "KindID":"1", "CID":"TXF"}
        headers = {'User-Agent': 'Mozilla/5.0'}
        try:
            res = requests.post(url, json=payload, headers=headers, timeout=5)
            if res.status_code == 200:
                data = res.json()
                items = data.get("RtData", {}).get("QuoteList", [])
                for item in items:
                    # Skip spot index
                    if item.get("SymbolID", "") == "TXF-S" or item.get("SymbolID", "") == "TXF-P":
                        continue
                    price_str = item.get("CLastPrice", "").strip()
                    ref_str = item.get("CRefPrice", "").strip()
                    if price_str and ref_str:
                        price = float(price_str)
                        prev_close = float(ref_str)
                        change = price - prev_close
                        change_pct = (change / prev_close) * 100 if prev_close != 0 else 0
                        return {
                            "name": "台指期夜盤",
                            "price": price,
                            "change": change,
                            "change_pct": change_pct,
                            "unit": "點"
                        }
        except Exception as e:
            print(f"⚠️ Exception fetching TAIFEX night futures: {e}")

        # 2. Fallback to HiStock (which works on GitHub Actions since it doesn't block cloud IPs)
        print("ℹ️ TAIFEX blocked or failed. Trying fallback to HiStock...")
        for symbol in ["FITXP", "FITX"]:
            url = f"https://histock.tw/index/{symbol}"
            headers = {
                'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36'
            }
            try:
                res = requests.get(url, headers=headers, timeout=5)
                if res.status_code == 200:
                    html = res.text
                    p_m = re.search(r'id="Price1_lbTPrice"[^>]*><span[^>]*>([\d\.]+)</span>', html)
                    c_m = re.search(r'id="Price1_lbTChange"[^>]*><span[^>]*>([^<]+)</span>', html)
                    pct_m = re.search(r'id="Price1_lbTPercent"[^>]*><span[^>]*>([^<]+)</span>', html)
                    
                    if p_m:
                        price = float(p_m.group(1))
                        change_str = c_m.group(1).replace('▲', '+').replace('▼', '-').replace(' ', '').strip() if c_m else '0'
                        percent_str = pct_m.group(1).replace('%', '').strip() if pct_m else '0'
                        
                        change = float(change_str)
                        change_pct = float(percent_str)
                        
                        if price > 0:
                            print(f"✅ Successfully fetched Taiwan futures ({symbol}) from HiStock: {price}")
                            return {
                                "name": "台指期夜盤",
                                "price": price,
                                "change": change,
                                "change_pct": change_pct,
                                "unit": "點"
                            }
            except Exception as e:
                print(f"⚠️ Exception fetching HiStock {symbol}: {e}")
        
        return None

    with concurrent.futures.ThreadPoolExecutor(max_workers=15) as executor:
        future_taifex = executor.submit(fetch_taifex_night)
        future_to_idx = {}
        for cat_name, symbols in categories.items():
            for idx in symbols:
                future = executor.submit(fetch_yahoo, idx)
                future_to_idx[future] = (cat_name, idx)
                
        for future in concurrent.futures.as_completed(future_to_idx):
            cat_name, idx = future_to_idx[future]
            try:
                result = future.result()
                if result:
                    dashboard_results[cat_name].append(result)
            except Exception as e:
                print(f"⚠️ Exception processing {idx['name']}: {e}")

    taifex_result = None
    try:
        taifex_result = future_taifex.result()
    except Exception as e:
        print(f"⚠️ Exception retrieving TAIFEX result: {e}")

    # Reorder results to match original category lists
    for cat_name, symbols in categories.items():
        ordered_results = []
        for idx in symbols:
            found = next((r for r in dashboard_results[cat_name] if r["name"] == idx["name"]), None)
            if found:
                ordered_results.append(found)
            # Insert Taiwan Night Market Futures right after "台股加權"
            if cat_name == "主要指數" and idx["name"] == "台股加權" and taifex_result:
                ordered_results.append(taifex_result)
        dashboard_results[cat_name] = ordered_results

    # Inject calculated and fetched macro data into specific categories
    for cat_name in dashboard_results:
        results = dashboard_results[cat_name]
        if cat_name == "利率與流動性":
            # 1. Yield Spread (10Y-2Y)
            if macro_data.get("spread_10y2y") is not None:
                results.append({"name": "10Y-2Y 利差", "price": macro_data["spread_10y2y"], "change": 0, "change_pct": 0, "unit": "%"})
            
            # 2. Real Interest Rate
            nominal_10y = next((x for x in results if x["name"] == "10Y. 美債"), None)
            if nominal_10y and macro_data.get("inflation_10y") is not None:
                real_rate = nominal_10y["price"] - macro_data["inflation_10y"]
                results.append({"name": "10Y. 實質利率", "price": real_rate, "change": 0, "change_pct": 0, "unit": "%"})
                results.append({"name": "10Y. 預期通膨", "price": macro_data["inflation_10y"], "change": 0, "change_pct": 0, "unit": "%"})
            
            # 3. Fed Funds & M2
            if macro_data.get("fed_funds") is not None:
                results.append({"name": "聯邦基金利率", "price": macro_data["fed_funds"], "change": 0, "change_pct": 0, "unit": "%"})
            if macro_data.get("m2") is not None:
                results.append({"name": "M2 貨幣供給", "price": macro_data["m2"], "change": 0, "change_pct": 0, "unit": "B$"})

        elif cat_name == "風險與情緒指標":
            # 1. High Yield Spread
            if macro_data.get("high_yield_spread") is not None:
                results.append({"name": "高收益債利差", "price": macro_data["high_yield_spread"], "change": 0, "change_pct": 0, "unit": "%"})
            
            # 2. Consumer Sentiment
            if macro_data.get("sentiment") is not None:
                results.append({"name": "消費者信心", "price": macro_data["sentiment"], "change": 0, "change_pct": 0, "unit": "點"})
    
    return dashboard_results

# ==========================================
# 3.5 Market Sentiment Section Rendering
# ==========================================
def load_or_compute_sentiment():
    """優先讀取 15 分鐘內剛產出的 reports/market_sentiment.json，否則即時運算（不推播 TG）。"""
    sentiment_path = report_dir / "market_sentiment.json"
    if sentiment_path.exists():
        try:
            data = json.loads(sentiment_path.read_text(encoding="utf-8"))
            updated_iso = data.get("updated_iso")
            if updated_iso:
                dt = datetime.fromisoformat(updated_iso)
                age_sec = (datetime.now(TW_TZ) - dt).total_seconds()
                if 0 <= age_sec <= 900:
                    return data
        except Exception as e:
            print(f"⚠️ 讀取既有 market_sentiment.json 失敗: {e}")

    try:
        from market_sentiment import analyze_market_sentiment
        return analyze_market_sentiment(save_json=True)
    except Exception as e:
        print(f"⚠️ 執行市場情緒分析失敗: {e}")
        return None


TW_FIXED_HOLIDAYS = {
    (1, 1): "元旦",
    (2, 28): "和平紀念日",
    (4, 4): "兒童節",
    (4, 5): "清明節",
    (5, 1): "勞動節",
    (9, 28): "教師節",
    (10, 10): "國慶日",
    (10, 25): "光復節",
    (12, 25): "行憲紀念日",
}
_TW_WEEKDAYS = ("一", "二", "三", "四", "五", "六", "日")


def _sentiment_short_meta(val: float) -> tuple[str, str, str]:
    """回傳 (色碼, 完整等級, 手機精簡等級)。"""
    if val < 25:
        return "#ef4444", "極度恐慌", "極恐"
    if val < 45:
        return "#f97316", "偏向恐慌", "恐慌"
    if val <= 55:
        return "#eab308", "中性觀望", "中性"
    if val < 75:
        return "#22c55e", "偏向樂觀", "樂觀"
    return "#10b981", "極度貪婪", "貪婪"


def _detect_today_market_closed(sentiment: dict) -> Optional[dict]:
    """判斷今日（台北時間）台股是否休市（週末、固定國定假日，或盤後無當日交易資料）。"""
    now = datetime.now(TW_TZ)
    today_str = now.strftime("%Y-%m-%d")
    wd = now.weekday()
    md_str = f"{now.month:02d}/{now.day:02d}({_TW_WEEKDAYS[wd]})"

    twii_date = ""
    for idx in (sentiment or {}).get("indices") or []:
        if idx.get("symbol") == "^TWII" and idx.get("date"):
            twii_date = str(idx["date"])
            break

    if wd >= 5:
        return {"reason": f"{md_str} 週末休市", "latest_trade_date": twii_date}

    fixed_name = TW_FIXED_HOLIDAYS.get((now.month, now.day))
    if fixed_name:
        return {"reason": f"{md_str} {fixed_name}休市", "latest_trade_date": twii_date}

    # 平日若已過 13:45（台股收盤後）且 ^TWII 最新日期仍早於今日，自動判定為國定假日／補假／颱風假休市
    if (now.hour > 13 or (now.hour == 13 and now.minute >= 45)) and twii_date and twii_date < today_str:
        return {"reason": f"{md_str} 國定假日／休市", "latest_trade_date": twii_date}

    return None


def _summarize_gap_holidays(trading_dates: list) -> list:
    """掃描近 5 個交易日區間（含至今日若休市）內所有休市日，區分平日國定假日與週末。"""
    parsed = []
    for ds in trading_dates:
        try:
            parsed.append(datetime.strptime(ds[:10], "%Y-%m-%d").date())
        except Exception:
            continue
    if not parsed:
        return []

    trade_set = set(parsed)
    start_d = min(parsed)
    now_tw = datetime.now(TW_TZ)
    today_d = now_tw.date()
    end_d = max(parsed)
    # 若今日本身休市（週末／固定假日／盤後仍無今日交易），一併納入休市區間提示
    if today_d > end_d and (
        today_d.weekday() >= 5
        or (today_d.month, today_d.day) in TW_FIXED_HOLIDAYS
        or (now_tw.hour > 13 or (now_tw.hour == 13 and now_tw.minute >= 45))
    ):
        end_d = today_d

    # 收集區間內所有非交易日
    missing_days = []
    cur = start_d
    while cur <= end_d:
        if cur not in trade_set:
            missing_days.append(cur)
        cur += timedelta(days=1)

    if not missing_days:
        return []

    tags = []
    i = 0
    while i < len(missing_days):
        d = missing_days[i]
        wd = d.weekday()
        if wd < 5:
            h_name = TW_FIXED_HOLIDAYS.get((d.month, d.day), "國定假日／休市")
            suffix = "休市" if not h_name.endswith("休市") else ""
            tags.append({
                "kind": "holiday",
                "text": f"{d.month:02d}/{d.day:02d}({_TW_WEEKDAYS[wd]}) {h_name}{suffix}",
            })
            i += 1
        else:
            # 連續的週六＋週日合併顯示
            j = i
            while j + 1 < len(missing_days) and missing_days[j + 1].weekday() >= 5 and (missing_days[j + 1] - missing_days[j]).days == 1:
                j += 1
            d_end = missing_days[j]
            if i == j:
                txt = f"{d.month:02d}/{d.day:02d}({_TW_WEEKDAYS[wd]}) 週末休市"
            else:
                txt = f"{d.month:02d}/{d.day:02d}({_TW_WEEKDAYS[wd]})～{d_end.month:02d}/{d_end.day:02d}({_TW_WEEKDAYS[d_end.weekday()]}) 週末休市"
            tags.append({"kind": "weekend", "text": txt})
            i = j + 1

    return tags


def _build_recent_5d_sentiment(sentiment: dict, backtest: dict) -> list:
    """從近一年回測日序列擷取過去 5 個交易日的情緒分數，並將最新一日與即時分數對齊。"""
    entries = []
    if backtest and backtest.get("benchmarks"):
        benches = backtest["benchmarks"]
        b = benches.get("^TWII") or benches.get(backtest.get("default_benchmark", "")) or next(iter(benches.values()))
        raw_series = (b or {}).get("daily_series") or []
        for row in raw_series[-6:]:
            if row.get("score") is not None:
                entries.append({
                    "date": str(row.get("date", "")),
                    "score": float(row["score"]),
                    "global": row.get("global"),
                    "trend": row.get("trend"),
                    "chips": row.get("chips"),
                })

    # 與即時儀表板最新分數對齊（避免同日分數不一致或盤中最新日漏掉）
    ov = (sentiment or {}).get("overall") or {}
    sub = (sentiment or {}).get("sub_scores") or {}
    live_score = ov.get("score")
    if isinstance(live_score, (int, float)):
        live_date = ""
        for idx in (sentiment or {}).get("indices") or []:
            if idx.get("symbol") == "^TWII" and idx.get("date"):
                live_date = str(idx["date"])
                break
        if not live_date:
            live_date = str((sentiment or {}).get("updated_iso", ""))[:10]

        live_node = {
            "date": live_date or "最新",
            "score": float(live_score),
            "global": sub.get("global_sentiment"),
            "trend": sub.get("market_trend"),
            "chips": sub.get("tw_chips"),
        }
        if entries:
            if live_date and entries[-1]["date"] == live_date:
                entries[-1] = live_node
            elif live_date and live_date > entries[-1]["date"]:
                entries.append(live_node)
        else:
            entries.append(live_node)

    if not entries:
        return []

    # 計算日變動後取最後 5 天
    for i, item in enumerate(entries):
        item["delta"] = round(item["score"] - entries[i - 1]["score"], 1) if i > 0 else None

    recent = entries[-5:]
    for i, item in enumerate(recent):
        item["is_latest"] = (i == len(recent) - 1)
    return recent


def _render_recent_5d_html(items: list) -> str:
    """渲染即時儀表板中的『📅 過去 5 日市場情緒走勢』卡片（桌機／手機自適應）。"""
    if not items:
        return ""

    first_sc = items[0]["score"]
    last_sc = items[-1]["score"]
    net_diff = round(last_sc - first_sc, 1)
    if net_diff >= 2.0:
        trend_cls = "badge-bull"
        trend_txt = f"近{len(items)}日 {net_diff:+.1f}（升溫 ↗）"
    elif net_diff <= -2.0:
        trend_cls = "badge-bear"
        trend_txt = f"近{len(items)}日 {net_diff:+.1f}（降溫 ↘）"
    else:
        trend_cls = "badge-neutral"
        trend_txt = f"近{len(items)}日 {net_diff:+.1f}（持平 →）"

    day_cards = ""
    prev_dt = None
    for it in items:
        sc = float(it["score"])
        color, full_lvl, short_lvl = _sentiment_short_meta(sc)
        bar_h = max(8.0, min(100.0, sc))
        date_str = it["date"]
        short_date = date_str[5:].replace("-", "/") if len(date_str) >= 10 else date_str
        wd_txt = ""
        has_weekday_holiday_before = False
        try:
            cur_dt = datetime.strptime(date_str[:10], "%Y-%m-%d").date()
            wd_txt = f"({_TW_WEEKDAYS[cur_dt.weekday()]})"
            if prev_dt is not None and (cur_dt - prev_dt).days > 1:
                chk = prev_dt + timedelta(days=1)
                while chk < cur_dt:
                    if chk.weekday() < 5:
                        has_weekday_holiday_before = True
                        break
                    chk += timedelta(days=1)
            prev_dt = cur_dt
        except Exception:
            pass

        delta = it.get("delta")
        if delta is None:
            delta_html = "<span class='s5d-delta muted'>—</span>"
        else:
            d_color = "#3fb950" if delta > 0 else ("#f85149" if delta < 0 else "#8b949e")
            delta_html = f"<span class='s5d-delta' style='color:{d_color}'>{delta:+.1f}</span>"

        def _f(v):
            return f"{v:.0f}" if isinstance(v, (int, float)) else "—"

        latest_cls = " is-latest" if it.get("is_latest") else ""
        gap_cls = " after-holiday" if has_weekday_holiday_before else ""
        latest_tag = "<span class='s5d-latest-tag'>最新</span>" if it.get("is_latest") else ""

        day_cards += f"""
            <div class="s5d-col{latest_cls}{gap_cls}">
                <div class="s5d-date">{short_date}<span class="s5d-wd">{wd_txt}</span>{latest_tag}</div>
                <div class="s5d-bar-stage">
                    <div class="s5d-mid-line"></div>
                    <div class="s5d-bar" style="height:{bar_h:.1f}%;background:{color};"></div>
                </div>
                <div class="s5d-score" style="color:{color}">{sc:.1f}</div>
                {delta_html}
                <div class="s5d-lvl-full">{full_lvl}</div>
                <div class="s5d-lvl-short">{short_lvl}</div>
                <div class="s5d-subs">全{_f(it.get('global'))} · 趨{_f(it.get('trend'))} · 籌{_f(it.get('chips'))}</div>
            </div>"""

    gap_tags = _summarize_gap_holidays([it["date"] for it in items])
    if gap_tags:
        tag_pills = "".join(
            f"<span class='s5d-h-pill {'is-holiday' if t['kind'] == 'holiday' else 'is-weekend'}'>{t['text']}</span>"
            for t in gap_tags
        )
        holiday_bar_html = f"""
            <div class="s5d-holiday-bar">
                <span class="s5d-h-label">🗓️ 期間休市日：</span>
                <div class="s5d-h-pills">{tag_pills}</div>
            </div>"""
    else:
        holiday_bar_html = ""

    return f"""
        <div class="sentiment-5d-card">
            <div class="s5d-header">
                <div class="s5d-title">📅 過去 5 個交易日情緒指標</div>
                <span class="trend-badge {trend_cls}">{trend_txt}</span>
            </div>
            <div class="s5d-grid">
                {day_cards}
            </div>
            {holiday_bar_html}
        </div>"""


def render_sentiment_section(sentiment: dict, backtest: dict = None) -> str:
    """將市場情緒儀表盤、過去 5 日情緒、休市提示、均線警示、大盤 MA 狀態表與台股籌碼轉為 HTML。"""
    if not sentiment:
        return ""

    recent_5d_html = _render_recent_5d_html(_build_recent_5d_sentiment(sentiment, backtest))
    closed_info = _detect_today_market_closed(sentiment)
    if closed_info:
        latest_txt = f"｜目前顯示最近交易日 <strong>{closed_info['latest_trade_date']}</strong> 收盤數據" if closed_info.get("latest_trade_date") else ""
        market_closed_banner = f"""
        <div class="market-closed-banner">
            <span>🛑 <strong>今日台股休市</strong>（{closed_info['reason']}）{latest_txt}</span>
        </div>"""
    else:
        market_closed_banner = ""

    ov = sentiment.get("overall", {})
    sub = sentiment.get("sub_scores", {})
    gi = sentiment.get("global_indicators", {})
    vix = gi.get("vix", {})
    cnn = gi.get("cnn_fear_greed", {})
    chips = sentiment.get("tw_chips", {})
    alerts = sentiment.get("alerts", [])
    indices = sentiment.get("indices", [])

    score = ov.get("score", 50.0)
    level = ov.get("level", "中性觀望")
    emoji = ov.get("emoji", "😐")
    color = ov.get("color", "#eab308")
    pointer_left = max(2.0, min(98.0, float(score)))

    def _fmt_score(v):
        return f"{v:.1f}" if isinstance(v, (int, float)) else "—"

    def _sub_bar(label, val, weight_txt):
        pct = max(0.0, min(100.0, float(val))) if isinstance(val, (int, float)) else 0.0
        bar_color = "#ef4444" if pct < 35 else ("#eab308" if pct < 55 else "#22c55e")
        return f"""
        <div class="sub-metric">
            <div class="sub-metric-head">
                <span>{label} <small style="color:#8b949e">({weight_txt})</small></span>
                <strong>{_fmt_score(val)}</strong>
            </div>
            <div class="sub-bar-track">
                <div class="sub-bar-fill" style="width:{pct:.1f}%; background:{bar_color};"></div>
            </div>
        </div>"""

    # 1) 訊號警示區
    if alerts:
        alert_items = ""
        for a in alerts[:10]:
            cls = "alert-bear" if a.get("direction") == "bear" else "alert-bull"
            icon = "🔻" if a.get("direction") == "bear" else "🚀"
            sev_badge = "<span class='sev-tag'>重大</span>" if a.get("severity") == "critical" else ""
            alert_items += f"""
            <div class="alert-pill {cls}">
                <div class="alert-pill-title">{icon} {a.get('title', '')} {sev_badge}</div>
                <div class="alert-pill-detail">{a.get('detail', '')}</div>
            </div>"""
        alerts_html = f"""
        <div class="alerts-box">
            <div class="alerts-box-title">🚨 即時大盤均線與情緒訊號（{len(alerts)} 筆）</div>
            <div class="alerts-grid">{alert_items}</div>
        </div>"""
    else:
        alerts_html = """
        <div class="alerts-box alerts-calm">
            ✅ 目前無重大均線突破／跌破或極端情緒警報，大盤依既有趨勢運行。
        </div>"""

    # 2) 大盤均線與技術分析總覽表（桌機表格＋手機原生卡片，點擊皆可展開互動式 K 線圖）
    ma_rows = ""
    ma_mobile_cards = ""
    index_chart_data: dict = {}
    for idx_i, idx in enumerate(indices):
        chart_key = f"idx_{idx_i}"
        if idx.get("error"):
            ma_rows += f"""
            <tr>
                <td><strong>{idx.get('name', '')}</strong><div class="sym-sub">{idx.get('symbol', '')}</div></td>
                <td colspan="15" style="color:#8b949e;">暫無資料（{idx.get('error')}）</td>
            </tr>"""
            ma_mobile_cards += f"""
            <div class="idx-m-card">
                <div class="idx-m-head">
                    <div><strong>{idx.get('name', '')}</strong> <span class="sym-sub">{idx.get('symbol', '')}</span></div>
                    <span class="muted" style="font-size:0.8rem;">暫無資料</span>
                </div>
            </div>"""
            continue

        chg_pct = idx.get("change_pct") or 0.0
        chg_color = "#3fb950" if chg_pct >= 0 else "#f85149"
        chg_sign = "+" if chg_pct >= 0 else ""

        trend_txt = idx.get("trend_status", "—")
        if "多" in trend_txt:
            trend_cls = "badge-bull"
        elif "空" in trend_txt:
            trend_cls = "badge-bear"
        else:
            trend_cls = "badge-neutral"

        ma_cells = ""
        ma_m_pills = ""
        ma_map = idx.get("ma", {})
        ma_short_labels = {"MA5": "5日", "MA20": "月線", "MA60": "季線", "MA120": "半年", "MA240": "年線"}
        for key in ["MA5", "MA20", "MA60", "MA120", "MA240"]:
            info = ma_map.get(key, {})
            val = info.get("value")
            above = info.get("above")
            bias = info.get("bias_pct")
            s_lbl = ma_short_labels[key]
            if val is None:
                ma_cells += "<td class='num-cell muted'>—</td>"
                ma_m_pills += f"<div class='idx-m-pill'><span class='idx-m-plbl'>{s_lbl}</span><strong class='muted'>—</strong></div>"
            else:
                dot = "▲" if above else "▼"
                c_cls = "ma-above" if above else "ma-below"
                b_txt = f"{bias:+.1f}%" if bias is not None else ""
                ma_cells += f"<td class='num-cell'><span class='{c_cls}'>{dot} {val:,.0f}</span><div class='bias-sub'>{b_txt}</div></td>"
                ma_m_pills += f"<div class='idx-m-pill'><span class='idx-m-plbl'>{s_lbl}</span><strong class='{c_cls}'>{dot}{b_txt}</strong><span class='idx-m-pval'>{val:,.0f}</span></div>"

        # 技術指標細項（MACD / KD / 布林 / 支撐壓力 / 量價 / 背離 / ADX / 週線 / 破底結構）
        ta = idx.get("ta", {})
        macd = ta.get("macd", {})
        kd = ta.get("kd", {})
        bb = ta.get("bollinger", {})
        vol = ta.get("volume", {})
        sr = ta.get("support_resistance", {})
        divs = ta.get("divergences", [])
        adx = ta.get("adx", {})
        wk = ta.get("weekly", {})
        struct = ta.get("structure", {})

        st_label = struct.get("label", "—")
        st_tone = struct.get("tone", "neutral")
        st_cls = "badge-bear" if st_tone == "bear" else ("badge-bull" if st_tone == "bull" else "badge-neutral")
        st_dist = struct.get("dist_to_low_pct")
        st_dist_txt = f"距前低 {st_dist:+.1f}%" if st_dist is not None else ""
        dow_txt = struct.get("dow_structure", "—")
        struct_cell = f"<td><span class='trend-badge {st_cls}'>{st_label}</span><div class='bias-sub'>{st_dist_txt} · {dow_txt.split(' ')[0]}</div></td>"

        adx_v = adx.get("adx")
        adx_reg = adx.get("regime", "—")
        wk_st = wk.get("status", "—")
        wk_cls = "ma-above" if wk.get("tone") == "bull" else ("ma-below" if wk.get("tone") == "bear" else "muted")
        adx_txt = f"ADX {adx_v:.0f} ({adx_reg})" if adx_v is not None else "ADX —"
        adx_wk_cell = f"<td class='num-cell'><span class='{wk_cls}'>{wk_st}</span><div class='bias-sub'>{adx_txt}</div></td>"

        macd_hist = macd.get("hist")
        macd_status = macd.get("status", "—")
        macd_cls = "ma-above" if (macd_hist is not None and macd_hist > 0) else ("ma-below" if (macd_hist is not None and macd_hist < 0) else "muted")
        macd_sub = f"{macd_hist:+.1f}" if macd_hist is not None else "—"
        macd_cell = f"<td class='num-cell'><span class='{macd_cls}'>{macd_status}</span><div class='bias-sub'>{macd_sub}</div></td>"

        k_v, d_v = kd.get("k"), kd.get("d")
        if k_v is not None and d_v is not None:
            kd_cls = "ma-above" if k_v >= d_v else "ma-below"
            kd_cell = f"<td class='num-cell'><span class='{kd_cls}'>{k_v:.0f}/{d_v:.0f}</span><div class='bias-sub'>{kd.get('zone', '')}</div></td>"
        else:
            kd_cell = "<td class='num-cell muted'>—</td>"

        pct_b = bb.get("pct_b")
        bb_status = bb.get("status", "—")
        bb_cls = "ma-above" if (pct_b is not None and pct_b >= 0.7) else ("ma-below" if (pct_b is not None and pct_b <= 0.3) else "")
        bb_sub = f"%B {pct_b:.2f}" if pct_b is not None else "—"
        bb_cell = f"<td class='num-cell'><span class='{bb_cls}'>{bb_status}</span><div class='bias-sub'>{bb_sub}</div></td>"

        sup_v, res_v = sr.get("support"), sr.get("resistance")
        sup_d, res_d = sr.get("support_dist_pct"), sr.get("resistance_dist_pct")
        sup_txt = f"撐 {sup_v:,.0f} (-{sup_d:.1f}%)" if sup_v and sup_d is not None else (f"撐 {sup_v:,.0f}" if sup_v else "撐 —")
        res_txt = f"壓 {res_v:,.0f} (+{res_d:.1f}%)" if res_v and res_d is not None else (f"壓 {res_v:,.0f}" if res_v else "壓 —")
        sr_cell = f"<td class='num-cell'><div class='ma-below' style='font-size:0.78rem;'>{res_txt}</div><div class='ma-above' style='font-size:0.78rem;'>{sup_txt}</div></td>"

        idx_sigs = idx.get("signals", [])
        if idx_sigs:
            sig_badges = "".join(
                f"<span class='sig-chip {'sig-bear' if s['direction'] == 'bear' else 'sig-bull'}'>{s['title'].replace(idx['name'] + ' ', '')}</span>"
                for s in idx_sigs[:2]
            )
        else:
            sig_badges = "<span class='muted'>—</span>"

        rsi_val = idx.get("rsi14")
        rsi_str = f"{rsi_val:.1f}" if rsi_val is not None else "—"

        # 展開抽屜中的技術明細與背離標籤
        div_html = "".join(
            f"<span class='sig-chip {'sig-bear' if d['direction'] == 'bear' else 'sig-bull'}'>⚡ {d['title']}：{d['detail']}</span>"
            for d in divs
        )
        vol_txt = f"{vol['ratio_5d']:.2f}x ({vol.get('status', '')})" if vol.get("ratio_5d") is not None else vol.get("status", "—")
        bw_txt = f"{bb['bandwidth']:.1f}%" if bb.get("bandwidth") is not None else "—"
        bb_range_txt = f"{bb['lower']:,.0f} ~ {bb['upper']:,.0f}" if bb.get("lower") and bb.get("upper") else "—"
        dif_txt = f"DIF {macd['dif']:+.1f} / DEA {macd['dea']:+.1f}" if macd.get("dif") is not None and macd.get("dea") is not None else "—"

        hist_list = idx.get("price_history", [])
        if hist_list:
            index_chart_data[chart_key] = {
                "name": idx["name"],
                "symbol": idx["symbol"],
                "history": hist_list,
                "ref_low": struct.get("ref_low"),
                "ref_low_date": struct.get("ref_low_date"),
                "ref_high": struct.get("ref_high"),
                "markers": idx.get("chart_markers", []),
            }

        struct_detail_txt = struct.get("detail") or "—"
        wk_kd_txt = f"週K {wk['k']:.0f}/D {wk['d']:.0f}" if (wk.get("k") is not None and wk.get("d") is not None) else ""
        wk_ma20_txt = f"週MA20 {wk['ma20']:,.0f}" if wk.get("ma20") is not None else ""
        adx_detail_txt = (
            f"ADX {adx_v:.1f} (+DI {adx['plus_di']:.1f} / -DI {adx['minus_di']:.1f} · {adx_reg})"
            if adx_v is not None and adx.get("plus_di") is not None and adx.get("minus_di") is not None
            else adx_txt
        )

        ma_rows += f"""
        <tr class="idx-clickable" onclick="toggleIndexChart('{chart_key}')">
            <td><strong>{idx['name']}</strong> <span class="expand-arrow" id="arrow-{chart_key}">▼</span><div class="sym-sub">{idx['symbol']}</div></td>
            <td class="num-cell">
                <strong>{idx['close']:,.2f}</strong>
                <div style="color:{chg_color};font-size:0.78rem;font-weight:600;">{chg_sign}{chg_pct:.2f}%</div>
            </td>
            <td><span class="trend-badge {trend_cls}">{trend_txt}</span></td>
            {struct_cell}
            {adx_wk_cell}
            {ma_cells}
            <td class="num-cell">{rsi_str}</td>
            {macd_cell}
            {kd_cell}
            {bb_cell}
            {sr_cell}
            <td>{sig_badges}</td>
        </tr>
        <tr id="chart-row-{chart_key}" class="chart-drawer-row" style="display:none;">
            <td colspan="16" style="padding:0;background:#0d1117;">
                <div class="ta-drawer-bar">
                    <span><b>破底／結構</b>：{st_label}（{dow_txt}）— {struct_detail_txt}</span>
                    <span><b>趨勢強度</b>：{adx_detail_txt}</span>
                    <span><b>週線濾網</b>：{wk_st} {wk_ma20_txt} {wk_kd_txt}</span>
                    <span><b>MACD</b>：{dif_txt}（{macd_status}）</span>
                    <span><b>KD(9,3,3)</b>：{f'K {k_v:.1f} / D {d_v:.1f}' if k_v is not None and d_v is not None else '—'}（{kd.get('zone', '—')}）</span>
                    <span><b>布林通道</b>：{bb_range_txt}｜帶寬 {bw_txt}</span>
                    <span><b>量比(5MA)</b>：{vol_txt}</span>
                    {f"<div class='ta-div-row'>{div_html}</div>" if div_html else ""}
                </div>
                <div id="chart-box-{chart_key}" class="idx-chart-box"></div>
            </td>
        </tr>"""

        kd_m_txt = f"<span class='{'ma-above' if k_v >= d_v else 'ma-below'}'>{k_v:.0f}/{d_v:.0f}</span> ({kd.get('zone', '')})" if (k_v is not None and d_v is not None) else "—"
        bb_m_txt = f"<span class='{bb_cls}'>{bb_status}</span> (%B {pct_b:.2f})" if pct_b is not None else bb_status
        ma_mobile_cards += f"""
        <div class="idx-m-card">
            <div class="idx-m-head" onclick="toggleMobileIndexChart('{chart_key}')">
                <div class="idx-m-title-wrap">
                    <div class="idx-m-name-row">
                        <strong>{idx['name']}</strong>
                        <span class="trend-badge {trend_cls}">{trend_txt}</span>
                    </div>
                    <div class="sym-sub">{idx['symbol']}</div>
                </div>
                <div class="idx-m-price-wrap">
                    <div class="idx-m-close">{idx['close']:,.2f}</div>
                    <div class="idx-m-chg" style="color:{chg_color};">{chg_sign}{chg_pct:.2f}% <span class="expand-arrow" id="m-arrow-{chart_key}">▼</span></div>
                </div>
            </div>
            <div class="idx-m-struct-bar struct-{st_tone}">
                <div class="idx-m-struct-top">
                    <span class="trend-badge {st_cls}">{st_label}</span>
                    <span class="idx-m-dow">{dow_txt}</span>
                </div>
                <div class="idx-m-struct-detail">{struct_detail_txt}</div>
            </div>
            <div class="idx-m-ma-grid">
                {ma_m_pills}
            </div>
            <div class="idx-m-ta-grid">
                <div><span>週線</span><strong class="{wk_cls}">{wk_st}</strong></div>
                <div><span>趨勢強度</span><strong>{adx_txt}</strong></div>
                <div><span>RSI14</span><strong>{rsi_str}</strong></div>
                <div><span>MACD</span><strong class="{macd_cls}">{macd_status}</strong></div>
                <div><span>KD</span><strong>{kd_m_txt}</strong></div>
                <div><span>布林</span><strong>{bb_m_txt}</strong></div>
                <div class="idx-m-sr"><span>波段壓／撐</span><strong><span class="ma-below">{res_txt}</span> · <span class="ma-above">{sup_txt}</span></strong></div>
            </div>
            {f"<div class='idx-m-sigs'>{sig_badges}</div>" if idx_sigs else ""}
            <button type="button" class="idx-m-toggle-btn" id="m-btn-{chart_key}" onclick="toggleMobileIndexChart('{chart_key}')">📈 展開互動 K 線圖（含前低支撐線／破底標記）</button>
            <div id="m-chart-drawer-{chart_key}" class="idx-m-drawer" style="display:none;">
                <div class="ta-drawer-bar">
                    <span><b>趨勢強度</b>：{adx_detail_txt}</span>
                    <span><b>週線</b>：{wk_st} {wk_ma20_txt} {wk_kd_txt}</span>
                    <span><b>MACD</b>：{dif_txt}</span>
                    <span><b>布林</b>：{bb_range_txt}（帶寬 {bw_txt}）</span>
                    <span><b>量比</b>：{vol_txt}</span>
                    {f"<div class='ta-div-row'>{div_html}</div>" if div_html else ""}
                </div>
                <div id="m-chart-box-{chart_key}" class="idx-chart-box idx-m-chart-box"></div>
            </div>
        </div>"""

    # 3) 情緒細項與台股籌碼卡片
    detail_cards = ""

    # CNN Fear & Greed
    if cnn.get("score") is not None:
        cnn_cls = classify_color_for_score(cnn["score"])
        prev_txt = f"前日 {cnn['previous_close']}" if cnn.get("previous_close") is not None else ""
        detail_cards += f"""
        <div class="sentiment-mini-card">
            <div class="mini-label">CNN 恐慌貪婪指數</div>
            <div class="mini-val" style="color:{cnn_cls}">{cnn['score']:.1f} <span class="mini-unit">/ 100</span></div>
            <div class="mini-sub">{cnn.get('rating', '')} {('· ' + prev_txt) if prev_txt else ''}</div>
        </div>"""

    # VIX
    if vix.get("value") is not None:
        vix_color = "#f85149" if vix["value"] >= 25 else ("#eab308" if vix["value"] >= 20 else "#3fb950")
        vix_chg = vix.get("change_pct") or 0.0
        detail_cards += f"""
        <div class="sentiment-mini-card">
            <div class="mini-label">VIX 恐慌指數</div>
            <div class="mini-val" style="color:{vix_color}">{vix['value']:.2f}</div>
            <div class="mini-sub">{vix.get('status', '')} · {vix_chg:+.1f}%</div>
        </div>"""

    # 台股三大法人買賣超
    inst = chips.get("institutional")
    if inst:
        t_tot = inst.get("today_total_b") or 0.0
        s5_tot = inst.get("sum5_total_b") or 0.0
        inst_color = "#3fb950" if t_tot >= 0 else "#f85149"
        detail_cards += f"""
        <div class="sentiment-mini-card">
            <div class="mini-label">三大法人買賣超 ({inst.get('date', '')})</div>
            <div class="mini-val" style="color:{inst_color}">{t_tot:+.1f} <span class="mini-unit">億</span></div>
            <div class="mini-sub">外資 {inst.get('today_foreign_b', 0):+.1f} · 投信 {inst.get('today_trust_b', 0):+.1f} ｜ 5日 {s5_tot:+.1f}億</div>
        </div>"""

    # 外資台指期未平倉（依近 1 年相對百分位與新常態門檻著色）
    fut = chips.get("futures_oi")
    if fut:
        net_oi = fut.get("foreign_net_oi", 0)
        d_oi = fut.get("daily_change", 0)
        pct_1y = fut.get("percentile_1y")
        if (pct_1y is not None and pct_1y <= 20) or net_oi <= -85000:
            fut_color = "#f85149"
        elif (pct_1y is not None and pct_1y >= 70) or net_oi >= -40000:
            fut_color = "#3fb950"
        else:
            fut_color = "#eab308"
        pct_txt = f" · 年分位 {pct_1y:.0f}%" if pct_1y is not None else ""
        detail_cards += f"""
        <div class="sentiment-mini-card">
            <div class="mini-label">外資台指期淨未平倉 ({fut.get('date', '')})</div>
            <div class="mini-val" style="color:{fut_color}">{net_oi:+,d} <span class="mini-unit">口</span></div>
            <div class="mini-sub">日變動 {d_oi:+,d} 口{pct_txt}</div>
        </div>"""

    # 大盤融資餘額 / 維持率
    margin = chips.get("margin")
    maint = chips.get("margin_maintenance")
    if margin:
        c1 = margin.get("change_1d_b")
        c5 = margin.get("change_5d_b")
        c5_pct = margin.get("change_5d_pct")
        m_sub = f"日 {c1:+.1f}億" if c1 is not None else ""
        if c5 is not None:
            pct_s = f" ({c5_pct:+.1f}%)" if c5_pct is not None else ""
            m_sub += f" · 5日 {c5:+.1f}億{pct_s}"
        if maint and maint.get("ratio") is not None:
            m_sub += f" ｜ 維持率 {maint['ratio']}%"
        detail_cards += f"""
        <div class="sentiment-mini-card">
            <div class="mini-label">台股大盤融資餘額 ({margin.get('date', '')})</div>
            <div class="mini-val">{margin['balance_b']:,.1f} <span class="mini-unit">億</span></div>
            <div class="mini-sub">{m_sub}</div>
        </div>"""

    # 3.4) ⚡ 融資斷頭雷達（全寬獨立卡片：自算估計維持率進度條＋3日減肥＋清洗比＋現償倍數）
    internals = sentiment.get("market_internals") or {}
    mradar = internals.get("margin_radar") or chips.get("margin_radar")
    margin_radar_html = ""
    if mradar and mradar.get("est_maint") is not None:
        mr_v = float(mradar["est_maint"])
        mr_tone = mradar.get("tone", "safe")
        mr_color = {
            "extreme": "#ef4444",
            "flush": "#f97316",
            "warn": "#eab308",
            "safe": "#22c55e",
        }.get(mr_tone, "#22c55e")
        mr_badge_cls = "badge-bear" if mr_tone in ("extreme", "flush") else ("badge-neutral" if mr_tone == "warn" else "badge-bull")
        # 進度條對應 125% ~ 175%（130%=10%, 140%=30%, 145%=40%, 155%=60%, 166.7%=83.4%）
        mr_ptr = max(2.0, min(98.0, (mr_v - 125.0) / 50.0 * 100.0))
        mr_5d_chg = mradar.get("est_maint_chg_5d")
        mr_5d_txt = f"5日 {mr_5d_chg:+.1f}%" if mr_5d_chg is not None else ""
        c1p = mradar.get("chg_1d_pct")
        c3p = mradar.get("chg_3d_pct")
        c3b = mradar.get("chg_3d_b")
        c3_color = "#f85149" if (c3p is not None and c3p < 0) else "#3fb950"
        c3_txt = f"{c3p:+.2f}%" if c3p is not None else "—"
        c3_sub = f"{c3b:+.1f}億" if c3b is not None else ""

        fr = mradar.get("flush_ratio_3d")
        fr_txt = f"{fr:.2f}x" if fr is not None else "無下跌清洗"
        fr_color = "#3fb950" if (fr is not None and fr >= 1.5) else "#c9d1d9"

        cr_r = mradar.get("cash_repay_ratio")
        cr_b = mradar.get("cash_repay_b")
        cr_txt = f"{cr_r:.2f}x" if cr_r is not None else "—"
        cr_color = "#f59e0b" if (cr_r is not None and cr_r >= 2.0) else "#c9d1d9"
        cr_sub = f"今日 {cr_b:.1f}億" if cr_b is not None else ""

        dist145 = mradar.get("dist_to_145_pct")
        dist_txt = f"距145%斷頭帶 {dist145:+.1f}%" if dist145 is not None else ""

        margin_radar_html = f"""
        <div class="margin-radar-card mr-{mr_tone}">
            <div class="mr-top">
                <div>
                    <div class="mr-title">⚡ 台股融資斷頭雷達 <span class="sym-sub">({mradar.get('date', '')} · 成本加權估計)</span></div>
                    <div class="mr-val-row">
                        <strong style="color:{mr_color};font-size:1.55rem;">{mr_v:.1f}%</strong>
                        <span class="mini-unit">估計大盤融資維持率</span>
                        {f"<span class='mr-sub-chip'>{mr_5d_txt}</span>" if mr_5d_txt else ""}
                        {f"<span class='mr-sub-chip'>{dist_txt}</span>" if dist_txt else ""}
                    </div>
                </div>
                <div style="display:flex;align-items:center;gap:0.45rem;flex-wrap:wrap;">
                    <span class="trend-badge {mr_badge_cls}" style="font-size:0.84rem;padding:4px 11px;">{mradar.get('label', '')}</span>
                    <button type="button" class="gauge-bt-link" onclick="switchPortalTab('radar')">⚡ 兩年斷頭回測 →</button>
                </div>
            </div>
            <div class="mr-bar-wrap">
                <div class="mr-bar">
                    <div class="mr-tick-line" style="left:30%;" title="140% 大斷頭"></div>
                    <div class="mr-tick-line" style="left:40%;" title="145% 斷頭線"></div>
                    <div class="mr-tick-line" style="left:60%;" title="155% 追繳警戒"></div>
                    <div class="gauge-pointer" style="left:{mr_ptr:.1f}%;"></div>
                </div>
                <div class="gauge-ticks">
                    <span>125%</span>
                    <span style="color:#f85149;">140% 大斷頭</span>
                    <span style="color:#fb923c;">145% 斷頭帶</span>
                    <span style="color:#eab308;">155% 警戒</span>
                    <span style="color:#3fb950;">175% 安全</span>
                </div>
            </div>
            <div class="mr-metrics">
                <div class="mr-m-item">
                    <span>3日融資變動</span>
                    <strong style="color:{c3_color};">{c3_txt}</strong>
                    <small>{c3_sub}｜日 {f'{c1p:+.2f}%' if c1p is not None else '—'}</small>
                </div>
                <div class="mr-m-item">
                    <span>籌碼清洗比 (3日)</span>
                    <strong style="color:{fr_color};">{fr_txt}</strong>
                    <small>&gt;1.5x 代表散戶加速停損</small>
                </div>
                <div class="mr-m-item">
                    <span>現償補錢倍數</span>
                    <strong style="color:{cr_color};">{cr_txt}</strong>
                    <small>{cr_sub}（&gt;=2x 補繳潮）</small>
                </div>
            </div>
            <div class="mr-hint">💡 {mradar.get('hint', '')}</div>
        </div>"""

    # 3.5) 大盤結構強化卡片：市場廣度（漲跌家數）/ 選擇權 P/C Ratio / 拉積盤偵測 / 上市全市場估值
    br = internals.get("breadth")
    pcr = internals.get("put_call_ratio")
    mval = internals.get("valuation")
    cdiv = internals.get("cap_divergence")

    internals_cards = ""
    if br:
        adv_r = br.get("advance_ratio_pct") or 50.0
        br_color = "#3fb950" if br.get("tone") == "bull" else ("#f85149" if br.get("tone") == "bear" else "#eab308")
        turn_txt = f" ｜ 成交 {br['turnover_b']:,.0f}億" if br.get("turnover_b") else ""
        internals_cards += f"""
        <div class="sentiment-mini-card internal-card">
            <div class="mini-label">📊 上市漲跌家數・市場廣度 ({br.get('date', '')})</div>
            <div class="mini-val" style="color:{br_color}">{adv_r:.1f}% <span class="mini-unit">上漲比 · {br.get('status', '')}</span></div>
            <div class="breadth-bar"><div class="breadth-up" style="width:{adv_r:.1f}%"></div><div class="breadth-down" style="width:{max(0.0, 100.0 - adv_r):.1f}%"></div></div>
            <div class="mini-sub">漲 {br['up']} (漲停 {br['limit_up']}) · 跌 {br['down']} (跌停 {br['limit_down']}) · 平 {br['flat']}{turn_txt}</div>
        </div>"""

    if pcr:
        oi_r = pcr.get("oi_ratio")
        pcr_color = "#3fb950" if pcr.get("tone") == "bull" else ("#f85149" if pcr.get("tone") == "bear" else "#eab308")
        c1_txt = f"日 {pcr['chg_1d']:+.1f}%" if pcr.get("chg_1d") is not None else ""
        c5_txt = f" · 5日 {pcr['chg_5d']:+.1f}%" if pcr.get("chg_5d") is not None else ""
        vr_txt = f" ｜ 成交量比 {pcr['vol_ratio']}%" if pcr.get("vol_ratio") is not None else ""
        internals_cards += f"""
        <div class="sentiment-mini-card internal-card">
            <div class="mini-label">🎯 台指選擇權 Put/Call 未平倉比 ({pcr.get('date', '')})</div>
            <div class="mini-val" style="color:{pcr_color}">{oi_r:.1f}% <span class="mini-unit">{pcr.get('status', '')}</span></div>
            <div class="mini-sub">{c1_txt}{c5_txt}{vr_txt}</div>
        </div>"""

    if cdiv:
        cd_color = "#3fb950" if cdiv.get("tone") == "bull" else ("#f85149" if cdiv.get("tone") == "bear" else "#eab308")
        internals_cards += f"""
        <div class="sentiment-mini-card internal-card">
            <div class="mini-label">⚖️ 權值 vs 中小型（拉積盤偵測）</div>
            <div class="mini-val" style="color:{cd_color};font-size:1.12rem;">{cdiv.get('status', '')}</div>
            <div class="mini-sub">20日：加權 {cdiv['twii_20d']:+.1f}% vs 櫃買 {cdiv['twoii_20d']:+.1f}%（差 {cdiv['spread_20d']:+.1f}%）｜ 5日差 {cdiv['spread_5d']:+.1f}%</div>
        </div>"""

    if mval:
        mv_color = "#3fb950" if mval.get("tone") == "bull" else ("#f85149" if mval.get("tone") == "bear" else "#eab308")
        dy_txt = f" · 殖利率 {mval['median_yield']}%" if mval.get("median_yield") is not None else ""
        internals_cards += f"""
        <div class="sentiment-mini-card internal-card">
            <div class="mini-label">💎 上市全市場中位數估值 ({mval.get('date', '')})</div>
            <div class="mini-val" style="color:{mv_color}">PE {mval['median_pe']:.1f}x <span class="mini-unit">· PB {mval['median_pb']:.2f}x</span></div>
            <div class="mini-sub">{mval.get('status', '')}{dy_txt} ｜ 低PE(&lt;15) {mval['low_pe_pct']}%</div>
        </div>"""

    internals_section = f"""
        <div class="internals-grid">
            {internals_cards}
        </div>""" if internals_cards else ""

    return f"""
        {market_closed_banner}
        <div class="section-header">
            <span class="section-title">🧭 市場情緒與大盤均線趨勢分析</span>
        </div>

        <div class="sentiment-hero">
            <div class="sentiment-gauge-card">
                <div class="gauge-top">
                    <span class="gauge-emoji">{emoji}</span>
                    <div style="flex:1;">
                        <div class="gauge-label">綜合市場情緒評分</div>
                        <div class="gauge-score" style="color:{color}">{score:.1f} <span class="gauge-level">{level}</span></div>
                    </div>
                    <button type="button" class="gauge-bt-link" onclick="switchPortalTab('accuracy')">🎯 近一年準確度 →</button>
                </div>
                <div class="gauge-bar-wrap">
                    <div class="gauge-bar">
                        <div class="gauge-pointer" style="left:{pointer_left:.1f}%;"></div>
                    </div>
                    <div class="gauge-ticks">
                        <span>0 極度恐慌</span>
                        <span>25 恐慌</span>
                        <span>50 中性</span>
                        <span>75 樂觀</span>
                        <span>100 貪婪</span>
                    </div>
                </div>
            </div>
            <div class="sentiment-subs-card">
                {_sub_bar("🌍 全球風險情緒", sub.get("global_sentiment"), "30%")}
                {_sub_bar("📈 大盤均線趨勢", sub.get("market_trend"), "40%")}
                {_sub_bar("🏦 台股籌碼情緒", sub.get("tw_chips"), "30%")}
            </div>
        </div>

        {recent_5d_html}

        {alerts_html}

        <div class="sentiment-mini-grid">
            {detail_cards}
        </div>

        {margin_radar_html}

        {internals_section}

        <div class="ma-table-hint">💡 點擊下方任一指數即可展開互動式 K 線圖（疊加 MA5～MA240、布林通道、關鍵前低支撐線、破底／破底翻標記與 ADX／週線明細）</div>
        <div class="ma-table-wrap desktop-only">
            <table class="ma-table">
                <thead>
                    <tr>
                        <th>指數</th>
                        <th class="num-cell">最新收盤</th>
                        <th>趨勢格局</th>
                        <th>破底／結構</th>
                        <th class="num-cell">週線／ADX</th>
                        <th class="num-cell">MA5</th>
                        <th class="num-cell">月線 MA20</th>
                        <th class="num-cell">季線 MA60</th>
                        <th class="num-cell">半年線 MA120</th>
                        <th class="num-cell">年線 MA240</th>
                        <th class="num-cell">RSI14</th>
                        <th class="num-cell">MACD</th>
                        <th class="num-cell">KD(9,3,3)</th>
                        <th class="num-cell">布林通道</th>
                        <th class="num-cell">波段壓／撐</th>
                        <th>今日訊號</th>
                    </tr>
                </thead>
                <tbody>
                    {ma_rows}
                </tbody>
            </table>
        </div>
        <div class="idx-mobile-list mobile-only">
            {ma_mobile_cards}
        </div>
        <script>
        window.__INDEX_CHART_DATA__ = {json.dumps(index_chart_data, ensure_ascii=False)};
        </script>
    """


def classify_color_for_score(val: float) -> str:
    if val < 25:
        return "#ef4444"
    if val < 45:
        return "#f97316"
    if val <= 55:
        return "#eab308"
    if val < 75:
        return "#22c55e"
    return "#10b981"


def load_or_compute_sentiment_backtest():
    """優先讀取 6 小時內剛產出的 reports/sentiment_backtest.json，否則即時執行近一年回測。"""
    bt_path = report_dir / "sentiment_backtest.json"
    if bt_path.exists():
        try:
            data = json.loads(bt_path.read_text(encoding="utf-8"))
            updated_iso = data.get("updated_iso")
            if updated_iso:
                dt = datetime.fromisoformat(updated_iso)
                age_sec = (datetime.now(TW_TZ) - dt).total_seconds()
                if 0 <= age_sec <= 21600 and data.get("benchmarks"):
                    return data
        except Exception as e:
            print(f"⚠️ 讀取既有 sentiment_backtest.json 失敗: {e}")

    try:
        from sentiment_backtest import run_sentiment_backtest
        return run_sentiment_backtest(save_json=True)
    except Exception as e:
        print(f"⚠️ 執行近一年情緒準確度回測失敗: {e}")
        return None


def render_accuracy_tab(backtest: dict) -> str:
    """渲染『🎯 情緒準確度回測（近一年）』分頁骨架並內嵌回測 JSON。"""
    if not backtest or not backtest.get("benchmarks"):
        return """
        <div class="bt-empty">
            <div style="font-size:2.2rem;margin-bottom:0.6rem;">📉</div>
            <div style="font-size:1.05rem;font-weight:700;color:#f0f6fc;margin-bottom:0.4rem;">暫無近一年情緒準確度回測資料</div>
            <div style="color:#8b949e;font-size:0.88rem;">請執行 <code>python sentiment_backtest.py</code> 或 <code>python market_sentiment.py</code> 後重新產生儀表板。</div>
        </div>
        """

    bt_json = json.dumps(backtest, ensure_ascii=False).replace("</", "<\\/")
    return f"""
        <div id="bt-root">
            <div class="bt-toolbar">
                <div class="bt-toolbar-left">
                    <div class="bt-title">🎯 情緒指標近一年準確度驗證</div>
                    <div class="bt-subtitle" id="bt-period-meta">載入回測數據中...</div>
                </div>
                <div class="bt-toolbar-controls">
                    <div class="bt-seg-group" id="bt-bench-switch" aria-label="基準指數切換"></div>
                    <div class="bt-seg-group" id="bt-horizon-switch" aria-label="觀察期切換">
                        <button type="button" class="bt-seg-btn" data-h="5">5日</button>
                        <button type="button" class="bt-seg-btn" data-h="10">10日</button>
                        <button type="button" class="bt-seg-btn active" data-h="20">20日</button>
                        <button type="button" class="bt-seg-btn" data-h="60">60日</button>
                    </div>
                </div>
            </div>

            <!-- 核心結論卡片：恐慌真的跌？樂觀真的漲？ -->
            <div class="bt-verdict-grid" id="bt-verdict-grid"></div>

            <!-- 互動式雙圖聯動走勢 -->
            <div class="section-header" style="justify-content:space-between;flex-wrap:wrap;gap:0.6rem;">
                <span class="section-title">📈 近一年大盤走勢 vs 綜合情緒分數（同步聯動）</span>
                <div class="bt-chart-toggles">
                    <label><input type="checkbox" id="bt-mk-fear" checked> <span style="color:#f85149;">●</span> 標記恐慌觸發</label>
                    <label><input type="checkbox" id="bt-mk-opt" checked> <span style="color:#3fb950;">●</span> 標記樂觀／貪婪觸發</label>
                </div>
            </div>
            <div class="bt-chart-card">
                <div class="bt-chart-hud" id="bt-chart-hud">滑鼠移至圖表上可同步檢視每日大盤點位、情緒分數與後續 5／10／20 日實際漲跌幅</div>
                <div class="bt-chart-label">指數收盤走勢（含波段情緒觸發點）</div>
                <div id="bt-price-chart" class="bt-chart-box" style="height:260px;"></div>
                <div class="bt-chart-label" style="border-top:1px solid #21262d;">綜合市場情緒分數（0 ~ 100｜虛線：25 極度恐慌 / 45 恐慌 / 55 樂觀 / 75 極度貪婪）</div>
                <div id="bt-score-chart" class="bt-chart-box" style="height:210px;"></div>
            </div>

            <!-- 五級情緒區間回測績效（圖表 + 桌機表格 / 手機卡片） -->
            <div class="section-header">
                <span class="section-title" id="bt-zone-title">📊 五級情緒區間未來報酬與勝率分佈</span>
            </div>
            <div class="bt-zone-bars-card" id="bt-zone-bars"></div>
            <div class="ma-table-wrap desktop-only">
                <table class="ma-table bt-table" id="bt-zone-table"></table>
            </div>
            <div class="bt-mobile-cards mobile-only" id="bt-zone-cards"></div>

            <!-- 三大子維度拆解：誰最準？ -->
            <div class="section-header">
                <span class="section-title">🔬 三大子維度準確度拆解（全球情緒 vs 大盤趨勢 vs 台股籌碼）</span>
            </div>
            <div class="ma-table-wrap desktop-only">
                <table class="ma-table bt-table" id="bt-sub-table"></table>
            </div>
            <div class="bt-mobile-cards mobile-only" id="bt-sub-cards"></div>

            <!-- 獨立波段事件實測紀錄 -->
            <div class="section-header" style="justify-content:space-between;flex-wrap:wrap;gap:0.6rem;">
                <span class="section-title">🗓️ 獨立情緒觸發事件實測紀錄（消除連續交易日重複計數）</span>
                <div class="bt-seg-group" id="bt-event-filter">
                    <button type="button" class="bt-seg-btn active" data-ev="all">全部事件</button>
                    <button type="button" class="bt-seg-btn" data-ev="fear">😰 恐慌觸發</button>
                    <button type="button" class="bt-seg-btn" data-ev="optimism">😊 樂觀觸發</button>
                </div>
            </div>
            <div class="bt-event-summary" id="bt-event-summary"></div>
            <div class="ma-table-wrap desktop-only">
                <table class="ma-table bt-table" id="bt-event-table"></table>
            </div>
            <div class="bt-mobile-cards mobile-only" id="bt-event-cards"></div>

            <!-- 近一年配置策略實測 -->
            <div class="section-header">
                <span class="section-title">⚖️ 近一年 T+1 配置策略實測（順勢避險 vs 反向抄底 vs 買進持有）</span>
            </div>
            <div class="bt-strat-grid" id="bt-strat-grid"></div>

            <!-- 方法論與資料來源說明 -->
            <div class="bt-method-box" id="bt-method-box"></div>
        </div>
        <script>
        window.__SENTIMENT_BACKTEST__ = {bt_json};
        </script>
    """


ACCURACY_TAB_CSS = """
        /* ── 分頁導覽列 ── */
        .portal-nav {
            background: #11161f;
            border-bottom: 1px solid #21262d;
            position: sticky;
            top: 0;
            z-index: 50;
            backdrop-filter: blur(8px);
        }
        .portal-nav-inner {
            max-width: 1240px;
            margin: 0 auto;
            padding: 0 1.5rem;
            display: flex;
            gap: 0.4rem;
            overflow-x: auto;
        }
        .portal-tab-btn {
            appearance: none;
            background: transparent;
            border: none;
            border-bottom: 2.5px solid transparent;
            color: #8b949e;
            font-family: inherit;
            font-size: 0.94rem;
            font-weight: 600;
            padding: 0.9rem 1.2rem;
            cursor: pointer;
            display: inline-flex;
            align-items: center;
            gap: 0.45rem;
            white-space: nowrap;
            transition: color 0.18s, border-color 0.18s, background 0.18s;
        }
        .portal-tab-btn:hover { color: #e6edf3; background: rgba(96, 165, 250, 0.05); }
        .portal-tab-btn.active { color: #60a5fa; border-bottom-color: #60a5fa; }
        .tab-pill {
            font-size: 0.7rem;
            padding: 1px 7px;
            border-radius: 999px;
            background: rgba(96, 165, 250, 0.16);
            color: #93c5fd;
            font-weight: 600;
        }
        .tab-panel { display: none; }
        .tab-panel.active { display: block; }
        .gauge-bt-link {
            appearance: none;
            background: rgba(96, 165, 250, 0.1);
            border: 1px solid rgba(96, 165, 250, 0.3);
            color: #93c5fd;
            border-radius: 999px;
            padding: 0.32rem 0.78rem;
            font-size: 0.78rem;
            font-weight: 600;
            cursor: pointer;
            font-family: inherit;
            white-space: nowrap;
            transition: all 0.18s;
        }
        .gauge-bt-link:hover { background: rgba(96, 165, 250, 0.22); border-color: #60a5fa; color: #fff; }

        /* ── 情緒準確度回測分頁樣式 ── */
        .bt-empty {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 3.5rem 1.5rem;
            text-align: center;
        }
        .bt-toolbar {
            display: flex;
            justify-content: space-between;
            align-items: flex-end;
            flex-wrap: wrap;
            gap: 1rem;
            margin-bottom: 1.4rem;
            padding-bottom: 1rem;
            border-bottom: 1px solid #21262d;
        }
        .bt-title { font-size: 1.35rem; font-weight: 700; color: #f0f6fc; }
        .bt-subtitle { font-size: 0.85rem; color: #8b949e; margin-top: 0.25rem; }
        .bt-toolbar-controls { display: flex; flex-wrap: wrap; gap: 0.6rem; align-items: center; }
        .bt-seg-group {
            display: inline-flex;
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 10px;
            padding: 3px;
            gap: 2px;
        }
        .bt-seg-btn {
            appearance: none;
            border: none;
            background: transparent;
            color: #8b949e;
            font-family: inherit;
            font-size: 0.8rem;
            font-weight: 600;
            padding: 0.36rem 0.78rem;
            border-radius: 7px;
            cursor: pointer;
            transition: all 0.16s;
            white-space: nowrap;
        }
        .bt-seg-btn:hover { color: #e6edf3; }
        .bt-seg-btn.active { background: rgba(96, 165, 250, 0.2); color: #60a5fa; }

        .bt-verdict-grid {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 1.15rem;
            margin-bottom: 1.8rem;
        }
        .bt-verdict-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.35rem;
            display: flex;
            flex-direction: column;
            gap: 0.7rem;
        }
        .bt-verdict-card.card-fear { border-top: 3px solid #f97316; }
        .bt-verdict-card.card-opt { border-top: 3px solid #22c55e; }
        .bt-verdict-card.card-overall { border-top: 3px solid #60a5fa; }
        .bt-vc-head { display: flex; justify-content: space-between; align-items: flex-start; gap: 0.5rem; }
        .bt-vc-q { font-size: 0.88rem; font-weight: 700; color: #c9d1d9; }
        .bt-vc-badge {
            font-size: 0.72rem;
            font-weight: 700;
            padding: 2px 8px;
            border-radius: 999px;
            white-space: nowrap;
        }
        .bt-badge-mom { background: rgba(63, 185, 80, 0.16); color: #3fb950; border: 1px solid rgba(63, 185, 80, 0.35); }
        .bt-badge-con { background: rgba(249, 115, 22, 0.18); color: #fb923c; border: 1px solid rgba(249, 115, 22, 0.38); }
        .bt-badge-mix { background: rgba(234, 179, 8, 0.15); color: #facc15; border: 1px solid rgba(234, 179, 8, 0.35); }
        .bt-badge-na { background: rgba(139, 148, 158, 0.15); color: #8b949e; border: 1px solid #30363d; }
        .bt-vc-headline { font-size: 1.02rem; font-weight: 700; color: #f0f6fc; line-height: 1.4; }
        .bt-vc-detail { font-size: 0.8rem; color: #8b949e; line-height: 1.55; }
        .bt-vc-kpi-row { display: grid; grid-template-columns: 1fr 1fr; gap: 0.6rem; }
        .bt-kpi {
            background: #0d1117;
            border: 1px solid #21262d;
            border-radius: 8px;
            padding: 0.6rem 0.75rem;
        }
        .bt-kpi-label { font-size: 0.72rem; color: #8b949e; }
        .bt-kpi-val { font-size: 1.25rem; font-weight: 700; margin-top: 2px; }
        .bt-kpi-sub { font-size: 0.72rem; color: #8b949e; margin-top: 1px; }
        .bt-split-bar {
            display: flex;
            height: 8px;
            border-radius: 999px;
            overflow: hidden;
            background: #21262d;
            margin-top: 2px;
        }
        .bt-split-down { background: #f85149; }
        .bt-split-up { background: #3fb950; }
        .bt-split-legend { display: flex; justify-content: space-between; font-size: 0.74rem; color: #8b949e; margin-top: 3px; }
        .bt-horizon-strip {
            display: grid;
            grid-template-columns: repeat(4, 1fr);
            gap: 0.35rem;
            padding-top: 0.45rem;
            border-top: 1px solid #21262d;
            font-size: 0.72rem;
            text-align: center;
        }
        .bt-hs-item { background: #0d1117; border-radius: 6px; padding: 0.35rem 0.2rem; border: 1px solid #21262d; }
        .bt-hs-item.active { border-color: #60a5fa; background: rgba(96, 165, 250, 0.1); }
        .bt-hs-h { color: #8b949e; font-size: 0.68rem; }
        .bt-hs-v { font-weight: 700; margin-top: 1px; }

        /* ── 雙圖聯動卡片 ── */
        .bt-chart-toggles { display: flex; gap: 1rem; font-size: 0.82rem; color: #c9d1d9; align-items: center; }
        .bt-chart-toggles label { cursor: pointer; display: inline-flex; align-items: center; gap: 0.3rem; }
        .bt-chart-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            overflow: hidden;
            margin-bottom: 1.8rem;
        }
        .bt-chart-hud {
            padding: 0.72rem 1rem;
            background: #1c2128;
            border-bottom: 1px solid #21262d;
            font-size: 0.82rem;
            color: #c9d1d9;
            display: flex;
            flex-wrap: wrap;
            gap: 0.4rem 1rem;
            align-items: center;
            min-height: 42px;
        }
        .bt-chart-label {
            padding: 0.4rem 1rem;
            font-size: 0.74rem;
            color: #8b949e;
            background: #131722;
            font-weight: 600;
        }
        .bt-chart-box { width: 100%; position: relative; background: #131722; }

        /* ── 五級區間視覺條形圖 ── */
        .bt-zone-bars-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.2rem 1.35rem;
            margin-bottom: 1rem;
            display: flex;
            flex-direction: column;
            gap: 0.75rem;
        }
        .bt-zbar-row {
            display: grid;
            grid-template-columns: 155px 1fr 165px;
            align-items: center;
            gap: 0.9rem;
            font-size: 0.84rem;
        }
        .bt-zbar-name { font-weight: 600; color: #e6edf3; white-space: nowrap; }
        .bt-zbar-name small { color: #8b949e; font-weight: 400; margin-left: 4px; }
        .bt-zbar-track {
            position: relative;
            height: 22px;
            background: #0d1117;
            border: 1px solid #21262d;
            border-radius: 6px;
            overflow: hidden;
        }
        .bt-zbar-zero {
            position: absolute;
            left: 50%;
            top: 0;
            bottom: 0;
            width: 1px;
            background: #484f58;
        }
        .bt-zbar-fill {
            position: absolute;
            top: 3px;
            bottom: 3px;
            border-radius: 4px;
            transition: width 0.25s ease, left 0.25s ease;
        }
        .bt-zbar-meta { text-align: right; font-size: 0.8rem; white-space: nowrap; }

        .bt-table .base-row td { background: rgba(96, 165, 250, 0.06); font-weight: 600; }
        .bt-event-summary {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(230px, 1fr));
            gap: 0.85rem;
            margin-bottom: 1rem;
        }
        .bt-ev-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 10px;
            padding: 0.9rem 1rem;
        }
        .bt-ev-card-title { font-size: 0.84rem; font-weight: 700; color: #f0f6fc; margin-bottom: 0.35rem; }
        .bt-ev-card-nums { font-size: 0.78rem; color: #8b949e; line-height: 1.55; }

        .bt-strat-grid {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 1.1rem;
            margin-bottom: 1.8rem;
        }
        .bt-strat-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.25rem;
        }
        .bt-strat-card.best { border-color: #3fb950; box-shadow: 0 0 0 1px rgba(63, 185, 80, 0.25); }
        .bt-strat-name { font-size: 1rem; font-weight: 700; color: #f0f6fc; }
        .bt-strat-desc { font-size: 0.78rem; color: #8b949e; margin: 0.25rem 0 0.85rem; }
        .bt-strat-ret { font-size: 1.65rem; font-weight: 700; margin-bottom: 0.6rem; }
        .bt-strat-stats { display: grid; grid-template-columns: 1fr 1fr 1fr; gap: 0.45rem; font-size: 0.76rem; }
        .bt-strat-stats div { background: #0d1117; border: 1px solid #21262d; border-radius: 7px; padding: 0.45rem 0.5rem; text-align: center; }
        .bt-strat-stats span { display: block; color: #8b949e; font-size: 0.68rem; }
        .bt-strat-stats strong { color: #e6edf3; }

        .bt-method-box {
            background: rgba(22, 27, 34, 0.7);
            border: 1px solid #21262d;
            border-radius: 12px;
            padding: 1.15rem 1.35rem;
            font-size: 0.82rem;
            color: #8b949e;
            line-height: 1.65;
        }
        .bt-method-box strong { color: #c9d1d9; }

        /* ── 響應式顯示控制與手機原生卡片 ── */
        html, body { overflow-x: clip; }
        button, a { touch-action: manipulation; }
        .desktop-only { display: block; }
        .mobile-only { display: none; }

        /* ── 手機版大盤技術卡片 ── */
        .idx-mobile-list {
            display: none;
            flex-direction: column;
            gap: 0.85rem;
            margin-bottom: 1.5rem;
        }
        .idx-m-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            overflow: hidden;
        }
        .idx-m-head {
            display: flex;
            justify-content: space-between;
            align-items: flex-start;
            gap: 0.7rem;
            padding: 0.9rem 0.95rem 0.65rem;
            cursor: pointer;
            -webkit-tap-highlight-color: transparent;
        }
        .idx-m-name-row { display: flex; align-items: center; gap: 0.45rem; flex-wrap: wrap; }
        .idx-m-name-row strong { font-size: 1rem; color: #f0f6fc; }
        .idx-m-price-wrap { text-align: right; flex-shrink: 0; }
        .idx-m-close { font-size: 1.08rem; font-weight: 700; color: #f0f6fc; line-height: 1.2; }
        .idx-m-chg { font-size: 0.8rem; font-weight: 600; margin-top: 2px; }
        .idx-m-ma-grid {
            display: grid;
            grid-template-columns: repeat(5, 1fr);
            gap: 0.32rem;
            padding: 0 0.85rem 0.65rem;
        }
        .idx-m-pill {
            background: #0d1117;
            border: 1px solid #21262d;
            border-radius: 7px;
            padding: 0.35rem 0.2rem;
            text-align: center;
            display: flex;
            flex-direction: column;
            gap: 1px;
        }
        .idx-m-plbl { font-size: 0.66rem; color: #8b949e; }
        .idx-m-pill strong { font-size: 0.72rem; line-height: 1.2; }
        .idx-m-pval { font-size: 0.64rem; color: #6e7681; }
        .idx-m-ta-grid {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 0.4rem 0.65rem;
            padding: 0.55rem 0.85rem;
            border-top: 1px solid #21262d;
            background: rgba(13, 17, 23, 0.45);
            font-size: 0.78rem;
        }
        .idx-m-ta-grid > div {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 0.4rem;
        }
        .idx-m-ta-grid span { color: #8b949e; font-size: 0.72rem; }
        .idx-m-ta-grid strong { color: #e6edf3; font-weight: 600; text-align: right; }
        .idx-m-sr { grid-column: 1 / -1; border-top: 1px dashed #21262d; padding-top: 0.35rem; }
        .idx-m-sigs {
            display: flex;
            flex-wrap: wrap;
            gap: 0.35rem;
            padding: 0.45rem 0.85rem 0.55rem;
            border-top: 1px solid #21262d;
        }
        .idx-m-toggle-btn {
            appearance: none;
            width: 100%;
            border: none;
            border-top: 1px solid #21262d;
            background: rgba(96, 165, 250, 0.08);
            color: #93c5fd;
            font-family: inherit;
            font-size: 0.82rem;
            font-weight: 600;
            padding: 0.62rem 0.9rem;
            cursor: pointer;
            transition: background 0.16s;
        }
        .idx-m-toggle-btn:active { background: rgba(96, 165, 250, 0.18); }
        .idx-m-drawer { border-top: 1px solid #21262d; background: #0d1117; }
        .idx-m-chart-box { height: 270px; }

        /* ── 手機版回測卡片列表 ── */
        .bt-mobile-cards {
            display: none;
            flex-direction: column;
            gap: 0.75rem;
            margin-bottom: 1.5rem;
        }
        .bt-m-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 0.9rem 0.95rem;
            display: flex;
            flex-direction: column;
            gap: 0.55rem;
        }
        .bt-m-card.base-card { border-color: rgba(96, 165, 250, 0.45); background: rgba(96, 165, 250, 0.06); }
        .bt-m-head {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 0.5rem;
            flex-wrap: wrap;
        }
        .bt-m-title { font-size: 0.92rem; font-weight: 700; color: #f0f6fc; }
        .bt-m-sub { font-size: 0.74rem; color: #8b949e; }
        .bt-m-grid4 {
            display: grid;
            grid-template-columns: repeat(4, 1fr);
            gap: 0.35rem;
        }
        .bt-m-cell {
            background: #0d1117;
            border: 1px solid #21262d;
            border-radius: 7px;
            padding: 0.4rem 0.25rem;
            text-align: center;
        }
        .bt-m-cell.active { border-color: #60a5fa; background: rgba(96, 165, 250, 0.1); }
        .bt-m-cell span { display: block; font-size: 0.66rem; color: #8b949e; }
        .bt-m-cell strong { display: block; font-size: 0.8rem; margin: 1px 0; }
        .bt-m-cell small { display: block; font-size: 0.64rem; color: #8b949e; }
        .bt-m-grid2 {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 0.5rem;
        }
        .bt-m-box {
            background: #0d1117;
            border: 1px solid #21262d;
            border-radius: 8px;
            padding: 0.5rem 0.65rem;
            font-size: 0.76rem;
            line-height: 1.5;
        }
        .bt-m-box-lbl { font-size: 0.7rem; color: #8b949e; font-weight: 600; margin-bottom: 2px; }
        .bt-m-foot {
            display: flex;
            justify-content: space-between;
            align-items: center;
            flex-wrap: wrap;
            gap: 0.4rem;
            font-size: 0.75rem;
            color: #8b949e;
            padding-top: 0.35rem;
            border-top: 1px solid #21262d;
        }
        .bt-m-more-btn {
            appearance: none;
            width: 100%;
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 10px;
            color: #93c5fd;
            font-family: inherit;
            font-size: 0.84rem;
            font-weight: 600;
            padding: 0.7rem;
            cursor: pointer;
        }

        .bt-verdict-grid-2 { grid-template-columns: repeat(2, 1fr); }
        @media (max-width: 960px) {
            .bt-verdict-grid, .bt-verdict-grid-2, .bt-strat-grid { grid-template-columns: 1fr; }
        }
        @media (max-width: 768px) {
            .desktop-only { display: none !important; }
            .mobile-only { display: block; }
            .idx-mobile-list.mobile-only,
            .bt-mobile-cards.mobile-only { display: flex; }

            header { padding: 1.15rem 1rem 0.95rem; }
            .logo { font-size: 1.65rem; letter-spacing: -0.8px; margin-bottom: 0.2rem; }
            .subtitle { font-size: 0.82rem; }
            .updated { margin-top: 0.65rem; padding: 0.28rem 0.85rem; font-size: 0.76rem; }
            .refresh-btn, .analyze-btn { margin-top: 0.55rem; margin-left: 0.25rem; padding: 0.35rem 0.85rem; font-size: 0.78rem; }

            .portal-nav-inner { padding: 0 0.25rem; gap: 0; scrollbar-width: none; }
            .portal-nav-inner::-webkit-scrollbar { display: none; }
            .portal-tab-btn {
                flex: 1;
                justify-content: center;
                padding: 0.72rem 0.25rem;
                font-size: 0.78rem;
                gap: 0.25rem;
                min-height: 44px;
            }
            .tab-pill { display: none; }
            main { padding: 1.05rem 0.75rem 2rem; }
            .section-header { margin: 1.4rem 0 0.85rem; padding-bottom: 0.55rem; }
            .section-title { font-size: 0.96rem; }

            .sentiment-hero { grid-template-columns: 1fr; gap: 0.85rem; margin-bottom: 0.9rem; }
            .sentiment-gauge-card, .sentiment-subs-card { padding: 1.05rem; }
            .gauge-top { flex-wrap: wrap; gap: 0.65rem; margin-bottom: 0.9rem; }
            .gauge-emoji { font-size: 2.1rem; }
            .gauge-score { font-size: 1.75rem; }
            .gauge-level { font-size: 0.92rem; }
            .gauge-bt-link { width: 100%; text-align: center; padding: 0.52rem 0.85rem; font-size: 0.84rem; }
            .gauge-ticks { font-size: 0.65rem; }

            .alerts-box { padding: 0.9rem; margin-bottom: 0.9rem; }
            .alerts-grid { grid-template-columns: 1fr; gap: 0.6rem; }
            .alert-pill { padding: 0.65rem 0.85rem; }

            .sentiment-mini-grid { grid-template-columns: 1fr 1fr; gap: 0.6rem; margin-bottom: 1rem; }
            .sentiment-mini-card { padding: 0.85rem 0.78rem; }
            .mini-label { font-size: 0.72rem; }
            .mini-val { font-size: 1.15rem; }
            .mini-sub { font-size: 0.7rem; line-height: 1.4; }

            .index-grid { grid-template-columns: 1fr 1fr; gap: 0.6rem; }
            .index-card { padding: 0.95rem 0.7rem; }
            .index-name { font-size: 0.78rem; margin-bottom: 0.3rem; }
            .index-price { font-size: 1.12rem; }
            .index-price .unit { font-size: 0.72rem; }
            .index-change { font-size: 0.78rem; }

            .report-grid { grid-template-columns: 1fr; gap: 0.7rem; }
            .card {
                flex-direction: row;
                align-items: center;
                gap: 0.85rem;
                padding: 0.95rem 1rem;
            }
            .card-icon { font-size: 1.65rem; margin-bottom: 0; }
            .card-title { font-size: 1rem; margin-bottom: 0.15rem; }
            .card-date { font-size: 0.78rem; margin-left: auto; white-space: nowrap; }

            .ma-table-hint { font-size: 0.76rem; }
            .ta-drawer-bar { padding: 0.65rem 0.85rem; gap: 0.35rem 0.9rem; font-size: 0.75rem; }

            /* ── 回測分頁手機排版 ── */
            .bt-toolbar { gap: 0.75rem; margin-bottom: 1rem; padding-bottom: 0.8rem; }
            .bt-title { font-size: 1.12rem; }
            .bt-subtitle { font-size: 0.78rem; line-height: 1.55; }
            .bt-toolbar-controls { width: 100%; flex-direction: column; align-items: stretch; gap: 0.5rem; }
            .bt-seg-group { width: 100%; display: flex; }
            .bt-seg-btn { flex: 1; text-align: center; padding: 0.48rem 0.35rem; font-size: 0.8rem; min-height: 38px; }

            .bt-verdict-grid { gap: 0.85rem; margin-bottom: 1.25rem; }
            .bt-verdict-card { padding: 1rem; gap: 0.6rem; }
            .bt-vc-head { flex-wrap: wrap; }
            .bt-vc-q { font-size: 0.84rem; }
            .bt-vc-headline { font-size: 0.95rem; }
            .bt-kpi { padding: 0.55rem 0.6rem; }
            .bt-kpi-val { font-size: 1.1rem; }
            .bt-kpi-sub { font-size: 0.68rem; }

            .bt-chart-toggles { width: 100%; font-size: 0.78rem; gap: 0.8rem; }
            .bt-chart-hud { padding: 0.6rem 0.75rem; font-size: 0.75rem; gap: 0.3rem 0.75rem; line-height: 1.45; }
            .bt-chart-label { padding: 0.35rem 0.75rem; font-size: 0.7rem; }
            .bt-chart-card { margin-bottom: 1.3rem; }

            .bt-zone-bars-card { padding: 0.9rem; gap: 0.8rem; }
            .bt-zbar-row {
                grid-template-columns: 1fr auto;
                gap: 0.3rem 0.5rem;
                font-size: 0.8rem;
            }
            .bt-zbar-track { grid-column: 1 / -1; height: 18px; order: 3; }
            .bt-zbar-meta { font-size: 0.78rem; }

            .bt-event-summary { grid-template-columns: 1fr 1fr; gap: 0.55rem; }
            .bt-ev-card { padding: 0.72rem 0.78rem; }
            .bt-ev-card-title { font-size: 0.78rem; }
            .bt-ev-card-nums { font-size: 0.72rem; }

            .bt-strat-grid { gap: 0.8rem; margin-bottom: 1.3rem; }
            .bt-strat-card { padding: 1rem; }
            .bt-strat-ret { font-size: 1.45rem; }
            .bt-method-box { padding: 0.95rem; font-size: 0.76rem; }

            footer { padding: 2.2rem 1rem; margin-top: 2rem; font-size: 0.78rem; }
        }
        @media (max-width: 360px) {
            .sentiment-mini-grid, .index-grid, .bt-event-summary { grid-template-columns: 1fr; }
            .idx-m-ma-grid { grid-template-columns: repeat(3, 1fr); }
        }
"""


ACCURACY_TAB_SCRIPT = r"""
    // ── 分頁切換（即時儀表板 / 情緒準確度回測）──
    let _btState = { bench: null, horizon: '20', eventFilter: 'all', showAllEventsMobile: false, rendered: false };
    let _btPriceChart = null;
    let _btScoreChart = null;
    let _btResizeObs = null;

    function switchPortalTab(tabName) {
        document.querySelectorAll('.portal-tab-btn').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.tab === tabName);
        });
        document.querySelectorAll('.tab-panel').forEach(p => {
            p.classList.toggle('active', p.id === 'tab-' + tabName);
        });
        try {
            history.replaceState(null, '', '#' + tabName);
        } catch (e) {}

        if (tabName === 'accuracy') {
            if (!_btState.rendered) {
                initBacktestTab();
            } else {
                setTimeout(resizeBacktestCharts, 40);
            }
        } else if (tabName === 'flow') {
            if (!_cfState.rendered) {
                initCapitalFlowTab();
            } else {
                setTimeout(resizeFlowChart, 40);
            }
        } else if (tabName === 'radar') {
            if (!_rdState.rendered) {
                initRadarBacktestTab();
            } else {
                setTimeout(resizeRadarCharts, 40);
            }
        }
    }

    function _fmtPct(v, showPlus = true) {
        if (v === null || v === undefined || Number.isNaN(v)) return '—';
        const sign = (showPlus && v > 0) ? '+' : '';
        return sign + Number(v).toFixed(2) + '%';
    }
    function _fmtRate(v) {
        if (v === null || v === undefined || Number.isNaN(v)) return '—';
        return Number(v).toFixed(1) + '%';
    }
    function _retColor(v) {
        if (v === null || v === undefined) return '#8b949e';
        return v > 0 ? '#3fb950' : (v < 0 ? '#f85149' : '#e6edf3');
    }
    function _badgeClass(type) {
        if (type === 'momentum') return 'bt-badge-mom';
        if (type === 'contrarian') return 'bt-badge-con';
        if (type === 'mixed') return 'bt-badge-mix';
        return 'bt-badge-na';
    }
    function _scoreColor(s) {
        if (s === null || s === undefined) return '#8b949e';
        if (s < 25) return '#ef4444';
        if (s < 45) return '#f97316';
        if (s <= 55) return '#eab308';
        if (s < 75) return '#22c55e';
        return '#10b981';
    }

    function initBacktestTab() {
        const data = window.__SENTIMENT_BACKTEST__;
        if (!data || !data.benchmarks) return;
        _btState.rendered = true;
        _btState.bench = data.default_benchmark || Object.keys(data.benchmarks)[0];

        // 基準指數切換鈕
        const benchWrap = document.getElementById('bt-bench-switch');
        if (benchWrap) {
            benchWrap.innerHTML = '';
            Object.keys(data.benchmarks).forEach(sym => {
                const b = data.benchmarks[sym];
                const btn = document.createElement('button');
                btn.type = 'button';
                btn.className = 'bt-seg-btn' + (sym === _btState.bench ? ' active' : '');
                btn.dataset.sym = sym;
                btn.textContent = (b.is_tw_market ? '🇹🇼 ' : '🇺🇸 ') + b.name;
                btn.onclick = () => {
                    _btState.bench = sym;
                    benchWrap.querySelectorAll('.bt-seg-btn').forEach(x => x.classList.toggle('active', x.dataset.sym === sym));
                    renderBacktestView();
                };
                benchWrap.appendChild(btn);
            });
        }

        // 觀察期切換鈕
        document.querySelectorAll('#bt-horizon-switch .bt-seg-btn').forEach(btn => {
            btn.onclick = () => {
                _btState.horizon = btn.dataset.h;
                document.querySelectorAll('#bt-horizon-switch .bt-seg-btn').forEach(x => x.classList.toggle('active', x.dataset.h === _btState.horizon));
                renderBacktestView(false);
            };
        });

        // 事件過濾鈕
        document.querySelectorAll('#bt-event-filter .bt-seg-btn').forEach(btn => {
            btn.onclick = () => {
                _btState.eventFilter = btn.dataset.ev;
                _btState.showAllEventsMobile = false;
                document.querySelectorAll('#bt-event-filter .bt-seg-btn').forEach(x => x.classList.toggle('active', x.dataset.ev === _btState.eventFilter));
                const b = data.benchmarks[_btState.bench];
                if (b) renderBacktestEvents(b);
            };
        });

        // 標記開關
        ['bt-mk-fear', 'bt-mk-opt'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.onchange = () => {
                const b = data.benchmarks[_btState.bench];
                if (b) renderBacktestCharts(b);
            };
        });

        renderBacktestView(true);
    }

    function renderBacktestView(rebuildCharts = true) {
        const data = window.__SENTIMENT_BACKTEST__;
        if (!data || !data.benchmarks) return;
        const b = data.benchmarks[_btState.bench];
        if (!b) return;
        const h = _btState.horizon;

        const metaEl = document.getElementById('bt-period-meta');
        if (metaEl) {
            const prColor = _retColor(b.period_return_pct);
            metaEl.innerHTML =
                `回測區間：<strong>${b.start_date} ~ ${b.end_date}</strong>（共 <strong>${b.trading_days}</strong> 交易日）` +
                `｜同期 ${b.name} 漲跌：<strong style="color:${prColor}">${_fmtPct(b.period_return_pct)}</strong>` +
                `｜情緒分數範圍：<strong>${b.score_summary.min} ~ ${b.score_summary.max}</strong>（中位數 ${b.score_summary.median}）`;
        }

        renderVerdictCards(b, h);
        renderZoneBarsAndTable(b, h);
        renderSubAttribution(b);
        renderBacktestEvents(b);
        renderStrategies(b);
        renderMethodology(data, b);

        if (rebuildCharts) {
            setTimeout(() => renderBacktestCharts(b), 30);
        }
    }

    function renderVerdictCards(b, h) {
        const grid = document.getElementById('bt-verdict-grid');
        if (!grid) return;
        const fH = b.fear.horizons[h] || {};
        const oH = b.optimism.horizons[h] || {};
        const baseH = b.baseline.horizons[h] || {};
        const dirH = b.directional[h] || {};
        const efH = b.extreme_fear.horizons[h] || {};
        const egH = b.extreme_greed.horizons[h] || {};

        const hsStrip = (grp, wantDown) => {
            return ['5', '10', '20', '60'].map(k => {
                const s = grp.horizons[k] || {};
                const rate = wantDown ? s.down_rate : s.up_rate;
                const active = k === h ? ' active' : '';
                return `<div class="bt-hs-item${active}">
                    <div class="bt-hs-h">+${k}日</div>
                    <div class="bt-hs-v" style="color:${_retColor(s.avg)}">${_fmtPct(s.avg)}</div>
                    <div class="bt-hs-h">${wantDown ? '跌' : '漲'} ${_fmtRate(rate)}</div>
                </div>`;
            }).join('');
        };

        const fDown = fH.down_rate ?? 0;
        const fUp = fH.up_rate ?? 0;
        const oUp = oH.up_rate ?? 0;
        const oDown = oH.down_rate ?? 0;

        const fv = b.verdicts.fear;
        const ov = b.verdicts.optimism;
        const av = b.verdicts.overall;

        grid.innerHTML = `
            <div class="bt-verdict-card card-fear">
                <div class="bt-vc-head">
                    <div class="bt-vc-q">😰 恐慌區間（&lt; 45 分）真的跌嗎？</div>
                    <span class="bt-vc-badge ${_badgeClass(fv.type)}">${fv.tag}</span>
                </div>
                <div class="bt-vc-headline">${fv.headline}</div>
                <div class="bt-vc-kpi-row">
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">未來 ${h} 日真的下跌（順勢）</div>
                        <div class="bt-kpi-val" style="color:${fDown >= 55 ? '#f85149' : '#e6edf3'}">${_fmtRate(fH.down_rate)}</div>
                        <div class="bt-kpi-sub">共 ${b.fear.days} 天（${b.fear.pct_days}%）｜有效 ${fH.n ?? 0} 筆</div>
                    </div>
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">未來 ${h} 日平均報酬</div>
                        <div class="bt-kpi-val" style="color:${_retColor(fH.avg)}">${_fmtPct(fH.avg)}</div>
                        <div class="bt-kpi-sub">中位數 ${_fmtPct(fH.median)}｜基準 ${_fmtPct(baseH.avg)}</div>
                    </div>
                </div>
                <div>
                    <div class="bt-split-bar">
                        <div class="bt-split-down" style="width:${fDown}%"></div>
                        <div class="bt-split-up" style="width:${fUp}%"></div>
                    </div>
                    <div class="bt-split-legend">
                        <span style="color:#f85149;">📉 下跌 ${_fmtRate(fH.down_rate)}</span>
                        <span style="color:#3fb950;">📈 反彈 ${_fmtRate(fH.up_rate)}</span>
                    </div>
                </div>
                <div class="bt-vc-detail">${fv.detail}${b.extreme_fear.days > 0 ? `<br>其中<strong>極度恐慌 (&lt;25)</strong> 共 ${b.extreme_fear.days} 天：+${h}日均 <span style="color:${_retColor(efH.avg)};font-weight:600;">${_fmtPct(efH.avg)}</span>（反彈率 ${_fmtRate(efH.up_rate)}）。` : ''}</div>
                <div class="bt-horizon-strip">${hsStrip(b.fear, true)}</div>
            </div>

            <div class="bt-verdict-card card-opt">
                <div class="bt-vc-head">
                    <div class="bt-vc-q">😊 樂觀區間（&gt; 55 分）真的漲嗎？</div>
                    <span class="bt-vc-badge ${_badgeClass(ov.type)}">${ov.tag}</span>
                </div>
                <div class="bt-vc-headline">${ov.headline}</div>
                <div class="bt-vc-kpi-row">
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">未來 ${h} 日真的上漲（順勢）</div>
                        <div class="bt-kpi-val" style="color:${oUp >= 55 ? '#3fb950' : '#e6edf3'}">${_fmtRate(oH.up_rate)}</div>
                        <div class="bt-kpi-sub">共 ${b.optimism.days} 天（${b.optimism.pct_days}%）｜有效 ${oH.n ?? 0} 筆</div>
                    </div>
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">未來 ${h} 日平均報酬</div>
                        <div class="bt-kpi-val" style="color:${_retColor(oH.avg)}">${_fmtPct(oH.avg)}</div>
                        <div class="bt-kpi-sub">中位數 ${_fmtPct(oH.median)}｜基準 ${_fmtPct(baseH.avg)}</div>
                    </div>
                </div>
                <div>
                    <div class="bt-split-bar">
                        <div class="bt-split-up" style="width:${oUp}%"></div>
                        <div class="bt-split-down" style="width:${oDown}%"></div>
                    </div>
                    <div class="bt-split-legend">
                        <span style="color:#3fb950;">📈 上漲 ${_fmtRate(oH.up_rate)}</span>
                        <span style="color:#f85149;">📉 拉回 ${_fmtRate(oH.down_rate)}</span>
                    </div>
                </div>
                <div class="bt-vc-detail">${ov.detail}${b.extreme_greed.days > 0 ? `<br>其中<strong>極度貪婪 (&gt;=75)</strong> 共 ${b.extreme_greed.days} 天：+${h}日均 <span style="color:${_retColor(egH.avg)};font-weight:600;">${_fmtPct(egH.avg)}</span>（上漲率 ${_fmtRate(egH.up_rate)}）。` : ''}</div>
                <div class="bt-horizon-strip">${hsStrip(b.optimism, false)}</div>
            </div>

            <div class="bt-verdict-card card-overall">
                <div class="bt-vc-head">
                    <div class="bt-vc-q">🎯 指標屬性診斷（順勢 vs 反向）</div>
                    <span class="bt-vc-badge ${_badgeClass(av.type)}">${av.tag}</span>
                </div>
                <div class="bt-vc-headline">${av.summary}</div>
                <div class="bt-vc-kpi-row">
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">${h} 日順勢方向準確率</div>
                        <div class="bt-kpi-val" style="color:${(dirH.momentum_accuracy ?? 0) >= 55 ? '#3fb950' : '#e6edf3'}">${_fmtRate(dirH.momentum_accuracy)}</div>
                        <div class="bt-kpi-sub">反向準確率 ${_fmtRate(dirH.contrarian_accuracy)}（${dirH.n_signals ?? 0} 筆）</div>
                    </div>
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">樂觀 − 恐慌 報酬差</div>
                        <div class="bt-kpi-val" style="color:${_retColor(dirH.spread_opt_minus_fear)}">${_fmtPct(dirH.spread_opt_minus_fear)}</div>
                        <div class="bt-kpi-sub">&gt;0 偏順勢｜&lt;0 偏反向</div>
                    </div>
                </div>
                <div class="bt-vc-kpi-row">
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">與未來 ${h} 日相關 (Spearman)</div>
                        <div class="bt-kpi-val" style="font-size:1.05rem;color:${_retColor(dirH.corr_spearman)}">${dirH.corr_spearman !== null && dirH.corr_spearman !== undefined ? (dirH.corr_spearman > 0 ? '+' : '') + dirH.corr_spearman.toFixed(3) : '—'}</div>
                        <div class="bt-kpi-sub">衡量領先預測力</div>
                    </div>
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">與過去 20 日相關 (同步性)</div>
                        <div class="bt-kpi-val" style="font-size:1.05rem;color:#60a5fa;">${b.corr_past_20 !== null && b.corr_past_20 !== undefined ? (b.corr_past_20 > 0 ? '+' : '') + b.corr_past_20.toFixed(3) : '—'}</div>
                        <div class="bt-kpi-sub">越接近 +1 越屬同步指標</div>
                    </div>
                </div>
                <div class="bt-horizon-strip">${['5','10','20','60'].map(k => {
                    const dk = b.directional[k] || {};
                    return `<div class="bt-hs-item${k === h ? ' active' : ''}">
                        <div class="bt-hs-h">+${k}日順勢</div>
                        <div class="bt-hs-v" style="color:${(dk.momentum_accuracy ?? 0) >= 55 ? '#3fb950' : '#e6edf3'}">${_fmtRate(dk.momentum_accuracy)}</div>
                        <div class="bt-hs-h">差 ${_fmtPct(dk.spread_opt_minus_fear)}</div>
                    </div>`;
                }).join('')}</div>
            </div>
        `;
    }

    function renderZoneBarsAndTable(b, h) {
        const titleEl = document.getElementById('bt-zone-title');
        if (titleEl) titleEl.textContent = `📊 五級情緒區間未來報酬與勝率分佈（條形圖顯示：未來 ${h} 日平均報酬）`;

        const barsEl = document.getElementById('bt-zone-bars');
        const rows = [...b.zones, {
            emoji: '📌', label: '全期基準', range: '全部交易日', color: '#60a5fa',
            days: b.baseline.days, pct_days: 100.0, horizons: b.baseline.horizons, note: '大盤自然走勢基準', isBase: true
        }];
        const vals = rows.map(r => Math.abs((r.horizons[h] && r.horizons[h].avg) || 0));
        const maxAbs = Math.max(2.0, ...vals);

        if (barsEl) {
            barsEl.innerHTML = rows.map(r => {
                const sh = r.horizons[h] || {};
                const avg = sh.avg;
                const wPct = avg !== null && avg !== undefined ? Math.min(48, Math.abs(avg) / maxAbs * 48) : 0;
                const leftPct = (avg !== null && avg < 0) ? (50 - wPct) : 50;
                const fillColor = avg === null || avg === undefined ? '#30363d' : (avg >= 0 ? '#3fb950' : '#f85149');
                return `<div class="bt-zbar-row">
                    <div class="bt-zbar-name">${r.emoji} ${r.label} <small>(${r.days}天)</small></div>
                    <div class="bt-zbar-track">
                        <div class="bt-zbar-zero"></div>
                        <div class="bt-zbar-fill" style="left:${leftPct}%;width:${wPct}%;background:${fillColor};"></div>
                    </div>
                    <div class="bt-zbar-meta">
                        <strong style="color:${_retColor(avg)}">${_fmtPct(avg)}</strong>
                        <span style="color:#8b949e;margin-left:6px;">漲 ${_fmtRate(sh.up_rate)}</span>
                    </div>
                </div>`;
            }).join('');
        }

        const tbl = document.getElementById('bt-zone-table');
        if (!tbl) return;
        const cellH = (sh) => {
            if (!sh || !sh.n) return `<td class="num-cell muted">—</td>`;
            return `<td class="num-cell">
                <strong style="color:${_retColor(sh.avg)}">${_fmtPct(sh.avg)}</strong>
                <div class="bias-sub">漲 ${_fmtRate(sh.up_rate)} / 跌 ${_fmtRate(sh.down_rate)}</div>
            </td>`;
        };
        tbl.innerHTML = `
            <thead>
                <tr>
                    <th>情緒區間</th>
                    <th class="num-cell">分數範圍</th>
                    <th class="num-cell">天數 (佔比)</th>
                    <th class="num-cell">未來 5 日</th>
                    <th class="num-cell">未來 10 日</th>
                    <th class="num-cell">未來 20 日</th>
                    <th class="num-cell">未來 60 日</th>
                    <th>20日實證判讀</th>
                </tr>
            </thead>
            <tbody>
                ${rows.map(r => `
                    <tr class="${r.isBase ? 'base-row' : ''}">
                        <td><span style="color:${r.color};font-weight:700;">${r.emoji} ${r.label}</span></td>
                        <td class="num-cell" style="color:#8b949e;">${r.range}</td>
                        <td class="num-cell">${r.days} 天 <span class="muted">(${r.pct_days}%)</span></td>
                        ${cellH(r.horizons['5'])}
                        ${cellH(r.horizons['10'])}
                        ${cellH(r.horizons['20'])}
                        ${cellH(r.horizons['60'])}
                        <td><span class="trend-badge ${r.note.includes('續跌') || r.note.includes('拉回') ? 'badge-bear' : (r.note.includes('走揚') || r.note.includes('反彈') ? 'badge-bull' : 'badge-neutral')}">${r.note}</span></td>
                    </tr>
                `).join('')}
            </tbody>
        `;

        // 手機版原生五級區間卡片
        const mCards = document.getElementById('bt-zone-cards');
        if (mCards) {
            mCards.innerHTML = rows.map(r => {
                const badgeCls = r.note.includes('續跌') || r.note.includes('拉回') ? 'badge-bear' : (r.note.includes('走揚') || r.note.includes('反彈') ? 'badge-bull' : 'badge-neutral');
                const cells = ['5', '10', '20', '60'].map(k => {
                    const sh = r.horizons[k] || {};
                    const active = k === h ? ' active' : '';
                    return `<div class="bt-m-cell${active}">
                        <span>+${k}日</span>
                        <strong style="color:${_retColor(sh.avg)}">${_fmtPct(sh.avg)}</strong>
                        <small>漲 ${_fmtRate(sh.up_rate)}</small>
                    </div>`;
                }).join('');
                return `<div class="bt-m-card${r.isBase ? ' base-card' : ''}">
                    <div class="bt-m-head">
                        <div>
                            <div class="bt-m-title" style="color:${r.color};">${r.emoji} ${r.label}</div>
                            <div class="bt-m-sub">${r.range} ｜ ${r.days} 天 (${r.pct_days}%)</div>
                        </div>
                        <span class="trend-badge ${badgeCls}">${r.note}</span>
                    </div>
                    <div class="bt-m-grid4">${cells}</div>
                </div>`;
            }).join('');
        }
    }

    function renderSubAttribution(b) {
        const tbl = document.getElementById('bt-sub-table');
        if (!tbl) return;
        const subs = b.sub_attribution || [];
        tbl.innerHTML = `
            <thead>
                <tr>
                    <th>指標維度</th>
                    <th class="num-cell">權重</th>
                    <th class="num-cell">恐慌 (&lt;45) +5日</th>
                    <th class="num-cell">恐慌 (&lt;45) +20日</th>
                    <th class="num-cell">樂觀 (&gt;55) +5日</th>
                    <th class="num-cell">樂觀 (&gt;55) +20日</th>
                    <th class="num-cell">5日順勢準確率</th>
                    <th class="num-cell">20日順勢準確率</th>
                    <th class="num-cell">20日相關係數</th>
                </tr>
            </thead>
            <tbody>
                ${subs.map(s => `
                    <tr class="${s.key === 'overall' ? 'base-row' : ''}">
                        <td><strong>${s.label}</strong></td>
                        <td class="num-cell muted">${s.weight}</td>
                        <td class="num-cell"><strong style="color:${_retColor(s.fear_avg_5)}">${_fmtPct(s.fear_avg_5)}</strong><div class="bias-sub">跌 ${_fmtRate(s.fear_down_5)} (${s.fear_days}天)</div></td>
                        <td class="num-cell"><strong style="color:${_retColor(s.fear_avg_20)}">${_fmtPct(s.fear_avg_20)}</strong><div class="bias-sub">跌 ${_fmtRate(s.fear_down_20)}</div></td>
                        <td class="num-cell"><strong style="color:${_retColor(s.opt_avg_5)}">${_fmtPct(s.opt_avg_5)}</strong><div class="bias-sub">漲 ${_fmtRate(s.opt_up_5)} (${s.opt_days}天)</div></td>
                        <td class="num-cell"><strong style="color:${_retColor(s.opt_avg_20)}">${_fmtPct(s.opt_avg_20)}</strong><div class="bias-sub">漲 ${_fmtRate(s.opt_up_20)}</div></td>
                        <td class="num-cell"><strong>${_fmtRate(s.mom_acc_5)}</strong></td>
                        <td class="num-cell"><strong>${_fmtRate(s.mom_acc_20)}</strong></td>
                        <td class="num-cell" style="color:${_retColor(s.spearman_20)};font-weight:600;">${s.spearman_20 !== null && s.spearman_20 !== undefined ? (s.spearman_20 > 0 ? '+' : '') + s.spearman_20.toFixed(3) : '—'}</td>
                    </tr>
                `).join('')}
            </tbody>
        `;

        // 手機版子維度卡片
        const mSub = document.getElementById('bt-sub-cards');
        if (mSub) {
            mSub.innerHTML = subs.map(s => {
                const spTxt = (s.spearman_20 !== null && s.spearman_20 !== undefined) ? (s.spearman_20 > 0 ? '+' : '') + s.spearman_20.toFixed(3) : '—';
                return `<div class="bt-m-card${s.key === 'overall' ? ' base-card' : ''}">
                    <div class="bt-m-head">
                        <div>
                            <div class="bt-m-title">${s.label}</div>
                            <div class="bt-m-sub">權重 ${s.weight}</div>
                        </div>
                        <span class="trend-badge ${(s.mom_acc_20 ?? 0) >= 55 ? 'badge-bull' : 'badge-neutral'}">20日順勢 ${_fmtRate(s.mom_acc_20)}</span>
                    </div>
                    <div class="bt-m-grid2">
                        <div class="bt-m-box">
                            <div class="bt-m-box-lbl">😰 恐慌 (&lt;45 · ${s.fear_days}天)</div>
                            <div>+5日：<strong style="color:${_retColor(s.fear_avg_5)}">${_fmtPct(s.fear_avg_5)}</strong> (跌 ${_fmtRate(s.fear_down_5)})</div>
                            <div>+20日：<strong style="color:${_retColor(s.fear_avg_20)}">${_fmtPct(s.fear_avg_20)}</strong> (跌 ${_fmtRate(s.fear_down_20)})</div>
                        </div>
                        <div class="bt-m-box">
                            <div class="bt-m-box-lbl">😊 樂觀 (&gt;55 · ${s.opt_days}天)</div>
                            <div>+5日：<strong style="color:${_retColor(s.opt_avg_5)}">${_fmtPct(s.opt_avg_5)}</strong> (漲 ${_fmtRate(s.opt_up_5)})</div>
                            <div>+20日：<strong style="color:${_retColor(s.opt_avg_20)}">${_fmtPct(s.opt_avg_20)}</strong> (漲 ${_fmtRate(s.opt_up_20)})</div>
                        </div>
                    </div>
                    <div class="bt-m-foot">
                        <span>5日順勢準確率：<strong>${_fmtRate(s.mom_acc_5)}</strong></span>
                        <span>20日相關：<strong style="color:${_retColor(s.spearman_20)}">${spTxt}</strong></span>
                    </div>
                </div>`;
            }).join('');
        }
    }

    function renderBacktestEvents(b) {
        const sumEl = document.getElementById('bt-event-summary');
        const tbl = document.getElementById('bt-event-table');
        const ev = b.events || { list: [], summary: {} };

        if (sumEl) {
            const keys = ['extreme_fear', 'fear_entry', 'opt_entry', 'extreme_greed'];
            sumEl.innerHTML = keys.map(k => {
                const s = ev.summary[k];
                if (!s) return '';
                const isFear = s.direction === 'fear';
                return `<div class="bt-ev-card" style="border-left:3px solid ${isFear ? '#f97316' : '#22c55e'};">
                    <div class="bt-ev-card-title">${isFear ? '🔻' : '🚀'} ${s.label} · <strong>${s.count} 次</strong></div>
                    <div class="bt-ev-card-nums">
                        +5日均 <strong style="color:${_retColor(s.avg_5)}">${_fmtPct(s.avg_5)}</strong>（順勢命中 ${_fmtRate(s.hit_rate_5)}）<br>
                        +20日均 <strong style="color:${_retColor(s.avg_20)}">${_fmtPct(s.avg_20)}</strong>（順勢命中 ${_fmtRate(s.hit_rate_20)}）
                    </div>
                </div>`;
            }).join('');
        }

        if (!tbl) return;
        const filtered = (ev.list || []).filter(item => _btState.eventFilter === 'all' || item.direction === _btState.eventFilter);
        const mEv = document.getElementById('bt-event-cards');
        if (!filtered.length) {
            tbl.innerHTML = `<tbody><tr><td style="text-align:center;padding:2rem;color:#8b949e;">此篩選條件下近一年無觸發事件</td></tr></tbody>`;
            if (mEv) mEv.innerHTML = `<div class="bt-m-card" style="text-align:center;color:#8b949e;">此篩選條件下近一年無觸發事件</div>`;
            return;
        }
        tbl.innerHTML = `
            <thead>
                <tr>
                    <th>觸發日期</th>
                    <th>事件類型</th>
                    <th class="num-cell">當日分數</th>
                    <th class="num-cell">當日收盤</th>
                    <th class="num-cell">+5日漲跌</th>
                    <th class="num-cell">+10日漲跌</th>
                    <th class="num-cell">+20日漲跌</th>
                    <th class="num-cell">20日內高／低</th>
                    <th>20日順勢判定</th>
                </tr>
            </thead>
            <tbody>
                ${filtered.map(e => {
                    const isFear = e.direction === 'fear';
                    const typeBadge = `<span class="sig-chip ${isFear ? 'sig-bear' : 'sig-bull'}">${e.label}</span>`;
                    let verdictCell = `<span class="muted">⏳ 未滿20日</span>`;
                    if (e.momentum_hit_20 === true) {
                        verdictCell = `<span class="trend-badge badge-bull">✅ 順勢命中（${isFear ? '真的跌' : '真的漲'}）</span>`;
                    } else if (e.momentum_hit_20 === false) {
                        verdictCell = `<span class="trend-badge badge-bear">↩️ 反向（${isFear ? '反而漲' : '反而跌'}）</span>`;
                    }
                    const hl = (e.max_gain_20 !== null && e.max_dd_20 !== null)
                        ? `<span style="color:#3fb950;">${_fmtPct(e.max_gain_20)}</span> / <span style="color:#f85149;">${_fmtPct(e.max_dd_20)}</span>`
                        : '—';
                    return `<tr>
                        <td><strong>${e.date}</strong></td>
                        <td>${typeBadge}</td>
                        <td class="num-cell" style="color:${_scoreColor(e.score)};font-weight:700;">${e.score}</td>
                        <td class="num-cell">${Number(e.close).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}</td>
                        <td class="num-cell" style="color:${_retColor(e.fwd_5)};font-weight:600;">${_fmtPct(e.fwd_5)}</td>
                        <td class="num-cell" style="color:${_retColor(e.fwd_10)};font-weight:600;">${_fmtPct(e.fwd_10)}</td>
                        <td class="num-cell" style="color:${_retColor(e.fwd_20)};font-weight:700;">${_fmtPct(e.fwd_20)}</td>
                        <td class="num-cell">${hl}</td>
                        <td>${verdictCell}</td>
                    </tr>`;
                }).join('')}
            </tbody>
        `;

        // 手機版事件卡片（預設先顯示最近 8 筆，可一鍵展開全部）
        if (mEv) {
            const limit = _btState.showAllEventsMobile ? filtered.length : 8;
            const visibleList = filtered.slice(0, limit);
            let cardsHtml = visibleList.map(e => {
                const isFear = e.direction === 'fear';
                const typeBadge = `<span class="sig-chip ${isFear ? 'sig-bear' : 'sig-bull'}">${e.label}</span>`;
                let verdictTag = `<span class="muted" style="font-size:0.74rem;">⏳ 未滿20日</span>`;
                if (e.momentum_hit_20 === true) {
                    verdictTag = `<span class="trend-badge badge-bull">✅ ${isFear ? '真的跌' : '真的漲'}</span>`;
                } else if (e.momentum_hit_20 === false) {
                    verdictTag = `<span class="trend-badge badge-bear">↩️ ${isFear ? '反而漲' : '反而跌'}</span>`;
                }
                const hlShort = (e.max_gain_20 !== null && e.max_dd_20 !== null)
                    ? `<span style="color:#3fb950;">${_fmtPct(e.max_gain_20)}</span><small style="color:#f85149;">${_fmtPct(e.max_dd_20)}</small>`
                    : '<strong>—</strong>';
                return `<div class="bt-m-card">
                    <div class="bt-m-head">
                        <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;">
                            <strong style="font-size:0.88rem;color:#f0f6fc;">${e.date}</strong>
                            ${typeBadge}
                        </div>
                        <span style="color:${_scoreColor(e.score)};font-weight:700;font-size:0.9rem;">${e.score} 分</span>
                    </div>
                    <div class="bt-m-head" style="font-size:0.76rem;color:#8b949e;">
                        <span>收盤 ${Number(e.close).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}</span>
                        ${verdictTag}
                    </div>
                    <div class="bt-m-grid4">
                        <div class="bt-m-cell"><span>+5日</span><strong style="color:${_retColor(e.fwd_5)}">${_fmtPct(e.fwd_5)}</strong></div>
                        <div class="bt-m-cell"><span>+10日</span><strong style="color:${_retColor(e.fwd_10)}">${_fmtPct(e.fwd_10)}</strong></div>
                        <div class="bt-m-cell"><span>+20日</span><strong style="color:${_retColor(e.fwd_20)}">${_fmtPct(e.fwd_20)}</strong></div>
                        <div class="bt-m-cell"><span>20日高低</span>${hlShort}</div>
                    </div>
                </div>`;
            }).join('');
            if (filtered.length > limit) {
                cardsHtml += `<button type="button" class="bt-m-more-btn" id="bt-ev-more-btn">展開全部 ${filtered.length} 筆觸發事件 ▼</button>`;
            }
            mEv.innerHTML = cardsHtml;
            const moreBtn = document.getElementById('bt-ev-more-btn');
            if (moreBtn) {
                moreBtn.onclick = () => {
                    _btState.showAllEventsMobile = true;
                    renderBacktestEvents(b);
                };
            }
        }
    }

    function renderStrategies(b) {
        const grid = document.getElementById('bt-strat-grid');
        if (!grid) return;
        const list = b.strategies || [];
        const bestRet = Math.max(...list.map(x => x.total_return_pct ?? -999));
        grid.innerHTML = list.map(s => {
            const isBest = s.total_return_pct === bestRet;
            return `<div class="bt-strat-card${isBest ? ' best' : ''}">
                <div class="bt-strat-name">${s.name} ${isBest ? '<span class="sig-chip sig-bull">近一年最高</span>' : ''}</div>
                <div class="bt-strat-desc">${s.desc}</div>
                <div class="bt-strat-ret" style="color:${_retColor(s.total_return_pct)}">${_fmtPct(s.total_return_pct)}</div>
                <div class="bt-strat-stats">
                    <div><span>最大回撤</span><strong style="color:#f85149;">${_fmtPct(s.max_drawdown_pct, false)}</strong></div>
                    <div><span>報酬／回撤</span><strong>${s.return_over_mdd !== null ? s.return_over_mdd.toFixed(2) + 'x' : '—'}</strong></div>
                    <div><span>平均持股</span><strong>${s.avg_exposure_pct}%</strong></div>
                </div>
            </div>`;
        }).join('');
    }

    function renderMethodology(data, b) {
        const box = document.getElementById('bt-method-box');
        if (!box) return;
        const ds = data.data_sources || {};
        box.innerHTML = `
            <strong>📘 回測方法論與資料說明（嚴格無未來資料洩漏）</strong><br>
            • <strong>回測公式</strong>：完全重現 <code>market_sentiment.py</code> 綜合情緒模型（全球風險情緒 30%＋大盤均線趨勢 40%＋台股籌碼情緒 30%），所有均線、RSI 與三大法人／外資期貨 240 日滾動百分位皆僅使用當日（含）以前資料。<br>
            • <strong>跨時區防洩漏</strong>：評估台股加權指數時，所有美股指數（S&amp;P 500／那指／費半）與全球指標（VIX／CNN／高收益債利差）均採前一日美股收盤值，確保台股收盤當下資訊完全已知。<br>
            • <strong>本次納入之歷史資料</strong>：大盤指數（${(ds.indices || []).join('、') || '—'}）｜VIX ${ds.vix_days || 0} 日｜CNN 恐慌貪婪 ${ds.cnn_days || 0} 日｜FRED 高收益債利差 ${ds.hy_spread_days || 0} 日｜台股籌碼 ${ds.tw_chips_days || 0} 日。<br>
            • <strong>判讀提醒</strong>：近一年僅代表特定市場週期（同期 ${b.name} ${_fmtPct(b.period_return_pct)}），策略模擬未計入交易稅與手續費，過去準確度不保證未來表現。
        `;
    }

    function destroyBacktestCharts() {
        if (_btResizeObs) { _btResizeObs.disconnect(); _btResizeObs = null; }
        if (_btPriceChart) { _btPriceChart.remove(); _btPriceChart = null; }
        if (_btScoreChart) { _btScoreChart.remove(); _btScoreChart = null; }
    }

    function resizeBacktestCharts() {
        const pBox = document.getElementById('bt-price-chart');
        const sBox = document.getElementById('bt-score-chart');
        if (_btPriceChart && pBox && pBox.clientWidth > 0) {
            _btPriceChart.applyOptions({ width: pBox.clientWidth });
        }
        if (_btScoreChart && sBox && sBox.clientWidth > 0) {
            _btScoreChart.applyOptions({ width: sBox.clientWidth });
        }
    }

    function renderBacktestCharts(b) {
        destroyBacktestCharts();
        const pBox = document.getElementById('bt-price-chart');
        const sBox = document.getElementById('bt-score-chart');
        const hud = document.getElementById('bt-chart-hud');
        if (!pBox || !sBox || !b.daily_series || !b.daily_series.length) return;
        if (typeof LightweightCharts === 'undefined') {
            pBox.innerHTML = '<div style="padding:2rem;text-align:center;color:#f85149;">⚠️ 無法載入 Lightweight Charts 元件</div>';
            return;
        }

        const seriesData = b.daily_series;
        const byDate = {};
        seriesData.forEach(d => { byDate[d.date] = d; });

        const isMobile = window.innerWidth <= 768;
        const pHeight = isMobile ? 210 : 260;
        const sHeight = isMobile ? 165 : 210;
        pBox.style.height = pHeight + 'px';
        sBox.style.height = sHeight + 'px';

        const width = pBox.clientWidth || pBox.parentElement.clientWidth || 760;
        const commonOpts = {
            width,
            layout: { background: { type: 'solid', color: '#131722' }, textColor: '#9ca3af', fontSize: isMobile ? 10 : 12 },
            grid: { vertLines: { color: '#1e2130' }, horzLines: { color: '#1e2130' } },
            crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
            handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
            handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
            timeScale: { borderColor: '#2d3250', timeVisible: false },
            rightPriceScale: { borderColor: '#2d3250' },
        };

        _btPriceChart = LightweightCharts.createChart(pBox, { ...commonOpts, height: pHeight });
        _btScoreChart = LightweightCharts.createChart(sBox, { ...commonOpts, height: sHeight });

        const priceSeries = _btPriceChart.addSeries(LightweightCharts.AreaSeries, {
            lineColor: '#60a5fa',
            topColor: 'rgba(96, 165, 250, 0.28)',
            bottomColor: 'rgba(96, 165, 250, 0.02)',
            lineWidth: 2,
        });
        priceSeries.setData(seriesData.map(d => ({ time: d.date, value: d.close })));

        // 在大盤走勢上標記獨立恐慌／樂觀觸發點
        const showFear = document.getElementById('bt-mk-fear')?.checked ?? true;
        const showOpt = document.getElementById('bt-mk-opt')?.checked ?? true;
        const evList = (b.events && b.events.list) ? [...b.events.list].reverse() : [];
        const markers = [];
        evList.forEach(e => {
            if (e.direction === 'fear' && !showFear) return;
            if (e.direction === 'optimism' && !showOpt) return;
            const isExt = e.type === 'extreme_fear' || e.type === 'extreme_greed';
            markers.push({
                time: e.date,
                position: e.direction === 'fear' ? 'belowBar' : 'aboveBar',
                color: e.type === 'extreme_fear' ? '#ef4444' : (e.direction === 'fear' ? '#f97316' : (e.type === 'extreme_greed' ? '#10b981' : '#22c55e')),
                shape: e.direction === 'fear' ? 'arrowUp' : 'arrowDown',
                text: isExt ? (e.direction === 'fear' ? '極恐' : '極貪') : (e.direction === 'fear' ? '恐' : '樂'),
            });
        });
        if (markers.length && typeof LightweightCharts.createSeriesMarkers === 'function') {
            LightweightCharts.createSeriesMarkers(priceSeries, markers);
        }

        const scoreSeries = _btScoreChart.addSeries(LightweightCharts.LineSeries, {
            color: '#f59e0b',
            lineWidth: 2,
            autoscaleInfoProvider: () => ({ priceRange: { minValue: 0, maxValue: 100 } }),
        });
        scoreSeries.setData(seriesData.map(d => ({ time: d.date, value: d.score })));

        // 情緒區間參考線
        [
            { price: 75, color: 'rgba(16,185,129,0.65)', style: LightweightCharts.LineStyle.Dashed, title: '極度貪婪 75' },
            { price: 55, color: 'rgba(34,197,94,0.45)', style: LightweightCharts.LineStyle.Dotted, title: '樂觀 55' },
            { price: 45, color: 'rgba(249,115,22,0.45)', style: LightweightCharts.LineStyle.Dotted, title: '恐慌 45' },
            { price: 25, color: 'rgba(239,68,68,0.65)', style: LightweightCharts.LineStyle.Dashed, title: '極度恐慌 25' },
        ].forEach(l => {
            scoreSeries.createPriceLine({
                price: l.price,
                color: l.color,
                lineWidth: 1,
                lineStyle: l.style,
                axisLabelVisible: true,
                title: l.title,
            });
        });

        // 雙圖時間軸縮放／拖曳同步
        let syncing = false;
        _btPriceChart.timeScale().subscribeVisibleLogicalRangeChange(range => {
            if (syncing || !range) return;
            syncing = true;
            _btScoreChart.timeScale().setVisibleLogicalRange(range);
            syncing = false;
        });
        _btScoreChart.timeScale().subscribeVisibleLogicalRangeChange(range => {
            if (syncing || !range) return;
            syncing = true;
            _btPriceChart.timeScale().setVisibleLogicalRange(range);
            syncing = false;
        });

        // 十字線與 HUD 同步
        const updateHud = (timeStr) => {
            const d = byDate[timeStr];
            if (!d || !hud) return;
            hud.innerHTML =
                `<span><strong>${d.date}</strong></span>` +
                `<span>${b.name} <strong>${Number(d.close).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}</strong></span>` +
                `<span>綜合情緒 <strong style="color:${_scoreColor(d.score)}">${d.score} (${d.level})</strong></span>` +
                `<span style="color:#8b949e;">全球 ${d.global ?? '—'} · 趨勢 ${d.trend ?? '—'} · 籌碼 ${d.chips ?? '—'}</span>` +
                `<span>實際後續：+5日 <strong style="color:${_retColor(d.fwd_5)}">${_fmtPct(d.fwd_5)}</strong> ｜ +10日 <strong style="color:${_retColor(d.fwd_10)}">${_fmtPct(d.fwd_10)}</strong> ｜ +20日 <strong style="color:${_retColor(d.fwd_20)}">${_fmtPct(d.fwd_20)}</strong></span>`;
        };

        _btPriceChart.subscribeCrosshairMove(param => {
            if (param.time && byDate[param.time]) {
                updateHud(param.time);
                _btScoreChart.setCrosshairPosition(byDate[param.time].score, param.time, scoreSeries);
            }
        });
        _btScoreChart.subscribeCrosshairMove(param => {
            if (param.time && byDate[param.time]) {
                updateHud(param.time);
                _btPriceChart.setCrosshairPosition(byDate[param.time].close, param.time, priceSeries);
            }
        });

        _btPriceChart.timeScale().fitContent();
        _btScoreChart.timeScale().fitContent();
        updateHud(seriesData[seriesData.length - 1].date);

        _btResizeObs = new ResizeObserver(entries => {
            if (entries[0] && entries[0].contentRect.width > 0) {
                const w = entries[0].contentRect.width;
                if (_btPriceChart) _btPriceChart.applyOptions({ width: w });
                if (_btScoreChart) _btScoreChart.applyOptions({ width: w });
            }
        });
        _btResizeObs.observe(pBox);
    }

    let _btResizeTimer = null;
    window.addEventListener('resize', () => {
        if (!_btState.rendered) return;
        clearTimeout(_btResizeTimer);
        _btResizeTimer = setTimeout(() => {
            const pBox = document.getElementById('bt-price-chart');
            const sBox = document.getElementById('bt-score-chart');
            if (!pBox || !sBox || pBox.clientWidth === 0) return;
            const isMobile = window.innerWidth <= 768;
            const pH = isMobile ? 210 : 260;
            const sH = isMobile ? 165 : 210;
            pBox.style.height = pH + 'px';
            sBox.style.height = sH + 'px';
            if (_btPriceChart) _btPriceChart.applyOptions({ width: pBox.clientWidth, height: pH });
            if (_btScoreChart) _btScoreChart.applyOptions({ width: sBox.clientWidth, height: sH });
        }, 120);
    });

    window.addEventListener('DOMContentLoaded', () => {
        if (window.location.hash === '#accuracy') {
            switchPortalTab('accuracy');
        } else if (window.location.hash === '#flow') {
            switchPortalTab('flow');
        } else if (window.location.hash === '#radar') {
            switchPortalTab('radar');
        }
    });
"""


def render_radar_backtest_tab(backtest: dict) -> str:
    """渲染第四分頁『⚡ 雷達回測』：融資斷頭雷達兩年實測 ＋ 五大指數線圖破底／破底翻實測。"""
    rb = (backtest or {}).get("radar_backtest") or {}
    if not rb or (not rb.get("margin_radar") and not rb.get("structure_radar")):
        return """
        <div class="bt-empty">
            <div style="font-size:2.2rem;margin-bottom:0.6rem;">⚡</div>
            <div style="font-size:1.05rem;font-weight:700;color:#f0f6fc;margin-bottom:0.4rem;">暫無雷達歷史回測資料</div>
            <div style="color:#8b949e;font-size:0.88rem;">請執行 <code>python sentiment_backtest.py</code> 或 <code>python market_sentiment.py</code> 後重新產生儀表板。</div>
        </div>
        """

    return """
        <div id="rd-root">
            <!-- Part 1: 融資斷頭雷達兩年實測 -->
            <div class="bt-toolbar">
                <div class="bt-toolbar-left">
                    <div class="bt-title">⚡ 台股融資斷頭雷達・兩年歷史實測</div>
                    <div class="bt-subtitle" id="rd-margin-meta">載入融資斷頭回測數據中...</div>
                </div>
                <div class="bt-toolbar-controls">
                    <div class="bt-seg-group" id="rd-horizon-switch" aria-label="觀察期切換">
                        <button type="button" class="bt-seg-btn" data-h="5">5日</button>
                        <button type="button" class="bt-seg-btn" data-h="10">10日</button>
                        <button type="button" class="bt-seg-btn active" data-h="20">20日</button>
                        <button type="button" class="bt-seg-btn" data-h="60">60日</button>
                    </div>
                </div>
            </div>

            <!-- 融資斷頭三張核心驗證卡（大斷頭 <140% vs 斷頭區 <145% vs 初跌警戒 145~155%） -->
            <div class="bt-verdict-grid" id="rd-margin-cards"></div>

            <!-- 雙圖聯動：加權指數 vs 自算估計大盤融資維持率 -->
            <div class="section-header" style="justify-content:space-between;flex-wrap:wrap;gap:0.6rem;">
                <span class="section-title">📈 近兩年台股加權 vs 估計融資維持率（自動標記斷頭日）</span>
                <span style="font-size:0.78rem;color:#8b949e;">紅箭頭＝全面大斷頭（&lt;140%）｜橘箭頭＝斷頭清洗（&lt;145%）</span>
            </div>
            <div class="bt-chart-card">
                <div class="bt-chart-hud" id="rd-chart-hud">移至圖表上可檢視每日加權點位、估計融資維持率、3日融資增減與後續 5／20／60 日實際漲幅</div>
                <div class="bt-chart-label">台股加權指數 (^TWII) 走勢（疊加歷次大斷頭／斷頭清洗觸發點）</div>
                <div id="rd-price-chart" class="bt-chart-box" style="height:250px;"></div>
                <div class="bt-chart-label" style="border-top:1px solid #21262d;">自算大盤估計融資維持率（%｜紅虛線 140% 大斷頭 / 橘虛線 145% 斷頭帶 / 黃點線 155% 追繳警戒）</div>
                <div id="rd-maint-chart" class="bt-chart-box" style="height:200px;"></div>
            </div>

            <!-- 五段維持率勝率表（桌機表格＋手機卡片） -->
            <div class="section-header">
                <span class="section-title">📊 各估計融資維持率區間・未來漲跌幅與反彈勝率</span>
            </div>
            <div class="ma-table-wrap desktop-only">
                <table class="ma-table bt-table" id="rd-bucket-table"></table>
            </div>
            <div class="bt-mobile-cards mobile-only" id="rd-bucket-cards"></div>

            <!-- 歷次獨立融資斷頭／初跌減肥事件表 -->
            <div class="section-header" style="justify-content:space-between;flex-wrap:wrap;gap:0.6rem;">
                <span class="section-title">🗓️ 歷次獨立融資斷頭 vs 初跌減肥事件實測（避開接刀驗證）</span>
                <div class="bt-seg-group" id="rd-ev-filter">
                    <button type="button" class="bt-seg-btn active" data-ev="all">全部事件</button>
                    <button type="button" class="bt-seg-btn" data-ev="flush">🔴 真斷頭清洗</button>
                    <button type="button" class="bt-seg-btn" data-ev="early">🟡 初跌融資減肥</button>
                </div>
            </div>
            <div class="ma-table-wrap desktop-only">
                <table class="ma-table bt-table" id="rd-event-table"></table>
            </div>
            <div class="bt-mobile-cards mobile-only" id="rd-event-cards"></div>

            <!-- Part 2: 五大指數線圖破底 vs 破底翻兩年實測 -->
            <div class="section-header" style="justify-content:space-between;flex-wrap:wrap;gap:0.6rem;margin-top:2.2rem;">
                <span class="section-title">📉 線圖「確認破底」vs「破底翻（假破底）」兩年實測</span>
                <div class="bt-seg-group" id="rd-struct-switch" style="flex-wrap:wrap;"></div>
            </div>
            <div class="bt-verdict-grid bt-verdict-grid-2" id="rd-struct-cards"></div>
            <div class="ma-table-wrap desktop-only">
                <table class="ma-table bt-table" id="rd-struct-table"></table>
            </div>
            <div class="bt-mobile-cards mobile-only" id="rd-struct-mobile-cards"></div>

            <div class="bt-method-box">
                <strong>📘 雷達回測說明</strong><br>
                • <strong>自算估計融資維持率</strong>：以 FinMind 每日全市場融資買進／賣出／現金償還與加權收盤價進行成本加權追蹤（初始 6 成融資＝166.67%），完全免費且無未來資料洩漏。<br>
                • <strong>實戰判讀重點</strong>：當融資單日大減但維持率仍在 150% 以上時（🟡 初跌融資大減），常屬初跌段洗盤而非底部；須搭配維持率殺破 <strong>145%／140%</strong> 與融資急殺清洗，短中線反彈勝率才顯著躍升。<br>
                • <strong>破底 vs 破底翻回測</strong>：以跌破前 20 日波段低點 &gt; 0.5% 定義確認破底（冷卻 8 交易日）；跌破後 1～5 日內強勢站回或當日下影線收腳站回定義破底翻。
            </div>
        </div>
    """


RADAR_TAB_SCRIPT = r"""
    // ── 雷達回測分頁互動邏輯（融資斷頭雷達 ＋ 破底／破底翻雷達）──
    let _rdState = { horizon: '20', evFilter: 'all', structSym: '^TWII', rendered: false };
    let _rdPriceChart = null;
    let _rdMaintChart = null;
    let _rdResizeObs = null;

    function initRadarBacktestTab() {
        const root = window.__SENTIMENT_BACKTEST__;
        const rb = root && root.radar_backtest;
        if (!rb) return;
        _rdState.rendered = true;

        // 觀察期切換
        document.querySelectorAll('#rd-horizon-switch .bt-seg-btn').forEach(btn => {
            btn.onclick = () => {
                _rdState.horizon = btn.dataset.h;
                document.querySelectorAll('#rd-horizon-switch .bt-seg-btn').forEach(x => x.classList.toggle('active', x.dataset.h === _rdState.horizon));
                if (rb.margin_radar) {
                    renderRadarMarginCards(rb.margin_radar, _rdState.horizon);
                    renderRadarBuckets(rb.margin_radar, _rdState.horizon);
                }
            };
        });

        // 斷頭事件篩選
        document.querySelectorAll('#rd-ev-filter .bt-seg-btn').forEach(btn => {
            btn.onclick = () => {
                _rdState.evFilter = btn.dataset.ev;
                document.querySelectorAll('#rd-ev-filter .bt-seg-btn').forEach(x => x.classList.toggle('active', x.dataset.ev === _rdState.evFilter));
                if (rb.margin_radar) renderRadarMarginEvents(rb.margin_radar);
            };
        });

        // 破底雷達指數切換鈕
        const srMap = rb.structure_radar || {};
        const syms = Object.keys(srMap);
        if (syms.length) {
            _rdState.structSym = srMap['^TWII'] ? '^TWII' : syms[0];
            const sw = document.getElementById('rd-struct-switch');
            if (sw) {
                sw.innerHTML = syms.map(s => `<button type="button" class="bt-seg-btn${s === _rdState.structSym ? ' active' : ''}" data-sym="${s}">${srMap[s].name}</button>`).join('');
                sw.querySelectorAll('.bt-seg-btn').forEach(btn => {
                    btn.onclick = () => {
                        _rdState.structSym = btn.dataset.sym;
                        sw.querySelectorAll('.bt-seg-btn').forEach(x => x.classList.toggle('active', x.dataset.sym === _rdState.structSym));
                        renderRadarStructure(srMap[_rdState.structSym]);
                    };
                });
            }
            renderRadarStructure(srMap[_rdState.structSym]);
        }

        if (rb.margin_radar) {
            const mr = rb.margin_radar;
            const metaEl = document.getElementById('rd-margin-meta');
            if (metaEl) {
                metaEl.innerHTML = `回測區間：<strong>${mr.start_date} ~ ${mr.end_date}</strong>（共 <strong>${mr.trading_days}</strong> 交易日）｜期間最低估計維持率：<strong style="color:#f85149;">${mr.min_est_maint}%</strong>｜最新水位：<strong>${mr.latest_est_maint}%</strong>`;
            }
            renderRadarMarginCards(mr, _rdState.horizon);
            renderRadarBuckets(mr, _rdState.horizon);
            renderRadarMarginEvents(mr);
            setTimeout(() => renderRadarCharts(mr), 30);
        }
    }

    function renderRadarMarginCards(mr, h) {
        const grid = document.getElementById('rd-margin-cards');
        if (!grid) return;
        const sc = mr.summary_cards || {};
        const baseH = (mr.baseline && mr.baseline.horizons[h]) || {};

        const makeCard = (cls, title, badgeTxt, badgeCls, grp, note) => {
            const gH = (grp && grp.horizons && grp.horizons[h]) || {};
            const up = gH.up_rate ?? 0;
            const dn = gH.down_rate ?? 0;
            const strip = ['5', '10', '20', '60'].map(k => {
                const sk = (grp && grp.horizons && grp.horizons[k]) || {};
                return `<div class="bt-hs-item${k === h ? ' active' : ''}">
                    <div class="bt-hs-h">+${k}日</div>
                    <div class="bt-hs-v" style="color:${_retColor(sk.avg)}">${_fmtPct(sk.avg)}</div>
                    <div class="bt-hs-h">勝 ${_fmtRate(sk.up_rate)}</div>
                </div>`;
            }).join('');
            return `<div class="bt-verdict-card ${cls}">
                <div class="bt-vc-head">
                    <div class="bt-vc-q">${title}</div>
                    <span class="bt-vc-badge ${badgeCls}">${badgeTxt}</span>
                </div>
                <div class="bt-vc-kpi-row">
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">未來 ${h} 日上漲勝率</div>
                        <div class="bt-kpi-val" style="color:${up >= 65 ? '#3fb950' : '#e6edf3'}">${_fmtRate(gH.up_rate)}</div>
                        <div class="bt-kpi-sub">出現 ${grp ? grp.days : 0} 天（有效 ${gH.n ?? 0} 筆）</div>
                    </div>
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">未來 ${h} 日平均報酬</div>
                        <div class="bt-kpi-val" style="color:${_retColor(gH.avg)}">${_fmtPct(gH.avg)}</div>
                        <div class="bt-kpi-sub">全期基準 ${_fmtPct(baseH.avg)}</div>
                    </div>
                </div>
                <div>
                    <div class="bt-split-bar">
                        <div class="bt-split-up" style="width:${up}%"></div>
                        <div class="bt-split-down" style="width:${dn}%"></div>
                    </div>
                    <div class="bt-split-legend">
                        <span style="color:#3fb950;">📈 上漲 ${_fmtRate(gH.up_rate)}</span>
                        <span style="color:#f85149;">📉 下跌 ${_fmtRate(gH.down_rate)}</span>
                    </div>
                </div>
                <div class="bt-vc-detail">${note}</div>
                <div class="bt-horizon-strip">${strip}</div>
            </div>`;
        };

        grid.innerHTML =
            makeCard('card-fear', '🔴 全面大斷頭（估計維持率 < 140%）', '歷史極端反彈區', 'bt-badge-mom', sc.lt140,
                '融資多殺多全面停損出清的極端水位，歷史上幾乎都是波段重要低點，反彈爆發力最強。') +
            makeCard('card-opt', '🟠 斷頭清洗帶（估計維持率 < 145%）', '高勝率抄底區', 'bt-badge-mom', sc.lt145,
                '追繳斷頭密集觸發區間，短線 5 日與波段 20～60 日平均報酬均大幅領先全期均值。') +
            makeCard('card-overall', '🟡 警戒／初跌區（145% ~ 155%）', '留意接刀風險', 'bt-badge-mix', sc.warn_145_155,
                '剛開始出現追繳或初跌減肥，雖有短彈機會，但若賣壓未清仍可能續殺至 145% 以下，宜分批勿重壓。');
    }

    function renderRadarBuckets(mr, h) {
        const tbl = document.getElementById('rd-bucket-table');
        const mCards = document.getElementById('rd-bucket-cards');
        const rows = [...(mr.buckets || []), {
            label: '📌 全期基準', range: '全部交易日', color: '#60a5fa',
            days: mr.baseline.days, pct_days: 100.0, horizons: mr.baseline.horizons, isBase: true
        }];

        const cellH = (sh) => {
            if (!sh || !sh.n) return `<td class="num-cell muted">—</td>`;
            return `<td class="num-cell"><strong style="color:${_retColor(sh.avg)}">${_fmtPct(sh.avg)}</strong><div class="bias-sub">勝 ${_fmtRate(sh.up_rate)} (${sh.n}筆)</div></td>`;
        };
        if (tbl) {
            tbl.innerHTML = `
                <thead>
                    <tr>
                        <th>維持率等級</th>
                        <th class="num-cell">區間</th>
                        <th class="num-cell">天數 (佔比)</th>
                        <th class="num-cell">未來 5 日</th>
                        <th class="num-cell">未來 10 日</th>
                        <th class="num-cell">未來 20 日</th>
                        <th class="num-cell">未來 60 日</th>
                    </tr>
                </thead>
                <tbody>
                    ${rows.map(r => `<tr class="${r.isBase ? 'base-row' : ''}">
                        <td><strong style="color:${r.color};">${r.label}</strong></td>
                        <td class="num-cell muted">${r.range}</td>
                        <td class="num-cell">${r.days} 天 <span class="muted">(${r.pct_days}%)</span></td>
                        ${cellH(r.horizons['5'])}
                        ${cellH(r.horizons['10'])}
                        ${cellH(r.horizons['20'])}
                        ${cellH(r.horizons['60'])}
                    </tr>`).join('')}
                </tbody>
            `;
        }
        if (mCards) {
            mCards.innerHTML = rows.map(r => {
                const cells = ['5', '10', '20', '60'].map(k => {
                    const sh = r.horizons[k] || {};
                    return `<div class="bt-m-cell${k === h ? ' active' : ''}">
                        <span>+${k}日</span>
                        <strong style="color:${_retColor(sh.avg)}">${_fmtPct(sh.avg)}</strong>
                        <small>勝 ${_fmtRate(sh.up_rate)}</small>
                    </div>`;
                }).join('');
                return `<div class="bt-m-card${r.isBase ? ' base-card' : ''}">
                    <div class="bt-m-head">
                        <div class="bt-m-title" style="color:${r.color};">${r.label}</div>
                        <div class="bt-m-sub">${r.range} · ${r.days}天 (${r.pct_days}%)</div>
                    </div>
                    <div class="bt-m-grid4">${cells}</div>
                </div>`;
            }).join('');
        }
    }

    function renderRadarMarginEvents(mr) {
        const tbl = document.getElementById('rd-event-table');
        const mCards = document.getElementById('rd-event-cards');
        const list = (mr.events || []).filter(e => _rdState.evFilter === 'all' || e.group === _rdState.evFilter);
        if (!list.length) {
            if (tbl) tbl.innerHTML = `<tbody><tr><td style="text-align:center;padding:2rem;color:#8b949e;">此篩選條件下無觸發事件</td></tr></tbody>`;
            if (mCards) mCards.innerHTML = `<div class="bt-m-card" style="text-align:center;color:#8b949e;">此篩選條件下無觸發事件</div>`;
            return;
        }
        const badgeFor = (t, lbl) => {
            const cls = t === 'extreme_flush' ? 'badge-bear' : (t === 'flush_active' ? 'badge-bear' : 'badge-neutral');
            return `<span class="trend-badge ${cls}">${lbl}</span>`;
        };
        if (tbl) {
            tbl.innerHTML = `
                <thead>
                    <tr>
                        <th>觸發日期</th>
                        <th>雷達等級</th>
                        <th class="num-cell">估計維持率</th>
                        <th class="num-cell">單日融資</th>
                        <th class="num-cell">3日融資</th>
                        <th class="num-cell">清洗比</th>
                        <th class="num-cell">+5日</th>
                        <th class="num-cell">+10日</th>
                        <th class="num-cell">+20日</th>
                        <th class="num-cell">+60日</th>
                    </tr>
                </thead>
                <tbody>
                    ${list.map(e => `<tr>
                        <td><strong>${e.date}</strong><div class="sym-sub">收 ${Number(e.close).toLocaleString('en-US', { maximumFractionDigits: 0 })}</div></td>
                        <td>${badgeFor(e.type, e.label)}</td>
                        <td class="num-cell" style="color:${e.est_maint < 145 ? '#f85149' : '#eab308'};font-weight:700;">${e.est_maint}%</td>
                        <td class="num-cell" style="color:${_retColor(e.chg_1d_pct)}">${_fmtPct(e.chg_1d_pct)}<div class="bias-sub">${e.chg_1d_b !== null ? (e.chg_1d_b > 0 ? '+' : '') + e.chg_1d_b + '億' : ''}</div></td>
                        <td class="num-cell" style="color:${_retColor(e.chg_3d_pct)};font-weight:600;">${_fmtPct(e.chg_3d_pct)}</td>
                        <td class="num-cell">${e.flush_ratio_3d !== null ? e.flush_ratio_3d.toFixed(2) + 'x' : '—'}</td>
                        <td class="num-cell" style="color:${_retColor(e.fwd_5)};font-weight:700;">${_fmtPct(e.fwd_5)}</td>
                        <td class="num-cell" style="color:${_retColor(e.fwd_10)};font-weight:600;">${_fmtPct(e.fwd_10)}</td>
                        <td class="num-cell" style="color:${_retColor(e.fwd_20)};font-weight:700;">${_fmtPct(e.fwd_20)}</td>
                        <td class="num-cell" style="color:${_retColor(e.fwd_60)};font-weight:700;">${_fmtPct(e.fwd_60)}</td>
                    </tr>`).join('')}
                </tbody>
            `;
        }
        if (mCards) {
            mCards.innerHTML = list.map(e => `<div class="bt-m-card">
                <div class="bt-m-head">
                    <div style="display:flex;align-items:center;gap:0.4rem;flex-wrap:wrap;">
                        <strong style="font-size:0.88rem;color:#f0f6fc;">${e.date}</strong>
                        ${badgeFor(e.type, e.label)}
                    </div>
                    <strong style="color:${e.est_maint < 145 ? '#f85149' : '#eab308'};font-size:0.92rem;">維持率 ${e.est_maint}%</strong>
                </div>
                <div class="bt-m-sub">單日融資 ${_fmtPct(e.chg_1d_pct)} (${e.chg_1d_b > 0 ? '+' : ''}${e.chg_1d_b}億) · 3日 ${_fmtPct(e.chg_3d_pct)}${e.flush_ratio_3d !== null ? ' · 清洗比 ' + e.flush_ratio_3d.toFixed(2) + 'x' : ''}</div>
                <div class="bt-m-grid4">
                    <div class="bt-m-cell"><span>+5日</span><strong style="color:${_retColor(e.fwd_5)}">${_fmtPct(e.fwd_5)}</strong></div>
                    <div class="bt-m-cell"><span>+10日</span><strong style="color:${_retColor(e.fwd_10)}">${_fmtPct(e.fwd_10)}</strong></div>
                    <div class="bt-m-cell"><span>+20日</span><strong style="color:${_retColor(e.fwd_20)}">${_fmtPct(e.fwd_20)}</strong></div>
                    <div class="bt-m-cell"><span>+60日</span><strong style="color:${_retColor(e.fwd_60)}">${_fmtPct(e.fwd_60)}</strong></div>
                </div>
            </div>`).join('');
        }
    }

    function renderRadarStructure(st) {
        const cards = document.getElementById('rd-struct-cards');
        const tbl = document.getElementById('rd-struct-table');
        const mCards = document.getElementById('rd-struct-mobile-cards');
        if (!st) return;

        const bd = st.breakdown || { count: 0, horizons: {} };
        const sp = st.spring || { count: 0, horizons: {} };

        const makeBox = (cls, title, cnt, grp, isBear) => {
            const h20 = (grp.horizons && grp.horizons['20']) || {};
            const h5 = (grp.horizons && grp.horizons['5']) || {};
            const strip = ['5', '10', '20'].map(k => {
                const sk = (grp.horizons && grp.horizons[k]) || {};
                const rate = isBear ? sk.down_rate : sk.up_rate;
                return `<div class="bt-hs-item">
                    <div class="bt-hs-h">+${k}日</div>
                    <div class="bt-hs-v" style="color:${_retColor(sk.avg)}">${_fmtPct(sk.avg)}</div>
                    <div class="bt-hs-h">${isBear ? '續跌' : '上漲'} ${_fmtRate(rate)}</div>
                </div>`;
            }).join('');
            return `<div class="bt-verdict-card ${cls}">
                <div class="bt-vc-head">
                    <div class="bt-vc-q">${st.name}｜${title}</div>
                    <span class="bt-vc-badge ${isBear ? 'bt-badge-con' : 'bt-badge-mom'}">近兩年 ${cnt} 次</span>
                </div>
                <div class="bt-vc-kpi-row">
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">+5日平均（${isBear ? '續跌率' : '上漲率'}）</div>
                        <div class="bt-kpi-val" style="color:${_retColor(h5.avg)}">${_fmtPct(h5.avg)}</div>
                        <div class="bt-kpi-sub">${isBear ? '續跌' : '上漲'} ${_fmtRate(isBear ? h5.down_rate : h5.up_rate)}</div>
                    </div>
                    <div class="bt-kpi">
                        <div class="bt-kpi-label">+20日平均（${isBear ? '續跌率' : '上漲率'}）</div>
                        <div class="bt-kpi-val" style="color:${_retColor(h20.avg)}">${_fmtPct(h20.avg)}</div>
                        <div class="bt-kpi-sub">${isBear ? '續跌' : '上漲'} ${_fmtRate(isBear ? h20.down_rate : h20.up_rate)}</div>
                    </div>
                </div>
                <div class="bt-horizon-strip" style="grid-template-columns:repeat(3,1fr);">${strip}</div>
            </div>`;
        };

        if (cards) {
            cards.innerHTML =
                makeBox('card-fear', '🔻 確認破底（跌破20日前低 >0.5%）', bd.count, bd, true) +
                makeBox('card-opt', '⚡ 破底翻（假破底站回前低）', sp.count, sp, false);
        }

        const evs = st.events || [];
        if (tbl) {
            tbl.innerHTML = `
                <thead>
                    <tr>
                        <th>觸發日期</th>
                        <th>線圖訊號</th>
                        <th class="num-cell">當日收盤</th>
                        <th class="num-cell">前20日低點</th>
                        <th class="num-cell">+5日</th>
                        <th class="num-cell">+10日</th>
                        <th class="num-cell">+20日</th>
                    </tr>
                </thead>
                <tbody>
                    ${evs.map(e => `<tr>
                        <td><strong>${e.date}</strong></td>
                        <td><span class="sig-chip ${e.type === 'breakdown' ? 'sig-bear' : 'sig-bull'}">${e.label}</span></td>
                        <td class="num-cell">${Number(e.close).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}</td>
                        <td class="num-cell muted">${Number(e.ref_low).toLocaleString('en-US', { minimumFractionDigits: 1, maximumFractionDigits: 1 })}</td>
                        <td class="num-cell" style="color:${_retColor(e.fwd_5)};font-weight:600;">${_fmtPct(e.fwd_5)}</td>
                        <td class="num-cell" style="color:${_retColor(e.fwd_10)};font-weight:600;">${_fmtPct(e.fwd_10)}</td>
                        <td class="num-cell" style="color:${_retColor(e.fwd_20)};font-weight:700;">${_fmtPct(e.fwd_20)}</td>
                    </tr>`).join('')}
                </tbody>
            `;
        }
        if (mCards) {
            mCards.innerHTML = evs.slice(0, 10).map(e => `<div class="bt-m-card">
                <div class="bt-m-head">
                    <div style="display:flex;align-items:center;gap:0.4rem;">
                        <strong style="font-size:0.86rem;">${e.date}</strong>
                        <span class="sig-chip ${e.type === 'breakdown' ? 'sig-bear' : 'sig-bull'}">${e.label}</span>
                    </div>
                    <span class="bt-m-sub">收 ${Number(e.close).toLocaleString('en-US', { maximumFractionDigits: 0 })} / 低 ${Number(e.ref_low).toLocaleString('en-US', { maximumFractionDigits: 0 })}</span>
                </div>
                <div class="bt-m-grid4" style="grid-template-columns:repeat(3,1fr);">
                    <div class="bt-m-cell"><span>+5日</span><strong style="color:${_retColor(e.fwd_5)}">${_fmtPct(e.fwd_5)}</strong></div>
                    <div class="bt-m-cell"><span>+10日</span><strong style="color:${_retColor(e.fwd_10)}">${_fmtPct(e.fwd_10)}</strong></div>
                    <div class="bt-m-cell"><span>+20日</span><strong style="color:${_retColor(e.fwd_20)}">${_fmtPct(e.fwd_20)}</strong></div>
                </div>
            </div>`).join('');
        }
    }

    function destroyRadarCharts() {
        if (_rdResizeObs) { _rdResizeObs.disconnect(); _rdResizeObs = null; }
        if (_rdPriceChart) { _rdPriceChart.remove(); _rdPriceChart = null; }
        if (_rdMaintChart) { _rdMaintChart.remove(); _rdMaintChart = null; }
    }

    function resizeRadarCharts() {
        const pBox = document.getElementById('rd-price-chart');
        const mBox = document.getElementById('rd-maint-chart');
        const isMobile = window.innerWidth <= 768;
        const pH = isMobile ? 205 : 250;
        const mH = isMobile ? 165 : 200;
        if (_rdPriceChart && pBox && pBox.clientWidth > 0) {
            pBox.style.height = pH + 'px';
            _rdPriceChart.applyOptions({ width: pBox.clientWidth, height: pH });
        }
        if (_rdMaintChart && mBox && mBox.clientWidth > 0) {
            mBox.style.height = mH + 'px';
            _rdMaintChart.applyOptions({ width: mBox.clientWidth, height: mH });
        }
    }

    function renderRadarCharts(mr) {
        destroyRadarCharts();
        const pBox = document.getElementById('rd-price-chart');
        const mBox = document.getElementById('rd-maint-chart');
        const hud = document.getElementById('rd-chart-hud');
        const seriesData = mr.daily_series || [];
        if (!pBox || !mBox || !seriesData.length || typeof LightweightCharts === 'undefined') return;

        const byDate = {};
        seriesData.forEach(d => { byDate[d.date] = d; });

        const isMobile = window.innerWidth <= 768;
        const pH = isMobile ? 205 : 250;
        const mH = isMobile ? 165 : 200;
        pBox.style.height = pH + 'px';
        mBox.style.height = mH + 'px';
        const width = pBox.clientWidth || pBox.parentElement.clientWidth || 340;

        const common = {
            width,
            layout: { background: { type: 'solid', color: '#131722' }, textColor: '#9ca3af', fontSize: isMobile ? 10 : 12 },
            grid: { vertLines: { color: '#1e2130' }, horzLines: { color: '#1e2130' } },
            crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
            handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
            handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
            timeScale: { borderColor: '#2d3250', timeVisible: false },
            rightPriceScale: { borderColor: '#2d3250' },
        };

        _rdPriceChart = LightweightCharts.createChart(pBox, { ...common, height: pH });
        _rdMaintChart = LightweightCharts.createChart(mBox, { ...common, height: mH });

        const priceSeries = _rdPriceChart.addSeries(LightweightCharts.AreaSeries, {
            lineColor: '#60a5fa',
            topColor: 'rgba(96, 165, 250, 0.26)',
            bottomColor: 'rgba(96, 165, 250, 0.02)',
            lineWidth: 2,
        });
        priceSeries.setData(seriesData.map(d => ({ time: d.date, value: d.close })));

        // 在大盤上標記歷次大斷頭／斷頭清洗點
        const evList = (mr.events || []).filter(e => e.group === 'flush').slice().reverse();
        const markers = evList.map(e => ({
            time: e.date,
            position: 'belowBar',
            color: e.type === 'extreme_flush' ? '#ef4444' : '#f97316',
            shape: 'arrowUp',
            text: e.type === 'extreme_flush' ? '大斷頭' : '斷頭',
        }));
        if (markers.length && typeof LightweightCharts.createSeriesMarkers === 'function') {
            LightweightCharts.createSeriesMarkers(priceSeries, markers);
        }

        const maintSeries = _rdMaintChart.addSeries(LightweightCharts.LineSeries, {
            color: '#fb923c',
            lineWidth: 2,
            priceFormat: { type: 'custom', formatter: v => v.toFixed(0) + '%' },
        });
        maintSeries.setData(seriesData.map(d => ({ time: d.date, value: d.est_maint })));

        [
            { price: 155, color: 'rgba(234,179,8,0.55)', style: LightweightCharts.LineStyle.Dotted, title: '警戒 155%' },
            { price: 145, color: 'rgba(249,115,22,0.75)', style: LightweightCharts.LineStyle.Dashed, title: '斷頭帶 145%' },
            { price: 140, color: 'rgba(239,68,68,0.85)', style: LightweightCharts.LineStyle.Dashed, title: '大斷頭 140%' },
        ].forEach(l => {
            maintSeries.createPriceLine({
                price: l.price,
                color: l.color,
                lineWidth: 1,
                lineStyle: l.style,
                axisLabelVisible: true,
                title: l.title,
            });
        });

        let syncing = false;
        _rdPriceChart.timeScale().subscribeVisibleLogicalRangeChange(r => {
            if (syncing || !r) return;
            syncing = true; _rdMaintChart.timeScale().setVisibleLogicalRange(r); syncing = false;
        });
        _rdMaintChart.timeScale().subscribeVisibleLogicalRangeChange(r => {
            if (syncing || !r) return;
            syncing = true; _rdPriceChart.timeScale().setVisibleLogicalRange(r); syncing = false;
        });

        const updateHud = (t) => {
            const d = byDate[t];
            if (!d || !hud) return;
            const mc = d.est_maint < 140 ? '#ef4444' : (d.est_maint < 145 ? '#f97316' : (d.est_maint < 155 ? '#eab308' : '#3fb950'));
            hud.innerHTML =
                `<span><strong>${d.date}</strong></span>` +
                `<span>加權 <strong>${Number(d.close).toLocaleString('en-US', { maximumFractionDigits: 0 })}</strong></span>` +
                `<span>估維持率 <strong style="color:${mc}">${d.est_maint}%</strong></span>` +
                `<span style="color:#8b949e;">融資 ${d.balance_b}億 (3日 ${_fmtPct(d.chg_3d_pct)})</span>` +
                `<span>實際後續：+5日 <strong style="color:${_retColor(d.fwd_5)}">${_fmtPct(d.fwd_5)}</strong> ｜ +20日 <strong style="color:${_retColor(d.fwd_20)}">${_fmtPct(d.fwd_20)}</strong> ｜ +60日 <strong style="color:${_retColor(d.fwd_60)}">${_fmtPct(d.fwd_60)}</strong></span>`;
        };

        _rdPriceChart.subscribeCrosshairMove(p => {
            if (p.time && byDate[p.time]) {
                updateHud(p.time);
                _rdMaintChart.setCrosshairPosition(byDate[p.time].est_maint, p.time, maintSeries);
            }
        });
        _rdMaintChart.subscribeCrosshairMove(p => {
            if (p.time && byDate[p.time]) {
                updateHud(p.time);
                _rdPriceChart.setCrosshairPosition(byDate[p.time].close, p.time, priceSeries);
            }
        });

        _rdPriceChart.timeScale().fitContent();
        _rdMaintChart.timeScale().fitContent();
        updateHud(seriesData[seriesData.length - 1].date);

        _rdResizeObs = new ResizeObserver(entries => {
            if (entries[0] && entries[0].contentRect.width > 0) {
                const w = entries[0].contentRect.width;
                if (_rdPriceChart) _rdPriceChart.applyOptions({ width: w });
                if (_rdMaintChart) _rdMaintChart.applyOptions({ width: w });
            }
        });
        _rdResizeObs.observe(pBox);
    }

    window.addEventListener('resize', () => {
        if (_rdState.rendered) resizeRadarCharts();
    });
"""


def load_or_compute_capital_flow():
    """優先讀取 15 分鐘內剛產出的 reports/capital_flow.json，否則即時執行第一階段資金流向分析。"""
    cf_path = report_dir / "capital_flow.json"
    if cf_path.exists():
        try:
            data = json.loads(cf_path.read_text(encoding="utf-8"))
            updated_iso = data.get("updated_iso")
            if updated_iso:
                dt = datetime.fromisoformat(updated_iso)
                age_sec = (datetime.now(TW_TZ) - dt).total_seconds()
                if 0 <= age_sec <= 900 and data.get("assets"):
                    return data
        except Exception as e:
            print(f"⚠️ 讀取既有 capital_flow.json 失敗: {e}")

    try:
        from capital_flow import analyze_capital_flow
        return analyze_capital_flow(save_json=True)
    except Exception as e:
        print(f"⚠️ 執行資金流向分析失敗: {e}")
        return None


def render_capital_flow_tab(flow: dict) -> str:
    """渲染『💸 資金流向』分頁骨架並內嵌 JSON（桌機／手機自適應）。"""
    if not flow or not flow.get("assets"):
        return """
        <div class="bt-empty">
            <div style="font-size:2.2rem;margin-bottom:0.6rem;">💸</div>
            <div style="font-size:1.05rem;font-weight:700;color:#f0f6fc;margin-bottom:0.4rem;">暫無資金流向資料</div>
            <div style="color:#8b949e;font-size:0.88rem;">請執行 <code>python capital_flow.py</code> 後重新產生儀表板。</div>
        </div>
        """

    cf_json = json.dumps(flow, ensure_ascii=False).replace("</", "<\\/")
    return f"""
        <div id="cf-root">
            <!-- 1. 現金流向總覽卡 -->
            <div class="cf-hero" id="cf-hero"></div>

            <!-- 2. 資金拉鋸雷達（避險/現金 ◀━━●━━▶ 風險/攻擊） -->
            <div class="section-header" style="justify-content:space-between;flex-wrap:wrap;gap:0.5rem;">
                <span class="section-title">⚖️ 資金流向拉鋸雷達（避險現金 ◀ 50 ▶ 風險攻擊）</span>
                <span style="font-size:0.78rem;color:#8b949e;">指標向右代表現金湧入風險／攻擊資產，向左代表退回債市／防禦／美元</span>
            </div>
            <div class="cf-tug-grid" id="cf-tug-grid"></div>

            <!-- 3. 近 3 個月大類資產資金分流走勢 -->
            <div class="section-header" style="justify-content:space-between;flex-wrap:wrap;gap:0.6rem;">
                <span class="section-title">📈 近 3 個月資金分流走勢（起點歸零累積報酬 %）</span>
                <div class="bt-seg-group" id="cf-chart-switch">
                    <button type="button" class="bt-seg-btn active" data-c="global">🌍 全球大類資產</button>
                    <button type="button" class="bt-seg-btn" data-c="tw">🇹🇼 台股核心 ETF</button>
                </div>
            </div>
            <div class="bt-chart-card">
                <div class="bt-chart-hud" id="cf-chart-hud">移至圖表上可同步檢視各類資產近 3 個月累計漲跌幅</div>
                <div class="cf-chart-legend" id="cf-chart-legend"></div>
                <div id="cf-line-chart" class="bt-chart-box" style="height:310px;"></div>
            </div>

            <!-- 4. 吸金 vs 失血 資金輪動總表（桌機表格 + 手機卡片） -->
            <div class="section-header" style="justify-content:space-between;flex-wrap:wrap;gap:0.6rem;">
                <span class="section-title">🧭 全球與台股資金輪動排行（量價吸金判定）</span>
                <div class="bt-toolbar-controls">
                    <div class="bt-seg-group" id="cf-group-filter">
                        <button type="button" class="bt-seg-btn active" data-g="all">全部</button>
                        <button type="button" class="bt-seg-btn" data-g="global">🌍 全球</button>
                        <button type="button" class="bt-seg-btn" data-g="tw">🇹🇼 台股 ETF</button>
                    </div>
                    <div class="bt-seg-group" id="cf-sort-switch">
                        <button type="button" class="bt-seg-btn active" data-s="flow_score">吸金評分</button>
                        <button type="button" class="bt-seg-btn" data-s="ret_5d">5日漲跌</button>
                        <button type="button" class="bt-seg-btn" data-s="ret_20d">20日漲跌</button>
                        <button type="button" class="bt-seg-btn" data-s="vol_ratio">量能倍數</button>
                    </div>
                </div>
            </div>
            <div class="ma-table-wrap desktop-only">
                <table class="ma-table bt-table" id="cf-asset-table"></table>
            </div>
            <div class="bt-mobile-cards mobile-only" id="cf-asset-cards"></div>

            <div class="bt-method-box">
                <strong>📘 資金流向判讀說明（第一階段：全球大類資產 ＋ 台股核心 ETF）</strong><br>
                • <strong>量能倍數（5D/20D）</strong>：以近 5 日平均成交金額 ÷ 近 20 日平均成交金額衡量資金進出熱度；<strong>&gt;= 1.12x 且收紅</strong> 判定為「🔥 真金流入」，<strong>&gt;= 1.12x 且收黑</strong> 判定為「🩸 放量撤出」。<br>
                • <strong>拉鋸位置（0～100）</strong>：結合配對比率的 5 日（55%）與 20 日（45%）變化計算，&gt; 50 偏向右側風險／攻擊／台股，&lt; 50 偏向左側避險／防禦／現金。<br>
                • <strong>相對基準（20日）</strong>：全球標的對比 S&amp;P 500 (SPY)、台股 ETF 對比 0050，正值代表跑贏大盤吸引超額資金。
            </div>
        </div>
        <script>
        window.__CAPITAL_FLOW__ = {cf_json};
        </script>
    """


CAPITAL_FLOW_CSS = """
        /* ── 休市提示與過去 5 日情緒走勢卡片 ── */
        .market-closed-banner {
            background: rgba(245, 158, 11, 0.12);
            border: 1px solid rgba(245, 158, 11, 0.4);
            border-left: 4px solid #f59e0b;
            border-radius: 10px;
            padding: 0.72rem 1rem;
            margin-bottom: 1.1rem;
            font-size: 0.86rem;
            color: #fde68a;
            display: flex;
            align-items: center;
            gap: 0.5rem;
        }
        .market-closed-banner strong { color: #fef3c7; }
        .sentiment-5d-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.15rem 1.3rem;
            margin-bottom: 1.2rem;
        }
        .s5d-header {
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 0.6rem;
            flex-wrap: wrap;
            margin-bottom: 0.9rem;
        }
        .s5d-title { font-size: 0.92rem; font-weight: 700; color: #f0f6fc; }
        .s5d-grid {
            display: grid;
            grid-template-columns: repeat(5, 1fr);
            gap: 0.75rem;
        }
        .s5d-col {
            background: #0d1117;
            border: 1px solid #21262d;
            border-radius: 10px;
            padding: 0.72rem 0.55rem;
            text-align: center;
            display: flex;
            flex-direction: column;
            align-items: center;
            gap: 0.22rem;
        }
        .s5d-col.is-latest {
            border-color: rgba(96, 165, 250, 0.55);
            background: rgba(96, 165, 250, 0.06);
        }
        .s5d-col.after-holiday {
            border-left: 2px dashed rgba(245, 158, 11, 0.6);
        }
        .s5d-date {
            font-size: 0.78rem;
            font-weight: 600;
            color: #c9d1d9;
            display: inline-flex;
            align-items: center;
            gap: 0.22rem;
        }
        .s5d-wd { color: #8b949e; font-weight: 400; font-size: 0.72rem; }
        .s5d-latest-tag {
            font-size: 0.64rem;
            padding: 1px 5px;
            border-radius: 999px;
            background: rgba(96, 165, 250, 0.2);
            color: #93c5fd;
        }
        .s5d-bar-stage {
            position: relative;
            width: 24px;
            height: 62px;
            background: #161b22;
            border: 1px solid #21262d;
            border-radius: 6px;
            margin: 0.25rem 0;
            display: flex;
            align-items: flex-end;
            overflow: hidden;
        }
        .s5d-mid-line {
            position: absolute;
            left: 0;
            right: 0;
            bottom: 50%;
            border-top: 1px dashed rgba(139, 148, 158, 0.45);
            z-index: 1;
        }
        .s5d-bar {
            width: 100%;
            border-radius: 4px 4px 0 0;
            transition: height 0.25s ease;
        }
        .s5d-score { font-size: 1.2rem; font-weight: 700; line-height: 1.15; }
        .s5d-delta { font-size: 0.74rem; font-weight: 600; line-height: 1.1; }
        .s5d-lvl-full { font-size: 0.74rem; color: #c9d1d9; }
        .s5d-lvl-short { display: none; font-size: 0.68rem; color: #c9d1d9; }
        .s5d-subs { font-size: 0.68rem; color: #8b949e; margin-top: 2px; }
        .s5d-holiday-bar {
            margin-top: 0.85rem;
            padding-top: 0.7rem;
            border-top: 1px solid #21262d;
            display: flex;
            align-items: center;
            flex-wrap: wrap;
            gap: 0.4rem 0.55rem;
            font-size: 0.76rem;
        }
        .s5d-h-label { color: #8b949e; font-weight: 600; white-space: nowrap; }
        .s5d-h-pills { display: flex; flex-wrap: wrap; gap: 0.4rem; }
        .s5d-h-pill {
            display: inline-block;
            padding: 2px 8px;
            border-radius: 999px;
            font-size: 0.73rem;
            font-weight: 600;
        }
        .s5d-h-pill.is-holiday {
            background: rgba(245, 158, 11, 0.15);
            color: #fbbf24;
            border: 1px solid rgba(245, 158, 11, 0.38);
        }
        .s5d-h-pill.is-weekend {
            background: rgba(139, 148, 158, 0.12);
            color: #8b949e;
            border: 1px solid #30363d;
        }
        /* ── 融資斷頭雷達卡片 ── */
        .margin-radar-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.15rem 1.3rem;
            margin-bottom: 1.15rem;
            display: flex;
            flex-direction: column;
            gap: 0.72rem;
        }
        .margin-radar-card.mr-extreme { border-left: 4px solid #ef4444; background: rgba(239, 68, 68, 0.06); }
        .margin-radar-card.mr-flush { border-left: 4px solid #f97316; background: rgba(249, 115, 22, 0.06); }
        .margin-radar-card.mr-warn { border-left: 4px solid #eab308; background: rgba(234, 179, 8, 0.05); }
        .margin-radar-card.mr-safe { border-left: 4px solid #22c55e; }
        .mr-top { display: flex; justify-content: space-between; align-items: flex-start; gap: 0.7rem; flex-wrap: wrap; }
        .mr-title { font-size: 0.88rem; font-weight: 700; color: #f0f6fc; margin-bottom: 0.25rem; }
        .mr-val-row { display: flex; align-items: baseline; flex-wrap: wrap; gap: 0.45rem; }
        .mr-sub-chip {
            font-size: 0.73rem;
            color: #c9d1d9;
            background: #0d1117;
            border: 1px solid #21262d;
            padding: 2px 7px;
            border-radius: 999px;
        }
        .mr-bar-wrap { margin-top: 0.1rem; }
        .mr-bar {
            position: relative;
            height: 11px;
            border-radius: 999px;
            background: linear-gradient(90deg, #ef4444 0%, #ef4444 30%, #f97316 40%, #eab308 60%, #22c55e 82%, #10b981 100%);
        }
        .mr-tick-line {
            position: absolute;
            top: 0;
            bottom: 0;
            width: 1.5px;
            background: rgba(13, 17, 23, 0.75);
        }
        .mr-metrics {
            display: grid;
            grid-template-columns: repeat(3, 1fr);
            gap: 0.65rem;
        }
        .mr-m-item {
            background: #0d1117;
            border: 1px solid #21262d;
            border-radius: 8px;
            padding: 0.58rem 0.75rem;
            display: flex;
            flex-direction: column;
            gap: 1px;
        }
        .mr-m-item span { font-size: 0.72rem; color: #8b949e; }
        .mr-m-item strong { font-size: 1.02rem; }
        .mr-m-item small { font-size: 0.69rem; color: #8b949e; }
        .mr-hint { font-size: 0.79rem; color: #c9d1d9; line-height: 1.5; }

        /* ── 大盤市場廣度／估值結構卡片與破底結構列 ── */
        .internals-grid {
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(260px, 1fr));
            gap: 1rem;
            margin-bottom: 1.35rem;
        }
        .internal-card { border-top: 2.5px solid #30363d; }
        .breadth-bar {
            display: flex;
            height: 7px;
            border-radius: 999px;
            overflow: hidden;
            background: #21262d;
            margin: 0.42rem 0 0.35rem;
        }
        .breadth-up { background: #3fb950; }
        .breadth-down { background: #f85149; }
        .idx-m-struct-bar {
            margin: 0 0.85rem 0.6rem;
            padding: 0.5rem 0.7rem;
            border-radius: 8px;
            background: #0d1117;
            border: 1px solid #21262d;
        }
        .idx-m-struct-bar.struct-bear { border-left: 3px solid #f85149; background: rgba(248, 81, 73, 0.06); }
        .idx-m-struct-bar.struct-bull { border-left: 3px solid #3fb950; background: rgba(63, 185, 80, 0.05); }
        .idx-m-struct-bar.struct-neutral { border-left: 3px solid #eab308; background: rgba(234, 179, 8, 0.06); }
        .idx-m-struct-top { display: flex; justify-content: space-between; align-items: center; gap: 0.4rem; flex-wrap: wrap; }
        .idx-m-dow { font-size: 0.72rem; color: #8b949e; font-weight: 600; }
        .idx-m-struct-detail { font-size: 0.72rem; color: #c9d1d9; margin-top: 0.25rem; line-height: 1.4; }

        /* ── 資金流向分頁樣式 ── */
        .cf-hero {
            display: grid;
            grid-template-columns: 1.15fr 1fr;
            gap: 1.15rem;
            margin-bottom: 1.5rem;
        }
        .cf-hero-main, .cf-hero-rank {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.35rem;
        }
        .cf-hero-top { display: flex; align-items: center; gap: 0.9rem; margin-bottom: 0.9rem; }
        .cf-hero-emoji { font-size: 2.4rem; line-height: 1; }
        .cf-hero-score { font-size: 2rem; font-weight: 700; line-height: 1.2; }
        .cf-hero-level { font-size: 0.96rem; font-weight: 600; margin-left: 0.35rem; }
        .cf-headline {
            background: rgba(96, 165, 250, 0.08);
            border: 1px solid rgba(96, 165, 250, 0.25);
            border-radius: 10px;
            padding: 0.78rem 0.95rem;
            font-size: 0.9rem;
            color: #f0f6fc;
            line-height: 1.55;
            margin: 0.85rem 0;
        }
        .cf-fx-strip { display: flex; flex-wrap: wrap; gap: 0.55rem; }
        .cf-fx-pill {
            background: #0d1117;
            border: 1px solid #21262d;
            border-radius: 8px;
            padding: 0.38rem 0.72rem;
            font-size: 0.78rem;
            color: #c9d1d9;
        }
        .cf-hero-rank {
            display: grid;
            grid-template-columns: 1fr 1fr;
            gap: 0.85rem;
        }
        .cf-rank-col { display: flex; flex-direction: column; gap: 0.5rem; }
        .cf-rank-title { font-size: 0.84rem; font-weight: 700; color: #f0f6fc; padding-bottom: 0.35rem; border-bottom: 1px solid #21262d; }
        .cf-rank-item {
            background: #0d1117;
            border: 1px solid #21262d;
            border-radius: 8px;
            padding: 0.55rem 0.7rem;
            display: flex;
            justify-content: space-between;
            align-items: center;
            gap: 0.5rem;
        }
        .cf-rank-name { font-size: 0.82rem; font-weight: 600; color: #e6edf3; }
        .cf-rank-sub { font-size: 0.7rem; color: #8b949e; }
        .cf-rank-val { text-align: right; font-size: 0.82rem; font-weight: 700; white-space: nowrap; }

        /* ── 資金拉鋸卡片 ── */
        .cf-tug-grid {
            display: grid;
            grid-template-columns: repeat(2, 1fr);
            gap: 1rem;
            margin-bottom: 1.7rem;
        }
        .cf-tug-card {
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.1rem 1.2rem;
            display: flex;
            flex-direction: column;
            gap: 0.55rem;
        }
        .cf-tug-head { display: flex; justify-content: space-between; align-items: center; gap: 0.5rem; flex-wrap: wrap; }
        .cf-tug-title { font-size: 0.92rem; font-weight: 700; color: #f0f6fc; }
        .cf-tug-ends { display: flex; justify-content: space-between; font-size: 0.76rem; font-weight: 600; color: #c9d1d9; }
        .cf-tug-track {
            position: relative;
            height: 12px;
            background: #0d1117;
            border: 1px solid #21262d;
            border-radius: 999px;
            overflow: hidden;
        }
        .cf-tug-mid { position: absolute; left: 50%; top: 0; bottom: 0; width: 1.5px; background: #484f58; z-index: 1; }
        .cf-tug-fill { position: absolute; top: 1px; bottom: 1px; border-radius: 999px; }
        .cf-tug-dot {
            position: absolute;
            top: 50%;
            width: 10px;
            height: 10px;
            border-radius: 50%;
            background: #f0f6fc;
            border: 2px solid #0d1117;
            transform: translate(-50%, -50%);
            z-index: 2;
        }
        .cf-tug-foot {
            display: flex;
            justify-content: space-between;
            flex-wrap: wrap;
            gap: 0.35rem;
            font-size: 0.75rem;
            color: #8b949e;
        }
        .cf-tug-desc { font-size: 0.74rem; color: #6e7681; }

        .cf-chart-legend {
            display: flex;
            flex-wrap: wrap;
            gap: 0.45rem 0.9rem;
            padding: 0.55rem 1rem;
            background: #131722;
            border-bottom: 1px solid #1e2130;
            font-size: 0.78rem;
        }
        .cf-leg-item { display: inline-flex; align-items: center; gap: 0.32rem; color: #c9d1d9; }
        .cf-leg-dot { width: 9px; height: 9px; border-radius: 50%; display: inline-block; }

        .cf-score-bar-wrap { display: inline-flex; align-items: center; gap: 0.45rem; }
        .cf-score-track { width: 64px; height: 7px; background: #21262d; border-radius: 999px; overflow: hidden; display: inline-block; vertical-align: middle; }
        .cf-score-fill { height: 100%; border-radius: 999px; }

        @media (max-width: 960px) {
            .cf-hero { grid-template-columns: 1fr; }
        }
        @media (max-width: 768px) {
            .cf-hero { gap: 0.85rem; margin-bottom: 1.15rem; }
            .cf-hero-main, .cf-hero-rank { padding: 1rem; }
            .cf-hero-emoji { font-size: 2rem; }
            .cf-hero-score { font-size: 1.65rem; }
            .cf-headline { font-size: 0.84rem; padding: 0.65rem 0.8rem; margin: 0.65rem 0; }
            .cf-hero-rank { grid-template-columns: 1fr; gap: 0.85rem; }
            .cf-tug-grid { grid-template-columns: 1fr; gap: 0.75rem; margin-bottom: 1.25rem; }
            .cf-tug-card { padding: 0.9rem 0.95rem; }
            .cf-tug-ends { font-size: 0.72rem; }
            .cf-chart-legend { padding: 0.45rem 0.75rem; font-size: 0.72rem; gap: 0.3rem 0.65rem; }

            .market-closed-banner { padding: 0.6rem 0.8rem; font-size: 0.78rem; margin-bottom: 0.85rem; }
            .sentiment-5d-card { padding: 0.9rem 0.75rem; margin-bottom: 0.9rem; }
            .s5d-header { margin-bottom: 0.65rem; }
            .s5d-title { font-size: 0.86rem; }
            .s5d-grid { gap: 0.35rem; }
            .s5d-col { padding: 0.5rem 0.2rem; border-radius: 8px; gap: 0.16rem; }
            .s5d-date { font-size: 0.7rem; }
            .s5d-wd { display: none; }
            .s5d-latest-tag { display: none; }
            .s5d-bar-stage { width: 18px; height: 48px; margin: 0.15rem 0; }
            .s5d-score { font-size: 0.96rem; }
            .s5d-delta { font-size: 0.66rem; }
            .s5d-lvl-full { display: none; }
            .s5d-lvl-short { display: block; }
            .s5d-subs { display: none; }
            .s5d-holiday-bar { margin-top: 0.65rem; padding-top: 0.55rem; font-size: 0.72rem; }
            .s5d-h-pill { font-size: 0.68rem; padding: 2px 7px; }
            .internals-grid { grid-template-columns: 1fr; gap: 0.65rem; margin-bottom: 1rem; }
            .margin-radar-card { padding: 0.95rem 0.9rem; margin-bottom: 0.85rem; }
            .mr-metrics { grid-template-columns: 1fr; gap: 0.45rem; }
            .mr-m-item { flex-direction: row; justify-content: space-between; align-items: center; flex-wrap: wrap; padding: 0.5rem 0.68rem; }
            .mr-m-item small { width: 100%; }
        }
"""


CAPITAL_FLOW_SCRIPT = r"""
    // ── 資金流向分頁互動邏輯 ──
    let _cfState = { chartGroup: 'global', groupFilter: 'all', sortBy: 'flow_score', rendered: false };
    let _cfChart = null;
    let _cfResizeObs = null;

    function initCapitalFlowTab() {
        const data = window.__CAPITAL_FLOW__;
        if (!data || !data.assets) return;
        _cfState.rendered = true;

        document.querySelectorAll('#cf-chart-switch .bt-seg-btn').forEach(btn => {
            btn.onclick = () => {
                _cfState.chartGroup = btn.dataset.c;
                document.querySelectorAll('#cf-chart-switch .bt-seg-btn').forEach(x => x.classList.toggle('active', x.dataset.c === _cfState.chartGroup));
                renderFlowChart(data);
            };
        });
        document.querySelectorAll('#cf-group-filter .bt-seg-btn').forEach(btn => {
            btn.onclick = () => {
                _cfState.groupFilter = btn.dataset.g;
                document.querySelectorAll('#cf-group-filter .bt-seg-btn').forEach(x => x.classList.toggle('active', x.dataset.g === _cfState.groupFilter));
                renderFlowAssets(data);
            };
        });
        document.querySelectorAll('#cf-sort-switch .bt-seg-btn').forEach(btn => {
            btn.onclick = () => {
                _cfState.sortBy = btn.dataset.s;
                document.querySelectorAll('#cf-sort-switch .bt-seg-btn').forEach(x => x.classList.toggle('active', x.dataset.s === _cfState.sortBy));
                renderFlowAssets(data);
            };
        });

        renderFlowHero(data);
        renderFlowTug(data);
        renderFlowAssets(data);
        setTimeout(() => renderFlowChart(data), 30);
    }

    function renderFlowHero(data) {
        const el = document.getElementById('cf-hero');
        if (!el) return;
        const s = data.summary || {};
        const ptr = Math.max(2, Math.min(98, Number(s.risk_score || 50)));

        const fxPills = [];
        if (s.fx) {
            const twdDir = s.fx.twd_stronger ? '台幣升值・偏匯入' : '台幣貶值・偏匯出';
            fxPills.push(`<span class="cf-fx-pill">💵 美元兌台幣 <strong>${s.fx.usdtwd}</strong> <span style="color:${s.fx.twd_stronger ? '#3fb950' : '#f85149'}">(${_fmtPct(s.fx.ret_5d)} · ${twdDir})</span></span>`);
        }
        if (s.dxy) {
            fxPills.push(`<span class="cf-fx-pill">🌐 美元指數 <strong>${s.dxy.close}</strong> <span style="color:${_retColor(s.dxy.ret_5d)}">(5日 ${_fmtPct(s.dxy.ret_5d)})</span></span>`);
        }

        const rankItemHtml = (a) => {
            const vr = a.vol_ratio !== null && a.vol_ratio !== undefined ? ` · 量比 ${a.vol_ratio.toFixed(2)}x` : '';
            return `<div class="cf-rank-item">
                <div>
                    <div class="cf-rank-name">${a.name}</div>
                    <div class="cf-rank-sub">${a.category}${vr} · ${a.status.label}</div>
                </div>
                <div class="cf-rank-val">
                    <div style="color:${_retColor(a.ret_5d)}">5日 ${_fmtPct(a.ret_5d)}</div>
                    <div style="font-size:0.7rem;color:${_retColor(a.ret_20d)}">20日 ${_fmtPct(a.ret_20d)}</div>
                </div>
            </div>`;
        };

        el.innerHTML = `
            <div class="cf-hero-main">
                <div class="cf-hero-top">
                    <span class="cf-hero-emoji">${s.emoji || '💸'}</span>
                    <div>
                        <div class="gauge-label">資金風險偏好評分（Risk-On / Risk-Off）</div>
                        <div class="cf-hero-score" style="color:${s.color || '#60a5fa'}">${s.risk_score ?? 50} <span class="cf-hero-level">${s.level || ''}</span></div>
                    </div>
                </div>
                <div class="gauge-bar-wrap">
                    <div class="gauge-bar">
                        <div class="gauge-pointer" style="left:${ptr}%;"></div>
                    </div>
                    <div class="gauge-ticks">
                        <span>0 全面避險</span>
                        <span>35 偏防禦</span>
                        <span>50 中性輪動</span>
                        <span>65 偏風險</span>
                        <span>100 積極攻擊</span>
                    </div>
                </div>
                <div class="cf-headline">💡 ${s.headline || ''}</div>
                <div class="cf-fx-strip">${fxPills.join('')}</div>
            </div>
            <div class="cf-hero-rank">
                <div class="cf-rank-col">
                    <div class="cf-rank-title">🔥 近期最吸金 Top 3</div>
                    ${(s.top_inflow || []).map(rankItemHtml).join('')}
                </div>
                <div class="cf-rank-col">
                    <div class="cf-rank-title">❄️ 近期失血最多 Top 3</div>
                    ${(s.top_outflow || []).map(rankItemHtml).join('')}
                </div>
            </div>
        `;
    }

    function renderFlowTug(data) {
        const grid = document.getElementById('cf-tug-grid');
        if (!grid) return;
        const pairs = data.tug_of_war || [];
        grid.innerHTML = pairs.map(p => {
            // 左端 (0) = 避險/防禦 (right_label)，右端 (100) = 風險/攻擊 (left_label)，與 0→100 儀表方向一致
            const pos = Number(p.position ?? 50);
            const isRisk = pos >= 50;
            const leftPct = isRisk ? 50 : pos;
            const widthPct = Math.abs(pos - 50);
            const fillColor = isRisk ? '#3fb950' : '#f85149';
            const badgeCls = p.tilt.startsWith('left') ? 'badge-bull' : (p.tilt.startsWith('right') ? 'badge-bear' : 'badge-neutral');
            const maTag = p.above_ma20 ? '<span class="ma-above">▲ 站上20日均比</span>' : '<span class="ma-below">▼ 跌破20日均比</span>';

            return `<div class="cf-tug-card">
                <div class="cf-tug-head">
                    <div class="cf-tug-title">${p.title}</div>
                    <span class="trend-badge ${badgeCls}">${p.verdict}</span>
                </div>
                <div class="cf-tug-ends">
                    <span style="color:${!isRisk ? '#f85149' : '#8b949e'}">${p.right_label}</span>
                    <span style="color:${isRisk ? '#3fb950' : '#8b949e'}">${p.left_label}</span>
                </div>
                <div class="cf-tug-track">
                    <div class="cf-tug-mid"></div>
                    <div class="cf-tug-fill" style="left:${leftPct}%;width:${widthPct}%;background:${fillColor};"></div>
                    <div class="cf-tug-dot" style="left:${pos}%;"></div>
                </div>
                <div class="cf-tug-foot">
                    <span>5日比率 <strong style="color:${_retColor(p.chg_5d)}">${_fmtPct(p.chg_5d)}</strong> ｜ 20日 <strong style="color:${_retColor(p.chg_20d)}">${_fmtPct(p.chg_20d)}</strong></span>
                    <span>${maTag}</span>
                </div>
                <div class="cf-tug-desc">${p.desc}</div>
            </div>`;
        }).join('');
    }

    function renderFlowAssets(data) {
        const tbl = document.getElementById('cf-asset-table');
        const mCards = document.getElementById('cf-asset-cards');
        const list = (data.assets || [])
            .filter(a => _cfState.groupFilter === 'all' || a.group === _cfState.groupFilter)
            .slice()
            .sort((a, b) => {
                const k = _cfState.sortBy;
                const va = a[k] ?? -999;
                const vb = b[k] ?? -999;
                return vb - va;
            });

        const toneCls = (tone) => tone === 'bull' ? 'badge-bull' : (tone === 'bear' ? 'badge-bear' : 'badge-neutral');
        const scoreBarColor = (sc) => sc >= 60 ? '#3fb950' : (sc <= 40 ? '#f85149' : '#eab308');

        if (tbl) {
            tbl.innerHTML = `
                <thead>
                    <tr>
                        <th>標的</th>
                        <th>分類</th>
                        <th class="num-cell">最新價</th>
                        <th class="num-cell">今日</th>
                        <th class="num-cell">5日漲跌</th>
                        <th class="num-cell">20日漲跌</th>
                        <th class="num-cell">相對基準 (20日)</th>
                        <th class="num-cell">量能倍數 (5D/20D)</th>
                        <th>量價吸金判定</th>
                        <th class="num-cell">吸金評分</th>
                    </tr>
                </thead>
                <tbody>
                    ${list.map(a => {
                        const vrTxt = a.vol_ratio !== null && a.vol_ratio !== undefined
                            ? `<span style="color:${a.vol_ratio >= 1.12 ? '#60a5fa' : '#c9d1d9'};font-weight:${a.vol_ratio >= 1.12 ? 700 : 400};">${a.vol_ratio.toFixed(2)}x</span>`
                            : '<span class="muted">—</span>';
                        const sc = Number(a.flow_score ?? 50);
                        return `<tr>
                            <td><strong>${a.name}</strong><div class="sym-sub">${a.symbol} · ${a.date}</div></td>
                            <td><span class="muted">${a.category}</span></td>
                            <td class="num-cell"><strong>${Number(a.close).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</strong></td>
                            <td class="num-cell" style="color:${_retColor(a.ret_1d)};font-weight:600;">${_fmtPct(a.ret_1d)}</td>
                            <td class="num-cell" style="color:${_retColor(a.ret_5d)};font-weight:700;">${_fmtPct(a.ret_5d)}</td>
                            <td class="num-cell" style="color:${_retColor(a.ret_20d)};font-weight:700;">${_fmtPct(a.ret_20d)}</td>
                            <td class="num-cell" style="color:${_retColor(a.rel_20d)};font-weight:600;">${_fmtPct(a.rel_20d)}</td>
                            <td class="num-cell">${vrTxt}</td>
                            <td><span class="trend-badge ${toneCls(a.status.tone)}">${a.status.label}</span></td>
                            <td class="num-cell">
                                <div class="cf-score-bar-wrap">
                                    <span class="cf-score-track"><span class="cf-score-fill" style="width:${sc}%;background:${scoreBarColor(sc)};"></span></span>
                                    <strong style="min-width:32px;">${sc.toFixed(1)}</strong>
                                </div>
                            </td>
                        </tr>`;
                    }).join('')}
                </tbody>
            `;
        }

        if (mCards) {
            mCards.innerHTML = list.map(a => {
                const sc = Number(a.flow_score ?? 50);
                const vrTxt = a.vol_ratio !== null && a.vol_ratio !== undefined ? `${a.vol_ratio.toFixed(2)}x` : '—';
                return `<div class="bt-m-card">
                    <div class="bt-m-head">
                        <div>
                            <div class="bt-m-title">${a.name}</div>
                            <div class="bt-m-sub">${a.category} · ${a.symbol} · 收 ${Number(a.close).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })}</div>
                        </div>
                        <span class="trend-badge ${toneCls(a.status.tone)}">${a.status.label}</span>
                    </div>
                    <div class="bt-m-grid4">
                        <div class="bt-m-cell"><span>5日</span><strong style="color:${_retColor(a.ret_5d)}">${_fmtPct(a.ret_5d)}</strong></div>
                        <div class="bt-m-cell"><span>20日</span><strong style="color:${_retColor(a.ret_20d)}">${_fmtPct(a.ret_20d)}</strong></div>
                        <div class="bt-m-cell"><span>相對基準</span><strong style="color:${_retColor(a.rel_20d)}">${_fmtPct(a.rel_20d)}</strong></div>
                        <div class="bt-m-cell"><span>量能比</span><strong style="color:${(a.vol_ratio ?? 0) >= 1.12 ? '#60a5fa' : '#e6edf3'}">${vrTxt}</strong></div>
                    </div>
                    <div class="bt-m-foot">
                        <span>吸金評分：<strong style="color:${scoreBarColor(sc)}">${sc.toFixed(1)}</strong> / 100</span>
                        <span class="cf-score-track" style="width:96px;"><span class="cf-score-fill" style="width:${sc}%;background:${scoreBarColor(sc)};"></span></span>
                    </div>
                </div>`;
            }).join('');
        }
    }

    function destroyFlowChart() {
        if (_cfResizeObs) { _cfResizeObs.disconnect(); _cfResizeObs = null; }
        if (_cfChart) { _cfChart.remove(); _cfChart = null; }
    }

    function resizeFlowChart() {
        const box = document.getElementById('cf-line-chart');
        if (_cfChart && box && box.clientWidth > 0) {
            const h = window.innerWidth <= 768 ? 240 : 310;
            box.style.height = h + 'px';
            _cfChart.applyOptions({ width: box.clientWidth, height: h });
        }
    }

    function renderFlowChart(data) {
        destroyFlowChart();
        const box = document.getElementById('cf-line-chart');
        const leg = document.getElementById('cf-chart-legend');
        const hud = document.getElementById('cf-chart-hud');
        const chartObj = (data.charts || {})[_cfState.chartGroup];
        if (!box || !chartObj || !chartObj.series || !chartObj.series.length) return;
        if (typeof LightweightCharts === 'undefined') {
            box.innerHTML = '<div style="padding:2rem;text-align:center;color:#f85149;">⚠️ 無法載入 Lightweight Charts 元件</div>';
            return;
        }

        const isMobile = window.innerWidth <= 768;
        const height = isMobile ? 240 : 310;
        box.style.height = height + 'px';
        const width = box.clientWidth || box.parentElement.clientWidth || 340;

        _cfChart = LightweightCharts.createChart(box, {
            width,
            height,
            layout: { background: { type: 'solid', color: '#131722' }, textColor: '#9ca3af', fontSize: isMobile ? 10 : 12 },
            grid: { vertLines: { color: '#1e2130' }, horzLines: { color: '#1e2130' } },
            crosshair: { mode: LightweightCharts.CrosshairMode.Normal },
            handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false },
            handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true },
            timeScale: { borderColor: '#2d3250', timeVisible: false },
            rightPriceScale: { borderColor: '#2d3250' },
        });

        const seriesHandles = [];
        chartObj.series.forEach((s, i) => {
            const line = _cfChart.addSeries(LightweightCharts.LineSeries, {
                color: s.color,
                lineWidth: i === 0 ? 2.4 : 1.8,
                priceFormat: { type: 'custom', formatter: v => (v > 0 ? '+' : '') + v.toFixed(1) + '%' },
                lastValueVisible: true,
                priceLineVisible: false,
            });
            line.setData(s.data);
            if (i === 0) {
                line.createPriceLine({
                    price: 0,
                    color: 'rgba(139,148,158,0.45)',
                    lineWidth: 1,
                    lineStyle: LightweightCharts.LineStyle.Dashed,
                    axisLabelVisible: false,
                    title: '0%',
                });
            }
            const byTime = {};
            s.data.forEach(pt => { byTime[pt.time] = pt.value; });
            seriesHandles.push({ label: s.label, color: s.color, byTime, latest: s.latest_pct });
        });

        if (leg) {
            leg.innerHTML = seriesHandles.map(s =>
                `<span class="cf-leg-item"><span class="cf-leg-dot" style="background:${s.color}"></span>${s.label} <strong style="color:${_retColor(s.latest)}">${_fmtPct(s.latest)}</strong></span>`
            ).join('');
        }

        const updateHud = (timeStr) => {
            if (!hud) return;
            const items = seriesHandles.map(s => {
                const v = s.byTime[timeStr];
                return `<span><span style="color:${s.color}">●</span> ${s.label} <strong style="color:${_retColor(v)}">${_fmtPct(v)}</strong></span>`;
            }).join('');
            hud.innerHTML = `<strong>${timeStr}</strong> ${items}`;
        };

        _cfChart.subscribeCrosshairMove(param => {
            if (param.time) updateHud(param.time);
        });

        const lastDate = chartObj.dates[chartObj.dates.length - 1];
        if (lastDate) updateHud(lastDate);

        _cfChart.timeScale().fitContent();
        _cfResizeObs = new ResizeObserver(entries => {
            if (entries[0] && entries[0].contentRect.width > 0 && _cfChart) {
                _cfChart.applyOptions({ width: entries[0].contentRect.width });
            }
        });
        _cfResizeObs.observe(box);
    }

    window.addEventListener('resize', () => {
        if (_cfState.rendered) resizeFlowChart();
    });
"""


# ==========================================
# 4. HTML Generation
# ==========================================
def generate_html():
    sentiment_data = load_or_compute_sentiment()
    backtest_data = load_or_compute_sentiment_backtest()
    sentiment_html = render_sentiment_section(sentiment_data, backtest_data)
    flow_data = load_or_compute_capital_flow()
    flow_tab_html = render_capital_flow_tab(flow_data)
    accuracy_tab_html = render_accuracy_tab(backtest_data)
    radar_tab_html = render_radar_backtest_tab(backtest_data)
    dashboard_data = fetch_dashboard_data()
    
    # Generate dashboard sections HTML
    dashboard_html = ""
    for cat_name, data in dashboard_data.items():
        if not data: continue
        
        cards = ""
        for idx in data:
            color = "#3fb950" if idx["change"] >= 0 else "#f85149"
            sign = "+" if idx["change"] >= 0 else ""
            cards += f"""
            <div class="index-card">
                <div class="index-name">{idx['name']}</div>
                <div class="index-price">{idx['price']:,.2f} <span class="unit">{idx['unit']}</span></div>
                <div class="index-change" style="color: {color}">
                    {sign}{idx['change']:,.2f} ({sign}{idx['change_pct']:.2f}%)
                </div>
            </div>"""
        
        dashboard_html += f"""
        <div class="section-header">
            <span class="section-title">{cat_name}</span>
        </div>
        <div class="index-grid">
            {cards}
        </div>"""

    # Parse industry reports
    html_files = sorted(report_dir.glob("*.html"), key=lambda p: p.name)
    items = []
    for path in html_files:
        if path.name == "index.html": continue
        m = re.match(r"(.+)_(\d{8})\.html", path.name)
        if m:
            raw_name = m.group(1)
            date_str = m.group(2)
            display = raw_name.replace("_", " ")
            items.append({"display": display, "file": path.name, "date": f"{date_str[:4]}-{date_str[4:6]}-{date_str[6:]}" })

    items.sort(key=lambda x: x["date"], reverse=True)
    report_cards = ""
    for it in items:
        report_cards += f"""
        <a href="{it['file']}" class="card">
            <div class="card-icon">📊</div>
            <div class="card-title">{it['display']}</div>
            <div class="card-date">{it['date']}</div>
        </a>"""

    no_reports = "<p class='no-report'>尚未產生任何族群報告。</p>" if not report_cards else ""

    html_template = f"""<!DOCTYPE html>
<html lang="zh-TW">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>TWStockPilot — 全球局勢儀表板</title>
    <link rel="preconnect" href="https://fonts.googleapis.com">
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700&display=swap" rel="stylesheet">
    <script src="lightweight-charts.standalone.production.js"></script>
    <style>
        *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
        body {{
            font-family: 'Inter', -apple-system, system-ui, sans-serif;
            background: #0d1117;
            color: #e6edf3;
            min-height: 100vh;
            line-height: 1.6;
        }}
        header {{
            background: linear-gradient(135deg, #1a2236 0%, #0d1117 100%);
            border-bottom: 1px solid #21262d;
            padding: 3rem 1.5rem 2.5rem;
            text-align: center;
        }}
        .logo {{ font-size: 2.8rem; font-weight: 700; letter-spacing: -1.5px; margin-bottom: 0.5rem; }}
        .logo span {{ color: #60a5fa; }}
        .subtitle {{ color: #8b949e; font-size: 1.1rem; }}
        .updated {{
            display: inline-block;
            margin-top: 1.5rem;
            background: rgba(48, 54, 61, 0.4);
            border: 1px solid #30363d;
            border-radius: 20px;
            padding: 0.4rem 1.2rem;
            font-size: 0.85rem;
            color: #8b949e;
        }}
        .updated span {{ color: #3fb950; font-weight: 600; }}
        
        .refresh-btn {{
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            margin-top: 1.2rem;
            margin-left: 0.8rem;
            background: rgba(96, 165, 250, 0.12);
            border: 1px solid rgba(96, 165, 250, 0.35);
            border-radius: 20px;
            padding: 0.4rem 1.2rem;
            font-size: 0.85rem;
            color: #60a5fa;
            cursor: pointer;
            transition: all 0.2s;
            font-family: inherit;
        }}
        .refresh-btn:hover {{ background: rgba(96, 165, 250, 0.22); border-color: #60a5fa; }}
        .refresh-btn:disabled {{ opacity: 0.5; cursor: not-allowed; }}
        
        .analyze-btn {{
            display: inline-flex;
            align-items: center;
            gap: 0.4rem;
            margin-top: 1.2rem;
            margin-left: 0.5rem;
            background: rgba(245, 158, 11, 0.12);
            border: 1px solid rgba(245, 158, 11, 0.35);
            border-radius: 20px;
            padding: 0.4rem 1.2rem;
            font-size: 0.85rem;
            color: #fbd38d;
            cursor: pointer;
            transition: all 0.2s;
            font-family: inherit;
        }}
        .analyze-btn:hover {{ background: rgba(245, 158, 11, 0.22); border-color: #fbd38d; }}
        .analyze-btn:disabled {{ opacity: 0.5; cursor: not-allowed; }}
        
        /* 全螢幕 loading 遮罩 */
        #loading-overlay {{
            display: none;
            position: fixed;
            inset: 0;
            background: rgba(13, 17, 23, 0.82);
            backdrop-filter: blur(4px);
            z-index: 999;
            flex-direction: column;
            align-items: center;
            justify-content: center;
            gap: 1rem;
            color: #e6edf3;
            font-size: 1.1rem;
        }}
        #loading-overlay.show {{ display: flex; }}
        .spinner {{
            width: 40px; height: 40px;
            border: 3px solid #30363d;
            border-top-color: #60a5fa;
            border-radius: 50%;
            animation: spin 0.8s linear infinite;
        }}
        @keyframes spin {{ to {{ transform: rotate(360deg); }} }}
        
        main {{ max-width: 1240px; margin: 0 auto; padding: 3rem 1.5rem; }}
        
        .section-header {{
            display: flex;
            align-items: center;
            margin: 2rem 0 1.2rem;
            padding-bottom: 0.8rem;
            border-bottom: 1px solid #21262d;
        }}
        .section-header:first-child {{ margin-top: 0; }}
        .section-title {{
            font-size: 1.1rem;
            font-weight: 700;
            color: #f0f6fc;
            letter-spacing: 0.5px;
            text-transform: uppercase;
        }}
        
        .index-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
            gap: 1.2rem;
        }}
        .index-card {{
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.5rem;
            text-align: center;
            transition: all 0.2s;
        }}
        .index-card:hover {{ transform: translateY(-3px); border-color: #444c56; background: #1c2128; }}
        .index-name {{ font-size: 0.85rem; color: #8b949e; font-weight: 600; margin-bottom: 0.5rem; }}
        .index-price {{ font-size: 1.5rem; font-weight: 700; color: #f0f6fc; margin-bottom: 0.3rem; }}
        .index-price .unit {{ font-size: 0.85rem; font-weight: 400; color: #8b949e; margin-left: 4px; }}
        .index-change {{ font-size: 0.9rem; font-weight: 600; }}

        .report-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(280px, 1fr));
            gap: 1.2rem;
        }}
        .card {{
            display: flex;
            flex-direction: column;
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.8rem;
            text-decoration: none;
            color: inherit;
            transition: all 0.2s cubic-bezier(0.4, 0, 0.2, 1);
        }}
        .card:hover {{
            border-color: #60a5fa;
            transform: translateY(-4px);
            background: #1c2128;
            box-shadow: 0 12px 24px rgba(0,0,0,0.3);
        }}
        .card-icon {{ font-size: 2.2rem; margin-bottom: 1rem; }}
        .card-title {{ font-size: 1.3rem; font-weight: 700; color: #f0f6fc; margin-bottom: 0.6rem; }}
        .card-date {{ font-size: 0.9rem; color: #8b949e; }}
        
        .no-report {{ color: #8b949e; text-align: center; padding: 4rem; font-style: italic; }}

        /* ── 市場情緒與大盤均線區塊 ── */
        .sentiment-hero {{
            display: grid;
            grid-template-columns: 1.25fr 1fr;
            gap: 1.2rem;
            margin-bottom: 1.2rem;
        }}
        .sentiment-gauge-card, .sentiment-subs-card {{
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.5rem;
        }}
        .gauge-top {{ display: flex; align-items: center; gap: 1rem; margin-bottom: 1.2rem; }}
        .gauge-emoji {{ font-size: 2.6rem; line-height: 1; }}
        .gauge-label {{ font-size: 0.85rem; color: #8b949e; font-weight: 600; }}
        .gauge-score {{ font-size: 2.2rem; font-weight: 700; line-height: 1.2; }}
        .gauge-level {{ font-size: 1rem; font-weight: 600; margin-left: 0.4rem; opacity: 0.95; }}
        .gauge-bar-wrap {{ margin-top: 0.5rem; }}
        .gauge-bar {{
            position: relative;
            height: 12px;
            border-radius: 999px;
            background: linear-gradient(90deg, #ef4444 0%, #f97316 25%, #eab308 50%, #22c55e 75%, #10b981 100%);
        }}
        .gauge-pointer {{
            position: absolute;
            top: -4px;
            width: 6px;
            height: 20px;
            background: #f0f6fc;
            border: 2px solid #0d1117;
            border-radius: 4px;
            transform: translateX(-50%);
            box-shadow: 0 0 8px rgba(255,255,255,0.65);
        }}
        .gauge-ticks {{
            display: flex;
            justify-content: space-between;
            font-size: 0.72rem;
            color: #8b949e;
            margin-top: 0.45rem;
        }}
        .sentiment-subs-card {{ display: flex; flex-direction: column; justify-content: center; gap: 0.95rem; }}
        .sub-metric-head {{ display: flex; justify-content: space-between; font-size: 0.88rem; margin-bottom: 0.35rem; }}
        .sub-bar-track {{ height: 8px; background: #21262d; border-radius: 999px; overflow: hidden; }}
        .sub-bar-fill {{ height: 100%; border-radius: 999px; transition: width 0.3s ease; }}

        .alerts-box {{
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.1rem 1.3rem;
            margin-bottom: 1.2rem;
        }}
        .alerts-calm {{ color: #8b949e; font-size: 0.9rem; text-align: center; }}
        .alerts-box-title {{ font-size: 0.92rem; font-weight: 700; margin-bottom: 0.8rem; color: #f0f6fc; }}
        .alerts-grid {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 0.8rem; }}
        .alert-pill {{
            border-radius: 10px;
            padding: 0.75rem 1rem;
            border: 1px solid #30363d;
            background: #0d1117;
        }}
        .alert-bear {{ border-left: 4px solid #f85149; background: rgba(248, 81, 73, 0.08); }}
        .alert-bull {{ border-left: 4px solid #3fb950; background: rgba(63, 185, 80, 0.08); }}
        .alert-pill-title {{ font-size: 0.9rem; font-weight: 700; color: #f0f6fc; margin-bottom: 0.2rem; }}
        .alert-pill-detail {{ font-size: 0.8rem; color: #8b949e; }}
        .sev-tag {{
            display: inline-block;
            background: #f85149;
            color: #fff;
            font-size: 0.7rem;
            padding: 1px 6px;
            border-radius: 6px;
            margin-left: 4px;
            vertical-align: middle;
        }}

        .sentiment-mini-grid {{
            display: grid;
            grid-template-columns: repeat(auto-fill, minmax(220px, 1fr));
            gap: 1rem;
            margin-bottom: 1.2rem;
        }}
        .sentiment-mini-card {{
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            padding: 1.1rem 1.2rem;
        }}
        .mini-label {{ font-size: 0.8rem; color: #8b949e; font-weight: 600; margin-bottom: 0.35rem; }}
        .mini-val {{ font-size: 1.4rem; font-weight: 700; color: #f0f6fc; }}
        .mini-unit {{ font-size: 0.82rem; font-weight: 400; color: #8b949e; }}
        .mini-sub {{ font-size: 0.78rem; color: #8b949e; margin-top: 0.25rem; }}

        .ma-table-wrap {{
            overflow-x: auto;
            background: #161b22;
            border: 1px solid #30363d;
            border-radius: 12px;
            margin-bottom: 1.8rem;
        }}
        .ma-table {{ width: 100%; border-collapse: collapse; white-space: nowrap; font-size: 0.86rem; }}
        .ma-table th {{
            background: #1c2128;
            color: #8b949e;
            font-weight: 600;
            font-size: 0.76rem;
            padding: 0.75rem 0.9rem;
            border-bottom: 1px solid #30363d;
            text-align: left;
        }}
        .ma-table td {{
            padding: 0.7rem 0.9rem;
            border-bottom: 1px solid #21262d;
            vertical-align: middle;
        }}
        .ma-table tbody tr:last-child td {{ border-bottom: none; }}
        .ma-table tbody tr:hover {{ background: rgba(96, 165, 250, 0.06); }}
        .num-cell {{ text-align: right !important; }}
        .sym-sub {{ font-size: 0.74rem; color: #8b949e; }}
        .bias-sub {{ font-size: 0.72rem; color: #8b949e; }}
        .ma-above {{ color: #3fb950; font-weight: 600; }}
        .ma-below {{ color: #f85149; font-weight: 600; }}
        .muted {{ color: #6e7681; }}
        .trend-badge {{
            display: inline-block;
            padding: 2px 8px;
            border-radius: 999px;
            font-size: 0.76rem;
            font-weight: 600;
        }}
        .badge-bull {{ background: rgba(63, 185, 80, 0.16); color: #3fb950; border: 1px solid rgba(63, 185, 80, 0.35); }}
        .badge-bear {{ background: rgba(248, 81, 73, 0.16); color: #f85149; border: 1px solid rgba(248, 81, 73, 0.35); }}
        .badge-neutral {{ background: rgba(234, 179, 8, 0.14); color: #eab308; border: 1px solid rgba(234, 179, 8, 0.32); }}
        .sig-chip {{
            display: inline-block;
            padding: 2px 7px;
            border-radius: 6px;
            font-size: 0.75rem;
            font-weight: 600;
            margin-right: 4px;
        }}
        .sig-bull {{ background: rgba(63, 185, 80, 0.18); color: #3fb950; }}
        .sig-bear {{ background: rgba(248, 81, 73, 0.18); color: #f85149; }}
        .ma-table-hint {{ font-size: 0.82rem; color: #8b949e; margin-bottom: 0.5rem; }}
        .idx-clickable {{ cursor: pointer; -webkit-tap-highlight-color: transparent; }}
        .idx-clickable:hover {{ background: rgba(96, 165, 250, 0.1) !important; }}
        .expand-arrow {{ font-size: 0.72rem; color: #60a5fa; margin-left: 3px; display: inline-block; transition: transform 0.2s; }}
        .expand-arrow.open {{ transform: rotate(180deg); }}
        .ta-drawer-bar {{
            display: flex;
            flex-wrap: wrap;
            gap: 0.6rem 1.4rem;
            padding: 0.85rem 1.1rem;
            background: #161b22;
            border-bottom: 1px solid #21262d;
            font-size: 0.82rem;
            color: #c9d1d9;
            white-space: normal;
        }}
        .ta-div-row {{ width: 100%; display: flex; flex-wrap: wrap; gap: 0.4rem; margin-top: 0.25rem; }}
        .idx-chart-box {{ width: 100%; height: 380px; position: relative; background: #131722; }}
        
        footer {{
            text-align: center;
            padding: 4rem 1.5rem;
            color: #484f58;
            font-size: 0.9rem;
            border-top: 1px solid #21262d;
            margin-top: 4rem;
        }}
        
        {ACCURACY_TAB_CSS}
        {CAPITAL_FLOW_CSS}
    </style>
</head>
<body>
    <!-- 全螢幕 Loading 遮罩 -->
    <div id="loading-overlay">
        <div class="spinner"></div>
        <span>資料更新中，請稍候...</span>
    </div>

    <header>
        <div class="logo">TW<span>Stock</span>Pilot</div>
        <p class="subtitle">全球局勢儀表板 · 宏觀經濟與族群量化分析</p>
        <div>
            <div class="updated">最後更新：<span>{now_str}</span></div>
            <div id="refresh-actions" style="display: none; margin-top: 1rem;">
                <button class="refresh-btn" id="refreshBtn" onclick="refreshData()">🔄 更新儀表板</button>
                <button class="analyze-btn" id="analyzeBtn" onclick="analyzeIndustry()">📊 更新族群分析</button>
            </div>
        </div>
    </header>

    <nav class="portal-nav" aria-label="儀表板分頁">
        <div class="portal-nav-inner">
            <button type="button" class="portal-tab-btn active" data-tab="dashboard" onclick="switchPortalTab('dashboard')">🧭 即時盤勢</button>
            <button type="button" class="portal-tab-btn" data-tab="flow" onclick="switchPortalTab('flow')">💸 資金流向</button>
            <button type="button" class="portal-tab-btn" data-tab="accuracy" onclick="switchPortalTab('accuracy')">🎯 情緒回測 <span class="tab-pill">1年</span></button>
            <button type="button" class="portal-tab-btn" data-tab="radar" onclick="switchPortalTab('radar')">⚡ 雷達回測 <span class="tab-pill">2年</span></button>
        </div>
    </nav>
    
    <script>
    async function refreshData() {{
        const btn = document.getElementById('refreshBtn');
        const overlay = document.getElementById('loading-overlay');
        const overlayText = overlay.querySelector('span');
        
        btn.disabled = true;
        btn.textContent = '⏳ 更新中...';
        overlayText.textContent = '資料更新中，請稍候...';
        overlay.classList.add('show');
        try {{
            const res = await fetch('/api/refresh');
            const data = await res.json();
            if (res.ok) {{
                location.reload();
            }} else {{
                alert('更新失敗：' + (data.message || '未知錯誤'));
                btn.disabled = false;
                btn.textContent = '🔄 更新儀表板';
                overlay.classList.remove('show');
            }}
        }} catch (e) {{
            alert('無法連線到本地伺服器，請確認伺服器已啟動。');
            btn.disabled = false;
            btn.textContent = '🔄 更新儀表板';
            overlay.classList.remove('show');
        }}
    }}
    
    async function analyzeIndustry() {{
        const btn = document.getElementById('analyzeBtn');
        const overlay = document.getElementById('loading-overlay');
        const overlayText = overlay.querySelector('span');
        
        btn.disabled = true;
        btn.textContent = '⏳ 分析中...';
        overlayText.textContent = '族群分析進行中（這可能需要數分鐘），請稍候...';
        overlay.classList.add('show');
        try {{
            const res = await fetch('/api/analyze');
            const data = await res.json();
            if (res.ok) {{
                location.reload();
            }} else {{
                alert('分析失敗：' + (data.message || '未知錯誤'));
                btn.disabled = false;
                btn.textContent = '📊 更新族群分析';
                overlay.classList.remove('show');
            }}
        }} catch (e) {{
            alert('無法連線到本地伺服器，請確認伺服器已啟動。');
            btn.disabled = false;
            btn.textContent = '📊 更新族群分析';
            overlay.classList.remove('show');
        }}
    }}
    
    // 只有在本地伺服器環境下，才顯示更新按鈕並啟用自動刷新
    if (window.location.hostname === 'localhost' || window.location.hostname === '127.0.0.1') {{
        document.getElementById('refresh-actions').style.display = 'block';
        
        // 背景每 5 分鐘自動刷新儀表板（不顯示全螢幕遮罩）
        setInterval(async () => {{
            try {{
                const res = await fetch('/api/refresh');
                if (res.ok) {{
                    location.reload();
                }}
            }} catch (e) {{
                console.log('Auto refresh failed');
            }}
        }}, 5 * 60 * 1000); // 5 minutes
    }}

    // ── 大盤互動式 K 線圖（Lightweight Charts，支援桌機表格抽屜與手機卡片抽屜）──
    const _idxRendered = new Set();
    const _idxCharts = {{}};

    function toggleIndexChart(key) {{
        const row = document.getElementById('chart-row-' + key);
        if (!row) return;
        const arrow = document.getElementById('arrow-' + key);
        const visible = row.style.display !== 'none';
        row.style.display = visible ? 'none' : 'table-row';
        if (arrow) arrow.classList.toggle('open', !visible);

        const chartKeyId = 'd_' + key;
        if (!visible) {{
            if (!_idxRendered.has(chartKeyId)) {{
                _idxRendered.add(chartKeyId);
                setTimeout(() => renderIndexChart(key, 'chart-box-' + key, chartKeyId), 40);
            }} else if (_idxCharts[chartKeyId]) {{
                const box = document.getElementById('chart-box-' + key);
                if (box && box.clientWidth > 0) {{
                    _idxCharts[chartKeyId].applyOptions({{ width: box.clientWidth }});
                    _idxCharts[chartKeyId].timeScale().fitContent();
                }}
            }}
        }}
    }}

    function toggleMobileIndexChart(key) {{
        const drawer = document.getElementById('m-chart-drawer-' + key);
        if (!drawer) return;
        const arrow = document.getElementById('m-arrow-' + key);
        const btn = document.getElementById('m-btn-' + key);
        const visible = drawer.style.display !== 'none';
        drawer.style.display = visible ? 'none' : 'block';
        if (arrow) arrow.classList.toggle('open', !visible);
        if (btn) btn.textContent = visible ? '📈 展開互動 K 線圖' : '🔼 收合 K 線圖';

        const chartKeyId = 'm_' + key;
        if (!visible) {{
            if (!_idxRendered.has(chartKeyId)) {{
                _idxRendered.add(chartKeyId);
                setTimeout(() => renderIndexChart(key, 'm-chart-box-' + key, chartKeyId), 40);
            }} else if (_idxCharts[chartKeyId]) {{
                const box = document.getElementById('m-chart-box-' + key);
                if (box && box.clientWidth > 0) {{
                    _idxCharts[chartKeyId].applyOptions({{ width: box.clientWidth }});
                    _idxCharts[chartKeyId].timeScale().fitContent();
                }}
            }}
        }}
    }}

    function renderIndexChart(key, boxId, chartKeyId) {{
        const store = window.__INDEX_CHART_DATA__ || {{}};
        const entry = store[key];
        const container = document.getElementById(boxId || ('chart-box-' + key));
        const storeKey = chartKeyId || key;
        if (!entry || !entry.history || !entry.history.length || !container) return;
        if (typeof LightweightCharts === 'undefined') {{
            container.innerHTML = '<div style="padding:2rem;text-align:center;color:#f85149;">⚠️ 無法載入 Lightweight Charts 圖表元件</div>';
            return;
        }}

        const data = entry.history;
        container.innerHTML = '';
        const isMobile = window.innerWidth <= 768;
        const chartHeight = isMobile ? 270 : 380;
        container.style.height = chartHeight + 'px';
        const initWidth = container.clientWidth || container.parentElement.clientWidth || 340;

        const chart = LightweightCharts.createChart(container, {{
            width: initWidth,
            height: chartHeight,
            layout: {{ background: {{ type: 'solid', color: '#131722' }}, textColor: '#9ca3af', fontSize: isMobile ? 10 : 12 }},
            grid: {{ vertLines: {{ color: '#1e2130' }}, horzLines: {{ color: '#1e2130' }} }},
            crosshair: {{ mode: LightweightCharts.CrosshairMode.Normal }},
            handleScroll: {{ mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false }},
            handleScale: {{ axisPressedMouseMove: true, mouseWheel: true, pinch: true }},
            timeScale: {{ borderColor: '#2d3250', timeVisible: true }},
        }});
        _idxCharts[storeKey] = chart;

        const candleSeries = chart.addSeries(LightweightCharts.CandlestickSeries, {{
            upColor: '#ef5350', downColor: '#26a69a',
            borderVisible: false, wickUpColor: '#ef5350', wickDownColor: '#26a69a',
        }});
        candleSeries.setData(data.map(d => ({{
            time: d.date, open: d.open, high: d.high, low: d.low, close: d.close
        }})));

        // 在 K 線圖上繪製關鍵前波段低點支撐線與前波段高點壓力線
        if (entry.ref_low) {{
            candleSeries.createPriceLine({{
                price: Number(entry.ref_low),
                color: 'rgba(34, 197, 94, 0.78)',
                lineWidth: 1.5,
                lineStyle: LightweightCharts.LineStyle.Dashed,
                axisLabelVisible: true,
                title: '前低支撐' + (entry.ref_low_date ? ' ' + entry.ref_low_date.slice(5) : ''),
            }});
        }}
        if (entry.ref_high) {{
            candleSeries.createPriceLine({{
                price: Number(entry.ref_high),
                color: 'rgba(248, 81, 73, 0.72)',
                lineWidth: 1.2,
                lineStyle: LightweightCharts.LineStyle.Dashed,
                axisLabelVisible: true,
                title: '前高壓力',
            }});
        }}
        // 疊加近半年『🔻破底』與『⚡破底翻』K 線標記點
        if (entry.markers && entry.markers.length && typeof LightweightCharts.createSeriesMarkers === 'function') {{
            LightweightCharts.createSeriesMarkers(candleSeries, entry.markers);
        }}

        const hasVol = data.some(d => d.volume && d.volume > 0);
        if (hasVol) {{
            const volSeries = chart.addSeries(LightweightCharts.HistogramSeries, {{
                color: '#26a69a', priceFormat: {{ type: 'volume' }}, priceScaleId: '',
                scaleMargins: {{ top: 0.82, bottom: 0 }},
            }});
            volSeries.setData(data.map(d => ({{
                time: d.date, value: d.volume || 0,
                color: d.close >= d.open ? 'rgba(239,83,80,0.35)' : 'rgba(38,166,154,0.35)'
            }})));
        }}

        const addLine = (field, color, lineWidth, lineStyle, title) => {{
            const s = chart.addSeries(LightweightCharts.LineSeries, {{
                color, lineWidth, lineStyle, title,
                crosshairMarkerVisible: false, lastValueVisible: false, priceLineVisible: false,
            }});
            const pts = data.filter(d => d[field] !== null && d[field] !== undefined).map(d => ({{
                time: d.date, value: d[field]
            }}));
            if (pts.length) s.setData(pts);
        }};

        addLine('ma5', '#f59e0b', 1, LightweightCharts.LineStyle.Solid, 'MA5');
        addLine('ma20', '#34d399', 1.5, LightweightCharts.LineStyle.Solid, 'MA20');
        addLine('ma60', '#60a5fa', 1.5, LightweightCharts.LineStyle.Solid, 'MA60');
        addLine('ma120', '#f472b6', 1.5, LightweightCharts.LineStyle.Dashed, 'MA120');
        addLine('ma240', '#fb923c', 1.8, LightweightCharts.LineStyle.Solid, 'MA240');
        addLine('bb_upper', '#a78bfa', 1, LightweightCharts.LineStyle.Dotted, 'BB+');
        addLine('bb_lower', '#a78bfa', 1, LightweightCharts.LineStyle.Dotted, 'BB-');

        const legend = document.createElement('div');
        Object.assign(legend.style, {{
            position: 'absolute', left: isMobile ? '6px' : '12px', top: isMobile ? '6px' : '10px', zIndex: 2,
            maxWidth: 'calc(100% - 72px)', lineHeight: '1.35',
            fontSize: isMobile ? '10px' : '12px', fontFamily: 'monospace', color: '#e6edf3', pointerEvents: 'none',
            background: 'rgba(13,17,23,0.72)', padding: isMobile ? '3px 6px' : '4px 8px', borderRadius: '6px'
        }});
        legend.innerHTML = `<b>${{entry.name}} (${{entry.symbol}})</b> · <span style="color:#f59e0b">MA5</span> <span style="color:#34d399">MA20</span> <span style="color:#60a5fa">MA60</span> <span style="color:#f472b6">MA120</span> <span style="color:#fb923c">MA240</span> <span style="color:#a78bfa">BB</span>`;
        container.appendChild(legend);

        chart.subscribeCrosshairMove((param) => {{
            if (!param.time || param.point.x < 0 || param.point.x > container.clientWidth) return;
            const cInfo = param.seriesData.get(candleSeries);
            if (!cInfo) return;
            const node = data.find(d => d.date === param.time) || {{}};
            legend.innerHTML = `
                <b>${{entry.name}}</b> ${{param.time}} · O:${{cInfo.open}} H:${{cInfo.high}} L:${{cInfo.low}} C:${{cInfo.close}}<br>
                <span style="color:#f59e0b">MA5:${{node.ma5 ?? '-'}}</span> |
                <span style="color:#34d399">MA20:${{node.ma20 ?? '-'}}</span> |
                <span style="color:#60a5fa">MA60:${{node.ma60 ?? '-'}}</span> |
                <span style="color:#f472b6">MA120:${{node.ma120 ?? '-'}}</span> |
                <span style="color:#fb923c">MA240:${{node.ma240 ?? '-'}}</span>
            `;
        }});

        new ResizeObserver(entries => {{
            if (entries[0] && entries[0].contentRect.width > 0) {{
                chart.applyOptions({{ width: entries[0].contentRect.width }});
            }}
        }}).observe(container);

        chart.timeScale().fitContent();
    }}
    {ACCURACY_TAB_SCRIPT}
    {CAPITAL_FLOW_SCRIPT}
    {RADAR_TAB_SCRIPT}
    </script>
    <main>
        <div id="tab-dashboard" class="tab-panel active">
            {sentiment_html}
            {dashboard_html}

            <div class="section-header">
                <span class="section-title">族群分析報告</span>
            </div>
            <div class="report-grid">
                {report_cards}
            </div>
            {no_reports}
        </div>

        <div id="tab-flow" class="tab-panel">
            {flow_tab_html}
        </div>

        <div id="tab-accuracy" class="tab-panel">
            {accuracy_tab_html}
        </div>

        <div id="tab-radar" class="tab-panel">
            {radar_tab_html}
        </div>
    </main>
    <footer>
        ⚠️ 本報告為量化模型輸出，僅供 AI 輔助分析參考，不構成投資建議。<br>
        Data provided by Yahoo Finance & FinMind API
    </footer>
</body>
</html>"""
    
    # 複製本地 Lightweight Charts JS 到 reports/ 供 index.html 載入（支援離線與 GitHub Pages）
    lw_src = Path(__file__).parent / "lightweight-charts.standalone.production.js"
    if lw_src.exists():
        try:
            shutil.copy2(lw_src, report_dir / lw_src.name)
        except Exception as e:
            print(f"⚠️ 複製 Lightweight Charts JS 失敗: {e}")

    (report_dir / "index.html").write_text(html_template, encoding="utf-8")
    print(f"✅ index.html generated successfully with dashboard and {len(items)} reports.")

if __name__ == "__main__":
    generate_html()
