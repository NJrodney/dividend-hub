"""
국채 3년 금리 빠른 패치 스크립트
==================================================
ECOS에서 최근 국채 금리만 받아서 analysis_tool_data.json의
BR 정보만 업데이트합니다.

특징:
  ✓ DART 배당 조회 생략
  ✓ KIND 조회 생략
  ✓ 주가 조회 생략
  ✓ 약 10초 이내 완료

사용법:
  python fetch_br_recent.py

입력: analysis_tool_data.json (같은 폴더)
출력: analysis_tool_data.json의 BR, BR_RECENT 갱신

필요 패키지:
  pip install requests
"""

import sys
import os
import json
from datetime import datetime

try:
    import requests
except ImportError:
    print("[설치 필요] pip install requests")
    sys.exit(1)


TOOL_FILE = "analysis_tool_data.json"

# ECOS API 설정
# ECOS 키는 저장소에 올리지 않는다. api_keys.local.json 의 "ECOS" 값을 쓴다.
# 우선순위: 환경변수 ECOS_API_KEY -> api_keys.local.json
KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'api_keys.local.json')
ECOS_BASE = "https://ecos.bok.or.kr/api"
STAT_CODE = "817Y002"   # 시장금리
ITEM_CODE = "010200000" # 국고채 3년


def get_api_key():
    """ECOS 키: 환경변수 또는 api_keys.local.json"""
    env_key = os.environ.get("ECOS_API_KEY")
    if env_key and len(env_key) > 10:
        return env_key
    if os.path.exists(KEY_FILE):
        try:
            with open(KEY_FILE, encoding="utf-8-sig") as f:
                key = str(json.load(f).get("ECOS", "")).strip()
            if len(key) > 10:
                return key
        except Exception as e:
            print(f"[키] {KEY_FILE} 읽기 실패: {e}")
    print(f"[키] {KEY_FILE} 에서 ECOS 키를 찾지 못했습니다.")
    print('      {"ECOS": "발급받은키", "DART": "발급받은키"} 형태로 만들어 주세요.')
    sys.exit(1)


ECOS_API_KEY = get_api_key()

NOW = datetime.now()
CUR_YEAR = NOW.year
DART_FROM = 2015  # 국채 이력 시작


def fetch_year_rates(year):
    """특정 연도의 국채 금리 일별 데이터 가져오기"""
    s = f"{year}0101"
    e = f"{year}1231" if year < CUR_YEAR else NOW.strftime("%Y%m%d")
    url = (f"{ECOS_BASE}/StatisticSearch/{ECOS_API_KEY}"
           f"/json/kr/1/400/{STAT_CODE}/D/{s}/{e}/{ITEM_CODE}")

    try:
        resp = requests.get(url, timeout=15)
        d = resp.json()
        if "RESULT" in d:
            # API 에러 메시지 출력
            print(f"  {year}: ✗ API 에러 — {d['RESULT'].get('MESSAGE', '알 수 없음')}")
            return None, None, None

        rows = next(iter(d.values()), {}).get("row", [])
        if not rows:
            print(f"  {year}: 데이터 없음 (응답에 row 없음)")
            return None, None, None

        dec_vals, all_vals, dated_vals = [], [], []
        for r in rows:
            t, v = r.get("TIME", ""), r.get("DATA_VALUE", "").strip()
            if len(t) == 8 and v:
                try:
                    val = float(v)
                    all_vals.append(val)
                    dated_vals.append((t, val))
                    if t[4:6] == "12":
                        dec_vals.append(val)
                except:
                    pass

        ann = round(sum(all_vals) / len(all_vals), 3) if all_vals else None
        dec = round(sum(dec_vals) / len(dec_vals), 3) if dec_vals else None

        return dec, ann, dated_vals
    except Exception as e:
        print(f"  {year}: ✗ {e}")
        return None, None, None


def main():
    print("=" * 62)
    print("  국채 금리 빠른 패치 (BR_RECENT 포함)")
    print("=" * 62)

    # API 키 확인
    key_masked = ECOS_API_KEY[:4] + "..." + ECOS_API_KEY[-4:] if len(ECOS_API_KEY) > 8 else "(너무 짧음)"
    print(f"\nECOS API 키: {key_masked}")
    print(f"  출처: {'환경변수' if os.environ.get('ECOS_API_KEY') else KEY_FILE}")
    print()

    if not os.path.exists(TOOL_FILE):
        print(f"\n[오류] {TOOL_FILE} 파일이 없습니다.")
        print("먼저 ecos_dart_collector_v3.py를 실행해야 합니다.")
        return

    with open(TOOL_FILE, "r", encoding="utf-8") as f:
        tool_data = json.load(f)

    existing_br = tool_data.get("BR", {})
    print(f"\n현재 저장된 국채: {len(existing_br)}개 연도")
    print()

    # 모든 연도 갱신 (과거 데이터는 변화 없지만 일관성 위해)
    br_dec = {}
    br_recent = None

    for year in range(DART_FROM, CUR_YEAR + 1):
        dec, ann, dated_vals = fetch_year_rates(year)
        if dec is None and ann is None:
            print(f"  {year}: 데이터 없음")
            continue

        if year == CUR_YEAR:
            # 올해: 최근 30영업일 평균 = BR_RECENT
            if dated_vals:
                dated_vals.sort(key=lambda x: x[0])
                last30 = [v for _, v in dated_vals[-30:]]
                recent = round(sum(last30) / len(last30), 3) if last30 else ann
                br_recent = recent
                # BR[올해]는 12월 평균 있으면 그것, 없으면 최근30일
                br_dec[year] = dec if dec else recent
                dc_label = f"12월={dec:.3f}%" if dec else "(미공시)"
                print(f"  {year}: {dc_label}  최근30일={recent:.3f}%  연평균={ann:.3f}%")
            else:
                br_dec[year] = ann
                print(f"  {year}: 연평균={ann:.3f}%")
        else:
            # 과거: 12월 평균
            br_dec[year] = dec if dec else ann
            if dec:
                print(f"  {year}: 12월={dec:.3f}%  연평균={ann:.3f}%")
            else:
                print(f"  {year}: 12월 데이터 없음 → 연평균 사용 ({ann:.3f}%)")

    # analysis_tool_data.json 업데이트
    # 안전장치: 새로 받아온 값이 거의 없으면 기존 BR 보존
    if len(br_dec) < 3:
        print()
        print("=" * 62)
        print(f"  ⚠ 새로 받아온 데이터가 {len(br_dec)}개뿐이라 기존 BR 값을 보존합니다.")
        print("  ECOS API 키를 확인하세요 (ecos_dart_collector_v3.py와 같은 키여야 함)")
        print("=" * 62)
        if br_recent is not None:
            tool_data["BR_RECENT"] = br_recent
            tool_data["BR_RECENT_AT"] = NOW.strftime("%Y-%m-%d")
            with open(TOOL_FILE, "w", encoding="utf-8") as f:
                json.dump(tool_data, f, ensure_ascii=False, indent=2)
            print(f"  💾 BR_RECENT ({br_recent:.3f}%)만 업데이트")
        else:
            print("  파일 변경 없음")
        return

    tool_data["BR"] = {str(y): v for y, v in br_dec.items()}
    if br_recent is not None:
        tool_data["BR_RECENT"] = br_recent
        tool_data["BR_RECENT_AT"] = NOW.strftime("%Y-%m-%d")
    tool_data["updated_at"] = NOW.strftime("%Y-%m-%d %H:%M")

    with open(TOOL_FILE, "w", encoding="utf-8") as f:
        json.dump(tool_data, f, ensure_ascii=False, indent=2)

    print()
    print("=" * 62)
    br_recent_str = f"{br_recent:.3f}%" if br_recent else "N/A"
    print(f"  💾 {TOOL_FILE} 업데이트 완료")
    print(f"  국채 {len(br_dec)}개 연도 + BR_RECENT {br_recent_str}")
    print("=" * 62)
    print()
    print("  👉 허브에서 analysis_tool_data.json 재업로드하세요")
    print()


if __name__ == "__main__":
    main()
