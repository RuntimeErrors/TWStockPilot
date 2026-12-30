"""
technical_indicators.py
TWStockPilot 共用技術分析計算引擎（供大盤 market_sentiment.py 與個股 industry_analyzer.py 共用）

支援項目：
1. 均線群：MA5 / MA10 / MA20 / MA60 / MA120 / MA240
2. 經典動能與震盪指標：
   - MACD (12, 26, 9)：DIF / DEA / 柱狀體、黃金／死亡交叉、柱體翻紅／翻綠
   - KD (9, 3, 3)：台灣市場標準遞迴公式、黃金／死亡交叉、超買(>80)／超賣(<20)區間
   - RSI (14)：Wilder EMA
   - 布林通道 (20, 2σ)：上／中／下軌、%B 位置、帶寬 (Bandwidth%) 與低波動壓縮 (Squeeze)
3. 支撐壓力與量價結構：
   - 透過 scipy argrelextrema 偵測近 120 日波段支撐位與壓力位及距離百分比
   - 成交量比（vs 5日均量）與價量狀態判定
4. 頂背離／底背離偵測：
   - 自動比對近期波段高低點與 RSI14 / MACD 柱狀體，偵測近期確認之頂背離與底背離
"""

from typing import Any, Optional

import numpy as np
import pandas as pd
from scipy.signal import argrelextrema

MA_WINDOWS = (5, 10, 20, 60, 120, 240)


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


def compute_kd(df: pd.DataFrame, period: int = 9) -> tuple[pd.Series, pd.Series]:
    """計算台灣市場標準 KD (9, 3, 3) 指標（K/D 初始值 50，平滑係數 1/3）。"""
    low_n = df["Low"].rolling(period).min()
    high_n = df["High"].rolling(period).max()
    denom = (high_n - low_n).replace(0, np.nan)
    rsv = ((df["Close"] - low_n) / denom * 100.0).clip(0.0, 100.0)

    k_vals = np.full(len(df), np.nan, dtype=float)
    d_vals = np.full(len(df), np.nan, dtype=float)
    k_prev = 50.0
    d_prev = 50.0
    rsv_arr = rsv.to_numpy()
    for i, rv in enumerate(rsv_arr):
        if np.isnan(rv):
            continue
        k_cur = (2.0 / 3.0) * k_prev + (1.0 / 3.0) * rv
        d_cur = (2.0 / 3.0) * d_prev + (1.0 / 3.0) * k_cur
        k_vals[i] = k_cur
        d_vals[i] = d_cur
        k_prev = k_cur
        d_prev = d_cur

    return pd.Series(k_vals, index=df.index), pd.Series(d_vals, index=df.index)


def compute_technical_indicators(df: pd.DataFrame) -> pd.DataFrame:
    """在 OHLCV DataFrame 上計算完整技術指標並回傳副本。"""
    out = df.copy()
    for col in ["Open", "High", "Low", "Close", "Volume"]:
        if col in out.columns:
            out[col] = pd.to_numeric(out[col], errors="coerce")

    # 1. 均線群
    for w in MA_WINDOWS:
        out[f"MA{w}"] = out["Close"].rolling(w).mean()

    # 2. 布林通道 (20, 2σ)
    out["STD20"] = out["Close"].rolling(20).std()
    out["BB_Upper"] = out["MA20"] + 2.0 * out["STD20"]
    out["BB_Lower"] = out["MA20"] - 2.0 * out["STD20"]
    bb_span = (out["BB_Upper"] - out["BB_Lower"]).replace(0, np.nan)
    out["BB_PctB"] = (out["Close"] - out["BB_Lower"]) / bb_span
    out["BB_Width"] = (out["BB_Upper"] - out["BB_Lower"]) / out["MA20"].replace(0, np.nan) * 100.0
    # 帶寬在過去 120 日的百分位（< 20% 視為壓縮蓄勢 Squeeze）
    out["BB_Width_PctRank"] = (
        out["BB_Width"]
        .rolling(120, min_periods=30)
        .apply(lambda x: float((x <= x.iloc[-1]).mean() * 100.0), raw=False)
    )

    # 3. RSI14 (Wilder EMA)
    delta = out["Close"].diff()
    gain = delta.where(delta > 0, 0.0).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    loss = (-delta.where(delta < 0, 0.0)).ewm(alpha=1.0 / 14.0, adjust=False).mean()
    out["RSI14"] = 100.0 - (100.0 / (1.0 + gain / loss.replace(0, np.nan)))

    # 4. MACD (12, 26, 9)
    out["EMA12"] = out["Close"].ewm(span=12, adjust=False).mean()
    out["EMA26"] = out["Close"].ewm(span=26, adjust=False).mean()
    out["MACD"] = out["EMA12"] - out["EMA26"]
    out["MACD_Signal"] = out["MACD"].ewm(span=9, adjust=False).mean()
    out["MACD_Hist"] = out["MACD"] - out["MACD_Signal"]

    # 5. KD (9, 3, 3)
    out["K9"], out["D9"] = compute_kd(out, period=9)

    # 6. ATR14 與 ADX / DMI (14)
    tr = pd.concat(
        [
            out["High"] - out["Low"],
            (out["High"] - out["Close"].shift(1)).abs(),
            (out["Low"] - out["Close"].shift(1)).abs(),
        ],
        axis=1,
    ).max(axis=1)
    out["ATR14"] = tr.rolling(14).mean()

    up_move = out["High"].diff()
    down_move = -out["Low"].diff()
    plus_dm = up_move.where((up_move > down_move) & (up_move > 0), 0.0)
    minus_dm = down_move.where((down_move > up_move) & (down_move > 0), 0.0)
    tr_s = tr.ewm(alpha=1.0 / 14.0, adjust=False).mean().replace(0, np.nan)
    out["Plus_DI14"] = 100.0 * plus_dm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / tr_s
    out["Minus_DI14"] = 100.0 * minus_dm.ewm(alpha=1.0 / 14.0, adjust=False).mean() / tr_s
    di_sum = (out["Plus_DI14"] + out["Minus_DI14"]).replace(0, np.nan)
    dx = 100.0 * (out["Plus_DI14"] - out["Minus_DI14"]).abs() / di_sum
    out["ADX14"] = dx.ewm(alpha=1.0 / 14.0, adjust=False).mean()

    # 7. 量比
    if "Volume" in out.columns:
        out["Vol_MA5"] = out["Volume"].rolling(5).mean()
        out["Vol_MA20"] = out["Volume"].rolling(20).mean()
        out["Vol_Ratio5"] = out["Volume"] / out["Vol_MA5"].replace(0, np.nan)
    else:
        out["Vol_MA5"] = np.nan
        out["Vol_MA20"] = np.nan
        out["Vol_Ratio5"] = np.nan

    return out


def detect_support_resistance(df: pd.DataFrame, lookback: int = 120, order: int = 8) -> dict:
    """偵測波段支撐與壓力位，回傳最接近現價的壓力／支撐及其距離百分比。"""
    sub = df.tail(lookback)
    if len(sub) < 20:
        return {"support": None, "support_dist_pct": None, "resistance": None, "resistance_dist_pct": None}

    close = float(sub["Close"].iloc[-1])
    highs = sub["High"].to_numpy()
    lows = sub["Low"].to_numpy()

    eff_order = min(order, max(2, len(sub) // 6))
    peak_idx = argrelextrema(highs, np.greater_equal, order=eff_order)[0]
    trough_idx = argrelextrema(lows, np.less_equal, order=eff_order)[0]

    # 找最接近現價的上方壓力與下方支撐
    cand_res = [float(highs[i]) for i in peak_idx if highs[i] > close * 1.003]
    cand_sup = [float(lows[i]) for i in trough_idx if lows[i] < close * 0.997]

    resistance = min(cand_res) if cand_res else _r(sub["High"].tail(60).max(), 2)
    support = max(cand_sup) if cand_sup else _r(sub["Low"].tail(60).min(), 2)

    res_dist = _r((resistance - close) / close * 100.0, 2) if resistance and close else None
    sup_dist = _r((close - support) / close * 100.0, 2) if support and close else None

    return {
        "support": _r(support, 2),
        "support_dist_pct": sup_dist,
        "resistance": _r(resistance, 2),
        "resistance_dist_pct": res_dist,
    }


def detect_divergences(df: pd.DataFrame, lookback: int = 50, order: int = 3, max_age: int = 8) -> list[dict]:
    """
    偵測近期確認之 RSI14 / MACD 頂背離與底背離：
    - 底背離 (Bullish)：價格破低 (p2 < p1 * 0.995)，但指標低點墊高
    - 頂背離 (Bearish)：價格創高 (p2 > p1 * 1.005)，但指標高點降低
    僅回報第二個極值點距最新 K 線 <= max_age 根的近期有效背離。
    """
    sub = df.tail(lookback).reset_index(drop=True)
    n = len(sub)
    if n < 20 or "RSI14" not in sub.columns or "MACD_Hist" not in sub.columns:
        return []

    lows = sub["Low"].to_numpy()
    highs = sub["High"].to_numpy()
    rsi = sub["RSI14"].to_numpy()
    hist = sub["MACD_Hist"].to_numpy()

    troughs = argrelextrema(lows, np.less_equal, order=order)[0]
    peaks = argrelextrema(highs, np.greater_equal, order=order)[0]

    # 也允許最後 1~2 根尚未形成右側完整極值但明顯已反彈/回落時納入比較
    divergences: list[dict] = []

    # 1. 檢查底背離（取最近兩個波段低點，距離至少 5 根 K 線）
    if len(troughs) >= 2:
        t2 = int(troughs[-1])
        prev_cands = [int(t) for t in troughs[:-1] if t2 - t >= 5]
        if prev_cands and (n - 1 - t2) <= max_age:
            t1 = prev_cands[-1]
            p1, p2 = float(lows[t1]), float(lows[t2])
            if p2 < p1 * 0.995:
                # RSI 底背離
                r1, r2 = rsi[t1], rsi[t2]
                if not np.isnan(r1) and not np.isnan(r2) and r2 > r1 + 2.5 and r1 < 45:
                    divergences.append({
                        "indicator": "RSI",
                        "type": "bullish_divergence",
                        "direction": "bull",
                        "severity": "high",
                        "title": "RSI 底背離（止跌反彈訊號）",
                        "detail": f"低點下移 ({p1:,.1f}→{p2:,.1f}) 但 RSI 墊高 ({r1:.1f}→{r2:.1f})",
                    })
                # MACD 柱體底背離
                h1, h2 = hist[t1], hist[t2]
                if not np.isnan(h1) and not np.isnan(h2) and h1 < 0 and h2 > h1 * 0.85 and h2 > h1:
                    divergences.append({
                        "indicator": "MACD",
                        "type": "bullish_divergence",
                        "direction": "bull",
                        "severity": "high",
                        "title": "MACD 底背離（空頭動能衰竭）",
                        "detail": f"低點下移 ({p1:,.1f}→{p2:,.1f}) 但 MACD 柱體收斂 ({h1:.2f}→{h2:.2f})",
                    })

    # 2. 檢查頂背離（取最近兩個波段高點，距離至少 5 根 K 線）
    if len(peaks) >= 2:
        k2 = int(peaks[-1])
        prev_cands = [int(k) for k in peaks[:-1] if k2 - k >= 5]
        if prev_cands and (n - 1 - k2) <= max_age:
            k1 = prev_cands[-1]
            p1, p2 = float(highs[k1]), float(highs[k2])
            if p2 > p1 * 1.005:
                # RSI 頂背離
                r1, r2 = rsi[k1], rsi[k2]
                if not np.isnan(r1) and not np.isnan(r2) and r2 < r1 - 2.5 and r1 > 55:
                    divergences.append({
                        "indicator": "RSI",
                        "type": "bearish_divergence",
                        "direction": "bear",
                        "severity": "high",
                        "title": "RSI 頂背離（高檔轉弱警戒）",
                        "detail": f"高點創高 ({p1:,.1f}→{p2:,.1f}) 但 RSI 走低 ({r1:.1f}→{r2:.1f})",
                    })
                # MACD 柱體頂背離
                h1, h2 = hist[k1], hist[k2]
                if not np.isnan(h1) and not np.isnan(h2) and h1 > 0 and h2 < h1 * 0.85 and h2 < h1:
                    divergences.append({
                        "indicator": "MACD",
                        "type": "bearish_divergence",
                        "direction": "bear",
                        "severity": "high",
                        "title": "MACD 頂背離（多頭動能背離）",
                        "detail": f"高點創高 ({p1:,.1f}→{p2:,.1f}) 但 MACD 柱體縮減 ({h1:.2f}→{h2:.2f})",
                    })

    return divergences


def compute_weekly_trend(df: pd.DataFrame) -> dict:
    """將日 K 重取樣為週 K（週五收盤），計算週 MA10/MA20 與週 KD(9,3,3) 作為大週期濾網。"""
    if df is None or len(df) < 60:
        return {"status": "資料不足", "tone": "neutral", "ma20": None, "above_ma20": None, "k": None, "d": None}

    wdf = df.copy()
    if "Date" in wdf.columns:
        wdf["_dt"] = pd.to_datetime(wdf["Date"], errors="coerce")
        wdf = wdf.dropna(subset=["_dt"]).set_index("_dt")
    elif not isinstance(wdf.index, pd.DatetimeIndex):
        wdf.index = pd.to_datetime(wdf.index, errors="coerce")
        wdf = wdf[wdf.index.notna()]

    if len(wdf) < 60:
        return {"status": "資料不足", "tone": "neutral", "ma20": None, "above_ma20": None, "k": None, "d": None}

    weekly = pd.DataFrame({
        "Open": wdf["Open"].resample("W-FRI").first(),
        "High": wdf["High"].resample("W-FRI").max(),
        "Low": wdf["Low"].resample("W-FRI").min(),
        "Close": wdf["Close"].resample("W-FRI").last(),
    }).dropna(subset=["Close"])

    if len(weekly) < 21:
        return {"status": "資料不足", "tone": "neutral", "ma20": None, "above_ma20": None, "k": None, "d": None}

    weekly["MA10"] = weekly["Close"].rolling(10).mean()
    weekly["MA20"] = weekly["Close"].rolling(20).mean()
    wk, wd = compute_kd(weekly, period=9)
    weekly["K9"], weekly["D9"] = wk, wd

    last = weekly.iloc[-1]
    prev = weekly.iloc[-2]
    c = float(last["Close"])
    m10 = _r(last["MA10"], 2)
    m20 = _r(last["MA20"], 2)
    prev_m20 = _r(prev["MA20"], 2)
    kv, dv = _r(last["K9"], 1), _r(last["D9"], 1)

    above_m20 = (c >= m20) if m20 is not None else None
    slope_up = (m20 >= prev_m20) if (m20 is not None and prev_m20 is not None) else None

    if m10 is not None and m20 is not None:
        if c > m10 > m20 and (kv is None or dv is None or kv >= dv):
            status, tone = "週線多頭", "bull"
        elif c >= m20:
            status, tone = "週線偏多整理", "bull"
        elif c < m10 < m20:
            status, tone = "週線空頭", "bear"
        else:
            status, tone = "週線轉弱", "bear"
    else:
        status, tone = "週線中性", "neutral"

    return {
        "status": status,
        "tone": tone,
        "close": _r(c, 2),
        "ma10": m10,
        "ma20": m20,
        "above_ma20": above_m20,
        "slope_up": slope_up,
        "k": kv,
        "d": dv,
    }


def detect_breakdown_structure(
    df: pd.DataFrame,
    divs: list[dict],
    adx_info: dict,
    lookback: int = 100,
) -> tuple[dict, list[dict]]:
    """
    偵測大盤／個股線圖『破底／逼近前低／破底翻（假破底）』與道氏高低點結構，
    並同步產出近 120 根 K 線上的破底與破底翻歷史標記（供 Lightweight Charts 疊加顯示）。
    """
    empty_res = {
        "state": "unknown",
        "label": "—",
        "tone": "neutral",
        "dow_structure": "—",
        "ref_low": None,
        "ref_low_date": None,
        "ref_high": None,
        "dist_to_low_pct": None,
        "broke_20d_low": False,
        "broke_60d_low": False,
        "days_below": 0,
        "vol_confirm": False,
        "has_bull_div": False,
        "detail": "",
    }
    if df is None or len(df) < 35:
        return empty_res, []

    sub = df.tail(lookback).reset_index(drop=True)
    n = len(sub)
    has_date = "Date" in sub.columns
    dates = [str(x) for x in sub["Date"].tolist()] if has_date else [str(i) for i in range(n)]

    highs = sub["High"].to_numpy(dtype=float)
    lows = sub["Low"].to_numpy(dtype=float)
    closes = sub["Close"].to_numpy(dtype=float)
    opens = sub["Open"].to_numpy(dtype=float)

    curr_close = float(closes[-1])
    curr_low = float(lows[-1])
    curr_high = float(highs[-1])
    curr_open = float(opens[-1])
    curr_atr = float(sub["ATR14"].iloc[-1]) if ("ATR14" in sub.columns and pd.notna(sub["ATR14"].iloc[-1])) else (curr_close * 0.015)
    curr_vr = float(sub["Vol_Ratio5"].iloc[-1]) if ("Vol_Ratio5" in sub.columns and pd.notna(sub["Vol_Ratio5"].iloc[-1])) else None

    # 1) 嚴格以最近 5 根以前的歷史區間尋找『關鍵波段前低』與『波段前高』，避免最新幾日自己干擾支撐位
    prior_end = max(15, n - 5)
    prior_lows = lows[:prior_end]
    prior_highs = highs[:prior_end]
    ord_p = min(5, max(2, len(prior_lows) // 10))
    troughs_p = argrelextrema(prior_lows, np.less_equal, order=ord_p)[0]
    peaks_p = argrelextrema(prior_highs, np.greater_equal, order=ord_p)[0]

    if len(troughs_p) > 0:
        ref_low_idx = int(troughs_p[-1])
        ref_low = float(prior_lows[ref_low_idx])
        ref_low_date = dates[ref_low_idx]
    else:
        ref_low_idx = int(np.argmin(prior_lows[-40:])) + max(0, len(prior_lows) - 40)
        ref_low = float(prior_lows[ref_low_idx])
        ref_low_date = dates[ref_low_idx]

    if len(peaks_p) > 0:
        ref_high = float(prior_highs[int(peaks_p[-1])])
    else:
        ref_high = float(np.max(prior_highs[-40:]))

    # 2) 道氏高低點結構（近 90 根的最近兩個波峰與波谷）
    all_troughs = argrelextrema(lows, np.less_equal, order=ord_p)[0]
    all_peaks = argrelextrema(highs, np.greater_equal, order=ord_p)[0]
    dow_structure = "區間震盪"
    if len(all_peaks) >= 2 and len(all_troughs) >= 2:
        hh = highs[all_peaks[-1]] > highs[all_peaks[-2]] * 1.003
        lh = highs[all_peaks[-1]] < highs[all_peaks[-2]] * 0.997
        hl = lows[all_troughs[-1]] > lows[all_troughs[-2]] * 1.003
        ll = lows[all_troughs[-1]] < lows[all_troughs[-2]] * 0.997
        if hh and hl:
            dow_structure = "多頭結構 (HH+HL)"
        elif lh and ll:
            dow_structure = "空頭結構 (LH+LL)"
        elif lh and hl:
            dow_structure = "三角收斂 (LH+HL)"
        elif hh and ll:
            dow_structure = "擴張震盪 (HH+LL)"

    # 3) 20 日 / 60 日新低判定（對比前一日以前的區間低點）
    low_20_prev = float(np.min(lows[max(0, n - 21) : n - 1])) if n > 21 else ref_low
    low_60_prev = float(np.min(lows[max(0, n - 61) : n - 1])) if n > 61 else ref_low
    broke_20d_low = curr_close < low_20_prev
    broke_60d_low = curr_close < low_60_prev

    # 4) 破底／假破底（破底翻）／逼近前低分類
    dist_to_low_pct = (curr_close - ref_low) / ref_low * 100.0 if ref_low > 0 else 0.0
    # 動態有效跌破門檻（0.5% ~ 1.2%，依 ATR 波動自適應）
    min_break_pct = max(0.50, min(1.20, (curr_atr / curr_close * 100.0) * 0.35)) if curr_close > 0 else 0.50

    # 連續收盤在 ref_low 之下的天數
    days_below = 0
    for c_v in reversed(closes):
        if c_v < ref_low:
            days_below += 1
        else:
            break

    # 過去 1~5 個交易日是否曾跌破 ref_low
    recent_5_lows = lows[max(0, n - 6) : n - 1]
    recent_5_closes = closes[max(0, n - 6) : n - 1]
    dipped_recently = bool(
        (len(recent_5_lows) > 0 and np.min(recent_5_lows) < ref_low * 0.998)
        or (len(recent_5_closes) > 0 and np.min(recent_5_closes) < ref_low)
    )

    body = abs(curr_close - curr_open)
    lower_shadow = min(curr_open, curr_close) - curr_low
    day_range = max(1e-9, curr_high - curr_low)
    close_pos = (curr_close - curr_low) / day_range  # 0=收最低, 1=收最高
    long_lower_shadow = (curr_low < ref_low * 0.998) and (curr_close >= ref_low) and (lower_shadow >= max(body * 1.2, day_range * 0.35))

    vol_confirm = bool(curr_vr is not None and curr_vr >= 1.3 and close_pos <= 0.35)
    has_bull_div = any(d.get("direction") == "bull" for d in (divs or []))
    adx_val = adx_info.get("adx") if adx_info else None

    if (dipped_recently and curr_close >= ref_low and dist_to_low_pct <= 4.5) or long_lower_shadow:
        state = "spring"
        label = "⚡ 疑似破底翻"
        tone = "bull"
        reason = "當日長下影線收腳站回前低" if long_lower_shadow else "近5日破低後收盤重新站回前低之上"
        detail = f"{reason}（前低 {ref_low:,.1f} / {ref_low_date}，現距 {dist_to_low_pct:+.1f}%）"
    elif dist_to_low_pct <= -min_break_pct:
        state = "confirmed_breakdown"
        tone = "bear"
        risk_notes = []
        if vol_confirm:
            risk_notes.append("放量長黑灌破")
        if broke_60d_low:
            risk_notes.append("創60日新低")
        if adx_val is not None and adx_val >= 25:
            risk_notes.append(f"ADX={adx_val:.0f}趨勢加速")
        if has_bull_div:
            risk_notes.append("但出現底背離(留意反彈)")
        if has_bull_div and not vol_confirm:
            label = "🔻 破底(背離觀察)"
        else:
            label = "🚨 確認破底"
        extra = "・".join(risk_notes) if risk_notes else f"連續 {days_below} 日收低於前低"
        detail = f"收盤 {curr_close:,.1f} 跌破前低 {ref_low:,.1f} ({dist_to_low_pct:.1f}%)｜{extra}"
    elif curr_close < ref_low or (curr_low < ref_low * 0.998 and close_pos < 0.4):
        state = "initial_break"
        label = "🔻 初破前低"
        tone = "bear"
        detail = f"測試跌破前低 {ref_low:,.1f} ({dist_to_low_pct:+.1f}%)，待觀察次日能否站回以辨真假破底"
    elif dist_to_low_pct <= 2.0:
        state = "testing_support"
        label = "🟡 逼近前低警戒"
        tone = "neutral"
        detail = f"距前波段低點 {ref_low:,.1f} ({ref_low_date}) 僅 +{dist_to_low_pct:.1f}%，密切觀察支撐防守"
    elif curr_close > ref_high * 1.002:
        state = "breakout_high"
        label = "🚀 突破前高"
        tone = "bull"
        detail = f"站上前波段高點 {ref_high:,.1f}，距前低支撐 +{dist_to_low_pct:.1f}%"
    else:
        state = "healthy"
        label = "🟢 守穩前低"
        tone = "bull"
        detail = f"位於前波段低點 {ref_low:,.1f} ({ref_low_date}) 上方 +{dist_to_low_pct:.1f}%"

    # 5) 掃描近 120 根歷史 K 線，標記顯著的『🔻破底』與『⚡破底翻』點位（含冷卻期 8 根防過度雜訊）
    chart_markers: list[dict] = []
    scan = df.tail(140).reset_index(drop=True)
    sn = len(scan)
    if sn >= 30 and "Date" in scan.columns:
        s_lows = scan["Low"].to_numpy(dtype=float)
        s_closes = scan["Close"].to_numpy(dtype=float)
        s_dates = [str(x) for x in scan["Date"].tolist()]
        last_bd_i = -99
        last_sp_i = -99
        for i in range(25, sn):
            prev_20_low = float(np.min(s_lows[i - 20 : i]))
            prev_c = float(s_closes[i - 1])
            c_i = float(s_closes[i])
            l_i = float(s_lows[i])
            # 確認破底：前日仍在 20 日前低之上，當日收盤明顯跌破 >0.5%
            if prev_c >= prev_20_low and c_i < prev_20_low * 0.995 and (i - last_bd_i >= 8):
                chart_markers.append({
                    "time": s_dates[i],
                    "position": "belowBar",
                    "color": "#ef4444",
                    "shape": "arrowDown",
                    "text": "破底",
                })
                last_bd_i = i
            # 破底翻：當日盤中破前 20 日低但收盤強勢站回，或前 1~3 日跌破後當日站回
            elif (
                (l_i < prev_20_low * 0.997 and c_i >= prev_20_low * 1.001)
                or (prev_c < prev_20_low and c_i >= prev_20_low * 1.002 and i - last_bd_i <= 5)
            ) and (i - last_sp_i >= 8):
                chart_markers.append({
                    "time": s_dates[i],
                    "position": "belowBar",
                    "color": "#22c55e",
                    "shape": "arrowUp",
                    "text": "破底翻",
                })
                last_sp_i = i

    res = {
        "state": state,
        "label": label,
        "tone": tone,
        "dow_structure": dow_structure,
        "ref_low": _r(ref_low, 2),
        "ref_low_date": ref_low_date,
        "ref_high": _r(ref_high, 2),
        "dist_to_low_pct": _r(dist_to_low_pct, 2),
        "broke_20d_low": bool(broke_20d_low),
        "broke_60d_low": bool(broke_60d_low),
        "days_below": int(days_below),
        "vol_confirm": vol_confirm,
        "has_bull_div": has_bull_div,
        "detail": detail,
    }
    return res, chart_markers


def extract_ta_summary(
    df_ind: pd.DataFrame,
    name: str = "",
    symbol: str = "",
    include_chart_history: bool = True,
    chart_bars: int = 180,
) -> dict:
    """從已計算指標的 DataFrame 萃取結構化技術分析摘要、事件訊號與圖表序列。"""
    curr = df_ind.iloc[-1]
    prev = df_ind.iloc[-2] if len(df_ind) >= 2 else curr
    close = float(curr["Close"])
    open_p = float(curr["Open"]) if pd.notna(curr["Open"]) else close

    ta_signals: list[dict] = []
    prefix = f"{name} " if name else ""

    # ── 1. MACD ──
    dif = _r(curr["MACD"], 2)
    dea = _r(curr["MACD_Signal"], 2)
    hist = _r(curr["MACD_Hist"], 2)
    prev_hist = _r(prev["MACD_Hist"], 2)
    macd_cross = None
    if hist is not None and prev_hist is not None:
        if prev_hist <= 0 and hist > 0:
            macd_cross = "golden"
            ta_signals.append({
                "index_name": name,
                "symbol": symbol,
                "type": "macd_golden_cross",
                "direction": "bull",
                "severity": "medium",
                "ma": "MACD",
                "title": f"{prefix}MACD 黃金交叉",
                "detail": f"柱狀體由負翻正 ({prev_hist:+.2f} → {hist:+.2f})",
            })
        elif prev_hist >= 0 and hist < 0:
            macd_cross = "death"
            ta_signals.append({
                "index_name": name,
                "symbol": symbol,
                "type": "macd_death_cross",
                "direction": "bear",
                "severity": "medium",
                "ma": "MACD",
                "title": f"{prefix}MACD 死亡交叉",
                "detail": f"柱狀體由正翻負 ({prev_hist:+.2f} → {hist:+.2f})",
            })
    macd_status = "翻多金叉" if macd_cross == "golden" else (
        "翻空死叉" if macd_cross == "death" else (
            "多方紅柱" if (hist is not None and hist > 0) else "空方綠柱"
        )
    )
    macd_info = {"dif": dif, "dea": dea, "hist": hist, "cross": macd_cross, "status": macd_status}

    # ── 2. KD (9, 3, 3) ──
    k_val = _r(curr["K9"], 1)
    d_val = _r(curr["D9"], 1)
    prev_k = _r(prev["K9"], 1)
    prev_d = _r(prev["D9"], 1)
    kd_cross = None
    if None not in (k_val, d_val, prev_k, prev_d):
        if prev_k <= prev_d and k_val > d_val:
            kd_cross = "golden"
            if k_val < 50:
                ta_signals.append({
                    "index_name": name,
                    "symbol": symbol,
                    "type": "kd_golden_cross",
                    "direction": "bull",
                    "severity": "high" if k_val <= 25 else "medium",
                    "ma": "KD",
                    "title": f"{prefix}KD 低檔黃金交叉",
                    "detail": f"K({k_val}) 上穿 D({d_val})",
                })
        elif prev_k >= prev_d and k_val < d_val:
            kd_cross = "death"
            if k_val > 50:
                ta_signals.append({
                    "index_name": name,
                    "symbol": symbol,
                    "type": "kd_death_cross",
                    "direction": "bear",
                    "severity": "high" if k_val >= 75 else "medium",
                    "ma": "KD",
                    "title": f"{prefix}KD 高檔死亡交叉",
                    "detail": f"K({k_val}) 跌破 D({d_val})",
                })

    if k_val is None:
        kd_zone = "—"
    elif k_val >= 80:
        kd_zone = "超買鈍化" if (d_val is not None and d_val >= 80) else "高檔超買"
    elif k_val <= 20:
        kd_zone = "超賣鈍化" if (d_val is not None and d_val <= 20) else "低檔超賣"
    else:
        kd_zone = "中性區間"
    kd_info = {"k": k_val, "d": d_val, "cross": kd_cross, "zone": kd_zone}

    # ── 3. 布林通道 (BB 20, 2σ) ──
    bb_up = _r(curr["BB_Upper"], 2)
    bb_mid = _r(curr["MA20"], 2)
    bb_lo = _r(curr["BB_Lower"], 2)
    pct_b = _r(curr["BB_PctB"], 2)
    bw = _r(curr["BB_Width"], 2)
    bw_rank = _r(curr["BB_Width_PctRank"], 1)
    squeeze = bool(bw_rank is not None and bw_rank <= 20.0)

    if pct_b is None:
        bb_status = "—"
    elif pct_b >= 1.0:
        bb_status = "突破上軌"
    elif pct_b <= 0.0:
        bb_status = "跌破下軌"
    elif squeeze:
        bb_status = "帶寬壓縮(變盤前兆)"
    elif pct_b >= 0.7:
        bb_status = "上軌偏強"
    elif pct_b <= 0.3:
        bb_status = "下軌偏弱"
    else:
        bb_status = "中軌震盪"

    if squeeze:
        ta_signals.append({
            "index_name": name,
            "symbol": symbol,
            "type": "bb_squeeze",
            "direction": "bull" if (pct_b is not None and pct_b >= 0.5) else "bear",
            "severity": "medium",
            "ma": "BB",
            "title": f"{prefix}布林帶寬壓縮",
            "detail": f"帶寬 {bw:.1f}%（近半年分位 {bw_rank:.0f}%），留意大方向變盤",
        })
    elif pct_b is not None and pct_b <= 0.0:
        ta_signals.append({
            "index_name": name,
            "symbol": symbol,
            "type": "bb_lower_break",
            "direction": "bear",
            "severity": "medium",
            "ma": "BB",
            "title": f"{prefix}跌破布林下軌",
            "detail": f"收盤 {close:,.2f} 低於下軌 {bb_lo:,.2f} (%B={pct_b:.2f})",
        })

    bb_info = {
        "upper": bb_up,
        "middle": bb_mid,
        "lower": bb_lo,
        "pct_b": pct_b,
        "bandwidth": bw,
        "bw_pct_rank": bw_rank,
        "squeeze": squeeze,
        "status": bb_status,
    }

    # ── 4. 量價結構 ──
    vol_latest = _r(curr["Volume"], 0) if "Volume" in curr.index and pd.notna(curr["Volume"]) else None
    vol_ratio = _r(curr["Vol_Ratio5"], 2)
    if vol_ratio is None or vol_latest == 0:
        vol_status = "無量資料"
    elif vol_ratio >= 1.4:
        vol_status = "放量攻擊" if close >= open_p else "放量下殺"
    elif vol_ratio <= 0.7:
        vol_status = "量縮整理"
    else:
        vol_status = "量能溫和"
    vol_info = {"latest": vol_latest, "ratio_5d": vol_ratio, "status": vol_status}

    # ── 5. 波段支撐／壓力 ──
    sr_info = detect_support_resistance(df_ind)

    # ── 6. 頂底背離 ──
    divs = detect_divergences(df_ind)
    for d in divs:
        ta_signals.append({
            "index_name": name,
            "symbol": symbol,
            "type": d["type"],
            "direction": d["direction"],
            "severity": d["severity"],
            "ma": d["indicator"],
            "title": f"{prefix}{d['title']}",
            "detail": d["detail"],
        })

    # ── 6.5 ADX 趨勢強度 ──
    adx_val = _r(curr["ADX14"], 1) if "ADX14" in curr.index else None
    pdi_val = _r(curr["Plus_DI14"], 1) if "Plus_DI14" in curr.index else None
    mdi_val = _r(curr["Minus_DI14"], 1) if "Minus_DI14" in curr.index else None
    if adx_val is None:
        adx_regime = "—"
    elif adx_val >= 30:
        adx_regime = "強多趨勢" if (pdi_val is not None and mdi_val is not None and pdi_val >= mdi_val) else "強空趨勢"
    elif adx_val >= 20:
        adx_regime = "偏多趨勢" if (pdi_val is not None and mdi_val is not None and pdi_val >= mdi_val) else "偏空趨勢"
    else:
        adx_regime = "盤整震盪"
    adx_info = {"adx": adx_val, "plus_di": pdi_val, "minus_di": mdi_val, "regime": adx_regime}

    # ── 6.6 週 K 趨勢濾網 ──
    weekly_info = compute_weekly_trend(df_ind)

    # ── 6.7 線圖破底／破底翻／高低點結構偵測 ──
    structure_info, chart_markers = detect_breakdown_structure(df_ind, divs=divs, adx_info=adx_info)
    st_state = structure_info.get("state")
    if st_state == "confirmed_breakdown":
        ta_signals.append({
            "index_name": name,
            "symbol": symbol,
            "type": "structure_breakdown",
            "direction": "bear",
            "severity": "critical",
            "ma": "STRUCTURE",
            "title": f"{prefix}{structure_info['label']}",
            "detail": structure_info["detail"],
        })
    elif st_state == "spring":
        ta_signals.append({
            "index_name": name,
            "symbol": symbol,
            "type": "structure_spring",
            "direction": "bull",
            "severity": "high",
            "ma": "STRUCTURE",
            "title": f"{prefix}出現破底翻（站回前低）",
            "detail": structure_info["detail"],
        })
    elif st_state == "testing_support" and (structure_info.get("dist_to_low_pct") or 99) <= 1.5:
        ta_signals.append({
            "index_name": name,
            "symbol": symbol,
            "type": "testing_support",
            "direction": "bear",
            "severity": "medium",
            "ma": "STRUCTURE",
            "title": f"{prefix}逼近前波段低點警戒",
            "detail": structure_info["detail"],
        })

    # ── 7. K 線圖序列（供 Lightweight Charts 使用）──
    price_history = []
    if include_chart_history:
        tail_df = df_ind.tail(chart_bars)
        has_date_col = "Date" in tail_df.columns
        for idx_val, row in tail_df.iterrows():
            dt_str = str(row["Date"]) if has_date_col else (
                idx_val.strftime("%Y-%m-%d") if hasattr(idx_val, "strftime") else str(idx_val)
            )
            c_v = _r(row["Close"], 2)
            if c_v is None:
                continue
            price_history.append({
                "date": dt_str,
                "open": _r(row["Open"], 2) if pd.notna(row["Open"]) else c_v,
                "high": _r(row["High"], 2) if pd.notna(row["High"]) else c_v,
                "low": _r(row["Low"], 2) if pd.notna(row["Low"]) else c_v,
                "close": c_v,
                "volume": int(row["Volume"]) if ("Volume" in row.index and pd.notna(row["Volume"])) else 0,
                "ma5": _r(row["MA5"], 2),
                "ma20": _r(row["MA20"], 2),
                "ma60": _r(row["MA60"], 2),
                "ma120": _r(row["MA120"], 2),
                "ma240": _r(row["MA240"], 2),
                "bb_upper": _r(row["BB_Upper"], 2),
                "bb_lower": _r(row["BB_Lower"], 2),
            })

    return {
        "macd": macd_info,
        "kd": kd_info,
        "bollinger": bb_info,
        "volume": vol_info,
        "support_resistance": sr_info,
        "divergences": divs,
        "adx": adx_info,
        "weekly": weekly_info,
        "structure": structure_info,
        "chart_markers": chart_markers,
        "ta_signals": ta_signals,
        "price_history": price_history,
    }
