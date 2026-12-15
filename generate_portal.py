import os
import glob
import re
import shutil
from pathlib import Path
from datetime import datetime, timezone, timedelta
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


def render_sentiment_section(sentiment: dict) -> str:
    """將市場情緒儀表盤、均線警示、大盤 MA 狀態表與台股籌碼轉為 HTML。"""
    if not sentiment:
        return ""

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

    # 2) 大盤均線與技術分析總覽表（點擊展開互動式 K 線圖）
    ma_rows = ""
    index_chart_data: dict = {}
    for idx_i, idx in enumerate(indices):
        chart_key = f"idx_{idx_i}"
        if idx.get("error"):
            ma_rows += f"""
            <tr>
                <td><strong>{idx.get('name', '')}</strong><div class="sym-sub">{idx.get('symbol', '')}</div></td>
                <td colspan="13" style="color:#8b949e;">暫無資料（{idx.get('error')}）</td>
            </tr>"""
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
        ma_map = idx.get("ma", {})
        for key in ["MA5", "MA20", "MA60", "MA120", "MA240"]:
            info = ma_map.get(key, {})
            val = info.get("value")
            above = info.get("above")
            bias = info.get("bias_pct")
            if val is None:
                ma_cells += "<td class='num-cell muted'>—</td>"
            else:
                dot = "▲" if above else "▼"
                c_cls = "ma-above" if above else "ma-below"
                b_txt = f"{bias:+.1f}%" if bias is not None else ""
                ma_cells += f"<td class='num-cell'><span class='{c_cls}'>{dot} {val:,.0f}</span><div class='bias-sub'>{b_txt}</div></td>"

        # 技術指標細項（MACD / KD / 布林 / 支撐壓力 / 量價 / 背離）
        ta = idx.get("ta", {})
        macd = ta.get("macd", {})
        kd = ta.get("kd", {})
        bb = ta.get("bollinger", {})
        vol = ta.get("volume", {})
        sr = ta.get("support_resistance", {})
        divs = ta.get("divergences", [])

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
            index_chart_data[chart_key] = {"name": idx["name"], "symbol": idx["symbol"], "history": hist_list}

        ma_rows += f"""
        <tr class="idx-clickable" onclick="toggleIndexChart('{chart_key}')">
            <td><strong>{idx['name']}</strong> <span class="expand-arrow" id="arrow-{chart_key}">▼</span><div class="sym-sub">{idx['symbol']}</div></td>
            <td class="num-cell">
                <strong>{idx['close']:,.2f}</strong>
                <div style="color:{chg_color};font-size:0.78rem;font-weight:600;">{chg_sign}{chg_pct:.2f}%</div>
            </td>
            <td><span class="trend-badge {trend_cls}">{trend_txt}</span></td>
            {ma_cells}
            <td class="num-cell">{rsi_str}</td>
            {macd_cell}
            {kd_cell}
            {bb_cell}
            {sr_cell}
            <td>{sig_badges}</td>
        </tr>
        <tr id="chart-row-{chart_key}" class="chart-drawer-row" style="display:none;">
            <td colspan="14" style="padding:0;background:#0d1117;">
                <div class="ta-drawer-bar">
                    <span><b>MACD</b>：{dif_txt}（{macd_status}）</span>
                    <span><b>KD(9,3,3)</b>：{f'K {k_v:.1f} / D {d_v:.1f}' if k_v is not None and d_v is not None else '—'}（{kd.get('zone', '—')}）</span>
                    <span><b>布林通道</b>：{bb_range_txt}｜帶寬 {bw_txt}</span>
                    <span><b>量比(5MA)</b>：{vol_txt}</span>
                    {f"<div class='ta-div-row'>{div_html}</div>" if div_html else ""}
                </div>
                <div id="chart-box-{chart_key}" class="idx-chart-box"></div>
            </td>
        </tr>"""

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

    return f"""
        <div class="section-header">
            <span class="section-title">🧭 市場情緒與大盤均線趨勢分析</span>
        </div>

        <div class="sentiment-hero">
            <div class="sentiment-gauge-card">
                <div class="gauge-top">
                    <span class="gauge-emoji">{emoji}</span>
                    <div>
                        <div class="gauge-label">綜合市場情緒評分</div>
                        <div class="gauge-score" style="color:{color}">{score:.1f} <span class="gauge-level">{level}</span></div>
                    </div>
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

        {alerts_html}

        <div class="sentiment-mini-grid">
            {detail_cards}
        </div>

        <div class="ma-table-hint">💡 點擊下方任一指數列，即可展開互動式 K 線圖（疊加 MA5～MA240、布林通道、成交量與技術分析明細）</div>
        <div class="ma-table-wrap">
            <table class="ma-table">
                <thead>
                    <tr>
                        <th>指數</th>
                        <th class="num-cell">最新收盤</th>
                        <th>趨勢格局</th>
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


# ==========================================
# 4. HTML Generation
# ==========================================
def generate_html():
    sentiment_data = load_or_compute_sentiment()
    sentiment_html = render_sentiment_section(sentiment_data)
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
        
        @media (max-width: 768px) {{
            .logo {{ font-size: 2.2rem; }}
            header {{ padding: 2.5rem 1.2rem; }}
            .sentiment-hero {{ grid-template-columns: 1fr; }}
            .sentiment-mini-grid {{ grid-template-columns: 1fr 1fr; gap: 0.8rem; }}
            .index-grid {{ grid-template-columns: 1fr 1fr; gap: 0.8rem; }}
            .index-price {{ font-size: 1.2rem; }}
            .card {{ padding: 1.4rem; }}
        }}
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

    // ── 大盤互動式 K 線圖（Lightweight Charts）──
    const _idxRendered = new Set();
    const _idxCharts = {{}};

    function toggleIndexChart(key) {{
        const row = document.getElementById('chart-row-' + key);
        if (!row) return;
        const arrow = document.getElementById('arrow-' + key);
        const visible = row.style.display !== 'none';
        row.style.display = visible ? 'none' : 'table-row';
        if (arrow) arrow.classList.toggle('open', !visible);

        if (!visible) {{
            if (!_idxRendered.has(key)) {{
                _idxRendered.add(key);
                setTimeout(() => renderIndexChart(key), 40);
            }} else if (_idxCharts[key]) {{
                const box = document.getElementById('chart-box-' + key);
                if (box && box.clientWidth > 0) {{
                    _idxCharts[key].applyOptions({{ width: box.clientWidth }});
                    _idxCharts[key].timeScale().fitContent();
                }}
            }}
        }}
    }}

    function renderIndexChart(key) {{
        const store = window.__INDEX_CHART_DATA__ || {{}};
        const entry = store[key];
        const container = document.getElementById('chart-box-' + key);
        if (!entry || !entry.history || !entry.history.length || !container) return;
        if (typeof LightweightCharts === 'undefined') {{
            container.innerHTML = '<div style="padding:2rem;text-align:center;color:#f85149;">⚠️ 無法載入 Lightweight Charts 圖表元件</div>';
            return;
        }}

        const data = entry.history;
        container.innerHTML = '';
        const chartHeight = window.innerWidth < 768 ? 300 : 380;
        container.style.height = chartHeight + 'px';
        const initWidth = container.clientWidth || container.parentElement.clientWidth || 720;

        const chart = LightweightCharts.createChart(container, {{
            width: initWidth,
            height: chartHeight,
            layout: {{ background: {{ type: 'solid', color: '#131722' }}, textColor: '#9ca3af' }},
            grid: {{ vertLines: {{ color: '#1e2130' }}, horzLines: {{ color: '#1e2130' }} }},
            crosshair: {{ mode: LightweightCharts.CrosshairMode.Normal }},
            handleScroll: {{ mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: false }},
            handleScale: {{ axisPressedMouseMove: true, mouseWheel: true, pinch: true }},
            timeScale: {{ borderColor: '#2d3250', timeVisible: true }},
        }});
        _idxCharts[key] = chart;

        const candleSeries = chart.addSeries(LightweightCharts.CandlestickSeries, {{
            upColor: '#ef5350', downColor: '#26a69a',
            borderVisible: false, wickUpColor: '#ef5350', wickDownColor: '#26a69a',
        }});
        candleSeries.setData(data.map(d => ({{
            time: d.date, open: d.open, high: d.high, low: d.low, close: d.close
        }})));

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
            position: 'absolute', left: '12px', top: '10px', zIndex: 2,
            fontSize: '12px', fontFamily: 'monospace', color: '#e6edf3', pointerEvents: 'none',
            background: 'rgba(13,17,23,0.65)', padding: '4px 8px', borderRadius: '6px'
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
    </script>
    <main>
        {sentiment_html}
        {dashboard_html}

        <div class="section-header">
            <span class="section-title">族群分析報告</span>
        </div>
        <div class="report-grid">
            {report_cards}
        </div>
        {no_reports}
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
