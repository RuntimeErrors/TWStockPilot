"""
capital_flow.py
TWStockPilot 第一階段「💸 資金流向」追蹤模組

透過 Yahoo Finance（並對台股 ETF 支援 FinMind 備援）抓取近 3 個月日行情與成交量，
從三個維度量化「現金正往哪邊跑」：
  1. 全球大類資產與美股產業 ETF（股／債／科技／防禦／黃金／美元／加密／台股外資）
  2. 台股核心 ETF 輪動（權值 0050／科技 0052／金融 0055／高息 0056・00878／低波 00713／美債 00679B・00687B／正2 00631L）
  3. 7 組「資金拉鋸比率（Tug-of-War）」＋ 5日／20日量價吸金判定 ＋ 60日正規化走勢對照

輸出：reports/capital_flow.json（供 generate_portal.py 渲染「💸 資金流向」分頁）
"""

import concurrent.futures
import json
import os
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
FLOW_JSON_PATH = REPORT_DIR / "capital_flow.json"

FINMIND_TOKEN = os.getenv("FINMIND_TOKEN", "").strip()
YAHOO_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/124.0.0.0 Safari/537.36"
    ),
    "Accept": "application/json,text/plain,*/*",
}

# ============================================================
# 1. 追蹤標的清單（第一階段：全球大類資產 + 台股核心 ETF）
# ============================================================
GLOBAL_ASSETS = [
    {"id": "SPY", "symbols": ["SPY"], "name": "S&P 500", "category": "美股大盤", "group": "global", "role": "risk", "has_vol": True},
    {"id": "QQQ", "symbols": ["QQQ"], "name": "那斯達克 100", "category": "科技成長", "group": "global", "role": "attack", "has_vol": True},
    {"id": "SMH", "symbols": ["SMH"], "name": "半導體 ETF", "category": "AI／半導體", "group": "global", "role": "attack", "has_vol": True},
    {"id": "XLF", "symbols": ["XLF"], "name": "美國金融", "category": "景氣循環", "group": "global", "role": "cyclical", "has_vol": True},
    {"id": "XLE", "symbols": ["XLE"], "name": "美國能源", "category": "原物料能源", "group": "global", "role": "cyclical", "has_vol": True},
    {"id": "XLP", "symbols": ["XLP"], "name": "必需消費", "category": "防禦類股", "group": "global", "role": "defense", "has_vol": True},
    {"id": "XLU", "symbols": ["XLU"], "name": "公用事業", "category": "防禦類股", "group": "global", "role": "defense", "has_vol": True},
    {"id": "HYG", "symbols": ["HYG"], "name": "高收益債", "category": "信用風險", "group": "global", "role": "risk", "has_vol": True},
    {"id": "IEF", "symbols": ["IEF"], "name": "中期美債 (7-10Y)", "category": "避險公債", "group": "global", "role": "safe", "has_vol": True},
    {"id": "TLT", "symbols": ["TLT"], "name": "長天期美債 (20Y+)", "category": "避險公債", "group": "global", "role": "safe", "has_vol": True},
    {"id": "SHY", "symbols": ["SHY"], "name": "短天期美債 (類現金)", "category": "類現金", "group": "global", "role": "cash", "has_vol": True},
    {"id": "GLD", "symbols": ["GLD"], "name": "黃金 ETF", "category": "實體避險", "group": "global", "role": "hedge", "has_vol": True},
    {"id": "BTC", "symbols": ["BTC-USD"], "name": "比特幣", "category": "加密風險", "group": "global", "role": "attack", "has_vol": True},
    {"id": "EWT", "symbols": ["EWT"], "name": "MSCI 台灣 ETF", "category": "外資台股", "group": "global", "role": "attack", "has_vol": True},
    {"id": "EEM", "symbols": ["EEM"], "name": "新興市場 ETF", "category": "海外風險", "group": "global", "role": "risk", "has_vol": True},
    {"id": "DXY", "symbols": ["DX-Y.NYB", "UUP"], "name": "美元指數", "category": "美元現金", "group": "global", "role": "cash", "has_vol": False},
    {"id": "USDTWD", "symbols": ["TWD=X"], "name": "美元兌台幣", "category": "匯率熱錢", "group": "global", "role": "fx", "has_vol": False},
]

TW_ASSETS = [
    {"id": "0050", "symbols": ["0050.TW"], "finmind_id": "0050", "name": "0050 元大台灣50", "category": "台股權值", "group": "tw", "role": "risk", "has_vol": True},
    {"id": "0052", "symbols": ["0052.TW"], "finmind_id": "0052", "name": "0052 富邦科技", "category": "科技電子", "group": "tw", "role": "attack", "has_vol": True},
    {"id": "00631L", "symbols": ["00631L.TW"], "finmind_id": "00631L", "name": "00631L 台灣50正2", "category": "槓桿攻擊", "group": "tw", "role": "attack", "has_vol": True},
    {"id": "0055", "symbols": ["0055.TW"], "finmind_id": "0055", "name": "0055 MSCI金融", "category": "金融股", "group": "tw", "role": "cyclical", "has_vol": True},
    {"id": "0056", "symbols": ["0056.TW"], "finmind_id": "0056", "name": "0056 元大高股息", "category": "高股息", "group": "tw", "role": "defense", "has_vol": True},
    {"id": "00878", "symbols": ["00878.TW"], "finmind_id": "00878", "name": "00878 永續高股息", "category": "高股息", "group": "tw", "role": "defense", "has_vol": True},
    {"id": "00713", "symbols": ["00713.TW"], "finmind_id": "00713", "name": "00713 高息低波", "category": "防禦低波", "group": "tw", "role": "defense", "has_vol": True},
    {"id": "00679B", "symbols": ["00679B.TWO", "00679B.TW"], "finmind_id": "00679B", "name": "00679B 元大美債20年", "category": "台股美債", "group": "tw", "role": "safe", "has_vol": True},
    {"id": "00687B", "symbols": ["00687B.TWO", "00687B.TW"], "finmind_id": "00687B", "name": "00687B 國泰20年美債", "category": "台股美債", "group": "tw", "role": "safe", "has_vol": True},
]

# 資金拉鋸配對（左側＝風險／攻擊／流入台股，右側＝避險／防禦／現金）
TUG_OF_WAR_PAIRS = [
    {
        "key": "stock_vs_long_bond",
        "title": "股市 vs 長天期美債",
        "num": "SPY",
        "den": "TLT",
        "left_label": "🚀 美股股市 (SPY)",
        "right_label": "🛡️ 長天期美債 (TLT)",
        "desc": "比率上升代表資金離開避險美債、回流股票市場",
        "scale_pct": 6.0,
        "weight": 0.22,
    },
    {
        "key": "stock_vs_cash",
        "title": "股市進場 vs 類現金短債",
        "num": "SPY",
        "den": "SHY",
        "left_label": "📈 積極持股 (SPY)",
        "right_label": "💵 短債類現金 (SHY)",
        "desc": "判斷場外現金是正積極買股，還是停泊在短債領息觀望",
        "scale_pct": 5.0,
        "weight": 0.16,
    },
    {
        "key": "tech_vs_defense",
        "title": "科技成長 vs 必需消費防禦",
        "num": "QQQ",
        "den": "XLP",
        "left_label": "⚡ 科技成長 (QQQ)",
        "right_label": "🧺 必需防禦 (XLP)",
        "desc": "資金偏好高成長科技股，或轉進抗跌防禦型消費股",
        "scale_pct": 6.0,
        "weight": 0.16,
    },
    {
        "key": "semi_vs_util",
        "title": "AI 半導體 vs 公用事業",
        "num": "SMH",
        "den": "XLU",
        "left_label": "🧠 半導體 (SMH)",
        "right_label": "🔌 公用事業 (XLU)",
        "desc": "最敏銳的攻擊景氣循環 vs 保守防禦輪動指標",
        "scale_pct": 9.0,
        "weight": 0.14,
    },
    {
        "key": "credit_vs_treasury",
        "title": "高收益信用債 vs 避險公債",
        "num": "HYG",
        "den": "IEF",
        "left_label": "🏦 信用風險 (HYG)",
        "right_label": "🏛️ 避險公債 (IEF)",
        "desc": "債市機構聰明錢風向，常領先股市反映風險緊縮",
        "scale_pct": 2.5,
        "weight": 0.12,
    },
    {
        "key": "tw_vs_us_fx",
        "title": "外資熱錢：台股 vs 美股",
        "num": "EWT",
        "den": "SPY",
        "left_label": "🇹🇼 台股外資 (EWT)",
        "right_label": "🇺🇸 留守美股 (SPY)",
        "desc": "搭配台幣匯率觀察國際熱錢是否正相對湧入台灣市場",
        "scale_pct": 6.0,
        "weight": 0.10,
    },
    {
        "key": "tw_attack_vs_bond",
        "title": "台股內部：科技權值 vs 美債高息",
        "num": "0052",
        "den": "00679B",
        "fallback_num": "0050",
        "fallback_den": "0056",
        "left_label": "🔥 台股科技 (0052)",
        "right_label": "🏦 美債／領息 (00679B)",
        "desc": "觀察國內投資人資金是在衝科技成長，還是躲進美債 ETF",
        "scale_pct": 8.0,
        "weight": 0.10,
    },
]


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


# ============================================================
# 2. 資料抓取（Yahoo Finance 為主、台股 FinMind 備援）
# ============================================================
def _fetch_yahoo_ohlcv(symbol: str, range_str: str = "6mo") -> pd.DataFrame:
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
    try:
        resp = requests.get(url, params={"range": range_str, "interval": "1d"}, headers=YAHOO_HEADERS, timeout=12)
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
            "Close": pd.to_numeric(q.get("close"), errors="coerce"),
            "Volume": pd.to_numeric(q.get("volume"), errors="coerce"),
        }).dropna(subset=["Close"]).drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
        return df
    except Exception as e:
        print(f"⚠️ [CapitalFlow] Yahoo {symbol} 失敗: {e}")
        return pd.DataFrame()


def _fetch_finmind_tw(stock_id: str, days: int = 160) -> pd.DataFrame:
    sd = (datetime.now(TW_TZ) - timedelta(days=days)).strftime("%Y-%m-%d")
    params: dict[str, str] = {"dataset": "TaiwanStockPrice", "data_id": stock_id, "start_date": sd}
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    try:
        resp = requests.get("https://api.finmindtrade.com/api/v4/data", params=params, timeout=18)
        if resp.status_code == 200:
            body = resp.json()
            if body.get("status") == 200 and body.get("data"):
                raw = pd.DataFrame(body["data"])
                df = pd.DataFrame({
                    "Date": raw["date"].astype(str),
                    "Close": pd.to_numeric(raw["close"], errors="coerce"),
                    "Volume": pd.to_numeric(raw["Trading_Volume"], errors="coerce"),
                }).dropna(subset=["Close"]).drop_duplicates(subset=["Date"], keep="last").sort_values("Date").reset_index(drop=True)
                return df
    except Exception as e:
        print(f"⚠️ [CapitalFlow] FinMind {stock_id} 失敗: {e}")
    return pd.DataFrame()


def _fetch_asset(meta: dict) -> tuple[str, pd.DataFrame, str]:
    for sym in meta["symbols"]:
        df = _fetch_yahoo_ohlcv(sym, range_str="6mo")
        if not df.empty and len(df) >= 22:
            return meta["id"], df, sym
    if meta.get("finmind_id"):
        df = _fetch_finmind_tw(meta["finmind_id"], days=180)
        if not df.empty and len(df) >= 22:
            return meta["id"], df, f"FM:{meta['finmind_id']}"
    return meta["id"], pd.DataFrame(), meta["symbols"][0]


# ============================================================
# 3. 單一資產與拉鋸配對運算
# ============================================================
def _classify_flow_status(ret_5d: Optional[float], ret_20d: Optional[float], vol_ratio: Optional[float]) -> dict:
    r5 = ret_5d or 0.0
    r20 = ret_20d or 0.0
    if vol_ratio is not None:
        if r5 >= 0.4 and vol_ratio >= 1.12:
            return {"key": "inflow_strong", "label": "🔥 真金流入", "tone": "bull"}
        if r5 <= -0.4 and vol_ratio >= 1.12:
            return {"key": "outflow_strong", "label": "🩸 放量撤出", "tone": "bear"}
        if r5 > 0.2 and r20 > 0:
            return {"key": "inflow_mild", "label": "📈 溫和吸金", "tone": "bull"}
        if r5 < -0.2 and r20 < 0:
            return {"key": "outflow_mild", "label": "❄️ 量縮失血", "tone": "bear"}
        if r5 > 0 and r20 <= 0:
            return {"key": "rotating_in", "label": "🌱 資金回補", "tone": "neutral"}
        return {"key": "consolidating", "label": "⏸️ 資金觀望", "tone": "neutral"}

    # 無成交量標的（如匯率、美元指數）
    if r5 >= 0.4 and r20 >= 0.5:
        return {"key": "inflow_strong", "label": "📈 強勢走升", "tone": "bull"}
    if r5 <= -0.4 and r20 <= -0.5:
        return {"key": "outflow_strong", "label": "📉 轉弱流出", "tone": "bear"}
    return {"key": "consolidating", "label": "⏸️ 區間整理", "tone": "neutral"}


def _compute_asset_metrics(meta: dict, df: pd.DataFrame, used_sym: str) -> Optional[dict]:
    if df is None or df.empty or len(df) < 22:
        return None
    close = df["Close"].astype(float)
    curr = float(close.iloc[-1])
    prev = float(close.iloc[-2])
    c5 = float(close.iloc[-6]) if len(close) >= 6 else prev
    c20 = float(close.iloc[-21]) if len(close) >= 21 else float(close.iloc[0])

    ret_1d = (curr / prev - 1.0) * 100.0 if prev else 0.0
    ret_5d = (curr / c5 - 1.0) * 100.0 if c5 else 0.0
    ret_20d = (curr / c20 - 1.0) * 100.0 if c20 else 0.0

    # 成交金額放大倍數：近 5 日平均成交金額 / 近 20 日平均成交金額
    vol_ratio = None
    avg_turnover_5d = None
    if meta.get("has_vol") and "Volume" in df.columns:
        vol = pd.to_numeric(df["Volume"], errors="coerce").fillna(0.0)
        turnover = close * vol
        valid_t = turnover[turnover > 0]
        if len(valid_t) >= 20:
            t5 = float(valid_t.tail(5).mean())
            t20 = float(valid_t.tail(20).mean())
            if t20 > 0:
                vol_ratio = t5 / t20
                avg_turnover_5d = t5

    # 綜合資金吸金分數 (-100 ~ +100，正值＝吸金、負值＝失血)
    # 結合 5日報酬(45%) + 20日報酬(35%) + 量能方向確認加權(20%)
    price_mom = ret_5d * 5.0 * 0.55 + ret_20d * 2.5 * 0.45
    vol_bonus = 0.0
    if vol_ratio is not None:
        v_delta = max(-0.5, min(1.0, vol_ratio - 1.0))
        if ret_5d > 0:
            vol_bonus = v_delta * 18.0
        elif ret_5d < 0:
            vol_bonus = -v_delta * 18.0
    flow_score = _clamp(50.0 + price_mom + vol_bonus, 0.0, 100.0)
    status = _classify_flow_status(ret_5d, ret_20d, vol_ratio)

    return {
        "id": meta["id"],
        "symbol": used_sym,
        "name": meta["name"],
        "category": meta["category"],
        "group": meta["group"],
        "role": meta["role"],
        "date": str(df["Date"].iloc[-1]),
        "close": _r(curr, 2),
        "ret_1d": _r(ret_1d, 2),
        "ret_5d": _r(ret_5d, 2),
        "ret_20d": _r(ret_20d, 2),
        "vol_ratio": _r(vol_ratio, 2),
        "avg_turnover_5d": _r(avg_turnover_5d, 0),
        "flow_score": _r(flow_score, 1),
        "status": status,
    }


def _compute_tug_of_war(pair: dict, dfs: dict[str, pd.DataFrame]) -> Optional[dict]:
    num_id = pair["num"]
    den_id = pair["den"]
    if (num_id not in dfs or dfs[num_id].empty) and pair.get("fallback_num"):
        num_id = pair["fallback_num"]
    if (den_id not in dfs or dfs[den_id].empty) and pair.get("fallback_den"):
        den_id = pair["fallback_den"]

    df_n = dfs.get(num_id)
    df_d = dfs.get(den_id)
    if df_n is None or df_d is None or df_n.empty or df_d.empty:
        return None

    sn = df_n.set_index("Date")["Close"].astype(float)
    sd = df_d.set_index("Date")["Close"].astype(float)
    joined = pd.concat([sn.rename("n"), sd.rename("d")], axis=1).sort_index().ffill().dropna()
    if len(joined) < 22:
        return None

    ratio = joined["n"] / joined["d"]
    curr = float(ratio.iloc[-1])
    r5_base = float(ratio.iloc[-6]) if len(ratio) >= 6 else float(ratio.iloc[-2])
    r20_base = float(ratio.iloc[-21]) if len(ratio) >= 21 else float(ratio.iloc[0])
    ma20 = float(ratio.tail(20).mean())

    chg_5d = (curr / r5_base - 1.0) * 100.0 if r5_base else 0.0
    chg_20d = (curr / r20_base - 1.0) * 100.0 if r20_base else 0.0
    above_ma20 = curr >= ma20

    # 綜合動能換算為 0 ~ 100 拉鋸位置（50 = 中性，>50 偏向左側風險/攻擊，<50 偏向右側避險/現金）
    blended_pct = 0.55 * chg_5d + 0.45 * chg_20d
    scale = float(pair.get("scale_pct", 6.0))
    position = _clamp(50.0 + (blended_pct / scale) * 42.0, 4.0, 96.0)

    if position >= 62:
        tilt = "left_strong"
        verdict = f"明顯流向 {pair['left_label'].split(' ')[1] if ' ' in pair['left_label'] else pair['left_label']}"
    elif position >= 54:
        tilt = "left_mild"
        verdict = f"小幅偏向 {pair['left_label'].split(' ')[1] if ' ' in pair['left_label'] else pair['left_label']}"
    elif position <= 38:
        tilt = "right_strong"
        verdict = f"明顯流向 {pair['right_label'].split(' ')[1] if ' ' in pair['right_label'] else pair['right_label']}"
    elif position <= 46:
        tilt = "right_mild"
        verdict = f"小幅偏向 {pair['right_label'].split(' ')[1] if ' ' in pair['right_label'] else pair['right_label']}"
    else:
        tilt = "neutral"
        verdict = "多空拉鋸・方向中性"

    return {
        "key": pair["key"],
        "title": pair["title"],
        "num_id": num_id,
        "den_id": den_id,
        "left_label": pair["left_label"],
        "right_label": pair["right_label"],
        "desc": pair["desc"],
        "ratio": _r(curr, 4),
        "chg_5d": _r(chg_5d, 2),
        "chg_20d": _r(chg_20d, 2),
        "above_ma20": above_ma20,
        "position": _r(position, 1),
        "tilt": tilt,
        "verdict": verdict,
        "weight": pair["weight"],
    }


def _build_normalized_chart(asset_specs: list[tuple[str, str, str]], dfs: dict[str, pd.DataFrame], bars: int = 65) -> dict:
    """建立近 3 個月（~65 交易日）起點歸零的累積漲跌幅 (%) 比較序列，方便直觀觀察資金分流。"""
    series_map = {}
    for aid, label, color in asset_specs:
        df = dfs.get(aid)
        if df is not None and len(df) >= 20:
            s = df.set_index("Date")["Close"].astype(float)
            series_map[aid] = (label, color, s)

    if not series_map:
        return {"dates": [], "series": []}

    # 使用共同區間（以基準標的日期為主，其餘 ffill）
    base_aid = next(iter(series_map.keys()))
    base_dates = list(series_map[base_aid][2].index)[-bars:]
    if len(base_dates) < 10:
        return {"dates": [], "series": []}

    out_series = []
    for aid, (label, color, s) in series_map.items():
        aligned = s.reindex(s.index.union(base_dates)).sort_index().ffill().reindex(base_dates)
        first_valid = aligned.dropna()
        if len(first_valid) < 10:
            continue
        base_val = float(first_valid.iloc[0])
        if base_val <= 0:
            continue
        pts = []
        for dt, val in aligned.items():
            if pd.notna(val):
                pts.append({"time": str(dt), "value": round((float(val) / base_val - 1.0) * 100.0, 2)})
        if pts:
            out_series.append({
                "id": aid,
                "label": label,
                "color": color,
                "latest_pct": pts[-1]["value"],
                "data": pts,
            })

    return {"dates": base_dates, "series": out_series}


# ============================================================
# 4. 主分析函式
# ============================================================
def analyze_capital_flow(save_json: bool = True) -> Optional[dict]:
    """執行第一階段全球＋台股核心 ETF 資金流向分析。"""
    now = datetime.now(TW_TZ)
    all_metas = GLOBAL_ASSETS + TW_ASSETS

    dfs: dict[str, pd.DataFrame] = {}
    used_syms: dict[str, str] = {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=12) as ex:
        futs = [ex.submit(_fetch_asset, m) for m in all_metas]
        for fut in concurrent.futures.as_completed(futs):
            try:
                aid, df, sym = fut.result()
                if df is not None and not df.empty:
                    dfs[aid] = df
                    used_syms[aid] = sym
            except Exception as e:
                print(f"⚠️ [CapitalFlow] 任務例外: {e}")

    if not dfs:
        print("⚠️ [CapitalFlow] 無法取得任何資金流向資料")
        return None

    # 1. 計算各標的吸金指標
    assets_list: list[dict] = []
    assets_map: dict[str, dict] = {}
    for m in all_metas:
        aid = m["id"]
        if aid in dfs:
            item = _compute_asset_metrics(m, dfs[aid], used_syms[aid])
            if item:
                assets_list.append(item)
                assets_map[aid] = item

    # 計算相對基準超額報酬（全球對比 SPY、台股對比 0050）
    spy_5 = (assets_map.get("SPY") or {}).get("ret_5d")
    spy_20 = (assets_map.get("SPY") or {}).get("ret_20d")
    tw50_5 = (assets_map.get("0050") or {}).get("ret_5d")
    tw50_20 = (assets_map.get("0050") or {}).get("ret_20d")
    for item in assets_list:
        if item["group"] == "global" and spy_20 is not None:
            item["rel_20d"] = _r((item["ret_20d"] or 0.0) - spy_20, 2)
            item["rel_5d"] = _r((item["ret_5d"] or 0.0) - (spy_5 or 0.0), 2)
        elif item["group"] == "tw" and tw50_20 is not None:
            item["rel_20d"] = _r((item["ret_20d"] or 0.0) - tw50_20, 2)
            item["rel_5d"] = _r((item["ret_5d"] or 0.0) - (tw50_5 or 0.0), 2)
        else:
            item["rel_20d"] = None
            item["rel_5d"] = None

    # 2. 計算 7 組資金拉鋸條
    tug_pairs: list[dict] = []
    for pair in TUG_OF_WAR_PAIRS:
        res_p = _compute_tug_of_war(pair, dfs)
        if res_p:
            tug_pairs.append(res_p)

    # 3. 計算整體風險偏好評分 (0~100，>58 Risk-On 風險偏好，<42 Risk-Off 避險退守)
    if tug_pairs:
        total_w = sum(p["weight"] for p in tug_pairs)
        risk_score = _r(sum(p["position"] * p["weight"] for p in tug_pairs) / total_w, 1)
    else:
        risk_score = 50.0

    if risk_score >= 62:
        regime = {"level": "風險偏好升溫 (Risk-On)", "emoji": "🚀", "color": "#22c55e", "tone": "bull"}
    elif risk_score >= 54:
        regime = {"level": "溫和偏多輪動", "emoji": "📈", "color": "#3fb950", "tone": "bull"}
    elif risk_score <= 38:
        regime = {"level": "避險防禦主導 (Risk-Off)", "emoji": "🛡️", "color": "#f85149", "tone": "bear"}
    elif risk_score <= 46:
        regime = {"level": "謹慎防禦偏向", "emoji": "⚖️", "color": "#f97316", "tone": "bear"}
    else:
        regime = {"level": "資金分歧・區間輪動", "emoji": "🔄", "color": "#eab308", "tone": "neutral"}

    # 4. 篩選吸金 Top 3 與 失血 Top 3（排除匯率、美元指數與 2x 槓桿 ETF 避免倍數失真）
    rankable = [a for a in assets_list if a["id"] not in ("USDTWD", "DXY", "00631L")]
    sorted_by_flow = sorted(rankable, key=lambda x: x["flow_score"], reverse=True)
    top_inflow = sorted_by_flow[:3]
    top_outflow = list(reversed(sorted_by_flow[-3:])) if len(sorted_by_flow) >= 3 else []

    # 5. 自動生成一句話「現金流向總結」
    in_names = "、".join(a["name"].split(" ")[-1] if a["group"] == "tw" else a["name"] for a in top_inflow[:2])
    out_names = "、".join(a["name"].split(" ")[-1] if a["group"] == "tw" else a["name"] for a in top_outflow[:2])

    fx = assets_map.get("USDTWD")
    fx_note = ""
    if fx and fx.get("ret_5d") is not None:
        if fx["ret_5d"] <= -0.35:
            fx_note = f"；台幣 5 日升值 {abs(fx['ret_5d']):.2f}%（外資熱錢偏向匯入）"
        elif fx["ret_5d"] >= 0.35:
            fx_note = f"；台幣 5 日貶值 {fx['ret_5d']:.2f}%（資金偏向美元避險／匯出）"
        else:
            fx_note = f"；台幣匯率持穩（{fx['close']:.2f}）"

    if in_names and out_names:
        headline = f"近 1～4 週資金正由【{out_names}】撤出，轉向流進【{in_names}】{fx_note}。"
    else:
        headline = f"目前市場處於「{regime['level']}」格局{fx_note}。"

    # 台幣 / 美元摘要小卡
    fx_summary = None
    if fx:
        fx_summary = {
            "usdtwd": fx["close"],
            "ret_5d": fx["ret_5d"],
            "ret_20d": fx["ret_20d"],
            "twd_stronger": (fx["ret_5d"] or 0.0) < 0,
        }
    dxy = assets_map.get("DXY")
    dxy_summary = None
    if dxy:
        dxy_summary = {
            "close": dxy["close"],
            "ret_5d": dxy["ret_5d"],
            "ret_20d": dxy["ret_20d"],
        }

    # 6. 60 日正規化資金走勢圖（全球大類資產 vs 台股核心 ETF）
    global_chart = _build_normalized_chart(
        [
            ("SPY", "美股 SPY", "#60a5fa"),
            ("SMH", "半導體 SMH", "#a78bfa"),
            ("TLT", "長債 TLT", "#f85149"),
            ("GLD", "黃金 GLD", "#facc15"),
            ("XLP", "防禦 XLP", "#94a3b8"),
            ("EWT", "台灣 EWT", "#34d399"),
        ],
        dfs,
        bars=65,
    )
    tw_chart = _build_normalized_chart(
        [
            ("0050", "0050 權值", "#60a5fa"),
            ("0052", "0052 科技", "#a78bfa"),
            ("0055", "0055 金融", "#fb923c"),
            ("0056", "0056 高息", "#34d399"),
            ("00878", "00878 永續高息", "#22d3ee"),
            ("00679B", "00679B 美債", "#f85149"),
        ],
        dfs,
        bars=65,
    )

    result = {
        "updated_at": now.strftime("%Y-%m-%d %H:%M (UTC+8)"),
        "updated_iso": now.isoformat(),
        "summary": {
            "risk_score": risk_score,
            **regime,
            "headline": headline,
            "top_inflow": top_inflow,
            "top_outflow": top_outflow,
            "fx": fx_summary,
            "dxy": dxy_summary,
        },
        "tug_of_war": tug_pairs,
        "assets": assets_list,
        "charts": {
            "global": global_chart,
            "tw": tw_chart,
        },
    }

    if save_json:
        try:
            FLOW_JSON_PATH.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"💾 已寫入資金流向報告：{FLOW_JSON_PATH}")
        except Exception as e:
            print(f"⚠️ 寫入 {FLOW_JSON_PATH} 失敗: {e}")

    return result


if __name__ == "__main__":
    print("🚀 執行第一階段資金流向分析...")
    res = analyze_capital_flow(save_json=True)
    if res:
        s = res["summary"]
        print(f"\n{s['emoji']} 風險偏好評分：{s['risk_score']}/100【{s['level']}】")
        print(f"💡 {s['headline']}")
        print(f"\n📊 成功抓取 {len(res['assets'])} 檔資產、{len(res['tug_of_war'])} 組拉鋸比率：")
        for p in res["tug_of_war"]:
            print(f"  • {p['title']:<18} 位置:{p['position']:5.1f} | 5日:{p['chg_5d']:+6.2f}% | 20日:{p['chg_20d']:+6.2f}% → {p['verdict']}")
        print("\n🔥 吸金 Top 3：", [(a["name"], a["ret_5d"], a["ret_20d"], a["vol_ratio"], a["status"]["label"]) for a in s["top_inflow"]])
        print("❄️ 失血 Top 3：", [(a["name"], a["ret_5d"], a["ret_20d"], a["vol_ratio"], a["status"]["label"]) for a in s["top_outflow"]])
