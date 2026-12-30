"""
market_sentiment.py
TWStockPilot 市場情緒與大盤均線趨勢分析模組

功能：
1. 全球情緒指標：VIX 恐慌指數、CNN Fear & Greed Index、FRED 高收益債利差 / 10Y-2Y 利差
2. 大盤均線趨勢（Yahoo Finance 近 2 年日 K）：
   - 監控 台股加權 (^TWII)、台股櫃買 (^TWOII)、S&P 500 (^GSPC)、那斯達克 (^IXIC)、費城半導體 (^SOX)
   - 計算 MA5 / MA10 / MA20(月) / MA60(季) / MA120(半年) / MA240(年)、RSI14、乖離率
   - 偵測昨日 vs 今日的均線突破 / 跌破、MA5xMA20 與 MA20xMA60 黃金/死亡交叉
3. 台股籌碼情緒（FinMind API，失敗時自動降級）：
   - 全市場三大法人買賣超（外資、投信、自營商、合計，今日與近 5 日）
   - 外資台指期（TX）淨未平倉口數與日變化
   - 全市場融資餘額變化與大盤融資維持率
4. 綜合情緒評分（0~100）與 5 級分類，輸出 reports/market_sentiment.json
5. 支援 Telegram 智慧推播（always / alert / none / auto）
"""

import argparse
import concurrent.futures
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Optional

import numpy as np
import pandas as pd
import requests

from technical_indicators import compute_technical_indicators, extract_ta_summary

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

# ============================================================
# 1. 常數與環境設定
# ============================================================
TW_TZ = timezone(timedelta(hours=8))
REPORT_DIR = Path("reports")
CACHE_DIR = Path("cache")
REPORT_DIR.mkdir(exist_ok=True)
CACHE_DIR.mkdir(exist_ok=True)

SENTIMENT_JSON_PATH = REPORT_DIR / "market_sentiment.json"
MACRO_CACHE_PATH = CACHE_DIR / "macro_cache.json"

FINMIND_TOKEN = os.getenv("FINMIND_TOKEN", "").strip()
TG_BOT_TOKEN = os.getenv("TG_BOT_TOKEN", "").strip()
TG_CHAT_ID = os.getenv("TG_CHAT_ID", "").strip()
PORTAL_URL = os.getenv("PORTAL_URL", "https://runtimeerrors.github.io/TWStockPilot/")

YAHOO_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
}

MONITORED_INDICES = [
    {"symbol": "^TWII", "finmind_id": "TAIEX", "name": "台股加權", "region": "TW", "weight": 0.35},
    {"symbol": "^TWOII", "finmind_id": "TPEx", "name": "台股櫃買", "region": "TW", "weight": 0.20},
    {"symbol": "^GSPC", "finmind_id": None, "name": "S&P 500", "region": "US", "weight": 0.20},
    {"symbol": "^IXIC", "finmind_id": None, "name": "那斯達克", "region": "US", "weight": 0.10},
    {"symbol": "^SOX", "finmind_id": None, "name": "費城半導體", "region": "US", "weight": 0.15},
]

MA_WINDOWS = [5, 10, 20, 60, 120, 240]
MA_LABELS = {
    5: "5日線",
    10: "10日線",
    20: "月線(MA20)",
    60: "季線(MA60)",
    120: "半年線(MA120)",
    240: "年線(MA240)",
}
MAJOR_MA_WINDOWS = (20, 60, 120, 240)
# 穿越均線最小有效幅度（0.2%），過濾緊貼均線來回毛刺造成的假突破／假跌破
MA_CROSS_MIN_CLEARANCE_PCT = 0.20


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(val)))


def _safe_round(val: Any, digits: int = 2) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if np.isnan(f) or np.isinf(f):
            return None
        return round(f, digits)
    except Exception:
        return None


def classify_sentiment(score: float) -> dict:
    """將 0~100 綜合情緒分數轉為 5 級情緒標籤與配色。"""
    s = _clamp(score)
    if s < 25:
        return {"level": "極度恐慌", "en": "Extreme Fear", "emoji": "😱", "color": "#ef4444"}
    if s < 45:
        return {"level": "偏向恐慌", "en": "Fear", "emoji": "😰", "color": "#f97316"}
    if s <= 55:
        return {"level": "中性觀望", "en": "Neutral", "emoji": "😐", "color": "#eab308"}
    if s < 75:
        return {"level": "偏向樂觀", "en": "Greed", "emoji": "😊", "color": "#22c55e"}
    return {"level": "極度貪婪", "en": "Extreme Greed", "emoji": "🔥", "color": "#10b981"}


# ============================================================
# 2. Yahoo Finance 歷史 K 線與均線突破 / 跌破偵測
# ============================================================
def fetch_yahoo_history(symbol: str, range_str: str = "2y", interval: str = "1d") -> pd.DataFrame:
    """從 Yahoo Finance Chart API 取得歷史日 K 線 (OHLCV)。"""
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
    params = {"range": range_str, "interval": interval}
    try:
        resp = requests.get(url, params=params, headers=YAHOO_HEADERS, timeout=12)
        if resp.status_code != 200:
            print(f"⚠️ Yahoo {symbol} HTTP {resp.status_code}")
            return pd.DataFrame()
        payload = resp.json()
        chart = payload.get("chart", {})
        if chart.get("error") or not chart.get("result"):
            print(f"⚠️ Yahoo {symbol} API error: {chart.get('error')}")
            return pd.DataFrame()

        res = chart["result"][0]
        timestamps = res.get("timestamp") or []
        quote_list = res.get("indicators", {}).get("quote") or []
        if not timestamps or not quote_list:
            return pd.DataFrame()

        q = quote_list[0]
        df = pd.DataFrame({
            "timestamp": timestamps,
            "Open": q.get("open"),
            "High": q.get("high"),
            "Low": q.get("low"),
            "Close": q.get("close"),
            "Volume": q.get("volume"),
        })
        df["Date"] = pd.to_datetime(df["timestamp"], unit="s", utc=True).dt.tz_convert(TW_TZ).dt.strftime("%Y-%m-%d")
        for col in ["Open", "High", "Low", "Close", "Volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")
        df = df.dropna(subset=["Close"])
        # 同一天若因盤中即時點造成重複，取最後一筆
        df = df.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
        return df
    except Exception as e:
        print(f"⚠️ Yahoo {symbol} 下載例外: {e}")
        return pd.DataFrame()


def fetch_finmind_index_history(data_id: str, days: int = 730) -> pd.DataFrame:
    """從 FinMind TaiwanStockPrice 抓取台股指數（如 TAIEX、TPEx）歷史日 K 作為備援。"""
    sd = (datetime.now(TW_TZ) - timedelta(days=days)).strftime("%Y-%m-%d")
    raw = _finmind_get("TaiwanStockPrice", start_date=sd, data_id=data_id)
    if raw.empty or "close" not in raw.columns:
        return pd.DataFrame()
    df = raw.rename(columns={
        "date": "Date",
        "open": "Open",
        "max": "High",
        "min": "Low",
        "close": "Close",
        "Trading_Volume": "Volume",
    }).copy()
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    df = df.dropna(subset=["Close"]).drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
    return df


def analyze_index_trend(idx_meta: dict, return_raw_df: bool = False) -> dict:
    """計算單一大盤指數的 MA5~MA240、RSI14、乖離率與突破/跌破訊號。"""
    symbol = idx_meta["symbol"]
    name = idx_meta["name"]
    finmind_id = idx_meta.get("finmind_id")

    # 台股櫃買 Yahoo ^TWOII 常回傳 404，直接優先或備援 FinMind
    if symbol == "^TWOII" and finmind_id:
        df = fetch_finmind_index_history(finmind_id, days=730)
    else:
        df = fetch_yahoo_history(symbol, range_str="2y", interval="1d")
        if (df.empty or len(df) < 25) and finmind_id:
            df = fetch_finmind_index_history(finmind_id, days=730)

    if df.empty or len(df) < 25:
        out = {
            "symbol": symbol,
            "name": name,
            "region": idx_meta["region"],
            "weight": idx_meta["weight"],
            "error": "無法取得足夠歷史行情資料",
            "signals": [],
        }
        if return_raw_df:
            out["_raw_df"] = df
        return out

    raw_df_copy = df.copy() if return_raw_df else None
    df = compute_technical_indicators(df)
    ta_summary = extract_ta_summary(df, name=name, symbol=symbol, include_chart_history=True, chart_bars=180)

    curr = df.iloc[-1]
    prev = df.iloc[-2]
    close = float(curr["Close"])
    prev_close = float(prev["Close"])
    change = close - prev_close
    change_pct = (change / prev_close * 100.0) if prev_close else 0.0

    # 各均線數值、站上/跌破狀態、乖離率
    ma_info = {}
    above_count = 0
    valid_ma_count = 0
    signals = []

    for w in MA_WINDOWS:
        col = f"MA{w}"
        curr_ma = _safe_round(curr[col], 2)
        prev_ma = _safe_round(prev[col], 2)
        if curr_ma is None:
            ma_info[col] = {"value": None, "above": None, "bias_pct": None}
            continue

        valid_ma_count += 1
        above = close >= curr_ma
        if above:
            above_count += 1
        bias_pct = _safe_round((close - curr_ma) / curr_ma * 100.0, 2)
        slope_up = (curr_ma >= prev_ma) if prev_ma is not None else None
        ma_info[col] = {
            "value": curr_ma,
            "above": above,
            "bias_pct": bias_pct,
            "slope_up": slope_up,
        }

        # 偵測大均線突破 / 跌破事件 (MA20 / MA60 / MA120 / MA240)，加入最小有效幅度過濾毛刺
        if w in MAJOR_MA_WINDOWS and prev_ma is not None:
            is_big_ma = w >= 60
            label = MA_LABELS[w]
            clearance_pct = abs((close - curr_ma) / curr_ma * 100.0) if curr_ma else 0.0
            if prev_close <= prev_ma and close > curr_ma and clearance_pct >= MA_CROSS_MIN_CLEARANCE_PCT:
                signals.append({
                    "index_name": name,
                    "symbol": symbol,
                    "type": "breakout",
                    "direction": "bull",
                    "severity": "high" if is_big_ma else "medium",
                    "ma": col,
                    "title": f"{name} 突破{label}",
                    "detail": f"收盤 {close:,.2f} 站上 {col} ({curr_ma:,.2f}, +{clearance_pct:.2f}%)",
                })
            elif prev_close >= prev_ma and close < curr_ma and clearance_pct >= MA_CROSS_MIN_CLEARANCE_PCT:
                signals.append({
                    "index_name": name,
                    "symbol": symbol,
                    "type": "breakdown",
                    "direction": "bear",
                    "severity": "critical" if is_big_ma else "medium",
                    "ma": col,
                    "title": f"{name} 跌破{label}",
                    "detail": f"收盤 {close:,.2f} 跌破 {col} ({curr_ma:,.2f}, -{clearance_pct:.2f}%)",
                })

    # 偵測均線交叉（MA5xMA20、MA20xMA60）
    for fast_w, slow_w, sev in [(5, 20, "medium"), (20, 60, "high")]:
        f_curr = _safe_round(curr[f"MA{fast_w}"], 4)
        s_curr = _safe_round(curr[f"MA{slow_w}"], 4)
        f_prev = _safe_round(prev[f"MA{fast_w}"], 4)
        s_prev = _safe_round(prev[f"MA{slow_w}"], 4)
        if None not in (f_curr, s_curr, f_prev, s_prev):
            if f_prev <= s_prev and f_curr > s_curr:
                signals.append({
                    "index_name": name,
                    "symbol": symbol,
                    "type": "golden_cross",
                    "direction": "bull",
                    "severity": sev,
                    "ma": f"MA{fast_w}xMA{slow_w}",
                    "title": f"{name} MA{fast_w}/MA{slow_w} 黃金交叉",
                    "detail": f"MA{fast_w} ({f_curr:,.1f}) 上穿 MA{slow_w} ({s_curr:,.1f})",
                })
            elif f_prev >= s_prev and f_curr < s_curr:
                signals.append({
                    "index_name": name,
                    "symbol": symbol,
                    "type": "death_cross",
                    "direction": "bear",
                    "severity": "critical" if slow_w >= 60 else sev,
                    "ma": f"MA{fast_w}xMA{slow_w}",
                    "title": f"{name} MA{fast_w}/MA{slow_w} 死亡交叉",
                    "detail": f"MA{fast_w} ({f_curr:,.1f}) 跌破 MA{slow_w} ({s_curr:,.1f})",
                })

    # 計算單一指數的技術趨勢分數 (0~100)
    # 1) 均線站上比例 (最高 60 分)
    ma_weights = {5: 8, 10: 8, 20: 12, 60: 14, 120: 9, 240: 9}
    ma_pos_score = 0.0
    ma_pos_max = 0.0
    for w, wt in ma_weights.items():
        info = ma_info.get(f"MA{w}", {})
        if info.get("above") is not None:
            ma_pos_max += wt
            if info["above"]:
                ma_pos_score += wt
    ma_ratio_score = (ma_pos_score / ma_pos_max * 60.0) if ma_pos_max > 0 else 30.0

    # 2) 多空排列加成 (最高 20 分)
    ma20_v = ma_info["MA20"]["value"]
    ma60_v = ma_info["MA60"]["value"]
    ma240_v = ma_info["MA240"]["value"]
    align_score = 10.0
    trend_status = "震盪整理"
    if ma20_v and ma60_v:
        if close > ma20_v > ma60_v and (ma240_v is None or ma60_v > ma240_v):
            align_score = 20.0
            trend_status = "強勢多頭排列"
        elif close > ma20_v and close > ma60_v:
            align_score = 16.0
            trend_status = "偏多格局"
        elif close < ma20_v < ma60_v and (ma240_v is None or ma60_v < ma240_v):
            align_score = 0.0
            trend_status = "空頭排列"
        elif close < ma20_v and close < ma60_v:
            align_score = 4.0
            trend_status = "偏空警戒"
        elif close >= ma60_v:
            align_score = 12.0
            trend_status = "季線之上震盪"
        else:
            align_score = 7.0
            trend_status = "季線之下反彈"

    # 3) RSI 動能分數 (最高 20 分)
    rsi14 = _safe_round(curr["RSI14"], 1)
    if rsi14 is not None:
        # RSI 30 -> 4 分, 50 -> 10 分, 70 -> 18 分
        rsi_score = _clamp((rsi14 - 20.0) / 60.0 * 20.0, 0.0, 20.0)
    else:
        rsi_score = 10.0

    tech_score = _safe_round(_clamp(ma_ratio_score + align_score + rsi_score), 1)

    # 合併高價值技術指標訊號（背離、MACD金死叉、KD高低檔交叉、布林壓縮/破下軌）
    ta_signals = ta_summary.get("ta_signals", [])
    all_signals = signals + ta_signals

    return {
        "symbol": symbol,
        "name": name,
        "region": idx_meta["region"],
        "weight": idx_meta["weight"],
        "date": str(curr["Date"]),
        "close": _safe_round(close, 2),
        "change": _safe_round(change, 2),
        "change_pct": _safe_round(change_pct, 2),
        "rsi14": rsi14,
        "ma": ma_info,
        "above_ma_count": above_count,
        "total_ma_count": valid_ma_count,
        "trend_status": trend_status,
        "tech_score": tech_score,
        "ta": {
            "macd": ta_summary["macd"],
            "kd": ta_summary["kd"],
            "bollinger": ta_summary["bollinger"],
            "volume": ta_summary["volume"],
            "support_resistance": ta_summary["support_resistance"],
            "divergences": ta_summary["divergences"],
            "adx": ta_summary["adx"],
            "weekly": ta_summary["weekly"],
            "structure": ta_summary["structure"],
        },
        "chart_markers": ta_summary.get("chart_markers", []),
        "price_history": ta_summary["price_history"],
        "signals": all_signals,
        "error": None,
        **({"_raw_df": raw_df_copy} if return_raw_df else {}),
    }


# ============================================================
# 3. 全球情緒指標：VIX、CNN Fear & Greed、FRED 利差
# ============================================================
def fetch_vix_sentiment(return_raw_df: bool = False) -> dict:
    """抓取 VIX 恐慌指數最新值與近 5 日變化（抓取 2 年以供情緒準確度回測共享）。"""
    df = fetch_yahoo_history("^VIX", range_str="2y", interval="1d")
    if df.empty:
        out = {"value": None, "error": "無法取得 VIX 資料"}
        if return_raw_df:
            out["_raw_df"] = df
        return out

    curr = float(df["Close"].iloc[-1])
    prev = float(df["Close"].iloc[-2]) if len(df) >= 2 else curr
    chg = curr - prev
    chg_pct = (chg / prev * 100.0) if prev else 0.0
    chg_5d = (curr - float(df["Close"].iloc[-6])) if len(df) >= 6 else None

    if curr < 15:
        status = "低波動樂觀"
    elif curr < 20:
        status = "正常偏穩"
    elif curr < 25:
        status = "警戒升溫"
    elif curr < 30:
        status = "市場恐慌"
    else:
        status = "極度恐慌"

    # VIX -> 情緒分數（VIX 15 => 77.5, VIX 20 => 55, VIX 25 => 32.5, VIX 30 => 10）
    score = _clamp(100.0 - (curr - 10.0) * 4.5, 0.0, 100.0)

    out = {
        "value": _safe_round(curr, 2),
        "change": _safe_round(chg, 2),
        "change_pct": _safe_round(chg_pct, 2),
        "change_5d": _safe_round(chg_5d, 2),
        "date": str(df["Date"].iloc[-1]),
        "status": status,
        "score": _safe_round(score, 1),
        "error": None,
    }
    if return_raw_df:
        out["_raw_df"] = df
    return out


def _finmind_get(dataset: str, start_date: str, data_id: Optional[str] = None) -> pd.DataFrame:
    """直接呼叫 FinMind v4 REST API，具備逾時控制與錯誤保護。"""
    params: dict[str, str] = {"dataset": dataset, "start_date": start_date}
    if data_id:
        params["data_id"] = data_id
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    try:
        resp = requests.get("https://api.finmindtrade.com/api/v4/data", params=params, timeout=20)
        if resp.status_code == 200:
            body = resp.json()
            if body.get("status") == 200 and body.get("data"):
                return pd.DataFrame(body["data"])
            msg = body.get("msg", "")
            if msg:
                print(f"⚠️ FinMind {dataset} 回應: {msg}")
        else:
            print(f"⚠️ FinMind {dataset} HTTP {resp.status_code}")
    except Exception as e:
        print(f"⚠️ FinMind {dataset} 請求失敗: {e}")
    return pd.DataFrame()


def fetch_cnn_fear_greed(return_history: bool = False) -> dict:
    """取得 CNN Fear & Greed Index（優先 CNN 官方 JSON，備援 FinMind）。"""
    # 1. CNN 官方 API
    cnn_url = "https://production.dataviz.cnn.io/index/fearandgreed/graphdata"
    headers = {
        "User-Agent": YAHOO_HEADERS["User-Agent"],
        "Accept": "application/json, text/plain, */*",
        "Referer": "https://edition.cnn.com/",
        "Origin": "https://edition.cnn.com",
    }
    try:
        resp = requests.get(cnn_url, headers=headers, timeout=12)
        if resp.status_code == 200:
            data = resp.json()
            fg = data.get("fear_and_greed", {})
            score = _safe_round(fg.get("score"), 1)
            if score is not None:
                rating = str(fg.get("rating", "")).title()
                ts = str(fg.get("timestamp", ""))[:10]
                out = {
                    "score": score,
                    "rating": rating,
                    "previous_close": _safe_round(fg.get("previous_close"), 1),
                    "previous_1_week": _safe_round(fg.get("previous_1_week"), 1),
                    "date": ts,
                    "source": "CNN",
                    "error": None,
                }
                if return_history:
                    hist_pts = data.get("fear_and_greed_historical", {}).get("data", [])
                    rows = {}
                    for pt in hist_pts:
                        if pt.get("x") is not None and pt.get("y") is not None:
                            dt = datetime.fromtimestamp(float(pt["x"]) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
                            rows[dt] = float(pt["y"])
                    out["_history"] = pd.Series(rows, dtype=float).sort_index() if rows else pd.Series(dtype=float)
                return out
    except Exception as e:
        print(f"⚠️ CNN Fear & Greed 直接抓取失敗: {e}")

    # 2. Fallback: FinMind CnnFearGreedIndex
    sd = (datetime.now(TW_TZ) - timedelta(days=540 if return_history else 30)).strftime("%Y-%m-%d")
    df = _finmind_get("CnnFearGreedIndex", start_date=sd)
    if not df.empty and "fear_greed" in df.columns:
        df = df.sort_values("date")
        last = df.iloc[-1]
        score = _safe_round(last["fear_greed"], 1)
        prev_score = _safe_round(df.iloc[-2]["fear_greed"], 1) if len(df) >= 2 else None
        if score is not None:
            out = {
                "score": score,
                "rating": str(last.get("fear_greed_emotion", "")).title(),
                "previous_close": prev_score,
                "previous_1_week": None,
                "date": str(last.get("date", "")),
                "source": "FinMind",
                "error": None,
            }
            if return_history:
                s = pd.to_numeric(df["fear_greed"], errors="coerce")
                hs = pd.Series(s.values, index=df["date"].astype(str).values).dropna()
                out["_history"] = hs[~hs.index.duplicated(keep="last")].sort_index()
            return out

    out = {"score": None, "rating": None, "source": None, "error": "無法取得 CNN 恐慌貪婪指數"}
    if return_history:
        out["_history"] = pd.Series(dtype=float)
    return out


def fetch_fred_latest(series_id: str, max_cache_age_days: int = 45, return_history: bool = False):
    """讀取 FRED 最新數據（優先較快的 fredgraph.csv，次選 .txt，最後備援未過期的本地快取）。
    當 return_history=True 時回傳 (latest_val, history_series)。"""
    cache: dict = {}
    if MACRO_CACHE_PATH.exists():
        try:
            cache = json.loads(MACRO_CACHE_PATH.read_text(encoding="utf-8"))
        except Exception:
            cache = {}

    now = datetime.now(TW_TZ)
    lookback_days = 540 if return_history else 90

    # 1. 優先嘗試 FRED CSV 端點（比 .txt 更輕量且較不易 timeout）
    csv_start = (now - timedelta(days=lookback_days)).strftime("%Y-%m-%d")
    csv_url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={csv_start}"
    try:
        resp = requests.get(csv_url, headers=YAHOO_HEADERS, timeout=10)
        if resp.status_code == 200 and "," in resp.text:
            hist_rows: dict[str, float] = {}
            for line in resp.text.strip().splitlines()[1:]:
                parts = line.strip().split(",")
                if len(parts) >= 2 and parts[1] not in ("", "."):
                    try:
                        hist_rows[parts[0]] = float(parts[1])
                    except ValueError:
                        continue
            if hist_rows:
                hist_s = pd.Series(hist_rows, dtype=float).sort_index()
                last_date = str(hist_s.index[-1])
                val = float(hist_s.iloc[-1])
                cache[series_id] = {
                    "value": val,
                    "date": last_date,
                    "updated": now.isoformat(),
                }
                try:
                    MACRO_CACHE_PATH.write_text(json.dumps(cache, indent=2), encoding="utf-8")
                except Exception:
                    pass
                return (val, hist_s) if return_history else val
    except Exception as e:
        print(f"⚠️ FRED CSV {series_id} 抓取失敗: {e}")

    # 2. 次選 .txt 端點
    url = f"https://fred.stlouisfed.org/data/{series_id}.txt"
    try:
        resp = requests.get(url, headers=YAHOO_HEADERS, timeout=10)
        if resp.status_code == 200:
            hist_rows = {}
            for line in resp.text.strip().splitlines():
                m = re.search(r"(\d{4}-\d{2}-\d{2})\s+([\-\d\.]+)", line)
                if m and (not return_history or m.group(1) >= csv_start):
                    hist_rows[m.group(1)] = float(m.group(2))
            if hist_rows:
                hist_s = pd.Series(hist_rows, dtype=float).sort_index()
                val = float(hist_s.iloc[-1])
                cache[series_id] = {
                    "value": val,
                    "date": str(hist_s.index[-1]),
                    "updated": now.isoformat(),
                }
                try:
                    MACRO_CACHE_PATH.write_text(json.dumps(cache, indent=2), encoding="utf-8")
                except Exception:
                    pass
                return (val, hist_s) if return_history else val
    except Exception as e:
        print(f"⚠️ FRED TXT {series_id} 抓取失敗: {e}")

    # 3. 備援快取（過期超過 max_cache_age_days 則不納入評分避免舊資料污染）
    if series_id in cache:
        c_date_str = cache[series_id].get("date")
        try:
            c_date = datetime.strptime(c_date_str, "%Y-%m-%d").replace(tzinfo=TW_TZ)
            if (now - c_date).days <= max_cache_age_days:
                v = _safe_round(cache[series_id].get("value"), 4)
                return (v, pd.Series(dtype=float)) if return_history else v
            print(f"ℹ️ FRED {series_id} 快取過期 ({c_date_str})，本次不納入評分")
        except Exception:
            v = _safe_round(cache[series_id].get("value"), 4)
            return (v, pd.Series(dtype=float)) if return_history else v
    return (None, pd.Series(dtype=float)) if return_history else None


# ============================================================
# 4. 台股專屬籌碼情緒（FinMind）
# ============================================================
def _percentile_rank(series: pd.Series, value: float) -> Optional[float]:
    """計算 value 在歷史序列中的百分位數 (0~100)，自動適應不同市場位階。"""
    clean = pd.to_numeric(series, errors="coerce").dropna()
    if len(clean) < 20:
        return None
    return float((clean <= value).mean() * 100.0)


def fetch_tw_chips_sentiment(return_raw: bool = False) -> dict:
    """抓取台股整體三大法人買賣超、外資台指期未平倉、全市場融資餘額（供近 1 年回測與融資斷頭雷達共享）。
    三大法人、期貨與融資抓取 540 日資料（嚴格因果 240 日滾動百分位，即時分數仍取近 240 日）。"""
    now = datetime.now(TW_TZ)
    sd_540 = (now - timedelta(days=540)).strftime("%Y-%m-%d")
    sd_730 = (now - timedelta(days=730)).strftime("%Y-%m-%d")

    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        f_inst = ex.submit(_finmind_get, "TaiwanStockTotalInstitutionalInvestors", sd_540)
        f_fut = ex.submit(_finmind_get, "TaiwanFuturesInstitutionalInvestors", sd_540, "TX")
        f_margin = ex.submit(_finmind_get, "TaiwanStockTotalMarginPurchaseShortSale", sd_730)

        df_inst = f_inst.result()
        df_fut = f_fut.result()
        df_margin = f_margin.result()

    chips: dict[str, Any] = {
        "institutional": None,
        "futures_oi": None,
        "margin": None,
        "margin_maintenance": None,
        "score": None,
        "summary_tags": [],
    }
    sub_scores: list[tuple[float, float]] = []  # (score, weight)

    # ── 4.1 全市場三大法人買賣超（換算為億元）──
    if not df_inst.empty and {"date", "name", "buy", "sell"}.issubset(df_inst.columns):
        di = df_inst.copy()
        di["net"] = (pd.to_numeric(di["buy"], errors="coerce") - pd.to_numeric(di["sell"], errors="coerce")) / 1e8
        piv = di.pivot_table(index="date", columns="name", values="net", aggfunc="sum").fillna(0.0).sort_index()

        # 合併外資（含外資自營）與自營商（含避險），排除 total 避免重複計算
        foreign_cols = [c for c in piv.columns if "Foreign" in c]
        trust_cols = [c for c in piv.columns if "Investment_Trust" in c]
        dealer_cols = [c for c in piv.columns if "Dealer" in c and "Foreign" not in c]

        daily_foreign = piv[foreign_cols].sum(axis=1) if foreign_cols else pd.Series(0.0, index=piv.index)
        daily_trust = piv[trust_cols].sum(axis=1) if trust_cols else pd.Series(0.0, index=piv.index)
        daily_dealer = piv[dealer_cols].sum(axis=1) if dealer_cols else pd.Series(0.0, index=piv.index)
        daily_total = daily_foreign + daily_trust + daily_dealer
        roll5_total = daily_total.rolling(5).sum().dropna()

        latest_date = str(piv.index[-1])
        today_foreign = _safe_round(daily_foreign.iloc[-1], 2)
        today_trust = _safe_round(daily_trust.iloc[-1], 2)
        today_dealer = _safe_round(daily_dealer.iloc[-1], 2)
        today_total = _safe_round(daily_total.iloc[-1], 2)

        sum5_foreign = _safe_round(daily_foreign.tail(5).sum(), 2)
        sum5_trust = _safe_round(daily_trust.tail(5).sum(), 2)
        sum5_total = _safe_round(daily_total.tail(5).sum(), 2)
        sum5_pct_1y = _safe_round(_percentile_rank(roll5_total.tail(240), sum5_total), 1) if sum5_total is not None else None

        chips["institutional"] = {
            "date": latest_date,
            "today_foreign_b": today_foreign,
            "today_trust_b": today_trust,
            "today_dealer_b": today_dealer,
            "today_total_b": today_total,
            "sum5_foreign_b": sum5_foreign,
            "sum5_trust_b": sum5_trust,
            "sum5_total_b": sum5_total,
            "sum5_percentile_1y": sum5_pct_1y,
        }

        # 2026 高點位尺度（5日 ±2000億 / 單日 ±700億）＋ 近 1 年動態百分位融合
        scaled_inst = _clamp(50.0 + (sum5_total or 0.0) / 2000.0 * 35.0 + (today_total or 0.0) / 700.0 * 15.0)
        s_inst = _clamp(0.50 * sum5_pct_1y + 0.50 * scaled_inst) if sum5_pct_1y is not None else scaled_inst
        sub_scores.append((s_inst, 0.45))
        if sum5_total is not None:
            if sum5_total >= 1200 or (sum5_pct_1y is not None and sum5_pct_1y >= 85):
                chips["summary_tags"].append("法人5日大買")
            elif sum5_total <= -1200 or (sum5_pct_1y is not None and sum5_pct_1y <= 15):
                chips["summary_tags"].append("法人5日大賣")

    # ── 4.2 外資台指期（TX）未平倉淨口數 ──
    if not df_fut.empty and {"date", "institutional_investors", "long_open_interest_balance_volume", "short_open_interest_balance_volume"}.issubset(df_fut.columns):
        dfu = df_fut.copy()
        mask_fi = dfu["institutional_investors"].astype(str).str.contains("外資|Foreign", case=False, na=False)
        df_fi = dfu[mask_fi].copy()
        if not df_fi.empty:
            df_fi["long_oi"] = pd.to_numeric(df_fi["long_open_interest_balance_volume"], errors="coerce").fillna(0)
            df_fi["short_oi"] = pd.to_numeric(df_fi["short_open_interest_balance_volume"], errors="coerce").fillna(0)
            df_fi["net_oi"] = df_fi["long_oi"] - df_fi["short_oi"]
            by_date = df_fi.groupby("date")["net_oi"].sum().sort_index()

            net_oi = int(by_date.iloc[-1])
            oi_change = int(by_date.iloc[-1] - by_date.iloc[-2]) if len(by_date) >= 2 else 0
            oi_change_5d = int(by_date.iloc[-1] - by_date.iloc[-6]) if len(by_date) >= 6 else oi_change
            oi_pct_1y = _safe_round(_percentile_rank(by_date.tail(240), float(net_oi)), 1)

            chips["futures_oi"] = {
                "date": str(by_date.index[-1]),
                "foreign_net_oi": net_oi,
                "daily_change": oi_change,
                "change_5d": oi_change_5d,
                "percentile_1y": oi_pct_1y,
            }

            # 改用「近 1 年相對水位百分位 (65%) + 短期回補/加空動能 (35%)」，自動適應 ETF 避險新常態
            momentum_fut = _clamp(50.0 + oi_change_5d / 10000.0 * 35.0 + oi_change / 4000.0 * 15.0)
            if oi_pct_1y is not None:
                s_fut = _clamp(0.65 * oi_pct_1y + 0.35 * momentum_fut)
            else:
                s_fut = _clamp(50.0 + (net_oi + 65000.0) / 40000.0 * 35.0 + oi_change / 4000.0 * 15.0)
            sub_scores.append((s_fut, 0.35))
            if (oi_pct_1y is not None and oi_pct_1y <= 15) or net_oi <= -85000:
                chips["summary_tags"].append("外資期貨重空")
            elif (oi_pct_1y is not None and oi_pct_1y >= 80) or net_oi >= -35000:
                chips["summary_tags"].append("外資期貨偏鬆")

    # ── 4.3 全市場大盤融資金額餘額（FinMind MarginPurchaseMoney 單位為元 → 億元）──
    if not df_margin.empty and {"date", "name", "TodayBalance"}.issubset(df_margin.columns):
        dm = df_margin[df_margin["name"] == "MarginPurchaseMoney"].copy()
        if not dm.empty:
            dm["bal_b"] = pd.to_numeric(dm["TodayBalance"], errors="coerce") / 1e8  # 元 -> 億元
            dm = dm.dropna(subset=["bal_b"]).sort_values("date")
            if not dm.empty:
                bal = _safe_round(dm["bal_b"].iloc[-1], 2)
                chg_1d = _safe_round(dm["bal_b"].iloc[-1] - dm["bal_b"].iloc[-2], 2) if len(dm) >= 2 else None
                chg_5d = _safe_round(dm["bal_b"].iloc[-1] - dm["bal_b"].iloc[-6], 2) if len(dm) >= 6 else None
                chg_5d_pct = (
                    _safe_round((dm["bal_b"].iloc[-1] - dm["bal_b"].iloc[-6]) / dm["bal_b"].iloc[-6] * 100.0, 2)
                    if len(dm) >= 6 and dm["bal_b"].iloc[-6] > 0
                    else None
                )
                chips["margin"] = {
                    "date": str(dm["date"].iloc[-1]),
                    "balance_b": bal,
                    "change_1d_b": chg_1d,
                    "change_5d_b": chg_5d,
                    "change_5d_pct": chg_5d_pct,
                }
                # 改用 5 日變動百分比（±5% 對應 ±30 分），不受融資總餘額規模通膨影響
                if chg_5d_pct is not None:
                    s_margin = _clamp(50.0 + (chg_5d_pct / 5.0) * 30.0)
                else:
                    s_margin = _clamp(50.0 + (chg_5d or 0.0) / 250.0 * 30.0)
                sub_scores.append((s_margin, 0.20))

    if sub_scores:
        total_w = sum(w for _, w in sub_scores)
        chips["score"] = _safe_round(sum(s * w for s, w in sub_scores) / total_w, 1)

    if return_raw:
        chips["_raw"] = (df_inst, df_fut, df_margin)
    return chips


def compute_margin_liquidation_radar(
    df_margin: Optional[pd.DataFrame],
    df_twii: Optional[pd.DataFrame],
) -> Optional[dict]:
    """
    利用免費公開之全市場融資買賣／現償餘額與加權指數，自算『大盤估計融資維持率』與 4 級融資斷頭雷達：
      - 成本加權追蹤（假設融資 6 成、初始維持率 166.67%），免付費即可精準偵測追繳與大斷頭潮
      - 同步計算：1日／3日／5日融資變動%、籌碼清洗比（融資3日減幅 / 大盤3日跌幅）、現償補錢倍數
    """
    if (
        df_margin is None or df_margin.empty
        or df_twii is None or df_twii.empty
        or not {"date", "name", "TodayBalance"}.issubset(df_margin.columns)
    ):
        return None

    dm = df_margin[df_margin["name"] == "MarginPurchaseMoney"].copy()
    if dm.empty or len(dm) < 25:
        return None
    for col in ("buy", "sell", "Return", "YesBalance", "TodayBalance"):
        if col in dm.columns:
            dm[col] = pd.to_numeric(dm[col], errors="coerce") / 1e8  # 元 -> 億元
    dm = dm.dropna(subset=["TodayBalance"]).sort_values("date").drop_duplicates("date", keep="last").set_index("date")

    tw = df_twii.copy()
    if "Date" in tw.columns:
        tw = tw.drop_duplicates("Date", keep="last").sort_values("Date").set_index("Date")
    tw_close = pd.to_numeric(tw["Close"], errors="coerce").dropna().rename("Close")

    j = dm.join(tw_close, how="inner").sort_index()
    if len(j) < 25:
        return None

    # 滾動成本法估算大盤融資維持率
    avg_cost = float(j["Close"].iloc[0])
    est_maint_list: list[float] = []
    for _, row in j.iterrows():
        p_now = float(row["Close"])
        bal_prev = float(row["YesBalance"]) if ("YesBalance" in row.index and pd.notna(row["YesBalance"])) else float(row["TodayBalance"])
        buy_v = float(row["buy"]) if ("buy" in row.index and pd.notna(row["buy"])) else 0.0
        sell_v = float(row["sell"]) if ("sell" in row.index and pd.notna(row["sell"])) else 0.0
        ret_v = float(row["Return"]) if ("Return" in row.index and pd.notna(row["Return"])) else 0.0
        rem = max(0.0, bal_prev - sell_v - ret_v)
        tot = rem + buy_v
        if tot > 0:
            avg_cost = (rem * avg_cost + buy_v * p_now) / tot
        maint = (p_now / avg_cost) * 166.67 if avg_cost > 0 else 166.67
        est_maint_list.append(maint)

    j["est_maint"] = est_maint_list
    j["m_chg1_b"] = j["TodayBalance"] - j["YesBalance"] if "YesBalance" in j.columns else j["TodayBalance"].diff(1)
    j["m_chg1_pct"] = j["m_chg1_b"] / j["TodayBalance"].shift(1) * 100.0
    j["m_chg3_b"] = j["TodayBalance"].diff(3)
    j["m_chg3_pct"] = j["TodayBalance"].pct_change(3) * 100.0
    j["m_chg5_b"] = j["TodayBalance"].diff(5)
    j["m_chg5_pct"] = j["TodayBalance"].pct_change(5) * 100.0
    j["tw_chg3_pct"] = j["Close"].pct_change(3) * 100.0

    last = j.iloc[-1]
    est_maint = _safe_round(last["est_maint"], 1)
    est_maint_5d_chg = _safe_round(float(last["est_maint"] - j["est_maint"].iloc[-6]), 1) if len(j) >= 6 else None
    chg_1d_b = _safe_round(last["m_chg1_b"], 1)
    chg_1d_pct = _safe_round(last["m_chg1_pct"], 2)
    chg_3d_b = _safe_round(last["m_chg3_b"], 1)
    chg_3d_pct = _safe_round(last["m_chg3_pct"], 2)
    chg_5d_b = _safe_round(last["m_chg5_b"], 1)
    chg_5d_pct = _safe_round(last["m_chg5_pct"], 2)
    tw_3d_pct = _safe_round(last["tw_chg3_pct"], 2)

    # 籌碼清洗比：僅在大盤 3 日下跌 (< -0.5%) 且融資同步縮減時計算
    flush_ratio_3d = None
    if chg_3d_pct is not None and tw_3d_pct is not None and tw_3d_pct <= -0.5 and chg_3d_pct < 0:
        flush_ratio_3d = _safe_round(abs(chg_3d_pct) / abs(tw_3d_pct), 2)

    # 現金償還異常倍數（散戶補繳保證金潮指標）
    cash_repay_b = None
    cash_repay_ratio = None
    if "Return" in j.columns:
        ret_s = pd.to_numeric(j["Return"], errors="coerce").dropna()
        if len(ret_s) >= 20:
            cur_ret = float(ret_s.iloc[-1])
            avg20_ret = float(ret_s.tail(20).mean())
            cash_repay_b = _safe_round(cur_ret, 2)
            if avg20_ret > 0:
                cash_repay_ratio = _safe_round(cur_ret / avg20_ret, 2)

    # 4 級融資斷頭狀態判定（依據過去 2 年台股實證校準）
    m_v = est_maint if est_maint is not None else 166.7
    c1p = chg_1d_pct or 0.0
    c3p = chg_3d_pct or 0.0
    if m_v < 140.0 or (m_v < 145.0 and (c1p <= -7.0 or c3p <= -12.0)):
        level = "extreme_flush"
        label = "🔴 全面大斷頭極值"
        tone = "extreme"
        hint = "維持率殺破臨界＋融資劇烈清洗（近2年歷史 +5/+20日反彈勝率極高），密切留意止跌反彈契機"
    elif m_v < 145.0 or (m_v < 150.0 and (c1p <= -4.0 or c3p <= -8.0)):
        level = "flush_active"
        label = "🟠 斷頭清洗進行中"
        tone = "flush"
        hint = "融資進入追繳斷頭帶，若清洗比 > 1.5x（融資減幅遠大於大盤跌幅）代表籌碼趨近落底"
    elif m_v < 155.0 or c1p <= -2.5 or c3p <= -5.0 or (cash_repay_ratio is not None and cash_repay_ratio >= 2.0):
        level = "early_warning"
        label = "🟡 追繳警戒・防初跌接刀"
        tone = "warn"
        hint = "融資開始減肥或現償補錢升溫，但維持率尚未殺破 145%，提防初跌段過早接刀"
    else:
        level = "safe"
        label = "🟢 槓桿安全區"
        tone = "safe"
        hint = "估計維持率處於健康水位，尚無融資多殺多斷頭壓力"

    dist_to_145 = _safe_round((m_v - 145.0) / m_v * 100.0, 1) if m_v > 0 else None

    return {
        "date": str(j.index[-1]),
        "balance_b": _safe_round(last["TodayBalance"], 1),
        "est_maint": est_maint,
        "est_maint_chg_5d": est_maint_5d_chg,
        "dist_to_145_pct": dist_to_145,
        "chg_1d_b": chg_1d_b,
        "chg_1d_pct": chg_1d_pct,
        "chg_3d_b": chg_3d_b,
        "chg_3d_pct": chg_3d_pct,
        "chg_5d_b": chg_5d_b,
        "chg_5d_pct": chg_5d_pct,
        "flush_ratio_3d": flush_ratio_3d,
        "cash_repay_b": cash_repay_b,
        "cash_repay_ratio": cash_repay_ratio,
        "level": level,
        "label": label,
        "tone": tone,
        "hint": hint,
    }


# ============================================================
# 4.5 大盤結構強化：市場廣度 (TWSE) / 選擇權 P/C (TAIFEX) / 全市場估值 / 拉積盤偵測
# ============================================================
def _parse_twse_count_pair(text: str) -> tuple[int, int]:
    """解析 TWSE 如 '521(16)' 或 '1,096' 為 (主數量, 括號內漲跌停數)。"""
    s = str(text or "").replace(",", "").strip()
    m = re.match(r"(\d+)\s*\((\d+)\)", s)
    if m:
        return int(m.group(1)), int(m.group(2))
    m2 = re.match(r"(\d+)", s)
    return (int(m2.group(1)), 0) if m2 else (0, 0)


def fetch_tw_market_breadth() -> Optional[dict]:
    """從 TWSE MI_INDEX 取得上市股票漲跌家數、漲跌停數與成交金額（自動回溯最近交易日）。"""
    now = datetime.now(TW_TZ)
    for back in range(5):
        dt = now - timedelta(days=back)
        if dt.weekday() >= 5:
            continue
        date_param = dt.strftime("%Y%m%d")
        try:
            resp = requests.get(
                "https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX",
                params={"type": "MS", "date": date_param, "response": "json"},
                headers=YAHOO_HEADERS,
                timeout=10,
            )
            if resp.status_code != 200:
                continue
            body = resp.json()
            tables = body.get("tables") or []
            up_cnt = down_cnt = flat_cnt = limit_up = limit_down = 0
            turnover_b = None
            found_breadth = False

            for t in tables:
                if not isinstance(t, dict):
                    continue
                title = str(t.get("title", ""))
                rows = t.get("data") or []
                if "漲跌證券數合計" in title and rows:
                    for row in rows:
                        if len(row) < 3:
                            continue
                        lbl = str(row[0])
                        stock_col = str(row[2])  # 第 3 欄為「股票」不含權證雜訊
                        if "上漲" in lbl:
                            up_cnt, limit_up = _parse_twse_count_pair(stock_col)
                            found_breadth = True
                        elif "下跌" in lbl:
                            down_cnt, limit_down = _parse_twse_count_pair(stock_col)
                        elif "持平" in lbl:
                            flat_cnt, _ = _parse_twse_count_pair(stock_col)
                elif "大盤統計資訊" in title and rows:
                    for row in rows:
                        if len(row) >= 2 and "總計" in str(row[0]):
                            try:
                                turnover_b = _safe_round(float(str(row[1]).replace(",", "")) / 1e8, 1)
                            except Exception:
                                pass

            if found_breadth and (up_cnt + down_cnt) > 0:
                adv_ratio = _safe_round(up_cnt / (up_cnt + down_cnt) * 100.0, 1)
                if adv_ratio >= 65:
                    status, tone = "普漲多頭", "bull"
                elif adv_ratio >= 55:
                    status, tone = "偏多擴散", "bull"
                elif adv_ratio >= 45:
                    status, tone = "漲跌互見", "neutral"
                elif adv_ratio >= 35:
                    status, tone = "偏空壓抑", "bear"
                else:
                    status, tone = "普跌賣壓", "bear"
                return {
                    "date": dt.strftime("%Y-%m-%d"),
                    "up": up_cnt,
                    "limit_up": limit_up,
                    "down": down_cnt,
                    "limit_down": limit_down,
                    "flat": flat_cnt,
                    "advance_ratio_pct": adv_ratio,
                    "turnover_b": turnover_b,
                    "status": status,
                    "tone": tone,
                }
        except Exception as e:
            print(f"⚠️ TWSE 市場廣度 ({date_param}) 抓取失敗: {e}")
    return None


def fetch_tw_put_call_ratio() -> Optional[dict]:
    """從 TAIFEX OpenAPI 取得台指選擇權 Put/Call 未平倉比與成交量比（含日變動與 5 日變動）。"""
    try:
        resp = requests.get("https://openapi.taifex.com.tw/v1/PutCallRatio", headers=YAHOO_HEADERS, timeout=10)
        if resp.status_code != 200:
            return None
        rows = resp.json()
        if not isinstance(rows, list) or not rows:
            return None

        # TAIFEX OpenAPI 依日期由新到舊排列，先保險排序
        parsed = []
        for r in rows:
            d_raw = str(r.get("Date", "")).strip()
            oi_r = _safe_round(r.get("PutCallOIRatio%"), 2)
            vol_r = _safe_round(r.get("PutCallVolumeRatio%"), 2)
            if len(d_raw) == 8 and oi_r is not None:
                d_fmt = f"{d_raw[:4]}-{d_raw[4:6]}-{d_raw[6:]}"
                parsed.append({
                    "date": d_fmt,
                    "oi_ratio": oi_r,
                    "vol_ratio": vol_r,
                    "put_oi": int(float(r.get("PutOI") or 0)),
                    "call_oi": int(float(r.get("CallOI") or 0)),
                })
        if not parsed:
            return None

        parsed.sort(key=lambda x: x["date"])
        latest = parsed[-1]
        chg_1d = _safe_round(latest["oi_ratio"] - parsed[-2]["oi_ratio"], 2) if len(parsed) >= 2 else None
        chg_5d = _safe_round(latest["oi_ratio"] - parsed[-6]["oi_ratio"], 2) if len(parsed) >= 6 else None

        oi_val = latest["oi_ratio"]
        if oi_val >= 120:
            status, tone = "多方強力支撐", "bull"
        elif oi_val >= 100:
            status, tone = "偏多護城河", "bull"
        elif oi_val >= 85:
            status, tone = "中性偏空警戒", "neutral"
        else:
            status, tone = "空方主導警戒", "bear"

        return {
            "date": latest["date"],
            "oi_ratio": oi_val,
            "vol_ratio": latest["vol_ratio"],
            "chg_1d": chg_1d,
            "chg_5d": chg_5d,
            "put_oi": latest["put_oi"],
            "call_oi": latest["call_oi"],
            "status": status,
            "tone": tone,
        }
    except Exception as e:
        print(f"⚠️ TAIFEX Put/Call Ratio 抓取失敗: {e}")
    return None


def fetch_tw_market_valuation() -> Optional[dict]:
    """從 TWSE OpenAPI BWIBBU_ALL 計算上市全市場中位數 P/E、P/B、殖利率與低估值家數佔比。"""
    try:
        resp = requests.get("https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_ALL", headers=YAHOO_HEADERS, timeout=12)
        if resp.status_code != 200:
            return None
        rows = resp.json()
        if not isinstance(rows, list) or not rows:
            return None

        pes, pbs, yields = [], [], []
        roc_date = ""
        for r in rows:
            if not roc_date and r.get("Date"):
                roc_date = str(r["Date"]).strip()
            try:
                pe = float(r.get("PEratio") or 0)
                if 0 < pe < 200:
                    pes.append(pe)
            except Exception:
                pass
            try:
                pb = float(r.get("PBratio") or 0)
                if 0 < pb < 50:
                    pbs.append(pb)
            except Exception:
                pass
            try:
                dy = float(r.get("DividendYield") or 0)
                if 0 < dy < 30:
                    yields.append(dy)
            except Exception:
                pass

        if not pes or not pbs:
            return None

        med_pe = _safe_round(float(np.median(pes)), 2)
        med_pb = _safe_round(float(np.median(pbs)), 2)
        med_dy = _safe_round(float(np.median(yields)), 2) if yields else None
        low_pe_pct = _safe_round(sum(1 for x in pes if x < 15.0) / len(pes) * 100.0, 1)
        low_pb_pct = _safe_round(sum(1 for x in pbs if x < 1.5) / len(pbs) * 100.0, 1)

        # 民國日期如 1151229 -> 2026-12-29
        date_fmt = roc_date
        if len(roc_date) == 7 and roc_date.isdigit():
            date_fmt = f"{int(roc_date[:3]) + 1911}-{roc_date[3:5]}-{roc_date[5:]}"

        if med_pe <= 14.0:
            status, tone = "估值偏低(具安全邊際)", "bull"
        elif med_pe <= 20.0:
            status, tone = "估值合理區間", "neutral"
        else:
            status, tone = "估值偏高(留意回檔)", "bear"

        return {
            "date": date_fmt,
            "sample_count": len(pes),
            "median_pe": med_pe,
            "median_pb": med_pb,
            "median_yield": med_dy,
            "low_pe_pct": low_pe_pct,
            "low_pb_pct": low_pb_pct,
            "status": status,
            "tone": tone,
        }
    except Exception as e:
        print(f"⚠️ TWSE 全市場估值抓取失敗: {e}")
    return None


def _compute_tw_cap_divergence(raw_indices_dfs: dict[str, pd.DataFrame]) -> Optional[dict]:
    """比較加權 (^TWII) 與櫃買 (^TWOII) 5日／20日報酬差，偵測『拉積盤（權值撐盤、中小轉弱）』背離。"""
    df_tw = raw_indices_dfs.get("^TWII")
    df_otc = raw_indices_dfs.get("^TWOII")
    if df_tw is None or df_otc is None or len(df_tw) < 22 or len(df_otc) < 22:
        return None

    c_tw = df_tw["Close"].astype(float)
    c_otc = df_otc["Close"].astype(float)
    tw_5 = (float(c_tw.iloc[-1]) / float(c_tw.iloc[-6]) - 1.0) * 100.0
    tw_20 = (float(c_tw.iloc[-1]) / float(c_tw.iloc[-21]) - 1.0) * 100.0
    otc_5 = (float(c_otc.iloc[-1]) / float(c_otc.iloc[-6]) - 1.0) * 100.0
    otc_20 = (float(c_otc.iloc[-1]) / float(c_otc.iloc[-21]) - 1.0) * 100.0

    sp_5 = tw_5 - otc_5
    sp_20 = tw_20 - otc_20

    if (tw_20 > 1.0 and otc_20 < -1.0) or (sp_20 >= 5.0 and otc_20 < 0.0):
        status, tone, alert_flag = "拉積盤警戒（權值撐・中小弱）", "bear", True
    elif sp_20 <= -3.0 and otc_20 > 0.0:
        status, tone, alert_flag = "內資活絡（中小型領漲）", "bull", False
    elif tw_20 < -2.0 and otc_20 < -2.0:
        status, tone, alert_flag = "權值與中小同步走弱", "bear", False
    elif tw_20 > 2.0 and otc_20 > 2.0:
        status, tone, alert_flag = "權值與中小同步走強", "bull", False
    else:
        status, tone, alert_flag = "權值中小均衡輪動", "neutral", False

    return {
        "twii_5d": _safe_round(tw_5, 2),
        "twoii_5d": _safe_round(otc_5, 2),
        "spread_5d": _safe_round(sp_5, 2),
        "twii_20d": _safe_round(tw_20, 2),
        "twoii_20d": _safe_round(otc_20, 2),
        "spread_20d": _safe_round(sp_20, 2),
        "status": status,
        "tone": tone,
        "divergence_warning": alert_flag,
    }


# ============================================================
# 5. 綜合市場情緒分析主函式
# ============================================================
def analyze_market_sentiment(save_json: bool = True) -> dict:
    """執行完整的全球情緒 + 大盤均線趨勢 + 台股籌碼分析並回傳結構化 dict。"""
    now = datetime.now(TW_TZ)
    timestamp_str = now.strftime("%Y-%m-%d %H:%M (UTC+8)")

    # 並行抓取所有來源（保留原始歷史 DataFrame 供近一年準確度回測共享，避免重複請求）
    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        idx_futs = {ex.submit(analyze_index_trend, meta, True): meta["symbol"] for meta in MONITORED_INDICES}
        f_vix = ex.submit(fetch_vix_sentiment, True)
        f_cnn = ex.submit(fetch_cnn_fear_greed, True)
        f_hy = ex.submit(fetch_fred_latest, "BAMLH0A0HYM2", 45, True)
        f_spread = ex.submit(fetch_fred_latest, "T10Y2Y")
        f_chips = ex.submit(fetch_tw_chips_sentiment, True)
        f_breadth = ex.submit(fetch_tw_market_breadth)
        f_pcr = ex.submit(fetch_tw_put_call_ratio)
        f_val = ex.submit(fetch_tw_market_valuation)

        idx_results_map = {}
        raw_indices_dfs: dict[str, pd.DataFrame] = {}
        for fut, sym in idx_futs.items():
            res_i = fut.result()
            raw_df = res_i.pop("_raw_df", None)
            if raw_df is not None and not raw_df.empty:
                raw_indices_dfs[sym] = raw_df
            idx_results_map[sym] = res_i

        vix = f_vix.result()
        raw_vix_df = vix.pop("_raw_df", None)

        cnn = f_cnn.result()
        raw_cnn_hist = cnn.pop("_history", None)

        hy_spread, raw_hy_hist = f_hy.result()
        yield_spread = f_spread.result()

        tw_chips = f_chips.result()
        raw_chips_tuple = tw_chips.pop("_raw", None)

        tw_breadth = f_breadth.result()
        tw_pcr = f_pcr.result()
        tw_valuation = f_val.result()

    tw_cap_div = _compute_tw_cap_divergence(raw_indices_dfs)
    df_margin_raw = raw_chips_tuple[2] if (raw_chips_tuple and len(raw_chips_tuple) >= 3) else None
    margin_radar = compute_margin_liquidation_radar(df_margin_raw, raw_indices_dfs.get("^TWII"))
    if margin_radar:
        tw_chips["margin_radar"] = margin_radar
        tw_chips["margin_maintenance"] = {
            "date": margin_radar["date"],
            "ratio": margin_radar["est_maint"],
            "estimated": True,
        }
        if margin_radar["level"] in ("extreme_flush", "flush_active"):
            tw_chips["summary_tags"].append("融資斷頭清洗")

    market_internals = {
        "breadth": tw_breadth,
        "put_call_ratio": tw_pcr,
        "valuation": tw_valuation,
        "cap_divergence": tw_cap_div,
        "margin_radar": margin_radar,
    }

    indices = [idx_results_map[m["symbol"]] for m in MONITORED_INDICES]

    # ── 子維度 1：全球風險情緒 (30%) ──
    global_parts: list[tuple[float, float]] = []
    if cnn.get("score") is not None:
        global_parts.append((float(cnn["score"]), 0.45))
    if vix.get("score") is not None:
        global_parts.append((float(vix["score"]), 0.40))
    if hy_spread is not None:
        # 高收益債利差：3.0% 偏樂觀 (~75分), 4.5% 中性 (~45分), 6.5%+ 恐慌 (~10分)
        hy_score = _clamp(100.0 - (hy_spread - 2.0) * 20.0, 0.0, 100.0)
        global_parts.append((hy_score, 0.15))

    global_score = (
        _safe_round(sum(s * w for s, w in global_parts) / sum(w for _, w in global_parts), 1)
        if global_parts
        else None
    )

    # ── 子維度 2：大盤技術趨勢 (40%) ──
    tech_parts = [
        (float(idx["tech_score"]), float(idx["weight"]))
        for idx in indices
        if not idx.get("error") and idx.get("tech_score") is not None
    ]
    tech_score = (
        _safe_round(sum(s * w for s, w in tech_parts) / sum(w for _, w in tech_parts), 1)
        if tech_parts
        else None
    )

    # ── 子維度 3：台股籌碼情緒 (30%) ──
    chips_score = tw_chips.get("score")

    # ── 綜合情緒評分（動態歸一化權重）──
    composite_parts: list[tuple[float, float]] = []
    if global_score is not None:
        composite_parts.append((global_score, 0.30))
    if tech_score is not None:
        composite_parts.append((tech_score, 0.40))
    if chips_score is not None:
        composite_parts.append((chips_score, 0.30))

    overall_score = (
        _safe_round(sum(s * w for s, w in composite_parts) / sum(w for _, w in composite_parts), 1)
        if composite_parts
        else 50.0
    )
    classification = classify_sentiment(overall_score)

    # ── 彙整所有事件警報 ──
    alerts: list[dict] = []
    for idx in indices:
        alerts.extend(idx.get("signals", []))

    # 僅在至少具備大盤技術趨勢資料時，才觸發綜合極端情緒警報（避免離線時誤報）
    if tech_score is not None and len(composite_parts) >= 2:
        if overall_score <= 25:
            alerts.append({
                "index_name": "綜合情緒",
                "symbol": "SENTIMENT",
                "type": "extreme_fear",
                "direction": "bear",
                "severity": "critical",
                "ma": "",
                "title": f"市場情緒進入極度恐慌 ({overall_score})",
                "detail": "多項風險指標與趨勢同步轉弱，留意系統性風險或超跌反彈契機",
            })
        elif overall_score >= 75:
            alerts.append({
                "index_name": "綜合情緒",
                "symbol": "SENTIMENT",
                "type": "extreme_greed",
                "direction": "bull",
                "severity": "high",
                "ma": "",
                "title": f"市場情緒進入極度貪婪 ({overall_score})",
                "detail": "市場熱度偏高，留意追高乖離過大風險",
            })

    if vix.get("value") is not None and (
        vix["value"] >= 25
        or (vix["value"] >= 18 and vix.get("change_pct") is not None and vix["change_pct"] >= 15)
    ):
        alerts.append({
            "index_name": "VIX 恐慌指數",
            "symbol": "^VIX",
            "type": "vix_spike",
            "direction": "bear",
            "severity": "critical" if vix["value"] >= 30 else "high",
            "ma": "",
            "title": f"VIX 飆升警示：{vix['value']} ({vix['change_pct']:+.1f}%)",
            "detail": f"狀態：{vix['status']}，市場避險情緒明顯升溫",
        })

    # 多指數同步破底／市場內部結構預警
    bd_indices = [
        idx["name"]
        for idx in indices
        if not idx.get("error") and idx.get("ta", {}).get("structure", {}).get("state") == "confirmed_breakdown"
    ]
    if len(bd_indices) >= 2:
        alerts.append({
            "index_name": "多市場共振",
            "symbol": "STRUCTURE",
            "type": "multi_index_breakdown",
            "direction": "bear",
            "severity": "critical",
            "ma": "",
            "title": f"跨市場同步破底警戒（{len(bd_indices)} 大指數）",
            "detail": f"{'、'.join(bd_indices)} 同步確認跌破前波段低點，留意系統性下殺風險",
        })
    if tw_pcr and tw_pcr.get("oi_ratio") is not None and tw_pcr["oi_ratio"] < 85.0:
        alerts.append({
            "index_name": "選擇權籌碼",
            "symbol": "TXO",
            "type": "pcr_bearish",
            "direction": "bear",
            "severity": "high",
            "ma": "",
            "title": f"台指選擇權 P/C 未平倉比偏空 ({tw_pcr['oi_ratio']}%)",
            "detail": f"低於 85% 警戒線（{tw_pcr['status']}），空方力道主導、防破底加速",
        })
    if tw_cap_div and tw_cap_div.get("divergence_warning"):
        alerts.append({
            "index_name": "市場廣度",
            "symbol": "BREADTH",
            "type": "cap_divergence",
            "direction": "bear",
            "severity": "medium",
            "ma": "",
            "title": "拉積盤結構背離警戒",
            "detail": f"加權 20日 {tw_cap_div['twii_20d']:+.1f}% vs 櫃買 {tw_cap_div['twoii_20d']:+.1f}%（差 {tw_cap_div['spread_20d']:+.1f}%），中小型股明顯轉弱",
        })
    if margin_radar:
        m_lvl = margin_radar["level"]
        if m_lvl == "extreme_flush":
            alerts.append({
                "index_name": "融資斷頭雷達",
                "symbol": "MARGIN",
                "type": "margin_extreme_flush",
                "direction": "bull",
                "severity": "critical",
                "ma": "",
                "title": f"⚡ 融資全面大斷頭極值（估維持率 {margin_radar['est_maint']}%）",
                "detail": f"單日融資 {margin_radar['chg_1d_b']:+.1f}億({margin_radar['chg_1d_pct']:+.1f}%)｜3日 {margin_radar['chg_3d_pct']:+.1f}%｜{margin_radar['hint']}",
            })
        elif m_lvl == "flush_active":
            alerts.append({
                "index_name": "融資斷頭雷達",
                "symbol": "MARGIN",
                "type": "margin_flush_active",
                "direction": "bull",
                "severity": "high",
                "ma": "",
                "title": f"🟠 融資斷頭清洗進行中（估維持率 {margin_radar['est_maint']}%）",
                "detail": f"單日融資 {margin_radar['chg_1d_b']:+.1f}億({margin_radar['chg_1d_pct']:+.1f}%)｜3日 {margin_radar['chg_3d_pct']:+.1f}%｜{margin_radar['hint']}",
            })
        elif (margin_radar.get("cash_repay_ratio") or 0) >= 2.2 and (margin_radar.get("est_maint") or 170) < 155:
            alerts.append({
                "index_name": "融資斷頭雷達",
                "symbol": "MARGIN",
                "type": "margin_cash_repay_surge",
                "direction": "bear",
                "severity": "medium",
                "ma": "",
                "title": f"⚠️ 融資現金償還暴增 {margin_radar['cash_repay_ratio']:.1f}x（散戶補繳潮）",
                "detail": f"估計維持率 {margin_radar['est_maint']}%，留意追繳賣壓擴大（防初跌段過早接刀）",
            })

    # 依嚴重度排序（critical > high > medium）
    sev_order = {"critical": 0, "high": 1, "medium": 2}
    alerts.sort(key=lambda a: sev_order.get(a.get("severity", "medium"), 3))

    result = {
        "updated_at": timestamp_str,
        "updated_iso": now.isoformat(),
        "overall": {
            "score": overall_score,
            **classification,
        },
        "sub_scores": {
            "global_sentiment": global_score,
            "market_trend": tech_score,
            "tw_chips": chips_score,
        },
        "global_indicators": {
            "vix": vix,
            "cnn_fear_greed": cnn,
            "high_yield_spread": _safe_round(hy_spread, 2),
            "yield_spread_10y2y": _safe_round(yield_spread, 2),
        },
        "indices": indices,
        "tw_chips": tw_chips,
        "market_internals": market_internals,
        "alerts": alerts,
    }

    if save_json:
        try:
            SENTIMENT_JSON_PATH.write_text(
                json.dumps(result, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(f"💾 已寫入市場情緒報告：{SENTIMENT_JSON_PATH}")
        except Exception as e:
            print(f"⚠️ 寫入 {SENTIMENT_JSON_PATH} 失敗: {e}")

        # 同步利用已抓取的歷史序列產出近一年情緒準確度回測（不重複打 API）
        try:
            from sentiment_backtest import run_sentiment_backtest

            run_sentiment_backtest(
                save_json=True,
                indices_dfs=raw_indices_dfs,
                vix_df=raw_vix_df,
                cnn_series=raw_cnn_hist,
                hy_series=raw_hy_hist,
                chips_raw=raw_chips_tuple,
            )
        except Exception as e:
            print(f"⚠️ 產生近一年情緒準確度回測失敗: {e}")

    return result


# ============================================================
# 6. Telegram 推播格式化與傳送
# ============================================================
def format_telegram_message(data: dict, session_label: str = "市場情緒與大盤趨勢") -> str:
    ov = data["overall"]
    sub = data["sub_scores"]
    gi = data["global_indicators"]
    vix = gi.get("vix", {})
    cnn = gi.get("cnn_fear_greed", {})
    chips = data.get("tw_chips", {})
    alerts = data.get("alerts", [])

    lines = [
        f"📡 TWStockPilot｜{session_label}",
        f"🕒 {data['updated_at']}",
        "━━━━━━━━━━━━━━━━━━━━",
        f"{ov['emoji']} 綜合市場情緒：{ov['score']}/100【{ov['level']}】",
        (
            f"  • 全球情緒：{sub['global_sentiment'] if sub['global_sentiment'] is not None else 'N/A'}"
            f" ｜ 大盤趨勢：{sub['market_trend'] if sub['market_trend'] is not None else 'N/A'}"
            f" ｜ 台股籌碼：{sub['tw_chips'] if sub['tw_chips'] is not None else 'N/A'}"
        ),
    ]

    # 重大警報區
    if alerts:
        lines.append("")
        lines.append(f"🚨 今日關鍵訊號（{len(alerts)} 筆）：")
        for a in alerts[:8]:
            icon = "🔴" if a["direction"] == "bear" else "🟢"
            lines.append(f"  {icon} {a['title']}（{a['detail']}）")
    else:
        lines.append("")
        lines.append("✅ 今日無重大大均線突破／跌破訊號")

    # 主要大盤均線位置摘要
    lines.append("")
    lines.append("📊 大盤均線格局：")
    for idx in data.get("indices", []):
        if idx.get("error"):
            continue
        sign = "+" if (idx["change_pct"] or 0) >= 0 else ""
        ma20 = idx["ma"].get("MA20", {})
        ma60 = idx["ma"].get("MA60", {})
        ma240 = idx["ma"].get("MA240", {})
        m20_tag = "月▲" if ma20.get("above") else "月▼"
        m60_tag = "季▲" if ma60.get("above") else "季▼"
        m240_tag = ("年▲" if ma240.get("above") else "年▼") if ma240.get("above") is not None else ""
        lines.append(
            f"  • {idx['name']} {idx['close']:,.1f} ({sign}{idx['change_pct']:.2f}%) "
            f"[{m20_tag} {m60_tag} {m240_tag}] {idx['trend_status']}"
        )

    # 焦點技術面摘要（台股加權、台股櫃買、費半的 MACD / KD / 布林 / 支撐壓力）
    ta_lines = []
    for idx in data.get("indices", []):
        if idx.get("error") or idx.get("symbol") not in ("^TWII", "^TWOII", "^SOX"):
            continue
        ta = idx.get("ta", {})
        macd = ta.get("macd", {})
        kd = ta.get("kd", {})
        bb = ta.get("bollinger", {})
        sr = ta.get("support_resistance", {})
        k_s = f"K{kd['k']:.0f}/D{kd['d']:.0f}" if kd.get("k") is not None and kd.get("d") is not None else "—"
        sup_s = f"{sr['support']:,.0f}" if sr.get("support") else "—"
        res_s = f"{sr['resistance']:,.0f}" if sr.get("resistance") else "—"
        st = ta.get("structure", {})
        adx = ta.get("adx", {})
        wk = ta.get("weekly", {})
        st_s = st.get("label", "—")
        adx_s = f"ADX {adx['adx']:.0f}({adx.get('regime', '')})" if adx.get("adx") is not None else "ADX —"
        ta_lines.append(
            f"  • {idx['name']}：{st_s}｜{wk.get('status', '—')}｜{adx_s}"
            f"｜MACD {macd.get('status', '—')}｜KD {k_s}｜撐 {sup_s} / 壓 {res_s}"
        )
    if ta_lines:
        lines.append("")
        lines.append("📐 關鍵大盤技術與破底結構：")
        lines.extend(ta_lines)

    # 市場廣度與內部結構摘要
    internals = data.get("market_internals") or {}
    br = internals.get("breadth")
    pcr = internals.get("put_call_ratio")
    val = internals.get("valuation")
    cdiv = internals.get("cap_divergence")
    if any([br, pcr, val, cdiv]):
        lines.append("")
        lines.append("🔎 台股市場廣度與估值結構：")
        if br:
            lines.append(
                f"  • 漲跌家數({br['date']})：漲 {br['up']}(漲停{br['limit_up']}) / 跌 {br['down']}(跌停{br['limit_down']})｜上漲比 {br['advance_ratio_pct']}% ({br['status']})"
            )
        if pcr:
            c1 = f" ({pcr['chg_1d']:+.1f}%)" if pcr.get("chg_1d") is not None else ""
            lines.append(f"  • 選擇權 P/C 未平倉比({pcr['date']})：{pcr['oi_ratio']}%{c1} — {pcr['status']}")
        if val:
            dy_s = f" · 殖利率 {val['median_yield']}%" if val.get("median_yield") is not None else ""
            lines.append(f"  • 上市中位數估值：PE {val['median_pe']}x · PB {val['median_pb']}x{dy_s}（{val['status']}）")
        if cdiv:
            lines.append(f"  • 權值 vs 中小(20日)：加權 {cdiv['twii_20d']:+.1f}% vs 櫃買 {cdiv['twoii_20d']:+.1f}% — {cdiv['status']}")

    # 全球情緒細項
    lines.append("")
    lines.append("🌍 全球風險情緒：")
    if vix.get("value") is not None:
        lines.append(f"  • VIX：{vix['value']} ({vix['change_pct']:+.1f}%) — {vix['status']}")
    if cnn.get("score") is not None:
        lines.append(f"  • CNN 恐慌貪婪：{cnn['score']}/100 ({cnn.get('rating', '')})")
    if gi.get("high_yield_spread") is not None:
        lines.append(f"  • 高收益債利差：{gi['high_yield_spread']}%")

    # 台股籌碼細項
    inst = chips.get("institutional")
    fut = chips.get("futures_oi")
    margin = chips.get("margin")
    maint = chips.get("margin_maintenance")
    if any([inst, fut, margin, maint]):
        lines.append("")
        lines.append("🏦 台股籌碼動向：")
        if inst:
            lines.append(
                f"  • 三大法人({inst['date']})：今日 {inst['today_total_b']:+.1f}億"
                f"（外資 {inst['today_foreign_b']:+.1f} / 投信 {inst['today_trust_b']:+.1f}）｜5日 {inst['sum5_total_b']:+.1f}億"
            )
        if fut:
            pct_txt = f"｜年分位 {fut['percentile_1y']:.0f}%" if fut.get("percentile_1y") is not None else ""
            lines.append(
                f"  • 外資台指期({fut['date']})：淨未平倉 {fut['foreign_net_oi']:+,d} 口"
                f"（日變動 {fut['daily_change']:+,d}{pct_txt}）"
            )
        if margin:
            c1 = f"{margin['change_1d_b']:+.1f}億" if margin.get("change_1d_b") is not None else "N/A"
            c5_pct = f" ({margin['change_5d_pct']:+.2f}%)" if margin.get("change_5d_pct") is not None else ""
            c5 = f"{margin['change_5d_b']:+.1f}億{c5_pct}" if margin.get("change_5d_b") is not None else "N/A"
            lines.append(f"  • 大盤融資餘額：{margin['balance_b']:,.1f}億（日 {c1}｜5日 {c5}）")
        if maint and maint.get("ratio") is not None:
            est_tag = "（估）" if maint.get("estimated") else ""
            mr = chips.get("margin_radar") or {}
            mr_lbl = f" — {mr['label']}" if mr.get("label") else ""
            lines.append(f"  • 大盤融資維持率{est_tag}：{maint['ratio']}%{mr_lbl}")

    lines.append("")
    lines.append(f"🔗 完整儀表板：{PORTAL_URL}")
    return "\n".join(lines)


def send_telegram_message(text: str) -> bool:
    if not TG_BOT_TOKEN or not TG_CHAT_ID:
        print("⚠️ 未設定 TG_BOT_TOKEN 或 TG_CHAT_ID，跳過 Telegram 推播。")
        return False
    url = f"https://api.telegram.org/bot{TG_BOT_TOKEN}/sendMessage"
    try:
        resp = requests.post(
            url,
            json={
                "chat_id": TG_CHAT_ID,
                "text": text,
                "disable_web_page_preview": True,
            },
            timeout=20,
        )
        if resp.status_code == 200:
            print("📤 Telegram 市場情緒報告推播成功")
            return True
        print(f"❌ Telegram 推播失敗 [{resp.status_code}]: {resp.text[:200]}")
    except Exception as e:
        print(f"❌ Telegram 推播例外: {e}")
    return False


def _resolve_session_and_notify(notify_mode: str, alerts: list[dict]) -> tuple[bool, str]:
    """依據 notify_mode 與當前台北時間決定是否推播及標題。"""
    now = datetime.now(TW_TZ)
    hhmm = now.hour * 100 + now.minute

    if 500 <= hhmm <= 830:
        session_label = "開盤前市場情緒快報"
    elif 1250 <= hhmm <= 1345:
        session_label = "尾盤均線與情緒預警"
    elif 1630 <= hhmm <= 2100:
        session_label = "盤後市場情緒與籌碼總結"
    else:
        session_label = "市場情緒與大盤趨勢分析"

    if notify_mode == "none":
        return False, session_label
    if notify_mode == "always":
        return True, session_label
    if notify_mode == "alert":
        # 有任何均線突破/跌破、交叉、極端情緒或 VIX 飆升時才推播
        return len(alerts) > 0, session_label

    # auto 模式：尾盤時段只推警報；開盤前與盤後固定推播
    if 1250 <= hhmm <= 1345:
        return len(alerts) > 0, session_label
    if (500 <= hhmm <= 830) or (1630 <= hhmm <= 2100):
        return True, session_label
    return len(alerts) > 0, session_label


def main():
    parser = argparse.ArgumentParser(description="TWStockPilot 市場情緒與大盤均線趨勢分析")
    parser.add_argument(
        "--notify-mode",
        choices=["auto", "always", "alert", "none"],
        default="auto",
        help="Telegram 推播模式：always=一律推播, alert=僅警報推播, none=不推播, auto=依時段自動判斷",
    )
    parser.add_argument("--session-label", default="", help="自訂推播報告標題")
    args = parser.parse_args()

    print("🚀 啟動市場情緒與大盤均線趨勢分析...")
    data = analyze_market_sentiment(save_json=True)

    ov = data["overall"]
    print(f"📊 綜合情緒：{ov['score']}/100 ({ov['level']})｜警報數：{len(data['alerts'])}")

    should_notify, auto_label = _resolve_session_and_notify(args.notify_mode, data["alerts"])
    label = args.session_label.strip() or auto_label
    msg = format_telegram_message(data, session_label=label)

    if should_notify:
        send_telegram_message(msg)
    else:
        print(f"ℹ️ 本次不發送 Telegram 推播（notify_mode={args.notify_mode}, alerts={len(data['alerts'])}）")


if __name__ == "__main__":
    main()
