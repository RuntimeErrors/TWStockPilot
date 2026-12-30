"""
sentiment_backtest.py
TWStockPilot 市場情緒指標「近一年準確度回測」引擎

核心驗證問題：「恐慌真的跌？樂觀真的漲？」
嚴格遵守無未來資料洩漏（Strictly Causal）原則：
  - 所有均線、RSI、三大法人／外資期貨滾動 240 日百分位皆僅使用當日（含）以前之歷史資料
  - 評估台股加權 (^TWII) 時，美股與全球情緒指標（^GSPC/^IXIC/^SOX/^VIX/CNN/FRED）皆平移至前一日美股收盤，
    確保在台股當日收盤當下所有輸入皆為已知資訊。

輸出：reports/sentiment_backtest.json（供 generate_portal.py 渲染「🎯 情緒準確度回測」分頁）
"""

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

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

TW_TZ = timezone(timedelta(hours=8))
REPORT_DIR = Path("reports")
REPORT_DIR.mkdir(exist_ok=True)
BACKTEST_JSON_PATH = REPORT_DIR / "sentiment_backtest.json"

YAHOO_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
}

FINMIND_TOKEN = os.getenv("FINMIND_TOKEN", "").strip()

MONITORED_INDICES = [
    {"symbol": "^TWII", "finmind_id": "TAIEX", "name": "台股加權", "region": "TW", "weight": 0.35},
    {"symbol": "^TWOII", "finmind_id": "TPEx", "name": "台股櫃買", "region": "TW", "weight": 0.20},
    {"symbol": "^GSPC", "finmind_id": None, "name": "S&P 500", "region": "US", "weight": 0.20},
    {"symbol": "^IXIC", "finmind_id": None, "name": "那斯達克", "region": "US", "weight": 0.10},
    {"symbol": "^SOX", "finmind_id": None, "name": "費城半導體", "region": "US", "weight": 0.15},
]

ZONES = [
    {"key": "extreme_fear", "label": "極度恐慌", "range": "< 25", "lo": -1.0, "hi": 25.0, "hi_inclusive": False, "color": "#ef4444", "emoji": "😱"},
    {"key": "fear", "label": "偏向恐慌", "range": "25 ~ 45", "lo": 25.0, "hi": 45.0, "hi_inclusive": False, "color": "#f97316", "emoji": "😰"},
    {"key": "neutral", "label": "中性觀望", "range": "45 ~ 55", "lo": 45.0, "hi": 55.0, "hi_inclusive": True, "color": "#eab308", "emoji": "😐"},
    {"key": "optimism", "label": "偏向樂觀", "range": "55 ~ 75", "lo": 55.0, "hi": 75.0, "hi_inclusive": False, "color": "#22c55e", "emoji": "😊"},
    {"key": "extreme_greed", "label": "極度貪婪", "range": ">= 75", "lo": 75.0, "hi": 101.0, "hi_inclusive": True, "color": "#10b981", "emoji": "🔥"},
]

HORIZONS = [5, 10, 20, 60]


def _clamp(val: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(val)))


def _r(val: Any, digits: int = 2) -> Optional[float]:
    if val is None:
        return None
    try:
        f = float(val)
        if np.isnan(f) or np.isinf(f):
            return None
        return round(f, digits)
    except Exception:
        return None


def _level_name(score: float) -> str:
    if score < 25:
        return "極度恐慌"
    if score < 45:
        return "偏向恐慌"
    if score <= 55:
        return "中性觀望"
    if score < 75:
        return "偏向樂觀"
    return "極度貪婪"


# ============================================================
# 1. 歷史資料抓取（可獨立執行，也可接收 market_sentiment.py 快取）
# ============================================================
def _fetch_yahoo_df(symbol: str, range_str: str = "2y") -> pd.DataFrame:
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
    try:
        resp = requests.get(url, params={"range": range_str, "interval": "1d"}, headers=YAHOO_HEADERS, timeout=15)
        if resp.status_code != 200:
            return pd.DataFrame()
        payload = resp.json()
        chart = payload.get("chart", {})
        if chart.get("error") or not chart.get("result"):
            return pd.DataFrame()
        res = chart["result"][0]
        ts = res.get("timestamp") or []
        ql = res.get("indicators", {}).get("quote") or []
        if not ts or not ql:
            return pd.DataFrame()
        q = ql[0]
        df = pd.DataFrame({
            "Date": pd.to_datetime(ts, unit="s", utc=True).tz_convert(TW_TZ).strftime("%Y-%m-%d"),
            "Open": pd.to_numeric(q.get("open"), errors="coerce"),
            "High": pd.to_numeric(q.get("high"), errors="coerce"),
            "Low": pd.to_numeric(q.get("low"), errors="coerce"),
            "Close": pd.to_numeric(q.get("close"), errors="coerce"),
            "Volume": pd.to_numeric(q.get("volume"), errors="coerce"),
        }).dropna(subset=["Close"]).drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
        return df
    except Exception as e:
        print(f"⚠️ [Backtest] Yahoo {symbol} 抓取失敗: {e}")
        return pd.DataFrame()


def _finmind_get(dataset: str, start_date: str, data_id: Optional[str] = None) -> pd.DataFrame:
    params: dict[str, str] = {"dataset": dataset, "start_date": start_date}
    if data_id:
        params["data_id"] = data_id
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    try:
        resp = requests.get("https://api.finmindtrade.com/api/v4/data", params=params, timeout=25)
        if resp.status_code == 200:
            body = resp.json()
            if body.get("status") == 200 and body.get("data"):
                return pd.DataFrame(body["data"])
    except Exception as e:
        print(f"⚠️ [Backtest] FinMind {dataset} 抓取失敗: {e}")
    return pd.DataFrame()


def _fetch_finmind_index(data_id: str, days: int = 730) -> pd.DataFrame:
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
    return df.dropna(subset=["Close"]).drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)


def fetch_cnn_history() -> pd.Series:
    """抓取 CNN Fear & Greed 近一年每日歷史分數（優先 CNN 官方 JSON，備援 FinMind）。"""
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
            hist = data.get("fear_and_greed_historical", {}).get("data", [])
            if hist:
                rows = {}
                for pt in hist:
                    x = pt.get("x")
                    y = pt.get("y")
                    if x is not None and y is not None:
                        dt = datetime.fromtimestamp(float(x) / 1000.0, tz=timezone.utc).strftime("%Y-%m-%d")
                        rows[dt] = float(y)
                if rows:
                    return pd.Series(rows, dtype=float).sort_index()
    except Exception as e:
        print(f"⚠️ [Backtest] CNN 歷史資料抓取失敗: {e}")

    # Fallback: FinMind CnnFearGreedIndex
    sd = (datetime.now(TW_TZ) - timedelta(days=540)).strftime("%Y-%m-%d")
    df = _finmind_get("CnnFearGreedIndex", start_date=sd)
    if not df.empty and {"date", "fear_greed"}.issubset(df.columns):
        s = pd.to_numeric(df["fear_greed"], errors="coerce")
        out = pd.Series(s.values, index=df["date"].astype(str).values).dropna()
        return out[~out.index.duplicated(keep="last")].sort_index()

    return pd.Series(dtype=float)


def fetch_fred_history(series_id: str, days: int = 540) -> pd.Series:
    """抓取 FRED 歷史日序列（優先 fredgraph.csv，次選 .txt）。"""
    sd = (datetime.now(TW_TZ) - timedelta(days=days)).strftime("%Y-%m-%d")
    csv_url = f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}&cosd={sd}"
    try:
        resp = requests.get(csv_url, headers=YAHOO_HEADERS, timeout=12)
        if resp.status_code == 200 and "," in resp.text:
            rows = {}
            for line in resp.text.strip().splitlines()[1:]:
                parts = line.strip().split(",")
                if len(parts) >= 2 and parts[1] not in ("", "."):
                    try:
                        rows[parts[0]] = float(parts[1])
                    except ValueError:
                        continue
            if rows:
                return pd.Series(rows, dtype=float).sort_index()
    except Exception as e:
        print(f"⚠️ [Backtest] FRED CSV {series_id} 抓取失敗: {e}")

    url = f"https://fred.stlouisfed.org/data/{series_id}.txt"
    try:
        resp = requests.get(url, headers=YAHOO_HEADERS, timeout=12)
        if resp.status_code == 200:
            rows = {}
            for line in resp.text.strip().splitlines():
                m = re.search(r"(\d{4}-\d{2}-\d{2})\s+([\-\d\.]+)", line)
                if m and m.group(1) >= sd:
                    rows[m.group(1)] = float(m.group(2))
            if rows:
                return pd.Series(rows, dtype=float).sort_index()
    except Exception:
        pass
    return pd.Series(dtype=float)


# ============================================================
# 2. 每日情緒分數嚴格因果重建（與 market_sentiment.py 公式 100% 一致）
# ============================================================
def _compute_rsi_wilder(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0).ewm(alpha=1.0 / period, adjust=False).mean()
    loss = (-delta.where(delta < 0, 0.0)).ewm(alpha=1.0 / period, adjust=False).mean()
    return 100.0 - (100.0 / (1.0 + gain / loss.replace(0, np.nan)))


def compute_index_tech_score_series(df: pd.DataFrame) -> pd.Series:
    """對單一大盤日 K 計算每日技術趨勢分數 (0~100)，與 market_sentiment.py 完全一致。"""
    if df is None or df.empty or len(df) < 25:
        return pd.Series(dtype=float)

    d = df.copy()
    if "Date" in d.columns:
        d = d.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").set_index("Date")
    c = pd.to_numeric(d["Close"], errors="coerce").dropna()
    if len(c) < 25:
        return pd.Series(dtype=float)

    mas = {w: c.rolling(w).mean() for w in (5, 10, 20, 60, 120, 240)}
    rsi = _compute_rsi_wilder(c, 14)
    ma_weights = {5: 8, 10: 8, 20: 12, 60: 14, 120: 9, 240: 9}

    scores = {}
    for dt in c.index:
        cl = float(c.loc[dt])
        pos_s, pos_m = 0.0, 0.0
        for w, wt in ma_weights.items():
            mv = mas[w].loc[dt]
            if pd.notna(mv):
                pos_m += wt
                if cl >= float(mv):
                    pos_s += wt
        ma_ratio_score = (pos_s / pos_m * 60.0) if pos_m > 0 else 30.0

        m20, m60, m240 = mas[20].loc[dt], mas[60].loc[dt], mas[240].loc[dt]
        align = 10.0
        if pd.notna(m20) and pd.notna(m60):
            m20f, m60f = float(m20), float(m60)
            m240_ok = pd.isna(m240)
            if cl > m20f > m60f and (m240_ok or m60f > float(m240)):
                align = 20.0
            elif cl > m20f and cl > m60f:
                align = 16.0
            elif cl < m20f < m60f and (m240_ok or m60f < float(m240)):
                align = 0.0
            elif cl < m20f and cl < m60f:
                align = 4.0
            elif cl >= m60f:
                align = 12.0
            else:
                align = 7.0

        rv = rsi.loc[dt]
        rsi_s = _clamp((float(rv) - 20.0) / 60.0 * 20.0, 0.0, 20.0) if pd.notna(rv) else 10.0
        scores[dt] = _clamp(ma_ratio_score + align + rsi_s)

    return pd.Series(scores, dtype=float).sort_index()


def compute_tw_chips_score_series(
    df_inst: Optional[pd.DataFrame],
    df_fut: Optional[pd.DataFrame],
    df_margin: Optional[pd.DataFrame],
) -> pd.Series:
    """以嚴格因果滾動 240 交易日百分位重建每日台股籌碼情緒分數 (0~100)。"""
    inst_daily = pd.Series(dtype=float)
    inst_5d = pd.Series(dtype=float)
    if df_inst is not None and not df_inst.empty and {"date", "name", "buy", "sell"}.issubset(df_inst.columns):
        di = df_inst.copy()
        di["net"] = (pd.to_numeric(di["buy"], errors="coerce") - pd.to_numeric(di["sell"], errors="coerce")) / 1e8
        piv = di.pivot_table(index="date", columns="name", values="net", aggfunc="sum").fillna(0.0).sort_index()
        foreign_cols = [c for c in piv.columns if "Foreign" in c]
        trust_cols = [c for c in piv.columns if "Investment_Trust" in c]
        dealer_cols = [c for c in piv.columns if "Dealer" in c and "Foreign" not in c]
        cols = foreign_cols + trust_cols + dealer_cols
        if cols:
            inst_daily = piv[cols].sum(axis=1)
            inst_5d = inst_daily.rolling(5).sum()

    fut_oi = pd.Series(dtype=float)
    fut_chg1 = pd.Series(dtype=float)
    fut_chg5 = pd.Series(dtype=float)
    if df_fut is not None and not df_fut.empty and {
        "date",
        "institutional_investors",
        "long_open_interest_balance_volume",
        "short_open_interest_balance_volume",
    }.issubset(df_fut.columns):
        dfu = df_fut.copy()
        fi = dfu[dfu["institutional_investors"].astype(str).str.contains("外資|Foreign", case=False, na=False)].copy()
        if not fi.empty:
            fi["net_oi"] = (
                pd.to_numeric(fi["long_open_interest_balance_volume"], errors="coerce").fillna(0)
                - pd.to_numeric(fi["short_open_interest_balance_volume"], errors="coerce").fillna(0)
            )
            fut_oi = fi.groupby("date")["net_oi"].sum().sort_index()
            fut_chg1 = fut_oi.diff()
            fut_chg5 = fut_oi.diff(5)

    margin_chg5 = pd.Series(dtype=float)
    margin_chg5_pct = pd.Series(dtype=float)
    if df_margin is not None and not df_margin.empty and {"date", "name", "TodayBalance"}.issubset(df_margin.columns):
        dm = df_margin[df_margin["name"] == "MarginPurchaseMoney"].copy()
        if not dm.empty:
            dm["bal_b"] = pd.to_numeric(dm["TodayBalance"], errors="coerce") / 1e8
            mb = dm.dropna(subset=["bal_b"]).drop_duplicates("date", keep="last").set_index("date")["bal_b"].sort_index()
            margin_chg5 = mb.diff(5)
            margin_chg5_pct = mb.pct_change(5) * 100.0

    all_dates = sorted(set(inst_daily.index) | set(fut_oi.index) | set(margin_chg5_pct.index))
    if not all_dates:
        return pd.Series(dtype=float)

    # 先將三大法人、期貨、融資日序列計算滾動百分位（嚴格僅含 <= dt 之歷史 240 筆）
    scores = {}
    for dt in all_dates:
        parts: list[tuple[float, float]] = []

        if dt in inst_daily.index and pd.notna(inst_daily.loc[dt]):
            i1 = float(inst_daily.loc[dt])
            i5 = float(inst_5d.loc[dt]) if dt in inst_5d.index and pd.notna(inst_5d.loc[dt]) else i1
            hist_i5 = inst_5d.loc[:dt].dropna().tail(240)
            pct_i5 = float((hist_i5 <= i5).mean() * 100.0) if len(hist_i5) >= 20 else None
            scaled_inst = _clamp(50.0 + i5 / 2000.0 * 35.0 + i1 / 700.0 * 15.0)
            s_inst = _clamp(0.50 * pct_i5 + 0.50 * scaled_inst) if pct_i5 is not None else scaled_inst
            parts.append((s_inst, 0.45))

        if dt in fut_oi.index and pd.notna(fut_oi.loc[dt]):
            oi = float(fut_oi.loc[dt])
            oi1 = float(fut_chg1.loc[dt]) if dt in fut_chg1.index and pd.notna(fut_chg1.loc[dt]) else 0.0
            oi5 = float(fut_chg5.loc[dt]) if dt in fut_chg5.index and pd.notna(fut_chg5.loc[dt]) else oi1
            hist_oi = fut_oi.loc[:dt].dropna().tail(240)
            pct_oi = float((hist_oi <= oi).mean() * 100.0) if len(hist_oi) >= 20 else None
            mom_fut = _clamp(50.0 + oi5 / 10000.0 * 35.0 + oi1 / 4000.0 * 15.0)
            if pct_oi is not None:
                s_fut = _clamp(0.65 * pct_oi + 0.35 * mom_fut)
            else:
                s_fut = _clamp(50.0 + (oi + 65000.0) / 40000.0 * 35.0 + oi1 / 4000.0 * 15.0)
            parts.append((s_fut, 0.35))

        if dt in margin_chg5_pct.index and pd.notna(margin_chg5_pct.loc[dt]):
            m5p = float(margin_chg5_pct.loc[dt])
            s_margin = _clamp(50.0 + (m5p / 5.0) * 30.0)
            parts.append((s_margin, 0.20))
        elif dt in margin_chg5.index and pd.notna(margin_chg5.loc[dt]):
            m5 = float(margin_chg5.loc[dt])
            s_margin = _clamp(50.0 + m5 / 250.0 * 30.0)
            parts.append((s_margin, 0.20))

        if parts:
            tw = sum(w for _, w in parts)
            scores[dt] = sum(s * w for s, w in parts) / tw

    return pd.Series(scores, dtype=float).sort_index()


def _align_series_to_dates(s: pd.Series, target_dates: list[str], shift_calendar_days: int = 0) -> pd.Series:
    """將日期索引 Series 對齊至 target_dates（使用前值填補，可指定因果日曆平移）。"""
    if s is None or s.empty:
        return pd.Series(np.nan, index=target_dates, dtype=float)
    idx_dt = pd.to_datetime(s.index)
    if shift_calendar_days != 0:
        idx_dt = idx_dt + pd.Timedelta(days=shift_calendar_days)
    s_dt = pd.Series(s.values, index=idx_dt, dtype=float)
    s_dt = s_dt[~s_dt.index.duplicated(keep="last")].sort_index()
    tgt_dt = pd.to_datetime(target_dates)
    aligned = s_dt.reindex(s_dt.index.union(tgt_dt)).sort_index().ffill().reindex(tgt_dt)
    aligned.index = target_dates
    return aligned


# ============================================================
# 3. 準確度統計、事件實測與策略模擬
# ============================================================
def _stats_for_returns(ret_series: pd.Series) -> dict:
    clean = pd.to_numeric(ret_series, errors="coerce").dropna()
    n = int(len(clean))
    if n == 0:
        return {"n": 0, "avg": None, "median": None, "up_rate": None, "down_rate": None, "best": None, "worst": None}
    up_cnt = int((clean > 0).sum())
    down_cnt = int((clean < 0).sum())
    return {
        "n": n,
        "avg": _r(clean.mean(), 2),
        "median": _r(clean.median(), 2),
        "up_rate": _r(up_cnt / n * 100.0, 1),
        "down_rate": _r(down_cnt / n * 100.0, 1),
        "best": _r(clean.max(), 2),
        "worst": _r(clean.min(), 2),
    }


def _build_fear_verdict(fear_stats: dict, base_stats: dict) -> dict:
    """針對「恐慌真的跌嗎？」自動生成平實、直覺的實證結論。"""
    s5 = fear_stats["horizons"]["5"]
    s20 = fear_stats["horizons"]["20"]
    b20 = base_stats["horizons"]["20"]
    n20 = s20["n"]
    n5 = s5["n"]
    if n5 == 0 and n20 == 0:
        return {
            "tag": "樣本不足",
            "type": "insufficient",
            "headline": "近一年未出現恐慌區間（< 45 分）樣本",
            "detail": "市場近一年大多處於中性以上水位，尚無法實證恐慌訊號表現。",
        }

    # 以 20 日波段為主、5 日短線為輔判讀
    ref = s20 if n20 >= 5 else s5
    ref_h = 20 if n20 >= 5 else 5
    down_rate = ref["down_rate"] or 0.0
    up_rate = ref["up_rate"] or 0.0
    avg_ret = ref["avg"] or 0.0

    # 短線與中線是否分歧？
    short_down = (s5["down_rate"] or 0.0) >= 55.0 and (s5["avg"] or 0.0) < 0
    med_up = n20 >= 5 and (s20["up_rate"] or 0.0) >= 55.0 and (s20["avg"] or 0.0) > 0
    med_down = n20 >= 5 and (s20["down_rate"] or 0.0) >= 55.0 and (s20["avg"] or 0.0) < 0

    if short_down and med_up:
        return {
            "tag": "短線續跌・中線反彈",
            "type": "mixed",
            "headline": "短線會跌，但拉長到 1 個月反而是低接反彈點",
            "detail": (
                f"恐慌時未來 5 日下跌機率 {s5['down_rate']}%（均 {s5['avg']:+.2f}%），"
                f"但 20 日後上漲機率反升至 {s20['up_rate']}%（均 {s20['avg']:+.2f}%），"
                f"呈現「短空長多」特性。"
            ),
        }

    if down_rate >= 55.0 and avg_ret < 0:
        return {
            "tag": "順勢避險有效",
            "type": "momentum",
            "headline": f"是的，恐慌後未來 {ref_h} 日偏向續跌",
            "detail": (
                f"指標進入恐慌（< 45）後，未來 {ref_h} 日下跌機率達 {down_rate}%，"
                f"平均報酬 {avg_ret:+.2f}%（全期基準 {b20['avg']:+.2f}%），具實質避險警示價值。"
            ),
        }

    if up_rate >= 55.0 and avg_ret > 0:
        base_avg = b20["avg"] if (ref_h == 20 and b20["avg"] is not None) else (base_stats["horizons"]["5"]["avg"] or 0.0)
        if avg_ret >= base_avg:
            return {
                "tag": "偏向反向抄底訊號",
                "type": "contrarian",
                "headline": f"並非真的跌，恐慌後 {ref_h} 日反而常出現強勢反彈",
                "detail": (
                    f"指標跌入恐慌（< 45）後，未來 {ref_h} 日實際下跌機率僅 {down_rate}%，"
                    f"反而有 {up_rate}% 機率上漲、平均報酬 {avg_ret:+.2f}%（優於全期基準 {base_avg:+.2f}%），"
                    f"符合「別人恐慌我貪婪」特性。"
                ),
            }
        return {
            "tag": "未必真跌・但動能轉弱",
            "type": "mixed",
            "headline": f"未必真的收黑（下跌率 {down_rate}%），但漲幅明顯弱於大盤均值",
            "detail": (
                f"恐慌區間未來 {ref_h} 日雖仍有 {up_rate}% 機率收紅、平均 {avg_ret:+.2f}%，"
                f"但顯著低於全期基準（{base_avg:+.2f}%），屬於「動能降溫／相對弱勢」而非必然大跌。"
            ),
        }

    return {
        "tag": "方向分歧・震盪格局",
        "type": "mixed",
        "headline": f"恐慌後 {ref_h} 日漲跌互見，單靠恐慌不足以斷言必跌",
        "detail": (
            f"未來 {ref_h} 日下跌機率 {down_rate}%、上漲機率 {up_rate}%（平均 {avg_ret:+.2f}%），"
            f"建議搭配均線支撐與事件波段一併判讀。"
        ),
    }


def _build_optimism_verdict(opt_stats: dict, base_stats: dict) -> dict:
    """針對「樂觀真的漲嗎？」自動生成實證結論。"""
    s5 = opt_stats["horizons"]["5"]
    s20 = opt_stats["horizons"]["20"]
    b20 = base_stats["horizons"]["20"]
    n20 = s20["n"]
    n5 = s5["n"]
    if n5 == 0 and n20 == 0:
        return {
            "tag": "樣本不足",
            "type": "insufficient",
            "headline": "近一年未出現樂觀區間（> 55 分）樣本",
            "detail": "市場近一年大多偏弱，尚無法實證樂觀訊號表現。",
        }

    ref = s20 if n20 >= 5 else s5
    ref_h = 20 if n20 >= 5 else 5
    up_rate = ref["up_rate"] or 0.0
    down_rate = ref["down_rate"] or 0.0
    avg_ret = ref["avg"] or 0.0
    base_avg = b20["avg"] if (ref_h == 20 and b20["avg"] is not None) else (base_stats["horizons"]["5"]["avg"] or 0.0)

    if up_rate >= 55.0 and avg_ret > 0:
        if avg_ret >= base_avg:
            return {
                "tag": "順勢多頭有效",
                "type": "momentum",
                "headline": f"是的，樂觀區間未來 {ref_h} 日續漲勝率高且優於基準",
                "detail": (
                    f"指標處於樂觀（> 55）時，未來 {ref_h} 日上漲機率 {up_rate}%、"
                    f"平均報酬 {avg_ret:+.2f}%（優於全期基準 {base_avg:+.2f}%），具順勢延續力。"
                ),
            }
        return {
            "tag": "偏多但報酬低於均值",
            "type": "mixed",
            "headline": f"多數時候會漲（{up_rate}%），但漲幅略低於全期平均",
            "detail": (
                f"樂觀時未來 {ref_h} 日上漲機率 {up_rate}%、平均報酬 {avg_ret:+.2f}%，"
                f"略低於全期基準 {base_avg:+.2f}%（代表部分漲幅已在轉樂觀前先反應）。"
            ),
        }

    if down_rate >= 55.0 and avg_ret < 0:
        return {
            "tag": "過熱拉回警訊",
            "type": "contrarian",
            "headline": f"未必續漲，樂觀後 {ref_h} 日反而容易拉回",
            "detail": (
                f"指標進入樂觀（> 55）後，未來 {ref_h} 日上漲機率僅 {up_rate}%、"
                f"平均報酬 {avg_ret:+.2f}%，追高風險高於順勢收益。"
            ),
        }

    return {
        "tag": "高檔震盪・勝負接近",
        "type": "mixed",
        "headline": f"樂觀後 {ref_h} 日漲跌接近，偏向高檔整理",
        "detail": (
            f"未來 {ref_h} 日上漲機率 {up_rate}%、平均報酬 {avg_ret:+.2f}%（全期基準 {base_avg:+.2f}%），"
            f"宜避免情緒過熱時盲目追高。"
        ),
    }


def _extract_regime_events(df: pd.DataFrame) -> dict:
    """
    萃取獨立（非連續重複計算）的情緒波段觸發事件：
      - extreme_fear: 跌破 25（冷卻 10 交易日，或回升至 >= 35 後重置）
      - fear_entry:   由 >= 45 跌破 45（冷卻 10 交易日）
      - opt_entry:    由 <= 55 突破 55（冷卻 10 交易日）
      - extreme_greed:突破 75（冷卻 10 交易日，或回落至 <= 65 後重置）
    """
    events: list[dict] = []
    dates = list(df.index)
    closes = df["close"].to_numpy()
    scores = df["overall"].to_numpy()

    last_idx = {"extreme_fear": -999, "fear_entry": -999, "opt_entry": -999, "extreme_greed": -999}
    armed = {"extreme_fear": True, "extreme_greed": True}

    for i, dt in enumerate(dates):
        sc = float(scores[i])
        prev_sc = float(scores[i - 1]) if i > 0 else sc

        if sc >= 35.0:
            armed["extreme_fear"] = True
        if sc <= 65.0:
            armed["extreme_greed"] = True

        triggered: list[tuple[str, str, str]] = []
        if sc < 25.0 and armed["extreme_fear"] and (i - last_idx["extreme_fear"] >= 10):
            triggered.append(("extreme_fear", "極度恐慌 (<25)", "fear"))
            last_idx["extreme_fear"] = i
            armed["extreme_fear"] = False
        elif i > 0 and prev_sc >= 45.0 and sc < 45.0 and (i - last_idx["fear_entry"] >= 10):
            triggered.append(("fear_entry", "轉入恐慌 (<45)", "fear"))
            last_idx["fear_entry"] = i

        if sc >= 75.0 and armed["extreme_greed"] and (i - last_idx["extreme_greed"] >= 10):
            triggered.append(("extreme_greed", "極度貪婪 (>=75)", "optimism"))
            last_idx["extreme_greed"] = i
            armed["extreme_greed"] = False
        elif i > 0 and prev_sc <= 55.0 and sc > 55.0 and (i - last_idx["opt_entry"] >= 10):
            triggered.append(("opt_entry", "轉入樂觀 (>55)", "optimism"))
            last_idx["opt_entry"] = i

        for ev_key, ev_label, direction in triggered:
            c0 = float(closes[i])
            f5 = _r(df["fwd_5"].iloc[i], 2)
            f10 = _r(df["fwd_10"].iloc[i], 2)
            f20 = _r(df["fwd_20"].iloc[i], 2)

            # 未來 20 個交易日內的最大漲幅與最大回撤
            fut_slice = closes[i + 1 : min(len(closes), i + 21)]
            if len(fut_slice) >= 3:
                max_gain_20 = _r((float(np.max(fut_slice)) / c0 - 1.0) * 100.0, 2)
                max_dd_20 = _r((float(np.min(fut_slice)) / c0 - 1.0) * 100.0, 2)
            else:
                max_gain_20 = None
                max_dd_20 = None

            hit_5 = None if f5 is None else ((f5 < 0) if direction == "fear" else (f5 > 0))
            hit_20 = None if f20 is None else ((f20 < 0) if direction == "fear" else (f20 > 0))

            events.append({
                "date": dt,
                "type": ev_key,
                "label": ev_label,
                "direction": direction,
                "score": _r(sc, 1),
                "close": _r(c0, 2),
                "fwd_5": f5,
                "fwd_10": f10,
                "fwd_20": f20,
                "max_gain_20": max_gain_20,
                "max_dd_20": max_dd_20,
                "momentum_hit_5": hit_5,
                "momentum_hit_20": hit_20,
            })

    # 依時間新到舊排序（方便檢視最近觸發）
    events_sorted = list(reversed(events))

    # 各事件類型統計摘要
    summary = {}
    for ev_key, ev_label, direction in [
        ("extreme_fear", "極度恐慌 (<25)", "fear"),
        ("fear_entry", "轉入恐慌 (<45)", "fear"),
        ("opt_entry", "轉入樂觀 (>55)", "optimism"),
        ("extreme_greed", "極度貪婪 (>=75)", "optimism"),
    ]:
        sub = [e for e in events if e["type"] == ev_key]
        v5 = [e["fwd_5"] for e in sub if e["fwd_5"] is not None]
        v20 = [e["fwd_20"] for e in sub if e["fwd_20"] is not None]
        h5 = [e["momentum_hit_5"] for e in sub if e["momentum_hit_5"] is not None]
        h20 = [e["momentum_hit_20"] for e in sub if e["momentum_hit_20"] is not None]
        summary[ev_key] = {
            "label": ev_label,
            "direction": direction,
            "count": len(sub),
            "avg_5": _r(np.mean(v5), 2) if v5 else None,
            "avg_20": _r(np.mean(v20), 2) if v20 else None,
            "hit_rate_5": _r(sum(h5) / len(h5) * 100.0, 1) if h5 else None,
            "hit_rate_20": _r(sum(h20) / len(h20) * 100.0, 1) if h20 else None,
        }

    return {"list": events_sorted, "summary": summary}


def _simulate_strategies(df: pd.DataFrame) -> list[dict]:
    """
    比較三種透明的 T+1 每日再平衡策略（以收盤 T 分數決定 T -> T+1 曝險，零未來資料洩漏、未計手續費）：
      1. 買進持有 (基準)：全程 100% 持股
      2. 順勢避險配置：樂觀(>55) 100% / 中性(45~55) 50% / 恐慌(<45) 0%
      3. 反向抄底配置：恐慌(<45) 100% / 中性~樂觀(45~75) 50% / 極度貪婪(>=75) 0%
    """
    daily_ret = df["close"].pct_change().fillna(0.0)
    prev_score = df["overall"].shift(1)

    w_bh = pd.Series(1.0, index=df.index)
    w_mom = pd.Series(0.5, index=df.index)
    w_mom = w_mom.mask(prev_score > 55.0, 1.0).mask(prev_score < 45.0, 0.0)
    w_mom.iloc[0] = 0.0

    w_con = pd.Series(0.5, index=df.index)
    w_con = w_con.mask(prev_score < 45.0, 1.0).mask(prev_score >= 75.0, 0.0)
    w_con.iloc[0] = 0.0

    results = []
    for key, name, desc, weights in [
        ("buy_hold", "買進持有（大盤基準）", "全程 100% 持有指數", w_bh),
        ("momentum", "順勢避險配置", "樂觀(>55) 100%｜中性 50%｜恐慌(<45) 空手 0%", w_mom),
        ("contrarian", "反向抄底配置", "恐慌(<45) 100%｜中性~樂觀 50%｜極度貪婪(>=75) 0%", w_con),
    ]:
        strat_ret = daily_ret * weights
        equity = (1.0 + strat_ret).cumprod()
        total_ret = (float(equity.iloc[-1]) - 1.0) * 100.0
        running_max = equity.cummax()
        dd = (equity / running_max - 1.0) * 100.0
        max_dd = float(dd.min())
        avg_expo = float(weights.iloc[1:].mean() * 100.0) if len(weights) > 1 else 100.0
        ret_dd = (total_ret / abs(max_dd)) if abs(max_dd) > 0.01 else None

        results.append({
            "key": key,
            "name": name,
            "desc": desc,
            "total_return_pct": _r(total_ret, 2),
            "max_drawdown_pct": _r(max_dd, 2),
            "return_over_mdd": _r(ret_dd, 2),
            "avg_exposure_pct": _r(avg_expo, 1),
        })

    return results


def _evaluate_benchmark(
    target_symbol: str,
    target_name: str,
    target_df: pd.DataFrame,
    is_tw_market: bool,
    tech_by_sym: dict[str, pd.Series],
    vix_score_series: pd.Series,
    cnn_series: pd.Series,
    hy_score_series: pd.Series,
    chips_score_series: pd.Series,
) -> Optional[dict]:
    """對指定基準指數執行近一年完整情緒準確度回測。"""
    if target_df is None or target_df.empty or len(target_df) < 60:
        return None

    td = target_df.copy()
    if "Date" in td.columns:
        td = td.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").set_index("Date")
    close = pd.to_numeric(td["Close"], errors="coerce").dropna()
    if len(close) < 60:
        return None

    all_dates = list(close.index)
    # 美股收盤在台北時間隔日清晨，因此評估台股時將所有美股／全球資料平移 +1 日曆日以保證 100% 無未來洩漏
    us_shift = 1 if is_tw_market else 0

    # 對齊各子指標
    aligned_vix = _align_series_to_dates(vix_score_series, all_dates, shift_calendar_days=us_shift)
    aligned_cnn = _align_series_to_dates(cnn_series, all_dates, shift_calendar_days=us_shift)
    aligned_hy = _align_series_to_dates(hy_score_series, all_dates, shift_calendar_days=us_shift)
    aligned_chips = _align_series_to_dates(chips_score_series, all_dates, shift_calendar_days=0)

    aligned_tech_map = {}
    for meta in MONITORED_INDICES:
        sym = meta["symbol"]
        if sym in tech_by_sym and not tech_by_sym[sym].empty:
            shift = us_shift if meta["region"] == "US" else 0
            aligned_tech_map[sym] = (
                _align_series_to_dates(tech_by_sym[sym], all_dates, shift_calendar_days=shift),
                meta["weight"],
            )

    # 計算每日三個子維度與綜合分數
    global_vals = []
    trend_vals = []
    chips_vals = []
    overall_vals = []

    for dt in all_dates:
        # 1) 全球風險情緒 (30%)
        g_parts = []
        v_cnn = aligned_cnn.loc[dt]
        v_vix = aligned_vix.loc[dt]
        v_hy = aligned_hy.loc[dt]
        if pd.notna(v_cnn):
            g_parts.append((float(v_cnn), 0.45))
        if pd.notna(v_vix):
            g_parts.append((float(v_vix), 0.40))
        if pd.notna(v_hy):
            g_parts.append((float(v_hy), 0.15))
        g_sc = (sum(s * w for s, w in g_parts) / sum(w for _, w in g_parts)) if g_parts else np.nan

        # 2) 大盤均線趨勢 (40%)
        t_parts = []
        for sym, (ser, wt) in aligned_tech_map.items():
            v = ser.loc[dt]
            if pd.notna(v):
                t_parts.append((float(v), wt))
        t_sc = (sum(s * w for s, w in t_parts) / sum(w for _, w in t_parts)) if t_parts else np.nan

        # 3) 台股籌碼情緒 (30%)
        c_v = aligned_chips.loc[dt]
        c_sc = float(c_v) if pd.notna(c_v) else np.nan

        # 綜合情緒（動態歸一化權重，與 market_sentiment.py 完全一致）
        comp = []
        if not np.isnan(g_sc):
            comp.append((g_sc, 0.30))
        if not np.isnan(t_sc):
            comp.append((t_sc, 0.40))
        if not np.isnan(c_sc):
            comp.append((c_sc, 0.30))
        ov_sc = (sum(s * w for s, w in comp) / sum(w for _, w in comp)) if comp else np.nan

        global_vals.append(g_sc)
        trend_vals.append(t_sc)
        chips_vals.append(c_sc)
        overall_vals.append(ov_sc)

    full_df = pd.DataFrame(
        {
            "close": close.values,
            "global": global_vals,
            "trend": trend_vals,
            "chips": chips_vals,
            "overall": overall_vals,
        },
        index=all_dates,
    )

    # 計算未來與過去報酬率（百分比）
    for h in HORIZONS:
        full_df[f"fwd_{h}"] = full_df["close"].pct_change(h).shift(-h) * 100.0
    full_df["past_20"] = full_df["close"].pct_change(20) * 100.0

    # 取近 1 年（最新日期往前 365 日曆日）
    latest_dt = datetime.strptime(all_dates[-1], "%Y-%m-%d")
    cutoff_str = (latest_dt - timedelta(days=365)).strftime("%Y-%m-%d")
    eval_df = full_df[full_df.index >= cutoff_str].dropna(subset=["overall"]).copy()
    if len(eval_df) < 30:
        return None

    total_days = len(eval_df)

    # 全期基準報酬
    baseline_horizons = {str(h): _stats_for_returns(eval_df[f"fwd_{h}"]) for h in HORIZONS}
    baseline = {"days": total_days, "pct_days": 100.0, "horizons": baseline_horizons}

    # 恐慌 (<45) / 極度恐慌 (<25) / 樂觀 (>55) / 極度貪婪 (>=75)
    fear_df = eval_df[eval_df["overall"] < 45.0]
    ext_fear_df = eval_df[eval_df["overall"] < 25.0]
    opt_df = eval_df[eval_df["overall"] > 55.0]
    ext_greed_df = eval_df[eval_df["overall"] >= 75.0]

    def _group_pkg(sub_df: pd.DataFrame) -> dict:
        return {
            "days": int(len(sub_df)),
            "pct_days": _r(len(sub_df) / total_days * 100.0, 1),
            "horizons": {str(h): _stats_for_returns(sub_df[f"fwd_{h}"]) for h in HORIZONS},
        }

    fear_pkg = _group_pkg(fear_df)
    ext_fear_pkg = _group_pkg(ext_fear_df)
    opt_pkg = _group_pkg(opt_df)
    ext_greed_pkg = _group_pkg(ext_greed_df)

    fear_verdict = _build_fear_verdict(fear_pkg, baseline)
    opt_verdict = _build_optimism_verdict(opt_pkg, baseline)

    # 整體方向準確率（順勢：恐慌看跌 + 樂觀看漲，排除中性 45~55）與相關係數
    directional = {}
    for h in HORIZONS:
        col = f"fwd_{h}"
        f_valid = fear_df[col].dropna()
        o_valid = opt_df[col].dropna()
        denom = len(f_valid) + len(o_valid)
        if denom > 0:
            mom_hits = int((f_valid < 0).sum() + (o_valid > 0).sum())
            con_hits = int((f_valid > 0).sum() + (o_valid < 0).sum())
            mom_acc = _r(mom_hits / denom * 100.0, 1)
            con_acc = _r(con_hits / denom * 100.0, 1)
        else:
            mom_acc = None
            con_acc = None

        spread = (
            _r(float(o_valid.mean() - f_valid.mean()), 2)
            if len(f_valid) > 0 and len(o_valid) > 0
            else None
        )
        valid_pair = eval_df[["overall", col]].dropna()
        if len(valid_pair) >= 10:
            corr_p = _r(valid_pair["overall"].corr(valid_pair[col], method="pearson"), 3)
            corr_s = _r(valid_pair["overall"].corr(valid_pair[col], method="spearman"), 3)
        else:
            corr_p = None
            corr_s = None

        directional[str(h)] = {
            "n_signals": int(denom),
            "momentum_accuracy": mom_acc,
            "contrarian_accuracy": con_acc,
            "spread_opt_minus_fear": spread,
            "corr_pearson": corr_p,
            "corr_spearman": corr_s,
        }

    # 同步指標診斷：情緒分數與「過去 20 日報酬」相關係數
    past_pair = eval_df[["overall", "past_20"]].dropna()
    corr_past_20 = _r(past_pair["overall"].corr(past_pair["past_20"], method="spearman"), 3) if len(past_pair) >= 10 else None

    # 綜合屬性判定（以 20 日方向準確率與價差為主）
    d20 = directional["20"]
    d5 = directional["5"]
    if d20["momentum_accuracy"] is not None:
        if d20["momentum_accuracy"] >= 55.0 and (d20["spread_opt_minus_fear"] or 0) > 0:
            overall_nature = {
                "tag": "順勢趨勢型指標",
                "type": "momentum",
                "summary": f"20 日順勢方向準確率 {d20['momentum_accuracy']}%（樂觀組比恐慌組多賺 {d20['spread_opt_minus_fear']:+.2f}%），較適合順勢操作。",
            }
        elif d20["contrarian_accuracy"] is not None and d20["contrarian_accuracy"] >= 55.0 and (d20["spread_opt_minus_fear"] or 0) < 0:
            overall_nature = {
                "tag": "反向均值回歸型指標",
                "type": "contrarian",
                "summary": f"20 日反向操作準確率 {d20['contrarian_accuracy']}%（恐慌組反而跑贏樂觀組 {abs(d20['spread_opt_minus_fear']):.2f}%），極端低分較具抄底價值。",
            }
        else:
            overall_nature = {
                "tag": "同步反映型／混合訊號",
                "type": "mixed",
                "summary": (
                    f"與過去 20 日漲跌高度同步（相關係數 {corr_past_20 if corr_past_20 is not None else '—'}），"
                    f"未來 20 日順勢準確率 {d20['momentum_accuracy']}%、反向準確率 {d20['contrarian_accuracy']}%，宜搭配波段極端值判讀。"
                ),
            }
    else:
        overall_nature = {"tag": "樣本不足", "type": "insufficient", "summary": "有效多空訊號天數不足。"}

    # 五級情緒區間回測表
    zones_stats = []
    for z in ZONES:
        if z["hi_inclusive"]:
            sub = eval_df[(eval_df["overall"] >= z["lo"]) & (eval_df["overall"] <= z["hi"])]
        else:
            sub = eval_df[(eval_df["overall"] >= z["lo"]) & (eval_df["overall"] < z["hi"])]
        h_map = {str(h): _stats_for_returns(sub[f"fwd_{h}"]) for h in HORIZONS}

        # 單一區間簡評
        s20 = h_map["20"]
        if len(sub) == 0:
            note = "近一年未出現"
        elif s20["n"] < 3:
            note = f"樣本偏少 ({len(sub)} 天)"
        else:
            avg20 = s20["avg"] or 0.0
            up20 = s20["up_rate"] or 0.0
            if z["key"] in ("extreme_fear", "fear"):
                if avg20 < 0 and (s20["down_rate"] or 0) >= 55:
                    note = "順勢續跌"
                elif avg20 > 0 and up20 >= 55:
                    note = "反向反彈"
                else:
                    note = "震盪分歧"
            elif z["key"] in ("optimism", "extreme_greed"):
                if avg20 > 0 and up20 >= 55:
                    note = "順勢走揚"
                elif avg20 < 0 and (s20["down_rate"] or 0) >= 55:
                    note = "過熱拉回"
                else:
                    note = "高檔整理"
            else:
                note = "中性基準"

        zones_stats.append({
            "key": z["key"],
            "label": z["label"],
            "emoji": z["emoji"],
            "range": z["range"],
            "color": z["color"],
            "days": int(len(sub)),
            "pct_days": _r(len(sub) / total_days * 100.0, 1),
            "horizons": h_map,
            "note": note,
        })

    # 三大子維度拆解準確度
    sub_attribution = []
    for col, label, weight_txt in [
        ("overall", "🧭 綜合情緒總分", "100%"),
        ("global", "🌍 全球風險情緒", "30%"),
        ("trend", "📈 大盤均線趨勢", "40%"),
        ("chips", "🏦 台股籌碼情緒", "30%"),
    ]:
        valid = eval_df.dropna(subset=[col])
        if len(valid) < 20:
            continue
        f_sub = valid[valid[col] < 45.0]
        o_sub = valid[valid[col] > 55.0]
        f5 = _stats_for_returns(f_sub["fwd_5"])
        f20 = _stats_for_returns(f_sub["fwd_20"])
        o5 = _stats_for_returns(o_sub["fwd_5"])
        o20 = _stats_for_returns(o_sub["fwd_20"])

        # 方向準確率 (+5d / +20d)
        def _dim_acc(h_col: str) -> Optional[float]:
            fv = f_sub[h_col].dropna()
            ov = o_sub[h_col].dropna()
            d = len(fv) + len(ov)
            if d == 0:
                return None
            return _r(((fv < 0).sum() + (ov > 0).sum()) / d * 100.0, 1)

        pair20 = valid[[col, "fwd_20"]].dropna()
        sp20 = _r(pair20[col].corr(pair20["fwd_20"], method="spearman"), 3) if len(pair20) >= 10 else None
        sub_attribution.append({
            "key": col,
            "label": label,
            "weight": weight_txt,
            "fear_days": int(len(f_sub)),
            "opt_days": int(len(o_sub)),
            "fear_avg_5": f5["avg"],
            "fear_down_5": f5["down_rate"],
            "fear_avg_20": f20["avg"],
            "fear_down_20": f20["down_rate"],
            "opt_avg_5": o5["avg"],
            "opt_up_5": o5["up_rate"],
            "opt_avg_20": o20["avg"],
            "opt_up_20": o20["up_rate"],
            "mom_acc_5": _dim_acc("fwd_5"),
            "mom_acc_20": _dim_acc("fwd_20"),
            "spearman_20": sp20,
        })

    # 獨立波段觸發事件
    events_data = _extract_regime_events(eval_df)

    # 策略模擬
    strategies = _simulate_strategies(eval_df)

    # 每日序列（供前端互動式雙圖表渲染）
    daily_series = []
    for dt, row in eval_df.iterrows():
        sc = _r(row["overall"], 1)
        daily_series.append({
            "date": dt,
            "close": _r(row["close"], 2),
            "score": sc,
            "level": _level_name(sc) if sc is not None else "—",
            "global": _r(row["global"], 1),
            "trend": _r(row["trend"], 1),
            "chips": _r(row["chips"], 1),
            "fwd_5": _r(row["fwd_5"], 2),
            "fwd_10": _r(row["fwd_10"], 2),
            "fwd_20": _r(row["fwd_20"], 2),
        })

    period_return = _r((float(eval_df["close"].iloc[-1]) / float(eval_df["close"].iloc[0]) - 1.0) * 100.0, 2)

    return {
        "symbol": target_symbol,
        "name": target_name,
        "is_tw_market": is_tw_market,
        "start_date": str(eval_df.index[0]),
        "end_date": str(eval_df.index[-1]),
        "trading_days": total_days,
        "period_return_pct": period_return,
        "score_summary": {
            "min": _r(eval_df["overall"].min(), 1),
            "max": _r(eval_df["overall"].max(), 1),
            "median": _r(eval_df["overall"].median(), 1),
            "mean": _r(eval_df["overall"].mean(), 1),
            "latest": _r(eval_df["overall"].iloc[-1], 1),
        },
        "baseline": baseline,
        "fear": fear_pkg,
        "extreme_fear": ext_fear_pkg,
        "optimism": opt_pkg,
        "extreme_greed": ext_greed_pkg,
        "verdicts": {
            "fear": fear_verdict,
            "optimism": opt_verdict,
            "overall": overall_nature,
        },
        "directional": directional,
        "corr_past_20": corr_past_20,
        "zones": zones_stats,
        "sub_attribution": sub_attribution,
        "events": events_data,
        "strategies": strategies,
        "daily_series": daily_series,
    }


# ============================================================
# 3.5 雷達歷史實測引擎（融資斷頭雷達 2年回測 ＋ 線圖破底／破底翻 2年回測）
# ============================================================
def evaluate_margin_radar_backtest(
    df_margin: Optional[pd.DataFrame],
    df_twii: Optional[pd.DataFrame],
) -> Optional[dict]:
    """對『⚡ 台股融資斷頭雷達』執行近 2 年嚴格因果歷史實測。"""
    if (
        df_margin is None or df_margin.empty
        or df_twii is None or df_twii.empty
        or not {"date", "name", "TodayBalance"}.issubset(df_margin.columns)
    ):
        return None

    dm = df_margin[df_margin["name"] == "MarginPurchaseMoney"].copy()
    if dm.empty or len(dm) < 40:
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
    if len(j) < 45:
        return None

    # 滾動成本加權自算每日估計大盤融資維持率（初始 166.67%）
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
    j["tw_chg1_pct"] = j["Close"].pct_change(1) * 100.0
    j["tw_chg3_pct"] = j["Close"].pct_change(3) * 100.0
    if "Return" in j.columns:
        j["ret_ma20"] = j["Return"].rolling(20, min_periods=10).mean()
        j["cash_repay_ratio"] = j["Return"] / j["ret_ma20"].replace(0, np.nan)
    else:
        j["cash_repay_ratio"] = np.nan

    for h in HORIZONS:
        j[f"fwd_{h}"] = j["Close"].pct_change(h).shift(-h) * 100.0

    # 跳過前 15 個交易日作為成本加權暖身期
    ev = j.iloc[15:].copy()
    total_days = len(ev)
    if total_days < 30:
        return None

    def _pkg(sub: pd.DataFrame) -> dict:
        return {
            "days": int(len(sub)),
            "pct_days": _r(len(sub) / total_days * 100.0, 1),
            "horizons": {str(h): _stats_for_returns(sub[f"fwd_{h}"]) for h in HORIZONS},
        }

    baseline = _pkg(ev)
    lt140 = _pkg(ev[ev["est_maint"] < 140.0])
    lt145 = _pkg(ev[ev["est_maint"] < 145.0])
    mid_warn = _pkg(ev[(ev["est_maint"] >= 145.0) & (ev["est_maint"] < 155.0)])

    # 5 級不重疊維持率區間表
    bucket_defs = [
        ("lt140", "🔴 全面大斷頭", "< 140%", "#ef4444", ev["est_maint"] < 140.0),
        ("140_145", "🟠 斷頭清洗帶", "140% ~ 145%", "#f97316", (ev["est_maint"] >= 140.0) & (ev["est_maint"] < 145.0)),
        ("145_150", "🟡 追繳深警戒", "145% ~ 150%", "#eab308", (ev["est_maint"] >= 145.0) & (ev["est_maint"] < 150.0)),
        ("150_155", "🟡 初跌警戒區", "150% ~ 155%", "#ca8a04", (ev["est_maint"] >= 150.0) & (ev["est_maint"] < 155.0)),
        ("ge155", "🟢 槓桿安全區", ">= 155%", "#22c55e", ev["est_maint"] >= 155.0),
    ]
    buckets = []
    for key, label, rng, color, mask in bucket_defs:
        sub = ev[mask]
        pk = _pkg(sub)
        buckets.append({"key": key, "label": label, "range": rng, "color": color, **pk})

    # 萃取獨立波段斷頭／減肥事件（冷卻期 8 交易日；且同波段若從初跌升級為大斷頭仍記錄大斷頭）
    events: list[dict] = []
    last_idx = {"extreme_flush": -99, "flush_active": -99, "early_flush": -99}
    dates = list(ev.index)
    for i, dt in enumerate(dates):
        r = ev.loc[dt]
        mv = float(r["est_maint"])
        c1p = float(r["m_chg1_pct"]) if pd.notna(r["m_chg1_pct"]) else 0.0
        c3p = float(r["m_chg3_pct"]) if pd.notna(r["m_chg3_pct"]) else 0.0
        tw3 = float(r["tw_chg3_pct"]) if pd.notna(r["tw_chg3_pct"]) else 0.0
        fr3 = _r(abs(c3p) / abs(tw3), 2) if (tw3 <= -0.5 and c3p < 0) else None

        ev_type = ev_label = ev_group = None
        if (mv < 140.0 or (mv < 145.0 and (c1p <= -7.0 or c3p <= -12.0))) and (i - last_idx["extreme_flush"] >= 8):
            ev_type, ev_label, ev_group = "extreme_flush", "🔴 全面大斷頭", "flush"
            last_idx["extreme_flush"] = i
            last_idx["flush_active"] = i
        elif (mv < 145.0 or (mv < 150.0 and (c1p <= -4.0 or c3p <= -8.0))) and (i - last_idx["flush_active"] >= 8):
            ev_type, ev_label, ev_group = "flush_active", "🟠 斷頭清洗", "flush"
            last_idx["flush_active"] = i
        elif mv >= 145.0 and (c1p <= -2.5 or c3p <= -5.0) and (i - last_idx["early_flush"] >= 10) and (i - last_idx["flush_active"] >= 5):
            ev_type, ev_label, ev_group = "early_flush", "🟡 初跌融資大減", "early"
            last_idx["early_flush"] = i

        if ev_type:
            f5 = _r(r["fwd_5"], 2)
            f10 = _r(r["fwd_10"], 2)
            f20 = _r(r["fwd_20"], 2)
            f60 = _r(r["fwd_60"], 2)
            events.append({
                "date": dt,
                "type": ev_type,
                "group": ev_group,
                "label": ev_label,
                "close": _r(r["Close"], 1),
                "est_maint": _r(mv, 1),
                "chg_1d_b": _r(r["m_chg1_b"], 1),
                "chg_1d_pct": _r(c1p, 2),
                "chg_3d_pct": _r(c3p, 2),
                "flush_ratio_3d": fr3,
                "cash_repay_ratio": _r(r["cash_repay_ratio"], 2),
                "fwd_5": f5,
                "fwd_10": f10,
                "fwd_20": f20,
                "fwd_60": f60,
                "rebound_20": None if f20 is None else (f20 > 0),
                "rebound_5": None if f5 is None else (f5 > 0),
            })

    events_sorted = list(reversed(events))

    # 每日序列（供前端雙圖聯動走勢圖）
    daily_series = []
    for dt, r in ev.iterrows():
        daily_series.append({
            "date": dt,
            "close": _r(r["Close"], 2),
            "est_maint": _r(r["est_maint"], 1),
            "balance_b": _r(r["TodayBalance"], 1),
            "chg_3d_pct": _r(r["m_chg3_pct"], 2),
            "fwd_5": _r(r["fwd_5"], 2),
            "fwd_20": _r(r["fwd_20"], 2),
            "fwd_60": _r(r["fwd_60"], 2),
        })

    return {
        "start_date": str(ev.index[0]),
        "end_date": str(ev.index[-1]),
        "trading_days": total_days,
        "latest_est_maint": _r(ev["est_maint"].iloc[-1], 1),
        "min_est_maint": _r(ev["est_maint"].min(), 1),
        "baseline": baseline,
        "summary_cards": {
            "lt140": lt140,
            "lt145": lt145,
            "warn_145_155": mid_warn,
        },
        "buckets": buckets,
        "events": events_sorted,
        "daily_series": daily_series,
    }


def evaluate_structure_radar_backtest(indices_dfs: dict[str, pd.DataFrame]) -> dict:
    """回測過去 ~2 年五大指數出現『🔻 確認破底』與『⚡ 破底翻（假破底）』後的 5/10/20 日實際表現。"""
    out_by_sym: dict[str, dict] = {}
    for meta in MONITORED_INDICES:
        sym = meta["symbol"]
        df = indices_dfs.get(sym)
        if df is None or df.empty or len(df) < 60:
            continue
        d = df.copy()
        if "Date" in d.columns:
            d = d.drop_duplicates("Date", keep="last").sort_values("Date").reset_index(drop=True)
        for col in ("Close", "Low"):
            d[col] = pd.to_numeric(d[col], errors="coerce")
        d = d.dropna(subset=["Close", "Low"]).reset_index(drop=True)
        if len(d) < 60:
            continue

        for h in (5, 10, 20):
            d[f"fwd_{h}"] = d["Close"].pct_change(h).shift(-h) * 100.0

        lows = d["Low"].to_numpy(dtype=float)
        closes = d["Close"].to_numpy(dtype=float)
        dates = [str(x) for x in d["Date"].tolist()]

        bd_rows = []
        sp_rows = []
        ev_list = []
        last_bd_i = -99
        last_sp_i = -99

        for i in range(25, len(d)):
            prev_20_low = float(np.min(lows[i - 20 : i]))
            prev_c = float(closes[i - 1])
            c_i = float(closes[i])
            l_i = float(lows[i])

            if prev_c >= prev_20_low and c_i < prev_20_low * 0.995 and (i - last_bd_i >= 8):
                row_ev = {
                    "date": dates[i],
                    "type": "breakdown",
                    "label": "🔻 確認破底",
                    "close": _r(c_i, 2),
                    "ref_low": _r(prev_20_low, 2),
                    "fwd_5": _r(d["fwd_5"].iloc[i], 2),
                    "fwd_10": _r(d["fwd_10"].iloc[i], 2),
                    "fwd_20": _r(d["fwd_20"].iloc[i], 2),
                }
                bd_rows.append(row_ev)
                ev_list.append(row_ev)
                last_bd_i = i
            elif (
                (l_i < prev_20_low * 0.997 and c_i >= prev_20_low * 1.001)
                or (prev_c < prev_20_low and c_i >= prev_20_low * 1.002 and i - last_bd_i <= 5)
            ) and (i - last_sp_i >= 8):
                row_ev = {
                    "date": dates[i],
                    "type": "spring",
                    "label": "⚡ 破底翻",
                    "close": _r(c_i, 2),
                    "ref_low": _r(prev_20_low, 2),
                    "fwd_5": _r(d["fwd_5"].iloc[i], 2),
                    "fwd_10": _r(d["fwd_10"].iloc[i], 2),
                    "fwd_20": _r(d["fwd_20"].iloc[i], 2),
                }
                sp_rows.append(row_ev)
                ev_list.append(row_ev)
                last_sp_i = i

        def _agg(rows: list[dict]) -> dict:
            if not rows:
                return {"count": 0, "horizons": {str(h): _stats_for_returns(pd.Series(dtype=float)) for h in (5, 10, 20)}}
            rdf = pd.DataFrame(rows)
            return {
                "count": len(rows),
                "horizons": {str(h): _stats_for_returns(rdf[f"fwd_{h}"]) for h in (5, 10, 20)},
            }

        out_by_sym[sym] = {
            "symbol": sym,
            "name": meta["name"],
            "start_date": dates[25],
            "end_date": dates[-1],
            "breakdown": _agg(bd_rows),
            "spring": _agg(sp_rows),
            "events": list(reversed(ev_list))[:25],
        }

    return out_by_sym


# ============================================================
# 4. 主進入點：可接受已抓取資料，亦可獨立抓取
# ============================================================
def run_sentiment_backtest(
    save_json: bool = True,
    indices_dfs: Optional[dict[str, pd.DataFrame]] = None,
    vix_df: Optional[pd.DataFrame] = None,
    cnn_series: Optional[pd.Series] = None,
    hy_series: Optional[pd.Series] = None,
    chips_raw: Optional[tuple[Optional[pd.DataFrame], Optional[pd.DataFrame], Optional[pd.DataFrame]]] = None,
) -> Optional[dict]:
    """執行近一年情緒指標準確度回測＋近兩年融資斷頭與破底翻雷達回測。"""
    now = datetime.now(TW_TZ)
    sd_540 = (now - timedelta(days=540)).strftime("%Y-%m-%d")
    sd_730 = (now - timedelta(days=730)).strftime("%Y-%m-%d")

    indices_dfs = dict(indices_dfs) if indices_dfs else {}

    # 僅補抓尚未提供的來源，避免重複網路請求
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futs: dict[str, concurrent.futures.Future] = {}

        for meta in MONITORED_INDICES:
            sym = meta["symbol"]
            if sym not in indices_dfs or indices_dfs[sym] is None or indices_dfs[sym].empty:
                if sym == "^TWOII" and meta.get("finmind_id"):
                    futs[f"idx:{sym}"] = ex.submit(_fetch_finmind_index, meta["finmind_id"], 730)
                else:
                    futs[f"idx:{sym}"] = ex.submit(_fetch_yahoo_df, sym, "2y")

        if vix_df is None or vix_df.empty:
            futs["vix"] = ex.submit(_fetch_yahoo_df, "^VIX", "2y")
        if cnn_series is None:
            futs["cnn"] = ex.submit(fetch_cnn_history)
        if hy_series is None:
            futs["hy"] = ex.submit(fetch_fred_history, "BAMLH0A0HYM2", 540)

        if chips_raw is None:
            futs["inst"] = ex.submit(_finmind_get, "TaiwanStockTotalInstitutionalInvestors", sd_540)
            futs["fut"] = ex.submit(_finmind_get, "TaiwanFuturesInstitutionalInvestors", sd_540, "TX")
            futs["margin"] = ex.submit(_finmind_get, "TaiwanStockTotalMarginPurchaseShortSale", sd_730)

        df_inst = chips_raw[0] if chips_raw else None
        df_fut = chips_raw[1] if chips_raw else None
        df_margin = chips_raw[2] if chips_raw else None

        for key, fut in futs.items():
            try:
                val = fut.result()
            except Exception as e:
                print(f"⚠️ [Backtest] 取得 {key} 失敗: {e}")
                continue
            if key.startswith("idx:"):
                sym = key.split(":", 1)[1]
                indices_dfs[sym] = val
            elif key == "vix":
                vix_df = val
            elif key == "cnn":
                cnn_series = val
            elif key == "hy":
                hy_series = val
            elif key == "inst":
                df_inst = val
            elif key == "fut":
                df_fut = val
            elif key == "margin":
                df_margin = val

    # 1. 各大盤技術趨勢日序列
    tech_by_sym: dict[str, pd.Series] = {}
    for meta in MONITORED_INDICES:
        sym = meta["symbol"]
        df_i = indices_dfs.get(sym)
        if df_i is not None and not df_i.empty:
            tech_by_sym[sym] = compute_index_tech_score_series(df_i)

    # 2. VIX 情緒日序列（與 market_sentiment.py 公式完全一致）
    vix_score_series = pd.Series(dtype=float)
    if vix_df is not None and not vix_df.empty:
        vd = vix_df.drop_duplicates(subset=["Date"], keep="last").sort_values("Date").set_index("Date")
        vc = pd.to_numeric(vd["Close"], errors="coerce").dropna()
        vix_score_series = vc.apply(lambda x: _clamp(100.0 - (float(x) - 10.0) * 4.5, 0.0, 100.0))

    # 3. CNN 與 FRED 高收益債利差日序列
    cnn_s = cnn_series if isinstance(cnn_series, pd.Series) else pd.Series(dtype=float)
    hy_score_series = pd.Series(dtype=float)
    if isinstance(hy_series, pd.Series) and not hy_series.empty:
        hy_score_series = hy_series.apply(lambda x: _clamp(100.0 - (float(x) - 2.0) * 20.0, 0.0, 100.0))

    # 4. 台股籌碼情緒日序列
    chips_score_series = compute_tw_chips_score_series(df_inst, df_fut, df_margin)

    # 5. 分別評估台股加權 (^TWII) 與 S&P 500 (^GSPC)
    benchmarks: dict[str, dict] = {}
    tw_eval = _evaluate_benchmark(
        target_symbol="^TWII",
        target_name="台股加權指數",
        target_df=indices_dfs.get("^TWII"),
        is_tw_market=True,
        tech_by_sym=tech_by_sym,
        vix_score_series=vix_score_series,
        cnn_series=cnn_s,
        hy_score_series=hy_score_series,
        chips_score_series=chips_score_series,
    )
    if tw_eval:
        benchmarks["^TWII"] = tw_eval

    us_eval = _evaluate_benchmark(
        target_symbol="^GSPC",
        target_name="S&P 500 指數",
        target_df=indices_dfs.get("^GSPC"),
        is_tw_market=False,
        tech_by_sym=tech_by_sym,
        vix_score_series=vix_score_series,
        cnn_series=cnn_s,
        hy_score_series=hy_score_series,
        chips_score_series=chips_score_series,
    )
    if us_eval:
        benchmarks["^GSPC"] = us_eval

    if not benchmarks:
        print("⚠️ [Backtest] 無法產生任何基準指數回測資料")
        return None

    data_sources_used = {
        "indices": [m["name"] for m in MONITORED_INDICES if m["symbol"] in tech_by_sym and not tech_by_sym[m["symbol"]].empty],
        "vix_days": int(len(vix_score_series)),
        "cnn_days": int(len(cnn_s)),
        "hy_spread_days": int(len(hy_score_series)),
        "tw_chips_days": int(len(chips_score_series)),
    }

    # 6. 近 2 年雷達歷史回測（融資斷頭雷達 ＋ 五大指數破底／破底翻雷達）
    margin_radar_bt = evaluate_margin_radar_backtest(df_margin, indices_dfs.get("^TWII"))
    structure_radar_bt = evaluate_structure_radar_backtest(indices_dfs)

    result = {
        "updated_at": now.strftime("%Y-%m-%d %H:%M (UTC+8)"),
        "updated_iso": now.isoformat(),
        "default_benchmark": "^TWII" if "^TWII" in benchmarks else next(iter(benchmarks.keys())),
        "data_sources": data_sources_used,
        "benchmarks": benchmarks,
        "radar_backtest": {
            "margin_radar": margin_radar_bt,
            "structure_radar": structure_radar_bt,
        },
    }

    if save_json:
        try:
            BACKTEST_JSON_PATH.write_text(
                json.dumps(result, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            print(f"💾 已寫入近一年情緒準確度回測：{BACKTEST_JSON_PATH}")
        except Exception as e:
            print(f"⚠️ 寫入 {BACKTEST_JSON_PATH} 失敗: {e}")

    return result


if __name__ == "__main__":
    print("🚀 執行市場情緒指標近一年準確度回測...")
    res = run_sentiment_backtest(save_json=True)
    if res:
        tw = res["benchmarks"].get("^TWII")
        if tw:
            print(f"\n📈 {tw['name']}（{tw['start_date']} ~ {tw['end_date']}，共 {tw['trading_days']} 交易日，期間報酬 {tw['period_return_pct']:+.2f}%）")
            print(f"  😰 恐慌 (<45, {tw['fear']['days']}天)：{tw['verdicts']['fear']['tag']} — {tw['verdicts']['fear']['headline']}")
            print(f"  😊 樂觀 (>55, {tw['optimism']['days']}天)：{tw['verdicts']['optimism']['tag']} — {tw['verdicts']['optimism']['headline']}")
            print(f"  🎯 整體屬性：{tw['verdicts']['overall']['tag']} — {tw['verdicts']['overall']['summary']}")
            for z in tw["zones"]:
                h5 = z["horizons"]["5"]
                h20 = z["horizons"]["20"]
                print(
                    f"    {z['emoji']} {z['label']:<4} ({z['range']:<7}) {z['days']:3d}天 ({z['pct_days']:4.1f}%) | "
                    f"+5日: {str(h5['avg']) + '%' if h5['avg'] is not None else '—':>7} (跌{h5['down_rate']}%/漲{h5['up_rate']}%) | "
                    f"+20日: {str(h20['avg']) + '%' if h20['avg'] is not None else '—':>7} (跌{h20['down_rate']}%/漲{h20['up_rate']}%)"
                )
