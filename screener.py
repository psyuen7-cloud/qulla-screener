import io
import os
import time
from datetime import datetime
import requests
import pandas as pd
import yfinance as yf
import matplotlib
matplotlib.use("Agg")  # GitHub Actions 無 GUI 環境必須使用 Agg 後端
import mplfinance as mpf

TELEGRAM_TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")

TV_SCAN_URL = "https://scanner.tradingview.com/america/scan"


def send_telegram_message(text: str):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print("[WARN] Missing Telegram credentials.")
        print(text)
        return
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    payload = {
        "chat_id": TELEGRAM_CHAT_ID,
        "text": text,
    }
    try:
        r = requests.post(url, json=payload, timeout=15)
        r.raise_for_status()
    except Exception as e:
        print(f"[ERROR] sendMessage failed: {e}")


def send_telegram_photo(image_bytes: io.BytesIO, caption: str):
    if not TELEGRAM_TOKEN or not TELEGRAM_CHAT_ID:
        print(f"[WARN] Missing Telegram credentials. Caption:\n{caption}")
        return
    # Telegram sendPhoto caption 上限為 1024 字元
    safe_caption = caption[:1020] + "..." if len(caption) > 1024 else caption
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    files = {"photo": ("chart.png", image_bytes.getvalue(), "image/png")}
    data = {
        "chat_id": TELEGRAM_CHAT_ID,
        "caption": safe_caption,
    }
    try:
        r = requests.post(url, data=data, files=files, timeout=30)
        r.raise_for_status()
    except Exception as e:
        print(f"[ERROR] sendPhoto failed: {e}")


def _normalize_df(df: pd.DataFrame) -> pd.DataFrame:
    """確保 yfinance 下載的 DataFrame 為單層欄位名稱"""
    if isinstance(df.columns, pd.MultiIndex):
        df.columns = df.columns.get_level_values(0)
    return df.dropna(subset=["Open", "High", "Low", "Close", "Volume"])


def check_market_filter() -> str:
    """檢查 QQQ 與 IWM 的最新收盤價與 10/20 SMA"""
    status_lines = []
    above_both_count = 0
    below_both_count = 0

    for ticker in ["QQQ", "IWM"]:
        try:
            df = yf.download(ticker, period="3mo", progress=False, auto_adjust=False)
            df = _normalize_df(df)
            if len(df) < 20:
                status_lines.append(f"{ticker}: 資料不足")
                continue

            close = float(df["Close"].iloc[-1])
            sma10 = float(df["Close"].rolling(10).mean().iloc[-1])
            sma20 = float(df["Close"].rolling(20).mean().iloc[-1])

            if close >= sma10 and close >= sma20:
                tag = "站上10/20SMA"
                above_both_count += 1
            elif close < sma10 and close < sma20:
                tag = "跌破10/20SMA"
                below_both_count += 1
            else:
                tag = "均線糾結"

            status_lines.append(
                f"{ticker}: ${close:.2f} (10MA: ${sma10:.2f} | 20MA: ${sma20:.2f}) [{tag}]"
            )
        except Exception as e:
            status_lines.append(f"{ticker}: 抓取失敗 ({e})")

    if above_both_count == 2:
        signal = "🟢 綠燈：積極進攻"
    elif below_both_count == 2:
        signal = "🔴 紅燈：空手或嚴控風險"
    else:
        signal = "🟡 黃燈：縮減部位 / 謹慎篩選"

    return f"【大盤環境濾網】{signal}\n" + "\n".join(status_lines)


def fetch_tv_candidates() -> list[str]:
    """從 TradingView Scanner 抓取初篩強勢股"""
    payload = {
        "filter": [
            {"left": "close", "operation": "greater", "right": 5},
            {"left": "Value.Traded", "operation": "greater", "right": 20_000_000},
            {"left": "SMA20", "operation": "greater", "right": "SMA50"},
            {"left": "type", "operation": "equal", "right": "stock"},
        ],
        "options": {"lang": "en"},
        "markets": ["america"],
        "symbols": {"query": {"types": []}, "tickers": []},
        "columns": [
            "name",
            "close",
            "Perf.1M",
            "Perf.3M",
            "Perf.6M",
            "Value.Traded",
        ],
        "sort": {"sortBy": "Perf.3M", "sortOrder": "desc"},
        "range": [0, 150],
    }

    r = requests.post(TV_SCAN_URL, json=payload, timeout=20)
    r.raise_for_status()
    data = r.json().get("data", [])

    tickers = []
    for item in data:
        # item["s"] 格式例如 NASDAQ:NVDA
        raw_symbol = item.get("s", "")
        ticker = raw_symbol.split(":")[-1] if ":" in raw_symbol else raw_symbol
        if ticker and "." not in ticker:  # 排除少數特殊股號格式，避免 yfinance 失敗
            tickers.append(ticker)

    # 去重並保持排序
    return list(dict.fromkeys(tickers))


def get_news_and_earnings(ticker: str) -> tuple[str, list[str]]:
    """透過 yfinance 取得下一次財報日與近 3 則新聞標題"""
    earnings_str = "未知"
    news_titles = []

    try:
        t = yf.Ticker(ticker)

        # 抓取下一次財報日
        cal = t.calendar
        if isinstance(cal, dict) and "Earnings Date" in cal and cal["Earnings Date"]:
            ed = cal["Earnings Date"]
            if isinstance(ed, list) and len(ed) > 0:
                earnings_str = str(ed[0])[:10]
            else:
                earnings_str = str(ed)[:10]
        elif hasattr(cal, "empty") and not cal.empty:
            if "Earnings Date" in cal.index:
                earnings_str = str(cal.loc["Earnings Date"].iloc[0])[:10]

        # 抓取近 3 則新聞標題（相容舊版與新版 yfinance dict 結構）
        raw_news = t.news or []
        for item in raw_news[:3]:
            title = item.get("title")
            if not title and isinstance(item.get("content"), dict):
                title = item["content"].get("title")
            if title:
                news_titles.append(title.strip())
    except Exception as e:
        print(f"[WARN] Metadata fetch failed for {ticker}: {e}")

    return earnings_str, news_titles


def generate_chart(ticker: str, df: pd.DataFrame) -> io.BytesIO:
    """繪製近 45 個交易日 K 線圖 + 10/20 SMA + 成交量"""
    plot_df = df.tail(45).copy()

    # 設定 K 線樣式
    mc = mpf.make_marketcolors(
        up="#26a69a",
        down="#ef5350",
        edge="inherit",
        wick="inherit",
        volume="in",
    )
    style = mpf.make_mpf_style(
        marketcolors=mc,
        gridstyle="--",
        gridcolor="#e0e0e0",
        facecolor="white",
    )

    apds = []
    if "SMA10" in plot_df.columns and plot_df["SMA10"].notna().any():
        apds.append(mpf.make_addplot(plot_df["SMA10"], color="#1e88e5", width=1.2))
    if "SMA20" in plot_df.columns and plot_df["SMA20"].notna().any():
        apds.append(mpf.make_addplot(plot_df["SMA20"], color="#fb8c00", width=1.2))

    buf = io.BytesIO()
    mpf.plot(
        plot_df,
        type="candle",
        volume=True,
        addplot=apds,
        style=style,
        title=f"\n{ticker} - Daily (45D) | 10MA (Blue) / 20MA (Orange)",
        figsize=(10, 6),
        datetime_format="%m/%d",
        tight_layout=True,
        savefig=dict(fname=buf, dpi=120, bbox_inches="tight"),
    )
    buf.seek(0)
    return buf


def screen_stock(ticker: str):
    """精算條件並回傳結果字典"""
    try:
        df = yf.download(ticker, period="4mo", progress=False, auto_adjust=False)
        df = _normalize_df(df)
        if len(df) < 30:
            return None

        df["SMA10"] = df["Close"].rolling(10).mean()
        df["SMA20"] = df["Close"].rolling(20).mean()
        df["DailyRangePct"] = (df["High"] / df["Low"] - 1.0) * 100.0
        df["ADR20"] = df["DailyRangePct"].rolling(20).mean()

        last = df.iloc[-1]
        close = float(last["Close"])
        prev_high = float(last["High"])
        prev_low = float(last["Low"])
        sma10 = float(last["SMA10"])
        sma20 = float(last["SMA20"])
        adr20 = float(last["ADR20"])

        # 條件 1：20日 ADR% >= 5%
        if adr20 < 5.0:
            return None

        # 條件 2：股價站上 20 SMA 且距離 10 SMA <= 4%
        dist_sma10_pct = abs(close - sma10) / sma10 * 100.0
        if close < sma20 or dist_sma10_pct > 4.0:
            return None

        # 條件 3：近 3 日振幅收斂度 <= 0.65（近 3 日平均振幅 / 20 日 ADR）
        recent_3d_range_pct = float(df["DailyRangePct"].tail(3).mean())
        contraction = recent_3d_range_pct / adr20 if adr20 > 0 else 999.0
        if contraction > 0.65:
            return None

        # 計算關鍵價位與建議停損
        stop_1x_price = prev_high * (1.0 - adr20 / 100.0)
        stop_05x_price = prev_high * (1.0 - (adr20 * 0.5) / 100.0)

        return {
            "ticker": ticker,
            "df": df,
            "close": close,
            "prev_high": prev_high,
            "prev_low": prev_low,
            "sma10": sma10,
            "sma20": sma20,
            "adr20": adr20,
            "dist_sma10_pct": dist_sma10_pct,
            "contraction": contraction,
            "stop_1x_price": stop_1x_price,
            "stop_05x_price": stop_05x_price,
        }
    except Exception as e:
        print(f"[WARN] Screen failed for {ticker}: {e}")
        return None


def main():
    today_str = datetime.utcnow().strftime("%Y-%m-%d")
    market_summary = check_market_filter()

    print("Fetching candidates from TradingView...")
    try:
        candidates = fetch_tv_candidates()
    except Exception as e:
        send_telegram_message(
            f"{market_summary}\n\n[ERROR] TradingView API 請求失敗：{e}"
        )
        return

    print(f"Found {len(candidates)} TV candidates. Screening with yfinance...")
    passed = []
    for ticker in candidates:
        res = screen_stock(ticker)
        if res:
            passed.append(res)
        time.sleep(0.1)  # 輕微節流，降低被 Yahoo 限流風險

    header = (
        f"美股動能波段每日選股 ({today_str})\n"
        f"{market_summary}\n\n"
        f"初篩：{len(candidates)} 檔 ｜ 精篩符合：{len(passed)} 檔"
    )
    send_telegram_message(header)

    for item in passed:
        ticker = item["ticker"]
        earnings_str, news_titles = get_news_and_earnings(ticker)
        chart_buf = generate_chart(ticker, item["df"])

        news_block = (
            "\n".join([f"• {t}" for t in news_titles])
            if news_titles
            else "• 近期無新聞"
        )

        caption = (
            f"📌 {ticker} ｜ 現價: ${item['close']:.2f}\n"
            f"ADR20: {item['adr20']:.2f}% ｜ 距10MA: {item['dist_sma10_pct']:.2f}% ｜ 收斂度: {item['contraction']:.2f}\n"
            f"─────────────\n"
            f"🎯 突破參考（前高）: ${item['prev_high']:.2f}\n"
            f"🛑 LOD停損（前低）: ${item['prev_low']:.2f}\n"
            f"📐 1.0x ADR 停損: ${item['stop_1x_price']:.2f} (-{item['adr20']:.2f}%)\n"
            f"⚡ 0.5x ADR 停損 (Martin): ${item['stop_05x_price']:.2f} (-{item['adr20']*0.5:.2f}%)\n"
            f"─────────────\n"
            f"📅 下次財報日: {earnings_str}\n"
            f"📰 近期新聞:\n{news_block}"
        )

        send_telegram_photo(chart_buf, caption)
        time.sleep(0.5)  # 避免觸發 Telegram 連發限流


if __name__ == "__main__":
    main()
