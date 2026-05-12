#!/usr/bin/env python3
"""
台股高點反轉偵測器
每天 9:30 執行，掃描 AI 族群 + TAIEX，偵測「末升段反轉日」訊號

觸發條件（加權計分）：
  1. TAIEX > 49,000 點（警戒區）
  2. AI 股漲停 ≥ 3 檔（狂熱訊號）
  3. 開盤 30 分成交量 > 5日均量 2x（爆量）
  4. 開高走低 pattern（9:30 價 < 9:05 高點）
"""
import sys
import json
import urllib.request
import twstock
from datetime import datetime, time, timedelta, timezone
from collections import defaultdict

# ── 設定 ──
CST = timezone(timedelta(hours=8))
TAIEX_SYMBOL = "^TWII"

# AI 族群監控清單
AI_STOCKS = [
    "2330",  # 台積電
    "2317",  # 鴻海
    "2382",  # 廣達
    "3231",  # 緯創
    "2376",  # 技嘉
    "6669",  # 緯穎
    "3443",  # 創意
    "3661",  # 世芯-KY
    "2454",  # 聯發科
    "3533",  # 嘉澤
    "3017",  # 奇鋐
    "2383",  # 台光電
]

# 警報閾值
TAIEX_WARNING = 47000       # 大盤警戒點位
LIMIT_UP_PCT = 9.5          # 漲停判斷 %（台股 10% 漲停，留 0.5% 緩衝）
LIMIT_UP_MIN_COUNT = 3      # 漲停家數警戒
VOLUME_SPIKE_RATIO = 2.0    # 爆量倍數（vs 5日均量）
HIGH_DROP_PCT = 1.0         # 開高走低：從早盤高點回落 %

# Telegram（從環境變數讀取）
try:
    from telegram_utils import send_message
except ImportError:
    def send_message(text):
        print(text)


def yahoo_fetch(symbol, interval="1m", range_str="1d"):
    """抓 Yahoo Finance v8 API"""
    url = f"https://query1.finance.yahoo.com/v8/finance/chart/{symbol}?interval={interval}&range={range_str}"
    req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.loads(resp.read())
    except Exception as e:
        print(f"[yahoo] {symbol} 查詢失敗: {e}")
        return None


def get_taiex():
    """抓 TAIEX 即時資料"""
    data = yahoo_fetch(TAIEX_SYMBOL)
    if not data:
        return None
    try:
        result = data["chart"]["result"][0]
        meta = result["meta"]
        quotes = result.get("indicators", {}).get("quote", [{}])[0]
        timestamps = result.get("timestamp", [])

        current = meta.get("regularMarketPrice")
        prev_close = meta.get("previousClose")
        day_high = meta.get("regularMarketDayHigh")
        day_low = meta.get("regularMarketDayLow")

        # 計算前 30 分鐘成交量
        vol_30m = 0
        prices_30m = []
        if timestamps and quotes:
            market_open_ts = None
            for i, ts in enumerate(timestamps):
                dt = datetime.fromtimestamp(ts, tz=CST)
                if dt.time() >= time(9, 0):
                    if market_open_ts is None:
                        market_open_ts = ts
                    if ts - market_open_ts <= 1800:  # 30 分鐘
                        vol = quotes.get("volume", [0]*len(timestamps))[i] or 0
                        vol_30m += vol
                        p = quotes.get("open", [0]*len(timestamps))[i]
                        if p:
                            prices_30m.append(p)

        # 開盤 30 分最高點
        high_30m = max(prices_30m) if prices_30m else day_high
        current_30m = prices_30m[-1] if prices_30m else current

        # 5 日均量
        vol_5d_avg = _get_5d_avg_volume(TAIEX_SYMBOL)

        return {
            "symbol": "TAIEX",
            "name": "加權指數",
            "price": current,
            "prev_close": prev_close,
            "change_pct": (current - prev_close) / prev_close * 100 if current and prev_close else 0,
            "day_high": day_high,
            "day_low": day_low,
            "high_30m": high_30m,
            "current_30m": current_30m,
            "vol_30m": vol_30m,
            "vol_5d_avg": vol_5d_avg,
            "vol_ratio": vol_30m / vol_5d_avg if vol_5d_avg else 0,
            "level": "DANGER" if current and current >= TAIEX_WARNING else "NORMAL",
        }
    except Exception as e:
        print(f"[taiex] parse error: {e}")
        return None


def _get_5d_avg_volume(symbol):
    """抓 5 日平均成交量（日線）"""
    data = yahoo_fetch(symbol, interval="1d", range_str="5d")
    if not data:
        return 0
    try:
        quotes = data["chart"]["result"][0].get("indicators", {}).get("quote", [{}])[0]
        vols = [v for v in quotes.get("volume", []) if v]
        if not vols:
            return 0
        # 排除今天（最後一根可能不完整）
        vols = vols[:-1] if len(vols) > 1 else vols
        return sum(vols) / len(vols)
    except Exception:
        return 0


def get_stock_data(code):
    """抓個股即時資料"""
    try:
        data = twstock.realtime.get(code)
        if not data or not data.get("success"):
            return None

        rt = data["realtime"]

        def _p(v):
            try: return float(v)
            except: return None

        def _v(v):
            try: return int(float(v))
            except: return 0

        price = _p(rt.get("latest_trade_price", "-"))
        open_p = _p(rt.get("open", "-"))
        high = _p(rt.get("high", "-"))
        low = _p(rt.get("low", "-"))
        vol = _v(rt.get("accumulate_trade_volume", 0))

        # 計算漲跌幅（vs 昨收，用 Yahoo 輔助）
        yh = yahoo_fetch(f"{code}.TW", interval="1d", range_str="2d")
        prev_close = None
        if yh:
            try:
                prev_close = yh["chart"]["result"][0]["meta"].get("previousClose")
            except Exception:
                pass

        change_pct = (price - prev_close) / prev_close * 100 if price and prev_close else 0
        is_limit_up = change_pct >= LIMIT_UP_PCT if change_pct else False

        return {
            "code": code,
            "name": data["info"].get("name", code),
            "price": price,
            "open": open_p,
            "high": high,
            "low": low,
            "prev_close": prev_close,
            "change_pct": change_pct,
            "vol": vol,
            "is_limit_up": is_limit_up,
        }
    except Exception as e:
        print(f"[twstock] {code} error: {e}")
        return None


def compute_score(taiex, stocks):
    """加權計分，回傳 (score, reasons)"""
    score = 0
    reasons = []

    # 條件 1: TAIEX 位階
    if taiex and taiex["price"] and taiex["price"] >= TAIEX_WARNING:
        score += 30
        reasons.append(f"🔴 大盤 {taiex['price']:.0f} 點，已進入警戒區 (>{TAIEX_WARNING})")
    elif taiex and taiex["price"]:
        score += 10
        reasons.append(f"🟡 大盤 {taiex['price']:.0f} 點，尚未達警戒區")

    # 條件 2: AI 股漲停家數
    limit_ups = [s for s in stocks if s and s["is_limit_up"]]
    if len(limit_ups) >= LIMIT_UP_MIN_COUNT:
        score += 35
        names = ", ".join(f"{s['code']} {s['name']}" for s in limit_ups)
        reasons.append(f"🔴 AI 股漲停 {len(limit_ups)} 檔: {names}")
    elif limit_ups:
        score += 15
        names = ", ".join(f"{s['code']} {s['name']}" for s in limit_ups)
        reasons.append(f"🟡 AI 股漲停 {len(limit_ups)} 檔: {names}")
    else:
        reasons.append(f"🟢 無漲停 AI 股")

    # 條件 3: 爆量
    if taiex and taiex["vol_ratio"] >= VOLUME_SPIKE_RATIO:
        score += 25
        reasons.append(
            f"🔴 開盤爆量 {taiex['vol_ratio']:.1f}x "
            f"(30分 {taiex['vol_30m']/1e6:.0f}M / 5日均 {(taiex['vol_5d_avg']/1e6) if taiex['vol_5d_avg'] else 0:.0f}M)"
        )
    elif taiex and taiex["vol_ratio"] >= 1.5:
        score += 10
        reasons.append(f"🟡 開盤量增 {taiex['vol_ratio']:.1f}x")

    # 條件 4: 開高走低
    if taiex and taiex["high_30m"] and taiex["current_30m"]:
        drop_pct = (taiex["high_30m"] - taiex["current_30m"]) / taiex["high_30m"] * 100
        if drop_pct >= HIGH_DROP_PCT:
            score += 25
            reasons.append(
                f"🔴 開高走低！30分高 {taiex['high_30m']:.0f} → {taiex['current_30m']:.0f} "
                f"(-{drop_pct:.2f}%)"
            )
        elif drop_pct >= 0.5:
            score += 8
            reasons.append(f"🟡 盤中回落 {drop_pct:.2f}%")

    # 條件 5: 漲跌幅（大盤）
    if taiex and taiex["change_pct"]:
        if taiex["change_pct"] >= 2:
            score += 10
            reasons.append(f"🟡 大盤大漲 {taiex['change_pct']:+.2f}%")

    return score, reasons


def main():
    now = datetime.now(CST)
    import os as _os
    is_manual = _os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch"

    # 只在 9:25-9:40 之間執行（手動觸發除外）
    t = now.time()
    if not is_manual and (t < time(9, 25) or t > time(9, 40)):
        print(f"[skip] 非執行時段 ({now.strftime('%H:%M')})，手動觸發可略過")
        return

    # 非交易日跳過（手動觸發除外）
    if not is_manual and now.weekday() >= 5:
        return

    print(f"🔍 台股高點反轉偵測 — {now.strftime('%Y-%m-%d %H:%M')}")

    # 抓 TAIEX
    taiex = get_taiex()
    if not taiex:
        send_message("⚠ 台股高點偵測器：無法取得 TAIEX 資料")
        return

    # 抓 AI 股
    stocks = []
    for code in AI_STOCKS:
        s = get_stock_data(code)
        stocks.append(s)

    # 計分
    score, reasons = compute_score(taiex, stocks)

    # 組合訊息
    msg = f"🤖 <b>台股高點反轉偵測</b> — {now.strftime('%m/%d %H:%M')}\n"
    msg += "━" * 25 + "\n"

    # TAIEX 摘要
    if taiex["price"]:
        msg += f"📊 TAIEX: <b>{taiex['price']:.0f}</b> "
        msg += f"({taiex['change_pct']:+.2f}%)\n"
        msg += f"   位階: {'🔴 警戒區' if taiex['level'] == 'DANGER' else '🟢 正常'}\n"
        if taiex["vol_ratio"]:
            msg += f"   爆量: {taiex['vol_ratio']:.1f}x 5日均量\n"

    msg += "\n"

    # 漲停 AI 股
    limit_ups = [s for s in stocks if s and s["is_limit_up"]]
    rising = [s for s in stocks if s and s.get("change_pct", 0) >= 3]

    if limit_ups:
        msg += f"🚀 <b>漲停 AI 股 ({len(limit_ups)})</b>\n"
        for s in limit_ups:
            msg += f"  • {s['code']} {s['name']}: {s['price']:.0f} ({s['change_pct']:+.1f}%)\n"
    elif rising:
        msg += f"📈 <b>強勢 AI 股 ({len(rising)} ≥3%)</b>\n"
        for s in rising[:5]:
            msg += f"  • {s['code']} {s['name']}: {s['change_pct']:+.1f}%\n"

    msg += "\n<b>各項評分</b>\n"
    for r in reasons:
        msg += f"  {r}\n"

    msg += f"\n🎯 <b>總分: {score}/100</b>\n"

    # 判斷等級
    if score >= 80:
        msg += "🔴🔴 <b>強烈警報！可能為末升段反轉日</b> 🔴🔴"
    elif score >= 55:
        msg += "🔴 <b>高度警戒 — 多項訊號觸發</b>"
    elif score >= 30:
        msg += "🟡 <b>中度警報 — 持續觀察</b>"
    else:
        msg += "🟢 <b>目前無明顯反轉訊號</b>"

    print(f"Score: {score}/100")
    for r in reasons:
        print(f"  {r}")

    send_message(msg)


if __name__ == "__main__":
    main()
