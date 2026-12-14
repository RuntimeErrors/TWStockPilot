"""
backtest_thresholds.py
TWStockPilot 指標門檻「調整前 (OLD) vs 調整後 (NEW)」1 年歷史回測工具

回測項目（嚴格無未來資料洩漏，所有滾動百分位皆僅使用當日含以前歷史）：
  Part A: 市場情緒模組 (market_sentiment.py)
    1. 各子指標分數分佈與撞牆率（<=5 或 >=95 分的佔比）
    2. 各情緒區間對應台股加權 (^TWII) 未來 5 / 10 / 20 日報酬與勝率
    3. 大盤大均線 (MA20/60/120/240) 突破／跌破訊號：0% vs 0.2% 毛刺過濾之洗盤率與後續報酬
  Part B: 個股／族群多因子評分 (config.json + industry_groups.py)
    1. 五大族群代表股（2330, 2382, 2408, 0050, 00631L）近 1 年格局分佈比較
    2. 各格局未來 5 / 20 日報酬、勝率與多空價差（強勢多頭 vs 空頭啟動）
    3. 簡單波段策略（強勢多頭買進、轉弱或 ATR 停損出場）報酬與最大回撤比較
"""

import copy
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pandas as pd
import requests

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from industry_groups import INDUSTRY_GROUPS

TW_TZ = timezone(timedelta(hours=8))
FINMIND_TOKEN = os.getenv("FINMIND_TOKEN", "").strip()
YAHOO_HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"}


def clamp(v: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return max(lo, min(hi, float(v)))


def fetch_yahoo(symbol: str, range_str: str = "2y") -> pd.DataFrame:
    url = f"https://query2.finance.yahoo.com/v8/finance/chart/{symbol}"
    resp = requests.get(url, params={"range": range_str, "interval": "1d"}, headers=YAHOO_HEADERS, timeout=15)
    resp.raise_for_status()
    res = resp.json()["chart"]["result"][0]
    q = res["indicators"]["quote"][0]
    df = pd.DataFrame({
        "Date": pd.to_datetime(res["timestamp"], unit="s", utc=True).tz_convert(TW_TZ).strftime("%Y-%m-%d"),
        "Open": pd.to_numeric(q["open"], errors="coerce"),
        "High": pd.to_numeric(q["high"], errors="coerce"),
        "Low": pd.to_numeric(q["low"], errors="coerce"),
        "Close": pd.to_numeric(q["close"], errors="coerce"),
        "Volume": pd.to_numeric(q["volume"], errors="coerce"),
    }).dropna(subset=["Close"]).drop_duplicates(subset=["Date"], keep="last").sort_values("Date").set_index("Date")
    return df


def fetch_finmind(dataset: str, start_date: str, data_id: str = None) -> pd.DataFrame:
    params = {"dataset": dataset, "start_date": start_date}
    if data_id:
        params["data_id"] = data_id
    if FINMIND_TOKEN:
        params["token"] = FINMIND_TOKEN
    resp = requests.get("https://api.finmindtrade.com/api/v4/data", params=params, timeout=25)
    if resp.status_code != 200:
        return pd.DataFrame()
    body = resp.json()
    if body.get("status") == 200 and body.get("data"):
        return pd.DataFrame(body["data"])
    return pd.DataFrame()


def compute_rsi(close: pd.Series, period: int = 14) -> pd.Series:
    delta = close.diff()
    gain = delta.where(delta > 0, 0.0).ewm(alpha=1 / period, adjust=False).mean()
    loss = (-delta.where(delta < 0, 0.0)).ewm(alpha=1 / period, adjust=False).mean()
    return 100.0 - (100.0 / (1.0 + gain / loss.replace(0, np.nan)))


def compute_index_tech_series(df: pd.DataFrame) -> pd.Series:
    """每日計算大盤技術趨勢分數 (0~100)，與 market_sentiment.py 完全一致。"""
    c = df["Close"]
    mas = {w: c.rolling(w).mean() for w in [5, 10, 20, 60, 120, 240]}
    rsi = compute_rsi(c)
    ma_weights = {5: 8, 10: 8, 20: 12, 60: 14, 120: 9, 240: 9}
    scores = {}
    for dt in df.index:
        cl = c.loc[dt]
        pos_s, pos_m = 0.0, 0.0
        for w, wt in ma_weights.items():
            mv = mas[w].loc[dt]
            if pd.notna(mv):
                pos_m += wt
                if cl >= mv:
                    pos_s += wt
        ma_ratio_score = (pos_s / pos_m * 60.0) if pos_m > 0 else 30.0

        m20, m60, m240 = mas[20].loc[dt], mas[60].loc[dt], mas[240].loc[dt]
        align = 10.0
        if pd.notna(m20) and pd.notna(m60):
            if cl > m20 > m60 and (pd.isna(m240) or m60 > m240):
                align = 20.0
            elif cl > m20 and cl > m60:
                align = 16.0
            elif cl < m20 < m60 and (pd.isna(m240) or m60 < m240):
                align = 0.0
            elif cl < m20 and cl < m60:
                align = 4.0
            elif cl >= m60:
                align = 12.0
            else:
                align = 7.0

        rv = rsi.loc[dt]
        rsi_s = clamp((rv - 20.0) / 60.0 * 20.0, 0.0, 20.0) if pd.notna(rv) else 10.0
        scores[dt] = clamp(ma_ratio_score + align + rsi_s)
    return pd.Series(scores)


# ============================================================
# Part A: 市場情緒與大盤均線回測
# ============================================================
def run_market_sentiment_backtest() -> dict:
    print("\n" + "=" * 70)
    print("  📊 Part A：市場情緒與大盤均線門檻 1 年回測（OLD vs NEW）")
    print("=" * 70)

    sd_chip = (datetime.now(TW_TZ) - timedelta(days=540)).strftime("%Y-%m-%d")

    twii = fetch_yahoo("^TWII", "2y")
    vix = fetch_yahoo("^VIX", "2y")
    gspc = fetch_yahoo("^GSPC", "2y")
    sox = fetch_yahoo("^SOX", "2y")

    df_inst = fetch_finmind("TaiwanStockTotalInstitutionalInvestors", sd_chip)
    df_fut = fetch_finmind("TaiwanFuturesInstitutionalInvestors", sd_chip, "TX")
    df_margin = fetch_finmind("TaiwanStockTotalMarginPurchaseShortSale", sd_chip)

    # 整理籌碼日序列
    di = df_inst.copy()
    di["net"] = (pd.to_numeric(di["buy"], errors="coerce") - pd.to_numeric(di["sell"], errors="coerce")) / 1e8
    piv = di.pivot_table(index="date", columns="name", values="net", aggfunc="sum").fillna(0.0).sort_index()
    inst_cols = [c for c in piv.columns if c != "total"]
    inst_daily = piv[inst_cols].sum(axis=1)
    inst_5d = inst_daily.rolling(5).sum()

    fi = df_fut[df_fut["institutional_investors"].astype(str).str.contains("外資|Foreign", na=False)].copy()
    fi["net_oi"] = (
        pd.to_numeric(fi["long_open_interest_balance_volume"], errors="coerce").fillna(0)
        - pd.to_numeric(fi["short_open_interest_balance_volume"], errors="coerce").fillna(0)
    )
    fut_oi = fi.groupby("date")["net_oi"].sum().sort_index()
    fut_chg1 = fut_oi.diff()
    fut_chg5 = fut_oi.diff(5)

    dm = df_margin[df_margin["name"] == "MarginPurchaseMoney"].copy()
    dm["bal_b"] = pd.to_numeric(dm["TodayBalance"], errors="coerce") / 1e8
    margin_bal = dm.dropna(subset=["bal_b"]).drop_duplicates("date", keep="last").set_index("date")["bal_b"].sort_index()
    margin_chg5 = margin_bal.diff(5)
    margin_chg5_pct = margin_bal.pct_change(5) * 100.0

    # 計算大盤技術分序列
    tech_twii = compute_index_tech_series(twii)
    tech_gspc = compute_index_tech_series(gspc).reindex(twii.index, method="ffill")
    tech_sox = compute_index_tech_series(sox).reindex(twii.index, method="ffill")
    vix_aligned = vix["Close"].reindex(twii.index, method="ffill")

    # 未來報酬 (僅用於驗證，不參與當日計算)
    fwd_5 = twii["Close"].pct_change(5).shift(-5) * 100.0
    fwd_10 = twii["Close"].pct_change(10).shift(-10) * 100.0
    fwd_20 = twii["Close"].pct_change(20).shift(-20) * 100.0

    # 回測最近 220 個交易日（確保前面已有 ~120~240 天歷史計算滾動百分位）
    common_dates = sorted(set(twii.index) & set(inst_daily.index) & set(fut_oi.index) & set(margin_bal.index))
    eval_dates = common_dates[-220:]

    rows = []
    for dt in eval_dates:
        v = float(vix_aligned.loc[dt])
        # VIX
        vix_old = clamp(100.0 - (v - 10.0) * 3.2)
        vix_new = clamp(100.0 - (v - 10.0) * 4.5)

        # 大盤技術綜合
        tech_score = 0.50 * tech_twii.loc[dt] + 0.28 * tech_gspc.loc[dt] + 0.22 * tech_sox.loc[dt]

        # 三大法人（嚴格無未來資料：歷史窗口僅取 <= dt 之過去 240 交易日）
        i1 = float(inst_daily.loc[dt])
        i5 = float(inst_5d.loc[dt])
        inst_old = clamp(50.0 + i5 / 500.0 * 35.0 + i1 / 200.0 * 15.0)
        hist_i5 = inst_5d.loc[:dt].dropna().tail(240)
        pct_i5 = float((hist_i5 <= i5).mean() * 100.0) if len(hist_i5) >= 20 else 50.0
        scaled_inst = clamp(50.0 + i5 / 2000.0 * 35.0 + i1 / 700.0 * 15.0)
        inst_new = clamp(0.50 * pct_i5 + 0.50 * scaled_inst)

        # 外資期貨未平倉（嚴格因果滾動 240 交易日）
        oi = float(fut_oi.loc[dt])
        oi1 = float(fut_chg1.loc[dt]) if pd.notna(fut_chg1.loc[dt]) else 0.0
        oi5 = float(fut_chg5.loc[dt]) if pd.notna(fut_chg5.loc[dt]) else oi1
        fut_old = clamp(55.0 + (oi + 15000.0) / 30000.0 * 35.0 + oi1 / 5000.0 * 10.0)
        hist_oi = fut_oi.loc[:dt].dropna().tail(240)
        pct_oi = float((hist_oi <= oi).mean() * 100.0) if len(hist_oi) >= 20 else 50.0
        mom_fut = clamp(50.0 + oi5 / 10000.0 * 35.0 + oi1 / 4000.0 * 15.0)
        fut_new = clamp(0.65 * pct_oi + 0.35 * mom_fut)

        # 大盤融資
        m5 = float(margin_chg5.loc[dt]) if pd.notna(margin_chg5.loc[dt]) else 0.0
        m5_pct = float(margin_chg5_pct.loc[dt]) if pd.notna(margin_chg5_pct.loc[dt]) else 0.0
        margin_old = clamp(50.0 + m5 / 120.0 * 30.0)
        margin_new = clamp(50.0 + (m5_pct / 5.0) * 30.0)

        chips_old = 0.45 * inst_old + 0.35 * fut_old + 0.20 * margin_old
        chips_new = 0.45 * inst_new + 0.35 * fut_new + 0.20 * margin_new

        overall_old = 0.30 * vix_old + 0.40 * tech_score + 0.30 * chips_old
        overall_new = 0.30 * vix_new + 0.40 * tech_score + 0.30 * chips_new

        rows.append({
            "date": dt,
            "vix_old": vix_old, "vix_new": vix_new,
            "inst_old": inst_old, "inst_new": inst_new,
            "fut_old": fut_old, "fut_new": fut_new,
            "margin_old": margin_old, "margin_new": margin_new,
            "chips_old": chips_old, "chips_new": chips_new,
            "overall_old": overall_old, "overall_new": overall_new,
            "fwd_5": fwd_5.loc[dt], "fwd_10": fwd_10.loc[dt], "fwd_20": fwd_20.loc[dt],
        })

    res_df = pd.DataFrame(rows)
    print(f"回測期間：{res_df['date'].iloc[0]} ~ {res_df['date'].iloc[-1]}（共 {len(res_df)} 個交易日）\n")

    print("【1. 各指標分數分佈與撞牆率（<=5 或 >=95 分佔比，愈低愈具鑑別力）】")
    print(f"{'指標':<14} {'版本':<5} {'中位數':>7} {'標準差':>7} {'P10~P90':>15} {'撞牆率(%)':>10}")
    print("-" * 64)
    sat_summary = {}
    for label, col_o, col_n in [
        ("VIX情緒", "vix_old", "vix_new"),
        ("三大法人", "inst_old", "inst_new"),
        ("外資期貨OI", "fut_old", "fut_new"),
        ("大盤融資", "margin_old", "margin_new"),
        ("台股籌碼總分", "chips_old", "chips_new"),
        ("綜合市場情緒", "overall_old", "overall_new"),
    ]:
        for ver, col in [("OLD", col_o), ("NEW", col_n)]:
            s = res_df[col]
            sat = ((s <= 5) | (s >= 95)).mean() * 100.0
            p10, p90 = s.quantile(0.1), s.quantile(0.9)
            print(f"{label:<14} {ver:<5} {s.median():7.1f} {s.std():7.1f} {f'{p10:.1f}~{p90:.1f}':>15} {sat:9.1f}%")
            sat_summary[f"{label}_{ver}"] = {"median": round(s.median(), 1), "std": round(s.std(), 1), "sat_pct": round(sat, 1)}

    print("\n【2. 各情緒區間對應 ^TWII 未來報酬（驗證區間區分度）】")
    bins = [-1, 25, 45, 55, 75, 101]
    labels = ["極度恐慌(<25)", "偏向恐慌(25-45)", "中性觀望(45-55)", "偏向樂觀(55-75)", "極度貪婪(>=75)"]
    for ver, col in [("OLD", "overall_old"), ("NEW", "overall_new")]:
        print(f"\n  [{ver}] 綜合情緒分組：")
        res_df["zone"] = pd.cut(res_df[col], bins=bins, labels=labels)
        for z in labels:
            sub = res_df[res_df["zone"] == z]
            if len(sub) == 0:
                print(f"    {z:<16} 天數:   0")
                continue
            r5 = sub["fwd_5"].mean()
            r20 = sub["fwd_20"].mean()
            w20 = (sub["fwd_20"] > 0).mean() * 100.0
            print(f"    {z:<16} 天數:{len(sub):4d} ({len(sub)/len(res_df)*100:4.1f}%) | +5日:{r5:+6.2f}% | +20日:{r20:+6.2f}% (勝率 {w20:5.1f}%)")

    # 3. 大盤大均線突破／跌破回測：0% vs 0.2% 毛刺過濾
    print("\n【3. ^TWII 大均線突破／跌破回測（無過濾 0% vs 0.2% 毛刺過濾）】")
    tw_eval = twii.copy()
    for w in [20, 60, 120, 240]:
        tw_eval[f"MA{w}"] = tw_eval["Close"].rolling(w).mean()
    tw_eval["fwd_5"] = tw_eval["Close"].pct_change(5).shift(-5) * 100.0
    tw_eval["fwd_20"] = tw_eval["Close"].pct_change(20).shift(-20) * 100.0
    tw_slice = tw_eval.tail(240)

    for min_clr in [0.0, 0.20, 0.50]:
        bo_cnt = bd_cnt = whipsaw = 0
        bo_r20, bd_r20 = [], []
        idx_list = list(tw_slice.index)
        for i in range(1, len(idx_list)):
            dt, prev_dt = idx_list[i], idx_list[i - 1]
            c_now, c_prev = tw_slice.loc[dt, "Close"], tw_slice.loc[prev_dt, "Close"]
            for w in [20, 60, 120, 240]:
                m_now, m_prev = tw_slice.loc[dt, f"MA{w}"], tw_slice.loc[prev_dt, f"MA{w}"]
                if pd.isna(m_now) or pd.isna(m_prev):
                    continue
                clr = abs(c_now - m_now) / m_now * 100.0
                if c_prev <= m_prev and c_now > m_now and clr >= min_clr:
                    bo_cnt += 1
                    if pd.notna(tw_slice.loc[dt, "fwd_20"]):
                        bo_r20.append(tw_slice.loc[dt, "fwd_20"])
                    # 檢查未來 3 日內是否又跌破（假突破洗盤）
                    fut3 = tw_slice.iloc[i + 1 : i + 4]
                    if not fut3.empty and (fut3["Close"] < fut3[f"MA{w}"]).any():
                        whipsaw += 1
                elif c_prev >= m_prev and c_now < m_now and clr >= min_clr:
                    bd_cnt += 1
                    if pd.notna(tw_slice.loc[dt, "fwd_20"]):
                        bd_r20.append(tw_slice.loc[dt, "fwd_20"])
                    fut3 = tw_slice.iloc[i + 1 : i + 4]
                    if not fut3.empty and (fut3["Close"] > fut3[f"MA{w}"]).any():
                        whipsaw += 1
        tot_sig = bo_cnt + bd_cnt
        ws_rate = (whipsaw / tot_sig * 100.0) if tot_sig else 0.0
        bo_avg = np.mean(bo_r20) if bo_r20 else 0.0
        bd_avg = np.mean(bd_r20) if bd_r20 else 0.0
        print(
            f"  門檻 {min_clr:.2f}% | 總訊號:{tot_sig:2d} (突破:{bo_cnt:2d}, 跌破:{bd_cnt:2d}) "
            f"| 3日假訊號洗盤率:{ws_rate:5.1f}% | 突破+20日:{bo_avg:+6.2f}% | 跌破+20日:{bd_avg:+6.2f}%"
        )

    return sat_summary


# ============================================================
# Part B: 個股／族群多因子評分回測 (OLD vs NEW)
# ============================================================
OLD_CONFIG = {
    "scoring": {
        "tech": {
            "ma_bullish_score": 10, "ma_bearish_score": -15,
            "macd_cross_score": 0, "macd_bear_score": -2,
            "volume_breakout_multiplier": 1.5, "volume_breakout_score": 5,
            "price_new_high_days": 60, "price_new_high_score": 15,
            "momentum_5d_threshold": 8, "momentum_5d_score": 10,
            "momentum_20d_threshold": 15, "momentum_20d_score": 15,
        },
        "institutional": {
            "it_buy_score": 10, "it_sell_score": -5,
            "foreign_buy_score": 10, "foreign_sell_score": -8,
            "all_inst_agree_score": 5,
        },
        "margin": {
            "margin_drop_threshold": -500, "margin_drop_score": 5,
            "margin_surge_threshold": 2000, "margin_surge_score": -5,
            "short_ratio_threshold": 20, "short_ratio_score": -5,
        },
        "chip": {
            "tdcc_high_threshold": 60, "tdcc_high_score": 10,
            "tdcc_mid_threshold": 40, "tdcc_mid_score": 5,
            "tdcc_low_threshold": 20, "tdcc_low_score": -5,
        },
        "fundamental": {
            "rev_yoy_growth_score": 10, "rev_yoy_drop_score": -10,
            "eps_yoy_growth_score": 10, "eps_yoy_drop_score": -5,
            "gross_margin_threshold": 30, "gross_margin_score": 5,
            "op_margin_threshold": 10, "op_margin_score": 5,
        },
    },
    "status_thresholds": {"strong_bull": 65, "bull_bias": 50, "weak_consolidation": 40, "bear_start": 0},
    "indicators": {"stop_loss_atr_multiple": 1.5},
}

OLD_GROUP_OVERRIDES = {
    "2330": {"scoring": {"fundamental": {"gross_margin_threshold": 40, "op_margin_threshold": 15}, "tech": {"price_new_high_days": 45}}},
    "2382": {"scoring": {"fundamental": {"gross_margin_threshold": 40, "op_margin_threshold": 15}, "tech": {"price_new_high_days": 45}}},
    "2408": {"scoring": {"fundamental": {"gross_margin_threshold": 15, "op_margin_threshold": 5, "rev_yoy_growth_score": 12}, "tech": {"price_new_high_days": 90}}},
    "0050": {
        "scoring": {
            "fundamental": {"gross_margin_threshold": -999, "op_margin_threshold": -999, "rev_yoy_growth_score": 0, "rev_yoy_drop_score": 0, "eps_yoy_growth_score": 0, "eps_yoy_drop_score": 0},
            "tech": {"price_new_high_days": 120, "ma_bullish_score": 15, "ma_bearish_score": -20},
            "institutional": {"foreign_buy_score": 15, "it_buy_score": 15},
        }
    },
    "00631L": {
        "scoring": {
            "fundamental": {"gross_margin_threshold": -999, "op_margin_threshold": -999, "rev_yoy_growth_score": 0, "rev_yoy_drop_score": 0, "eps_yoy_growth_score": 0, "eps_yoy_drop_score": 0, "gross_margin_score": 0, "op_margin_score": 0},
            "chip": {"tdcc_high_score": 0, "tdcc_mid_score": 0, "tdcc_low_score": 0},
            "margin": {"margin_drop_score": 0, "margin_surge_score": 0, "short_ratio_score": 0},
            "tech": {"ma_bullish_score": 30, "ma_bearish_score": -30, "macd_cross_score": 15, "momentum_5d_score": 15, "momentum_20d_score": 20},
            "institutional": {"foreign_buy_score": 20, "foreign_sell_score": -15},
        }
    },
}


def merge_cfg(base: dict, overrides: dict) -> dict:
    m = copy.deepcopy(base)
    for sec, sv in (overrides or {}).items():
        if sec not in m:
            m[sec] = {}
        if isinstance(sv, dict):
            for sub, sub_v in sv.items():
                if sub not in m[sec]:
                    m[sec][sub] = {}
                if isinstance(sub_v, dict):
                    m[sec][sub].update(sub_v)
                else:
                    m[sec][sub] = sub_v
        else:
            m[sec] = sv
    return m


def get_new_overrides_for_sid(sid: str) -> dict:
    for gdata in INDUSTRY_GROUPS.values():
        if sid in gdata.get("stocks", {}):
            return gdata.get("config_overrides", {})
    return {}


def _adjust_splits(dp: pd.DataFrame) -> pd.DataFrame:
    """偵測並還原 FinMind 未還原股價中的股票分割（如單日開盤相對前收跳空超 ±35%）。"""
    dp = dp.copy()
    prev_close = dp["Close"].shift(1)
    # 若某日開盤價與前一日收盤價差距超過 35%，視為分割/併股跳空，將該日以前價格按比例還原
    ratio = dp["Open"] / prev_close
    split_indices = dp.index[(ratio < 0.65) | (ratio > 1.55)]
    for dt in split_indices:
        pos = dp.index.get_loc(dt)
        if pos > 0:
            factor = float(dp.iloc[pos]["Open"] / dp.iloc[pos - 1]["Close"])
            for col in ["Open", "High", "Low", "Close"]:
                dp.iloc[:pos, dp.columns.get_loc(col)] *= factor
    return dp


def score_stock_series(df_p, df_inst, df_margin, df_rev, df_fs, cfg: dict) -> pd.DataFrame:
    """每日嚴格因果重播個股多因子評分。"""
    dp = df_p.rename(columns={"date": "Date", "close": "Close", "open": "Open", "max": "High", "min": "Low", "Trading_Volume": "Volume"}).copy()
    for c in ["Open", "High", "Low", "Close", "Volume"]:
        dp[c] = pd.to_numeric(dp[c], errors="coerce")
    dp = dp.dropna(subset=["Close"]).drop_duplicates("Date", keep="last").sort_values("Date").set_index("Date")
    dp = _adjust_splits(dp)

    dp["MA20"] = dp["Close"].rolling(20).mean()
    dp["MA60"] = dp["Close"].rolling(60).mean()
    dp["V5"] = dp["Volume"].rolling(5).mean()
    dp["EMA12"] = dp["Close"].ewm(span=12, adjust=False).mean()
    dp["EMA26"] = dp["Close"].ewm(span=26, adjust=False).mean()
    dp["MACD"] = dp["EMA12"] - dp["EMA26"]
    dp["MACD_Sig"] = dp["MACD"].ewm(span=9, adjust=False).mean()
    dp["MACD_Hist"] = dp["MACD"] - dp["MACD_Sig"]
    dp["Mom5"] = dp["Close"].pct_change(5) * 100.0
    dp["Mom20"] = dp["Close"].pct_change(20) * 100.0
    tr = pd.concat([
        dp["High"] - dp["Low"],
        (dp["High"] - dp["Close"].shift(1)).abs(),
        (dp["Low"] - dp["Close"].shift(1)).abs(),
    ], axis=1).max(axis=1)
    dp["ATR14"] = tr.rolling(14).mean()

    # 法人 5 日累積
    fi_5 = pd.Series(0.0, index=dp.index)
    it_5 = pd.Series(0.0, index=dp.index)
    if not df_inst.empty:
        di = df_inst.copy()
        di["net"] = pd.to_numeric(di["buy"], errors="coerce") - pd.to_numeric(di["sell"], errors="coerce")
        ip = di.pivot_table(index="date", columns="name", values="net", aggfunc="sum").fillna(0.0).sort_index()
        if "Foreign_Investor" in ip.columns:
            fi_5 = ip["Foreign_Investor"].rolling(5).sum().reindex(dp.index, method="ffill").fillna(0.0)
        if "Investment_Trust" in ip.columns:
            it_5 = ip["Investment_Trust"].rolling(5).sum().reindex(dp.index, method="ffill").fillna(0.0)

    # 融資 5 日張數 & 百分比 & 券資比
    m5_s = pd.Series(np.nan, index=dp.index)
    m5_pct_s = pd.Series(np.nan, index=dp.index)
    sr_s = pd.Series(np.nan, index=dp.index)
    if not df_margin.empty and "MarginPurchaseTodayBalance" in df_margin.columns:
        dm = df_margin.drop_duplicates("date", keep="last").sort_values("date").set_index("date")
        mb = pd.to_numeric(dm["MarginPurchaseTodayBalance"], errors="coerce")
        sb = pd.to_numeric(dm.get("ShortSaleTodayBalance", pd.Series(dtype=float)), errors="coerce")
        m5_s = mb.diff(5).reindex(dp.index, method="ffill")
        m5_pct_s = (mb.pct_change(5) * 100.0).reindex(dp.index, method="ffill")
        sr_s = (sb / mb.replace(0, np.nan) * 100.0).reindex(dp.index, method="ffill")

    # 月營收 YoY（依公佈日對齊，避免未來資料）
    rev_yoy_s = pd.Series(np.nan, index=dp.index)
    if not df_rev.empty and "revenue" in df_rev.columns:
        dr = df_rev.drop_duplicates("date", keep="last").sort_values("date").set_index("date")
        dr["rev"] = pd.to_numeric(dr["revenue"], errors="coerce")
        dr["yoy"] = dr["rev"].pct_change(12) * 100.0
        rev_yoy_s = dr["yoy"].reindex(dp.index, method="ffill")

    # 財報（毛利率、營益率、EPS YoY — 用財報日期+45天近似公告日避免 lookahead）
    gm_s = pd.Series(np.nan, index=dp.index)
    opm_s = pd.Series(np.nan, index=dp.index)
    eps_yoy_s = pd.Series(np.nan, index=dp.index)
    if not df_fs.empty and {"date", "type", "value"}.issubset(df_fs.columns):
        dfs = df_fs.copy()
        dfs["value"] = pd.to_numeric(dfs["value"], errors="coerce")
        dfs["avail_date"] = (pd.to_datetime(dfs["date"]) + pd.Timedelta(days=45)).dt.strftime("%Y-%m-%d")

        def _extract_ts(kw):
            sub = dfs[dfs["type"].astype(str).str.contains(kw, case=False, na=False)]
            if sub.empty:
                return pd.Series(dtype=float)
            return sub.groupby("avail_date")["value"].last().sort_index()

        rev_fs = _extract_ts("^Revenue$|營業收入")
        gp_fs = _extract_ts("GrossProfit|營業毛利")
        op_fs = _extract_ts("OperatingIncome|營業利益")
        eps_fs = _extract_ts("^EPS$|基本每股盈餘")
        if not rev_fs.empty and not gp_fs.empty:
            gm_s = (gp_fs / rev_fs.replace(0, np.nan) * 100.0).reindex(dp.index, method="ffill")
        if not rev_fs.empty and not op_fs.empty:
            opm_s = (op_fs / rev_fs.replace(0, np.nan) * 100.0).reindex(dp.index, method="ffill")
        if len(eps_fs) >= 5:
            ey = (eps_fs - eps_fs.shift(4)) / eps_fs.shift(4).abs().replace(0, np.nan) * 100.0
            eps_yoy_s = ey.reindex(dp.index, method="ffill")

    c_score = cfg["scoring"]
    c_status = cfg["status_thresholds"]
    nh_days = int(c_score["tech"].get("price_new_high_days", 60))
    status_map = sorted(
        [(c_status["strong_bull"], "強勢多頭"), (c_status["bull_bias"], "震盪偏多"),
         (c_status["weak_consolidation"], "弱勢盤整"), (c_status["bear_start"], "空頭啟動")],
        key=lambda x: x[0], reverse=True,
    )

    # 評估近 200 個交易日
    dates = list(dp.index)
    start_idx = max(nh_days + 1, len(dates) - 200)
    out = []
    for i in range(start_idx, len(dates)):
        dt = dates[i]
        row = dp.iloc[i]
        prev_hist = dp.iloc[i - 1]["MACD_Hist"]
        score = 50.0

        # 技術面
        if pd.notna(row["MA20"]) and pd.notna(row["MA60"]):
            if row["Close"] > row["MA20"] > row["MA60"]:
                score += c_score["tech"]["ma_bullish_score"]
            elif row["Close"] < row["MA20"] < row["MA60"]:
                score += c_score["tech"]["ma_bearish_score"]
        if pd.notna(row["MACD_Hist"]) and pd.notna(prev_hist):
            if row["MACD_Hist"] > 0 and prev_hist <= 0:
                score += c_score["tech"]["macd_cross_score"]
            elif row["MACD_Hist"] < 0:
                score += c_score["tech"]["macd_bear_score"]
        if pd.notna(row["V5"]) and row["V5"] > 0 and row["Volume"] > row["V5"] * c_score["tech"]["volume_breakout_multiplier"] and row["Close"] > row["Open"]:
            score += c_score["tech"]["volume_breakout_score"]
        recent_high = dp["High"].iloc[i - nh_days : i].max()
        if pd.notna(recent_high) and row["Close"] >= recent_high:
            score += c_score["tech"]["price_new_high_score"]
        if pd.notna(row["Mom5"]) and row["Mom5"] > c_score["tech"].get("momentum_5d_threshold", 8):
            score += c_score["tech"].get("momentum_5d_score", 10)
        if pd.notna(row["Mom20"]) and row["Mom20"] > c_score["tech"].get("momentum_20d_threshold", 15):
            score += c_score["tech"].get("momentum_20d_score", 15)

        # 法人面
        fi_v, it_v = fi_5.loc[dt], it_5.loc[dt]
        score += c_score["institutional"]["it_buy_score"] if it_v > 0 else c_score["institutional"]["it_sell_score"]
        score += c_score["institutional"]["foreign_buy_score"] if fi_v > 0 else c_score["institutional"]["foreign_sell_score"]
        if fi_v > 0 and it_v > 0:
            score += c_score["institutional"]["all_inst_agree_score"]

        # 融資面
        drop_pct_th = c_score["margin"].get("margin_drop_pct_threshold")
        surge_pct_th = c_score["margin"].get("margin_surge_pct_threshold")
        mp = m5_pct_s.loc[dt]
        m5v = m5_s.loc[dt]
        if pd.notna(mp) and drop_pct_th is not None and surge_pct_th is not None:
            if mp < drop_pct_th:
                score += c_score["margin"]["margin_drop_score"]
            elif mp > surge_pct_th:
                score += c_score["margin"]["margin_surge_score"]
        elif pd.notna(m5v):
            if m5v < c_score["margin"]["margin_drop_threshold"]:
                score += c_score["margin"]["margin_drop_score"]
            elif m5v > c_score["margin"].get("margin_surge_threshold", 2000):
                score += c_score["margin"]["margin_surge_score"]
        srv = sr_s.loc[dt]
        if pd.notna(srv) and srv > c_score["margin"]["short_ratio_threshold"]:
            score += c_score["margin"]["short_ratio_score"]

        # 基本面
        ry = rev_yoy_s.loc[dt]
        if pd.notna(ry):
            if ry > 0:
                score += c_score["fundamental"]["rev_yoy_growth_score"]
            elif ry < 0:
                score += c_score["fundamental"]["rev_yoy_drop_score"]
        ey = eps_yoy_s.loc[dt]
        if pd.notna(ey):
            if ey > 0:
                score += c_score["fundamental"].get("eps_yoy_growth_score", 10)
            elif ey < 0:
                score += c_score["fundamental"].get("eps_yoy_drop_score", -5)
        gm = gm_s.loc[dt]
        if pd.notna(gm) and gm > c_score["fundamental"]["gross_margin_threshold"]:
            score += c_score["fundamental"]["gross_margin_score"]
        opm = opm_s.loc[dt]
        if pd.notna(opm) and opm > c_score["fundamental"]["op_margin_threshold"]:
            score += c_score["fundamental"]["op_margin_score"]

        score = clamp(score)
        status = next((lbl for th, lbl in status_map if score >= th), "空頭啟動")
        out.append({"date": dt, "close": row["Close"], "atr14": row["ATR14"], "score": score, "status": status})

    res = pd.DataFrame(out).set_index("date")
    res["fwd_5"] = res["close"].pct_change(5).shift(-5) * 100.0
    res["fwd_20"] = res["close"].pct_change(20).shift(-20) * 100.0
    return res


def simulate_swing_strategy(df_res: pd.DataFrame, atr_mult: float) -> dict:
    """波段回測：格局=強勢多頭隔日開盤(以收盤近似)進場，格局轉弱(弱勢盤整/空頭啟動)或觸及移動 ATR 停損出場。"""
    in_pos = False
    entry_price = 0.0
    peak_price = 0.0
    equity = 1.0
    eq_curve = []
    trades = []

    for i in range(len(df_res)):
        row = df_res.iloc[i]
        price = float(row["close"])
        atr = float(row["atr14"]) if pd.notna(row["atr14"]) else price * 0.02
        st = row["status"]

        if not in_pos:
            if st == "強勢多頭":
                in_pos = True
                entry_price = price
                peak_price = price
        else:
            peak_price = max(peak_price, price)
            stop_price = peak_price - atr_mult * atr
            if price < stop_price or st in ("弱勢盤整", "空頭啟動"):
                ret = (price - entry_price) / entry_price
                equity *= (1.0 + ret)
                trades.append(ret * 100.0)
                in_pos = False

        cur_eq = equity * (price / entry_price) if in_pos else equity
        eq_curve.append(cur_eq)

    if in_pos:
        ret = (float(df_res.iloc[-1]["close"]) - entry_price) / entry_price
        equity *= (1.0 + ret)
        trades.append(ret * 100.0)

    eq_s = pd.Series(eq_curve)
    mdd = ((eq_s / eq_s.cummax()) - 1.0).min() * 100.0 if not eq_s.empty else 0.0
    bh = (float(df_res.iloc[-1]["close"]) / float(df_res.iloc[0]["close"]) - 1.0) * 100.0
    win_rate = (sum(1 for t in trades if t > 0) / len(trades) * 100.0) if trades else 0.0
    return {
        "total_ret": (equity - 1.0) * 100.0,
        "mdd": mdd,
        "bh_ret": bh,
        "trades": len(trades),
        "win_rate": win_rate,
    }


def run_stock_scoring_backtest():
    print("\n" + "=" * 70)
    print("  📈 Part B：個股／族群多因子評分 1 年回測（OLD vs NEW）")
    print("=" * 70)

    new_cfg_global = json.loads(Path("config.json").read_text(encoding="utf-8"))
    sd_price = (datetime.now(TW_TZ) - timedelta(days=540)).strftime("%Y-%m-%d")
    sd_fs = (datetime.now(TW_TZ) - timedelta(days=900)).strftime("%Y-%m-%d")

    sample_stocks = [
        ("2330", "台積電(半導體上游)"),
        ("2382", "廣達(AI伺服器代工)"),
        ("2408", "南亞科(記憶體)"),
        ("0050", "元大台灣50(ETF)"),
        ("00631L", "正2(Leveraged_ETF)"),
    ]

    all_old = []
    all_new = []

    print(f"\n{'標的':<18} {'版':<4} {'強多%':>6} {'偏多%':>6} {'盤整%':>6} {'空頭%':>6} | {'策略報酬':>8} {'最大回撤':>8} {'交易數':>5} {'勝率':>6} {'買持':>8}")
    print("-" * 98)

    for sid, label in sample_stocks:
        df_p = fetch_finmind("TaiwanStockPrice", sd_price, sid)
        if df_p.empty:
            print(f"⚠️ {sid} 無法取得股價，跳過")
            continue
        df_inst = fetch_finmind("TaiwanStockInstitutionalInvestorsBuySell", sd_price, sid)
        df_margin = fetch_finmind("TaiwanStockMarginPurchaseShortSale", sd_price, sid)
        df_rev = fetch_finmind("TaiwanStockMonthRevenue", sd_fs, sid)
        df_fs = fetch_finmind("TaiwanStockFinancialStatements", sd_fs, sid)

        cfg_old = merge_cfg(OLD_CONFIG, OLD_GROUP_OVERRIDES.get(sid, {}))
        cfg_new = merge_cfg(new_cfg_global, get_new_overrides_for_sid(sid))

        res_old = score_stock_series(df_p, df_inst, df_margin, df_rev, df_fs, cfg_old)
        res_new = score_stock_series(df_p, df_inst, df_margin, df_rev, df_fs, cfg_new)
        all_old.append(res_old)
        all_new.append(res_new)

        for ver, rdf, atr_m in [("OLD", res_old, 1.5), ("NEW", res_new, 1.8)]:
            vc = rdf["status"].value_counts(normalize=True) * 100.0
            sb = vc.get("強勢多頭", 0.0)
            bb = vc.get("震盪偏多", 0.0)
            wc = vc.get("弱勢盤整", 0.0)
            br = vc.get("空頭啟動", 0.0)
            sim = simulate_swing_strategy(rdf, atr_m)
            print(
                f"{label:<18} {ver:<4} {sb:5.1f}% {bb:5.1f}% {wc:5.1f}% {br:5.1f}% | "
                f"{sim['total_ret']:+7.1f}% {sim['mdd']:+7.1f}% {sim['trades']:5d} {sim['win_rate']:5.1f}% {sim['bh_ret']:+7.1f}%"
            )

    # 彙總所有代表股的格局對應未來報酬
    print("\n【五檔代表股彙總：各格局未來 +5日 / +20日平均報酬與勝率】")
    for ver, dfs in [("OLD", all_old), ("NEW", all_new)]:
        comb = pd.concat(dfs)
        print(f"\n  [{ver}] 總樣本數 {len(comb)} 筆：")
        bull_r20 = bear_r20 = None
        for st in ["強勢多頭", "震盪偏多", "弱勢盤整", "空頭啟動"]:
            sub = comb[comb["status"] == st]
            if len(sub) == 0:
                print(f"    {st:<8} 佔比:  0.0% (0筆)")
                continue
            r5 = sub["fwd_5"].mean()
            r20 = sub["fwd_20"].mean()
            w20 = (sub["fwd_20"] > 0).mean() * 100.0
            if st == "強勢多頭":
                bull_r20 = r20
            if st == "空頭啟動":
                bear_r20 = r20
            print(f"    {st:<8} 佔比:{len(sub)/len(comb)*100:5.1f}% ({len(sub):4d}筆) | +5日:{r5:+6.2f}% | +20日:{r20:+6.2f}% (勝率 {w20:5.1f}%)")
        if bull_r20 is not None and bear_r20 is not None:
            print(f"    👉 多空 +20日報酬價差（強勢多頭 − 空頭啟動）：{bull_r20 - bear_r20:+.2f}%")


if __name__ == "__main__":
    run_market_sentiment_backtest()
    run_stock_scoring_backtest()
