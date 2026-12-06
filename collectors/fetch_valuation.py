"""
EPS·BPS·PER·PBR 수집 스크립트
=============================
허브의 상대가치(RV) 화면에 손으로 넣던 값을 자동으로 채운다.

두 가지를 한다.
  1) 연도별 EPS·배당성향·BPS → dart_dividend.json 의 years_data 에 추가
  2) 현재 PER·EPS·PBR·BPS    → market_data.json 의 각 종목에 추가

PER·PBR 밴드는 허브가 화면에서 계산한다.
  PER = 그 해 주가(stk_price) ÷ 그 해 EPS
  PBR = 그 해 주가(stk_price) ÷ 그 해 BPS
주가는 dart_dividend.json 에 이미 들어 있다 (배당기준일 주가 역산값).

사용법:
  python fetch_valuation.py              # 둘 다
  python fetch_valuation.py --dart       # 연도별 EPS·BPS 만 (DART, 15분)
  python fetch_valuation.py --now        # 현재값 만 (네이버, 3분)
  python fetch_valuation.py --prune      # BPS 걸러내기 만 (10초)
  python fetch_valuation.py --limit 20   # 앞 20종목만 (시험용)

입력: dart_dividend.json, market_data.json (같은 폴더)
출력: 같은 두 파일 덮어쓰기 (기존 내용 유지 + 항목 추가)

필요 패키지:
  pip install requests

API 키: 같은 폴더의 api_keys.local.json 의 DART 값을 쓴다.

어디서 가져오는가
  연도별 EPS·배당성향: DART 배당에 관한 사항(alotMatter). 수집기가 배당을 받을 때
    쓰는 바로 그 표에 "(연결)주당순이익(원)" 과 "(연결)현금배당성향(%)" 줄이 있다.
  연도별 BPS: 자본총계 ÷ 주식수. 자본총계는 DART 주요계정(fnlttSinglAcnt),
    주식수는 같은 배당 표의 당기순이익 ÷ 주당순이익 으로 구한다.
  현재값: 네이버 종목 API. 키가 필요 없다.

DART 는 2015년부터 제공한다. 한 번 부르면 당기·전기·전전기 3개 연도가 와서
종목당 4번만 부르면 11년치가 채워진다.

주의
  ecos_dart_collector_v3.py 를 다시 돌리면 dart_dividend.json 과 market_data.json 을
  처음부터 새로 만들기 때문에 여기서 넣은 값이 모두 날아간다. 전체 재수집 뒤에는
  이 스크립트를 다시 돌려야 한다.

예상 소요: 700종목 기준 DART 15분 + 네이버 3분
"""

import sys
import os
import json
import time
import argparse
from datetime import datetime

try:
    import requests
except ImportError:
    print("=" * 60)
    print("  [설치 필요] pip install requests")
    print("=" * 60)
    sys.exit(1)


DART_FILE = "dart_dividend.json"
MARKET_FILE = "market_data.json"
KEY_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                        'api_keys.local.json')

DART_BASE = "https://opendart.fss.or.kr/api"
NAVER_URL = "https://m.stock.naver.com/api/stock/{code}/integration"
NAVER_HEADERS = {
    "User-Agent": ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) "
                   "Chrome/131.0.0.0 Safari/537.36"),
    "Referer": "https://m.stock.naver.com/",
}

DART_FROM = 2015          # DART 제공 시작 연도
DELAY_DART = 0.12
DELAY_NAVER = 0.15

# 배당 표에서 찾을 줄 이름. 회사마다 (연결)/(별도) 표기가 다르다.
EPS_KEYS = ["주당순이익", "주당순손익", "주당순이익(손실)"]
PAYOUT_KEYS = ["현금배당성향"]
NETINC_KEYS = ["당기순이익", "당기순손익", "당기순이익(손실)"]

# BPS 걸러내기 기준 (phase_prune 참고)
PBR_ABSURD_LO = 0.02      # 그 해 PBR 이 이보다 낮으면 자료가 깨진 것으로 본다
PBR_ABSURD_HI = 50
PBR_GAP_LO = 0.25         # 지금 PBR 과 몇 배까지 벌어지는 것을 받아들일지
PBR_GAP_HI = 4


def load_dart_key():
    if not os.path.exists(KEY_FILE):
        print(f"  [키] {KEY_FILE} 이(가) 없습니다.")
        print('       {"ECOS": "발급받은키", "DART": "발급받은키"} 형태로 만드세요.')
        sys.exit(1)
    with open(KEY_FILE, encoding='utf-8-sig') as f:
        d = json.load(f)
    key = str(d.get("DART", "")).strip()
    if not key:
        print(f"  [키] {KEY_FILE} 에 DART 키가 비어 있습니다.")
        sys.exit(1)
    return key


def to_num(s):
    """DART 금액 문자열 → 숫자. '-' 나 빈칸은 None."""
    s = str(s or "").replace(",", "").strip()
    if not s or s in ("-", "—"):
        return None
    neg = s.startswith("(") and s.endswith(")")
    if neg:
        s = s[1:-1]
    try:
        v = float(s)
    except ValueError:
        return None
    return -v if neg else v


def pick_row(rows, keys, exclude=()):
    """se 에 keys 중 하나가 들어간 줄을 찾는다. 연결 우선, 없으면 별도."""
    hits = []
    for r in rows:
        se = str(r.get("se", "")).replace(" ", "")
        if any(x in se for x in exclude):
            continue
        if not any(k.replace(" ", "") in se for k in keys):
            continue
        rank = 0 if "연결" in se else (1 if "별도" in se else 2)
        hits.append((rank, r))
    if not hits:
        return None
    hits.sort(key=lambda x: x[0])
    return hits[0][1]


def anchor_years(last_year):
    """한 번 부르면 3개 연도가 오므로, 3년 간격으로 기준연도를 잡는다."""
    ys = []
    y = last_year
    while y >= DART_FROM:
        ys.append(y)
        y -= 3
    # 과거부터 채운다. 같은 연도가 두 번 나오면 먼저(옛 보고서) 값을 쓴다.
    return sorted(ys)


def fetch_dart_years(key, corp_code, last_year):
    """종목 하나의 연도별 EPS·배당성향·주식수를 모은다."""
    out = {}   # year -> {"eps":, "payout":, "shares":}
    for anchor in anchor_years(last_year):
        try:
            r = requests.get(f"{DART_BASE}/alotMatter.json",
                             params={"crtfc_key": key, "corp_code": corp_code,
                                     "bsns_year": str(anchor),
                                     "reprt_code": "11011"},
                             timeout=20).json()
        except Exception:
            time.sleep(DELAY_DART)
            continue
        if r.get("status") != "000" or not r.get("list"):
            time.sleep(DELAY_DART)
            continue

        rows = r["list"]
        eps_row = pick_row(rows, EPS_KEYS)
        po_row = pick_row(rows, PAYOUT_KEYS)
        # 당기순이익 줄은 주당순이익과 글자가 겹치므로 '주당' 이 든 줄은 뺀다.
        ni_row = pick_row(rows, NETINC_KEYS, exclude=("주당",))

        for col, yr in (("thstrm", anchor),
                        ("frmtrm", anchor - 1),
                        ("lwfr", anchor - 2)):
            if yr < DART_FROM:
                continue
            eps = to_num(eps_row.get(col)) if eps_row else None
            po = to_num(po_row.get(col)) if po_row else None
            ni = to_num(ni_row.get(col)) if ni_row else None
            if eps is None and po is None:
                continue
            cur = out.setdefault(yr, {})
            # 먼저 채운 값(옛 보고서)을 유지한다. 액면분할 전후 값이
            # 섞이면 주가와 기준이 어긋나기 때문.
            if eps is not None and "eps" not in cur:
                cur["eps"] = round(eps, 2)
            if po is not None and "payout" not in cur:
                cur["payout"] = round(po, 2)
            # 주식수 = 당기순이익(백만원) ÷ 주당순이익(원)
            if ni and eps and eps != 0 and "shares" not in cur:
                cur["shares"] = (ni * 1_000_000) / eps
        time.sleep(DELAY_DART)
    return out


def fetch_dart_equity(key, corp_code, last_year):
    """종목 하나의 연도별 자본총계를 모은다 (원 단위)."""
    out = {}
    for anchor in anchor_years(last_year):
        got = None
        for fs_div in ("CFS", "OFS"):   # 연결 우선, 없으면 별도
            try:
                r = requests.get(f"{DART_BASE}/fnlttSinglAcnt.json",
                                 params={"crtfc_key": key, "corp_code": corp_code,
                                         "bsns_year": str(anchor),
                                         "reprt_code": "11011",
                                         "fs_div": fs_div},
                                 timeout=25).json()
            except Exception:
                time.sleep(DELAY_DART)
                continue
            if r.get("status") == "000" and r.get("list"):
                got = r["list"]
                break
            time.sleep(DELAY_DART)
        if not got:
            continue

        eq = None
        for row in got:
            if str(row.get("account_nm", "")).replace(" ", "") == "자본총계":
                eq = row
                break
        if eq:
            for col, yr in (("thstrm_amount", anchor),
                            ("frmtrm_amount", anchor - 1),
                            ("bfefrmtrm_amount", anchor - 2)):
                if yr < DART_FROM:
                    continue
                v = to_num(eq.get(col))
                if v and yr not in out:
                    out[yr] = v
        time.sleep(DELAY_DART)
    return out


def fetch_naver_now(code):
    """네이버에서 현재 PER·EPS·PBR·BPS·추정값을 받는다."""
    try:
        r = requests.get(NAVER_URL.format(code=code),
                         headers=NAVER_HEADERS, timeout=15)
        if r.status_code != 200:
            return None
        d = r.json()
    except Exception:
        return None

    want = {"per": "per", "eps": "eps", "pbr": "pbr", "bps": "bps",
            "cnsPer": "cper", "cnsEps": "ceps"}
    out = {}
    for row in d.get("totalInfos", []):
        k = want.get(row.get("code"))
        if not k:
            continue
        v = to_num(str(row.get("value", "")).replace("배", "")
                   .replace("원", "").replace("%", ""))
        if v is not None and v != 0:
            out[k] = round(v, 2)
    return out or None


def phase_dart(key, limit):
    print()
    print("=" * 62)
    print("  1단계 · 연도별 EPS·배당성향·BPS (DART)")
    print("=" * 62)

    if not os.path.exists(DART_FILE):
        print(f"  [중단] {DART_FILE} 이 없습니다.")
        return False
    with open(DART_FILE, encoding="utf-8-sig") as f:
        doc = json.load(f)
    divs = doc.get("dividends", doc)

    items = [(n, d) for n, d in divs.items() if isinstance(d, dict) and d.get("corp_code")]
    if limit:
        items = items[:limit]
    last_year = datetime.now().year - 1
    print(f"  {len(items)}개 종목 · {DART_FROM}~{last_year} ({len(anchor_years(last_year))}회 호출/종목)")
    print()

    n_eps = n_bps = n_fail = 0
    t0 = time.time()
    for i, (name, d) in enumerate(items, 1):
        if i % 25 == 0 or i == len(items):
            el = time.time() - t0
            eta = el / i * (len(items) - i)
            print(f"    [{i}/{len(items)}] EPS {n_eps}종목 · BPS {n_bps}종목 "
                  f"· 남은 시간 약 {eta/60:.0f}분")
        corp = d["corp_code"]
        yd = d.setdefault("years_data", {})
        try:
            vals = fetch_dart_years(key, corp, last_year)
            equity = fetch_dart_equity(key, corp, last_year)
        except Exception:
            n_fail += 1
            continue
        if not vals:
            n_fail += 1
            continue

        got_eps = got_bps = False
        for yr, v in vals.items():
            slot = yd.setdefault(str(yr), {})
            if v.get("eps") is not None:
                slot["eps"] = v["eps"]
                got_eps = True
            if v.get("payout") is not None:
                slot["payout"] = v["payout"]
            sh = v.get("shares")
            eq = equity.get(yr)
            if sh and eq and sh > 0:
                slot["bps"] = round(eq / sh)
                got_bps = True
        if got_eps:
            n_eps += 1
        if got_bps:
            n_bps += 1

    doc["valuation_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    with open(DART_FILE, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)

    print()
    print(f"  💾 {DART_FILE} 업데이트됨")
    print(f"     EPS 들어간 종목 {n_eps}개 · BPS 들어간 종목 {n_bps}개 · 실패 {n_fail}개")
    return True


def phase_now(limit):
    print()
    print("=" * 62)
    print("  2단계 · 현재 PER·EPS·PBR·BPS (네이버)")
    print("=" * 62)

    if not os.path.exists(MARKET_FILE):
        print(f"  [중단] {MARKET_FILE} 이 없습니다.")
        return False
    with open(MARKET_FILE, encoding="utf-8-sig") as f:
        doc = json.load(f)
    entries = doc.get("market", doc)

    items = [(n, v) for n, v in entries.items()
             if isinstance(v, dict) and v.get("c")]
    if limit:
        items = items[:limit]
    print(f"  {len(items)}개 종목")
    print()

    ok = fail = 0
    t0 = time.time()
    for i, (name, v) in enumerate(items, 1):
        if i % 50 == 0 or i == len(items):
            el = time.time() - t0
            eta = el / i * (len(items) - i)
            print(f"    [{i}/{len(items)}] 받음 {ok}개 · 남은 시간 약 {eta/60:.0f}분")
        got = fetch_naver_now(str(v["c"]).zfill(6))
        if got:
            v.update(got)
            ok += 1
        else:
            fail += 1
        time.sleep(DELAY_NAVER)

    doc["valuation_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    with open(MARKET_FILE, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, separators=(",", ":"))

    print()
    print(f"  💾 {MARKET_FILE} 업데이트됨 (받음 {ok}개 · 못 받음 {fail}개)")
    return True


def phase_prune():
    """BPS 가 엉뚱하게 나온 종목을 걸러낸다.

    BPS 는 자본총계 ÷ 주식수 이고, 주식수는 배당 표의 당기순이익 ÷ 주당순이익
    으로 구한다. 지배주주 몫과 전체가 섞여 있는 회사(지주회사 등)에서는
    주식수가 몇 배씩 틀리고, 그러면 그 종목 PBR 밴드가 통째로 어긋난다.

    PBR 은 비율이라 액면분할에는 영향이 없다. 그래서 그 해 PBR 을 지금
    PBR(네이버)과 맞춰 보고, 너무 벌어지면 그 종목 BPS 를 모두 지운다.
    EPS 와 배당성향은 그대로 남긴다.
    """
    print()
    print("=" * 62)
    print("  3단계 · BPS 걸러내기")
    print("=" * 62)

    if not (os.path.exists(DART_FILE) and os.path.exists(MARKET_FILE)):
        print("  [건너뜀] 두 JSON 이 모두 있어야 합니다.")
        return False
    with open(DART_FILE, encoding="utf-8-sig") as f:
        doc = json.load(f)
    with open(MARKET_FILE, encoding="utf-8-sig") as f:
        market = json.load(f)
    divs = doc.get("dividends", doc)
    entries = market.get("market", market)

    n_year = n_stock = 0
    for name, d in divs.items():
        if not isinstance(d, dict):
            continue
        yd = d.get("years_data") or {}
        if not yd:
            continue

        # 1) 말이 안 되는 연도를 먼저 지운다
        for y, row in yd.items():
            bps = row.get("bps")
            px = row.get("stk_price")
            if not bps:
                continue
            if bps <= 0:
                del row["bps"]
                n_year += 1
                continue
            if px and not (PBR_ABSURD_LO <= px / bps <= PBR_ABSURD_HI):
                del row["bps"]
                n_year += 1

        # 2) 가장 최근 연도 PBR 을 지금 PBR 과 맞춰 본다
        now_pbr = (entries.get(name) or {}).get("pbr")
        if not now_pbr or now_pbr <= 0:
            continue
        ys = sorted((int(y) for y, r in yd.items()
                     if r.get("bps") and r.get("stk_price")), reverse=True)
        if not ys:
            continue
        row = yd[str(ys[0])]
        gap = (row["stk_price"] / row["bps"]) / now_pbr
        if not (PBR_GAP_LO <= gap <= PBR_GAP_HI):
            for r in yd.values():
                if "bps" in r:
                    del r["bps"]
                    n_year += 1
            n_stock += 1

    doc["valuation_updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    with open(DART_FILE, "w", encoding="utf-8") as f:
        json.dump(doc, f, ensure_ascii=False, indent=2)

    left = sum(1 for d in divs.values()
               if isinstance(d, dict)
               and any(r.get("bps") for r in (d.get("years_data") or {}).values()))
    print(f"  💾 BPS 지운 종목 {n_stock}개 · 지운 연도 {n_year}개 · 남은 종목 {left}개")
    return True


def main():
    p = argparse.ArgumentParser(description="EPS·BPS·PER·PBR 수집")
    p.add_argument("--dart", action="store_true", help="연도별 EPS·BPS 만")
    p.add_argument("--now", action="store_true", help="현재값 만")
    p.add_argument("--prune", action="store_true", help="BPS 걸러내기 만")
    p.add_argument("--limit", type=int, default=None, help="앞 N종목만 (시험용)")
    args = p.parse_args()

    only = args.dart or args.now or args.prune
    do_dart = args.dart or not only
    do_now = args.now or not only
    do_prune = args.prune or not only

    if do_dart:
        phase_dart(load_dart_key(), args.limit)
    if do_now:
        phase_now(args.limit)
    if do_prune and not args.limit:
        phase_prune()

    print()
    print("  👉 이제 허브에서 두 JSON 을 다시 업로드하세요.")
    print("  👉 관심종목의 EPS·PER·PBR 칸이 자동으로 채워집니다.")
    print()


if __name__ == "__main__":
    main()
