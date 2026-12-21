import os
import requests
import pandas as pd
import yfinance as yf

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")

def send_telegram(msg):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print(msg)
        return
    tg_host = "api.telegram" + ".org"
    url = f"https://{tg_host}/bot{TELEGRAM_TOKEN}/sendMessage"
    requests.post(url, json={"chat_id": TELEGRAM_CHAT_ID, "text": msg, "parse_mode": "Markdown"})

def get_candidates():
    tickers = set()
    tv_host = "scanner.tradingview" + ".com"
    tv_url = f"https://{tv_host}/america/scan"
    headers = {
        "User-Agent": "Mozilla/5.0",
        "Content-Type": "application/json"
    }
    
    # 分別抓取 1M, 3M, 6M 漲幅最強的前 50 檔高流動性美股
    for perf_col in ["Perf.1M", "Perf.3M", "Perf.6M"]:
        payload = {
            "filter": [
                {"left": "exchange", "operation": "in_range", "right": ["NASDAQ", "NYSE", "AMEX"]},
                {"left": "close", "operation": "greater", "right": 5},
                {"left": "Value.Traded", "operation": "greater", "right": 20000000},
                {"left": "SMA20", "operation": "greater", "right": "SMA50"}
            ],
            "options": {"lang": "en"},
            "markets": ["america"],
            "symbols": {"query": {"types": []}, "tickers": []},
            "columns": ["name", "close", "industry", perf_col],
            "sort": {"sortBy": perf_col, "sortOrder": "desc"},
            "range": [0, 50]
        }
        res = requests.post(tv_url, json=payload, headers=headers, timeout=15).json()
        for item in res.get("data", []):
            d = item.get("d", [])
            if len(d) >= 3:
                tickers.add((d[0], d[2]))
    return list(tickers)

def analyze_stocks(candidates):
    watchlist = []
    for ticker, industry in candidates:
        try:
            hist = yf.Ticker(ticker).history(period="2mo")
            if len(hist) < 25:
                continue
            
            # 1. 計算 20 日 ADR%
            daily_range_pct = ((hist["High"] - hist["Low"]) / hist["Low"]) * 100
            adr_20 = daily_range_pct.tail(20).mean()
            if adr_20 < 5.0:
                continue
            
            # 2. 均線與位置過濾 (站上 20 SMA 且距離 10 SMA 不超過 4%)
            close = hist["Close"].iloc[-1]
            sma10 = hist["Close"].tail(10).mean()
            sma20 = hist["Close"].tail(20).mean()
            if not (close >= sma20 and abs(close - sma10) / sma10 <= 0.04):
                continue
            
            # 3. 波動收斂 (Tightness)：近 3 天平均振幅 < 20 日 ADR 的 65%
            recent_3d_range = daily_range_pct.tail(3).mean()
            tightness_ratio = recent_3d_range / adr_20
            if tightness_ratio <= 0.65:
                watchlist.append({
                    "ticker": ticker,
                    "industry": industry or "Other",
                    "close": round(close, 2),
                    "adr": round(adr_20, 1),
                    "tightness": round(tightness_ratio, 2)
                })
        except Exception:
            continue
    return pd.DataFrame(watchlist)

def main():
    candidates = get_candidates()
    df = analyze_stocks(candidates)
    
    if df.empty:
        send_telegram("📊 *今日 Qullamaggie / Martin Luk 掃描*\n今日無符合「高ADR + 均線極度收斂」的標的，建議多看少做。")
        return

    industry_counts = df["industry"].value_counts()
    df["ind_count"] = df["industry"].map(industry_counts)
    df = df.sort_values(by=["ind_count", "adr"], ascending=[False, False])

    lines = ["🚀 *每日高動能波段觀察名單 (Focus List)*\n"]
    for ind, group in df.groupby("industry", sort=False):
        lines.append(f"🔥 *{ind}* ({len(group)} 檔)")
        for _, r in group.iterrows():
            lines.append(f"• `{r['ticker']}` | 現價: ${r['close']} | ADR: {r['adr']}% | 收斂度: {r['tightness']}")
        lines.append("")

    send_telegram("\n".join(lines))

if __name__ == "__main__":
    main()
