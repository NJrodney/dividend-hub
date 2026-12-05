"""
전체 시장 현재가 일괄 수집 스크립트
====================================
market_data.json의 모든 종목(보통주 + 우선주)의 현재가를 수집하여
허브의 스크리너 전체 데이터에 반영.

사용법:
  python fetch_all_prices.py

  (옵션)
  python fetch_all_prices.py --limit 100   # 상위 100개만
  python fetch_all_prices.py --resume      # 중단된 지점부터 이어서

입력: market_data.json (같은 폴더)
출력: market_data.json 덮어쓰기 (기존 데이터 유지 + 현재가 추가)
     _progress.json (중단 시 이어하기용 임시 파일)

필요 패키지:
  pip install finance-datareader

예상 소요: 600종목 기준 약 5~10분
"""

import sys
import os
import json
import time
import argparse
from datetime import datetime

try:
    import FinanceDataReader as fdr
except ImportError:
    print("=" * 60)
    print("  [설치 필요] pip install finance-datareader")
    print("=" * 60)
    sys.exit(1)


MARKET_FILE = "market_data.json"
PROGRESS_FILE = "_progress.json"


def fetch_price(code):
    """단일 종목 현재가 조회 (최근 영업일 종가)"""
    try:
        df = fdr.DataReader(code, start=None)
        if df is None or df.empty:
            return None, None
        latest = df.iloc[-1]
        price = int(round(float(latest["Close"])))
        date = df.index[-1].strftime("%Y-%m-%d")
        return price, date
    except Exception as e:
        return None, None


def load_progress():
    """중단된 진행 상황 로드"""
    if not os.path.exists(PROGRESS_FILE):
        return {}
    try:
        with open(PROGRESS_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_progress(prices):
    """진행 상황 저장 (중단 대비)"""
    with open(PROGRESS_FILE, "w", encoding="utf-8") as f:
        json.dump({"prices": prices, "saved_at": datetime.now().isoformat()}, f, ensure_ascii=False)


def main():
    parser = argparse.ArgumentParser(description="전체 시장 현재가 일괄 수집")
    parser.add_argument("--limit", type=int, default=None,
                        help="상위 N개만 처리 (기본: 전체)")
    parser.add_argument("--resume", action="store_true",
                        help="_progress.json에서 이어서 실행")
    parser.add_argument("--no-save-progress", action="store_true",
                        help="중간 저장 생략 (빠르지만 중단 시 이어하기 불가)")
    args = parser.parse_args()

    print("=" * 62)
    print("  전체 시장 현재가 일괄 수집")
    print("=" * 62)

    # market_data.json 로드
    if not os.path.exists(MARKET_FILE):
        print(f"  [오류] {MARKET_FILE} 파일이 없습니다.")
        print(f"  먼저 ecos_dart_collector_v3.py를 실행해 market_data.json을 생성하세요.")
        return

    try:
        with open(MARKET_FILE, "r", encoding="utf-8") as f:
            market = json.load(f)
    except Exception as e:
        print(f"  [오류] {MARKET_FILE} 읽기 실패: {e}")
        return

    market_entries = market.get("market", market)  # 두 형식 모두 지원
    if not isinstance(market_entries, dict) or not market_entries:
        print(f"  [오류] market 데이터가 비어있습니다.")
        return

    # 종목코드 추출
    all_stocks = []  # [(name, code), ...]
    for name, info in market_entries.items():
        code = info.get("c") if isinstance(info, dict) else None
        if code and isinstance(code, str) and code.isdigit() and len(code) == 6:
            all_stocks.append((name, code))

    total_all = len(all_stocks)
    if args.limit:
        all_stocks = all_stocks[:args.limit]
    total = len(all_stocks)

    # 이어하기
    prices = {}
    if args.resume:
        saved = load_progress()
        prices = saved.get("prices", {})
        if prices:
            print(f"  🔄 이어하기: 이전 진행 {len(prices)}개 로드됨")

    remaining = [s for s in all_stocks if s[1] not in prices]
    skip = total - len(remaining)

    print(f"  전체 종목: {total_all}개")
    if args.limit:
        print(f"  처리 대상: {total}개 (--limit {args.limit})")
    if skip:
        print(f"  이미 처리: {skip}개 (이어하기)")
    print(f"  남은 작업: {len(remaining)}개")
    print(f"  예상 소요: 약 {len(remaining) * 0.4 / 60:.1f}분")
    print("=" * 62)

    if not remaining:
        print("  ✓ 이미 모두 처리되었습니다.")
    else:
        failed = []
        latest_date = None
        start_time = time.time()

        for i, (name, code) in enumerate(remaining, 1):
            # 진행률 표시
            elapsed = time.time() - start_time
            rate = i / elapsed if elapsed > 0 else 0
            eta = (len(remaining) - i) / rate if rate > 0 else 0

            print(f"  [{skip+i:4d}/{total}] {name[:20]:20s} ({code}) ... ",
                  end="", flush=True)

            price, date = fetch_price(code)
            if price:
                prices[code] = {"price": price, "date": date, "name": name}
                if not latest_date or date > latest_date:
                    latest_date = date
                eta_str = f"남은시간 {eta/60:.1f}분" if eta > 60 else f"남은시간 {eta:.0f}초"
                print(f"{price:>10,}원 ({date}) · {eta_str}")
            else:
                failed.append((name, code))
                print("실패")

            # 100개마다 중간 저장
            if not args.no_save_progress and i % 100 == 0:
                save_progress(prices)
                print(f"      💾 중간 저장 (진행 {skip+i}/{total})")

            # API 부하 방지
            time.sleep(0.1)

        print()
        print("=" * 62)
        print(f"  ✓ {len(prices)}/{total}개 수집 완료")
        if failed:
            print(f"  ✗ 실패: {len(failed)}개")
            for n, c in failed[:10]:
                print(f"      - {n} ({c})")
            if len(failed) > 10:
                print(f"      ... 외 {len(failed) - 10}개")
        print("=" * 62)

    # market_data.json 업데이트: 각 종목에 cp, cp_date 필드 추가
    print("\n  market_data.json 업데이트 중...")
    updated = 0
    for name, info in market_entries.items():
        if not isinstance(info, dict):
            continue
        code = info.get("c")
        if code and code in prices:
            info["cp"] = prices[code]["price"]
            info["cp_date"] = prices[code]["date"]
            updated += 1

    # 메타데이터 갱신
    if "updated_at" in market:
        market["prices_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")

    with open(MARKET_FILE, "w", encoding="utf-8") as f:
        json.dump(market, f, ensure_ascii=False, separators=(",", ":"))
    print(f"  💾 {MARKET_FILE} 업데이트됨 ({updated}개 종목에 cp 추가)")

    # _progress.json 삭제 (성공 시)
    if os.path.exists(PROGRESS_FILE) and not args.no_save_progress:
        try:
            os.remove(PROGRESS_FILE)
        except Exception:
            pass

    print()
    print("  👉 이제 허브에서 market_data.json을 다시 업로드하세요.")
    print("  👉 스크리너 모든 종목에 현재가 기반 배당률이 표시됩니다.")
    print()


if __name__ == "__main__":
    main()
