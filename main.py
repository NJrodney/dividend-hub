"""
main.py
=======
매매 신호 모니터링 시스템 메인 실행 파일.
"""

import time
import traceback
from datetime import datetime, time as dtime

from kis_client    import KISClient, load_config
from telegram_bot  import TelegramBot
from park_strategy import load_params, compute_indicators, get_zone, check_signals


TIMEFRAME_LABEL = {
    "D": "일봉", "W": "주봉",
    "60": "60분봉", "15": "15분봉", "5": "5분봉",
}

def is_market_open(start: str, end: str) -> bool:
    now = datetime.now().time()
    s   = dtime(*map(int, start.split(":")))
    e   = dtime(*map(int, end.split(":")))
    return s <= now <= e

def get_ohlcv(kis: KISClient, ticker: str, timeframe: str):
    if timeframe == "D":
        return kis.get_daily_ohlcv(ticker, days=60)
    elif timeframe == "W":
        return kis.get_weekly_ohlcv(ticker, weeks=40)
    else:
        return kis.get_minute_ohlcv(ticker, interval=timeframe)


# ──────────────────────────────────────────
# 매일 아침 현황 요약
# ──────────────────────────────────────────
def send_daily_status(bot, kis, watchlist, params, timeframe, names={}):
    """매일 장 시작 시 전 종목 현황 요약 발송"""
    print(f"\n[{datetime.now().strftime('%H:%M')}] 일일 현황 요약 발송 중...")
    lines = [
        "📊 <b>일일 모니터링 현황</b>",
        f"🕐 {datetime.now().strftime('%Y-%m-%d %H:%M')}",
        "━━━━━━━━━━━━━━",
    ]

    for ticker in watchlist:
        try:
            df = get_ohlcv(kis, ticker, timeframe)
            if df is None or len(df) < 25:
                lines.append(f"⚠️ {ticker} — 데이터 부족")
                continue

            df = compute_indicators(df, params)
            df = get_zone(df, params)
            df = check_signals(df, params)
            latest = df.iloc[-1]

            # 종목명: watchlist.txt 우선, 없으면 API 조회
            name = names.get(ticker)
            if not name:
                current = kis.get_current_price(ticker)
                name    = current.get("name", ticker)
                price   = current.get("price", int(latest["close"]))
            else:
                price = int(latest["close"])

            zone_emoji = {"A": "🟢", "B": "🟡", "C": "🔴"}.get(latest["zone"], "⚪")
            zone_label = {"A": "5일선 위", "B": "눌림목", "C": "20일선 이탈"}.get(latest["zone"], "")

            lines.append(
                f"{zone_emoji} <b>{name}</b> ({ticker})\n"
                f"   현재가 {price:,}원 | 거래량 {latest['vol_ratio']:.1f}배 | {zone_label}"
            )
            time.sleep(0.5)

        except Exception as e:
            lines.append(f"⚠️ {ticker} — 조회 실패: {str(e)[:30]}")

    lines += [
        "━━━━━━━━━━━━━━",
        "✅ 시스템 정상 작동 중",
        f"📋 감시 종목 {len(watchlist)}개 | 기준봉 {TIMEFRAME_LABEL.get(timeframe, timeframe)}",
    ]
    bot.send("\n".join(lines))
    print("  → 현황 요약 발송 완료")


# ──────────────────────────────────────────
# 신호 감지
# ──────────────────────────────────────────
def check_ticker(kis, bot, ticker, timeframe, params, last_signals, names={}):
    try:
        df = get_ohlcv(kis, ticker, timeframe)
        if df is None or len(df) < 25:
            print(f"  [{ticker}] 데이터 부족")
            return

        df = compute_indicators(df, params)
        df = get_zone(df, params)
        df = check_signals(df, params)

        latest = df.iloc[-1]
        signal = latest["signal"]
        zone   = latest["zone"]

        # 종목명
        name = names.get(ticker, ticker)

        print(f"  [{name}({ticker})] Zone={zone} | 신호={signal} | "
              f"거래량={latest['vol_ratio']:.1f}x | 현재가={latest['close']:,.0f}")

        if signal == "HOLD":
            return
        if last_signals.get(ticker) == signal:
            return

        # 현재가 실시간 조회
        current = kis.get_current_price(ticker)
        price   = current.get("price", int(latest["close"]))
        # API에서 종목명 오면 우선 사용, 없으면 watchlist.txt 이름
        api_name = current.get("name", "")
        display_name = api_name if api_name and api_name != ticker else name

        bot.send_signal({
            "signal":    signal,
            "ticker":    ticker,
            "name":      display_name,
            "price":     price,
            "vol_ratio": latest["vol_ratio"],
            "zone":      zone,
            "timeframe": TIMEFRAME_LABEL.get(timeframe, timeframe),
        })

        last_signals[ticker] = signal
        print(f"  [{display_name}({ticker})] ✅ 알림 발송: {signal}")

    except Exception as e:
        print(f"  [{ticker}] 오류: {e}")
        traceback.print_exc()


# ──────────────────────────────────────────
# 메인 루프
# ──────────────────────────────────────────
def main():
    print("=" * 50)
    print("  박병창 매매 신호 모니터링 시스템")
    print("=" * 50)

    config    = load_config("config.yaml")
    watchlist = config.get("watchlist", [])
    names     = config.get("names", {})
    timeframe = config.get("timeframe", "D")
    sched     = config.get("schedule", {})
    start_t   = sched.get("start_time", "09:00")
    end_t     = sched.get("end_time",   "15:30")
    interval  = sched.get("interval_min", 1) * 60

    params = load_params()

    kis = KISClient(config)
    bot = TelegramBot(
        token   = config["telegram"]["token"],
        chat_id = str(config["telegram"]["chat_id"]),
    )

    print(f"감시 종목: {watchlist}")
    print(f"기준봉: {TIMEFRAME_LABEL.get(timeframe, timeframe)}")
    print(f"장 시간: {start_t} ~ {end_t} | 체크 주기: {interval//60}분")
    print("-" * 50)

    bot.send_start(watchlist, TIMEFRAME_LABEL.get(timeframe, timeframe))

    last_signals: dict = {}
    daily_sent: bool   = False
    last_date: str     = ""

    while True:
        now     = datetime.now()
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        today   = now.strftime("%Y-%m-%d")

        if today != last_date:
            last_signals.clear()
            daily_sent = False
            last_date  = today
            print(f"\n[{today}] 새 거래일 시작 — 신호 초기화")

        # 매일 장 시작 시각에 현황 요약 발송
        if now.hour == int(start_t.split(":")[0]) and now.minute == int(start_t.split(":")[1]) and not daily_sent:
            send_daily_status(bot, kis, watchlist, params, timeframe, names)
            daily_sent = True

        if not is_market_open(start_t, end_t):
            print(f"[{now_str}] 장 외 시간 — 대기 중...")
            time.sleep(60)
            continue

        print(f"\n[{now_str}] 신호 체크 시작")
        for ticker in watchlist:
            check_ticker(kis, bot, ticker, timeframe, params, last_signals, names)
            time.sleep(1.0)

        print(f"  → {interval//60}분 후 재확인")
        time.sleep(interval)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\n\n모니터링 종료 (Ctrl+C)")
    except Exception as e:
        print(f"\n치명적 오류: {e}")
        traceback.print_exc()
