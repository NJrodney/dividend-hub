"""
코스피200 명단 수집 스크립트
============================
market_data.json의 종목에 코스피200 표시(k2)를 채운다.
허브 스크리너의 시장 필터에서 "KOSPI 200"을 고를 때 쓰인다.

사용법:
  python fetch_kospi200.py

  (옵션)
  python fetch_kospi200.py --dry-run   # 파일은 건드리지 않고 결과만 출력

입력: market_data.json (같은 폴더)
출력: market_data.json 덮어쓰기 (k2 필드만 갱신)
     kospi200.json (명단 사본, 다음 실행 때 참고용)

필요 패키지:
  pip install pandas xlrd

왜 이 방식인가
  KRX는 지수 구성종목을 무료로 주지 않는다. data.krx.co.kr은 로그인이
  필요하고, index.krx.co.kr은 "지수 구성정보 구매요청"으로 안내한다.
  FinanceDataReader의 StockListing('KOSPI200')도 지원이 끊겼다.
  그래서 코스피200을 그대로 담는 ETF인 KODEX 200(069500)의 투자종목정보
  (PDF)를 쓴다. 운용사가 매일 공시하는 공개 자료이고 로그인이 없다.
  지수를 전량 복제하는 ETF라 명단이 지수와 사실상 같다.

예상 소요: 10초 안쪽
"""

import sys
import os
import io
import re
import json
import argparse
from datetime import datetime, timedelta

try:
    import requests
except ImportError:
    print("=" * 60)
    print("  [설치 필요] pip install requests")
    print("=" * 60)
    sys.exit(1)

try:
    import pandas as pd
except ImportError:
    print("=" * 60)
    print("  [설치 필요] pip install pandas xlrd")
    print("=" * 60)
    sys.exit(1)


MARKET_FILE = "market_data.json"
LIST_FILE = "kospi200.json"

# KODEX 200 상품 페이지와 투자종목정보(PDF) 내려받기 주소
PRODUCT_URL = "https://www.samsungfund.com/etf/product/view.do?id=2ETF01"
PDF_URL = "https://www.samsungfund.com/excel_pdf.do?fId=2ETF01&gijunYMD={ymd}"
HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/131.0.0.0 Safari/537.36"),
    "Referer": PRODUCT_URL,
}

# 명단이 이 범위를 벗어나면 받아온 자료가 깨진 것으로 보고 저장하지 않는다.
MIN_COUNT = 180
MAX_COUNT = 220


def download_pdf():
    """가장 최신 기준일의 투자종목정보(PDF) 엑셀을 내려받는다.

    운용사는 다음 거래일 기준으로 PDF를 올린다. 없는 날짜를 달라고 하면
    빈 응답이 온다. 그래서 날짜를 하루씩 뒤로 밀면서 찾는다. 평일에는
    한두 번에 잡히고, 연휴라도 2주 전까지만 본다.
    """
    today = datetime.now().date()
    for delta in range(3, -11, -1):
        ymd = (today + timedelta(days=delta)).strftime("%Y%m%d")
        try:
            r = requests.get(PDF_URL.format(ymd=ymd), headers=HEADERS, timeout=60)
        except Exception as e:
            print(f"  [건너뜀] {ymd} 조회 실패: {type(e).__name__}")
            continue
        if r.status_code == 200 and len(r.content) > 2000:
            return r.content, ymd
    return None, None


def fetch_codes(blob):
    """투자종목정보(PDF) 엑셀에서 종목코드를 뽑는다."""
    try:
        df = pd.read_excel(io.BytesIO(blob), engine="xlrd", header=None)
    except Exception as e:
        return None, f"엑셀 읽기 실패: {type(e).__name__} {e}"

    # "종목코드" 머리글이 있는 칸만 읽는다. 평가금액이 우연히 6자리일 때
    # 종목코드로 잘못 읽는 일을 막는다.
    col = None
    for r_i in range(min(10, len(df))):
        for c_i in range(df.shape[1]):
            if str(df.iat[r_i, c_i]).strip() == "종목코드":
                col = c_i
                break
        if col is not None:
            break
    if col is None:
        return None, "엑셀에서 '종목코드' 칸을 못 찾았습니다 (서식이 바뀐 듯)"

    codes = []
    for val in df.iloc[:, col]:
        s = str(val).strip()
        if re.fullmatch(r"\d{6}", s):
            codes.append(s)

    # 순서 유지하며 중복 제거
    seen = set()
    uniq = [c for c in codes if not (c in seen or seen.add(c))]
    return uniq, None


def get_kospi200_codes():
    """코스피200 종목코드 목록과 기준일을 돌려준다."""
    print("  KODEX 200 투자종목정보(PDF) 조회 중...")
    blob, ymd = download_pdf()
    if not blob:
        print("  [실패] 최근 2주 사이에 받을 자료가 없습니다.")
        print("         사이트가 바뀌었을 수 있습니다. PDF_URL을 확인하세요.")
        return None, None

    codes, err = fetch_codes(blob)
    if err:
        print(f"  [실패] {err}")
        return None, None

    if not (MIN_COUNT <= len(codes) <= MAX_COUNT):
        print(f"  [실패] 받아온 종목이 {len(codes)}개입니다. "
              f"({MIN_COUNT}~{MAX_COUNT}개여야 정상)")
        print("         자료가 깨진 것으로 보고 저장하지 않습니다.")
        return None, None

    print(f"  ✓ 기준일 {ymd[:4]}-{ymd[4:6]}-{ymd[6:]} · {len(codes)}개 종목")
    return codes, ymd


def main():
    parser = argparse.ArgumentParser(description="코스피200 명단 수집")
    parser.add_argument("--dry-run", action="store_true",
                        help="파일을 고치지 않고 결과만 출력")
    args = parser.parse_args()

    print()
    print("=" * 62)
    print("  코스피200 명단 수집")
    print("=" * 62)

    codes, ymd = get_kospi200_codes()
    if not codes:
        sys.exit(1)
    code_set = set(codes)

    if not os.path.exists(MARKET_FILE):
        print(f"\n  [중단] {MARKET_FILE}이 없습니다.")
        print("  먼저 ecos_dart_collector_v3.py를 실행하세요.")
        sys.exit(1)

    with open(MARKET_FILE, encoding="utf-8-sig") as f:
        market = json.load(f)
    entries = market.get("market", market)

    added = kept = removed = 0
    matched_names = []
    for name, info in entries.items():
        if not isinstance(info, dict):
            continue
        code = str(info.get("c", "")).zfill(6)
        if code in code_set:
            if info.get("k2") == 1:
                kept += 1
            else:
                added += 1
            info["k2"] = 1
            matched_names.append(name)
        elif "k2" in info:
            # 지수에서 빠진 종목의 묵은 표시를 지운다.
            del info["k2"]
            removed += 1

    print()
    print(f"  허브 종목 {len(entries)}개 중 코스피200 {len(matched_names)}개")
    print(f"    새로 표시 {added}개 · 그대로 {kept}개 · 표시 지움 {removed}개")
    print(f"  (코스피200 {len(codes)}개 중 "
          f"{len(codes) - len(matched_names)}개는 허브에 없는 종목 — "
          f"무배당이면 정상입니다)")

    if args.dry_run:
        print("\n  --dry-run 이라 파일은 그대로 둡니다.")
        print()
        return

    market["kospi200_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    market["kospi200_base_date"] = f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}"
    with open(MARKET_FILE, "w", encoding="utf-8") as f:
        json.dump(market, f, ensure_ascii=False, separators=(",", ":"))
    print(f"\n  💾 {MARKET_FILE} 업데이트됨")

    with open(LIST_FILE, "w", encoding="utf-8") as f:
        json.dump({"base_date": f"{ymd[:4]}-{ymd[4:6]}-{ymd[6:]}",
                   "updated_at": datetime.now().strftime("%Y-%m-%d %H:%M"),
                   "source": "KODEX 200 투자종목정보(PDF)",
                   "codes": codes}, f, ensure_ascii=False, indent=1)
    print(f"  💾 {LIST_FILE} 저장됨 (명단 사본)")

    print()
    print("  👉 이제 허브에서 market_data.json을 다시 업로드하세요.")
    print("  👉 스크리너 시장 필터의 KOSPI 200이 동작합니다.")
    print()
    print("  코스피200은 해마다 6월·12월에 바뀝니다. 그때 다시 실행하세요.")
    print()


if __name__ == "__main__":
    main()
