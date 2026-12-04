"""
US Dividend Hub - 로컬 백엔드 서버
실행: python server.py
접속: http://localhost:5000
"""

from flask import Flask, jsonify, request, send_from_directory
from flask_cors import CORS
import yfinance as yf
import time
import threading
import os
from datetime import datetime, timedelta

app = Flask(__name__)
CORS(app)

# HTML 파일이 있는 폴더 (server.py와 같은 폴더)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ── 캐시 (같은 종목 반복 조회 방지, 15분 유효) ──────────
_cache = {}
_cache_lock = threading.Lock()
CACHE_TTL = 3600  # 1시간

def get_cached(ticker):
    with _cache_lock:
        if ticker in _cache:
            data, ts = _cache[ticker]
            if time.time() - ts < CACHE_TTL:
                return data
    return None

def set_cached(ticker, data):
    with _cache_lock:
        _cache[ticker] = (data, time.time())


# ── 단일 종목 데이터 조회 ────────────────────────────────
def fetch_quote(symbol):
    cached = get_cached(symbol)
    if cached:
        return cached

    try:
        t = yf.Ticker(symbol)

        # 가격: 5일치로 넉넉히 가져와서 NaN 제거 후 마지막 유효값 사용
        hist = t.history(period='5d', auto_adjust=True)
        hist_clean = hist['Close'].dropna()
        price = round(float(hist_clean.iloc[-1]), 2) if not hist_clean.empty else None
        prev  = round(float(hist_clean.iloc[-2]), 2) if len(hist_clean) >= 2 else None
        change    = round(price - prev, 2)            if price and prev else None
        changePct = round((price - prev)/prev*100, 2) if price and prev else None
        # 주식분할 감지: 등락률이 ±50% 초과이면 분할/병합으로 간주하고 당일 데이터만 사용
        if changePct and abs(changePct) > 50:
            change    = None
            changePct = None

        # 1년 / 5년 주가 상승률 계산 (토탈 리턴 분석용)
        try:
            hist1y = t.history(period='1y', auto_adjust=True)
            hist1y_clean = hist1y['Close'].dropna()
            price_1y_ago  = round(float(hist1y_clean.iloc[0]), 2) if not hist1y_clean.empty else None
            price_cagr_1y = round((price / price_1y_ago - 1) * 100, 2) if price and price_1y_ago else None
        except:
            price_1y_ago  = None
            price_cagr_1y = None

        try:
            import pandas as pd
            hist5y = t.history(period='5y', auto_adjust=True)
            hist5y_clean = hist5y['Close'].dropna()
            # 실제 데이터가 4년(약 1000 거래일) 이상인지 확인
            # 짧은 ETF는 CAGR 계산 왜곡 방지
            if not hist5y_clean.empty and len(hist5y_clean) >= 1000:
                price_5y_ago  = round(float(hist5y_clean.iloc[0]), 2)
                actual_years  = len(hist5y_clean) / 252  # 실제 연수
                price_cagr_5y = round(((price / price_5y_ago) ** (1/actual_years) - 1) * 100, 2) \
                                if price and price_5y_ago > 0 else None
                # 비정상값 필터 (-50% ~ +100%)
                if price_cagr_5y and (price_cagr_5y < -50 or price_cagr_5y > 100):
                    price_cagr_5y = None
            else:
                price_5y_ago  = None
                price_cagr_5y = None  # 데이터 부족 → null
        except:
            price_5y_ago  = None
            price_cagr_5y = None

        # 기업 정보
        try:
            full_info     = t.info
            raw_yield     = full_info.get('dividendYield')    # 소수 형태 (0.032 = 3.2%)
            dividend_rate = full_info.get('dividendRate')     # 연간 배당금 달러

            # dividendRate 없으면 최근 1년 배당 히스토리 합산으로 계산
            if not dividend_rate:
                try:
                    div_hist = t.dividends
                    if not div_hist.empty:
                        import pandas as pd
                        one_year_ago = pd.Timestamp.now(tz='UTC') - pd.DateOffset(years=1)
                        recent_divs  = div_hist[div_hist.index >= one_year_ago]
                        if not recent_divs.empty:
                            dividend_rate = round(float(recent_divs.sum()), 4)
                except:
                    dividend_rate = None

            # 배당 CAGR 5년 계산 (Rule of 72용)
            div_cagr_5y = None
            try:
                div_hist = t.dividends
                if not div_hist.empty:
                    import pandas as pd
                    now = pd.Timestamp.now(tz='UTC')
                    # 최근 1년 배당 합산
                    div_1y_recent = div_hist[div_hist.index >= now - pd.DateOffset(years=1)]
                    # 5년 전 1년치 배당 합산 (최근 1년치와 같은 1년 구간이어야 비교가 됨)
                    div_1y_5yago  = div_hist[
                        (div_hist.index >= now - pd.DateOffset(years=6)) &
                        (div_hist.index <  now - pd.DateOffset(years=5))
                    ]
                    recent_sum = float(div_1y_recent.sum()) if not div_1y_recent.empty else None
                    old_sum    = float(div_1y_5yago.sum())  if not div_1y_5yago.empty  else None
                    if recent_sum and old_sum and old_sum > 0 and recent_sum > 0:
                        # CAGR: (최근/5년전)^(1/5) - 1
                        div_cagr_5y = round(((recent_sum / old_sum) ** (1/5) - 1) * 100, 2)
                        # 비정상값 필터
                        if div_cagr_5y < -30 or div_cagr_5y > 100:
                            div_cagr_5y = None
            except:
                div_cagr_5y = None

            # 1) dividendRate + 현재가로 직접 계산 (가장 정확)
            if price and dividend_rate and dividend_rate > 0:
                calc_yield = round(dividend_rate / price * 100, 2)
                # 비정상값 필터 (50% 초과는 데이터 오류)
                live_yield = calc_yield if calc_yield < 50 else None

            # 2) dividendRate 없으면 dividendYield 사용
            elif raw_yield:
                if raw_yield < 1:
                    calc_yield = round(raw_yield * 100, 2)
                else:
                    calc_yield = round(raw_yield, 2)
                live_yield = calc_yield if calc_yield < 50 else None
            else:
                live_yield = None
            high52  = full_info.get('fiftyTwoWeekHigh')
            low52   = full_info.get('fiftyTwoWeekLow')
            mkt_cap = full_info.get('marketCap')
            volume  = full_info.get('volume') or full_info.get('averageVolume')
        except:
            fast = t.fast_info
            live_yield    = None
            dividend_rate = None
            high52  = getattr(fast, 'year_high', None)
            low52   = getattr(fast, 'year_low',  None)
            mkt_cap = getattr(fast, 'market_cap', None)
            volume  = getattr(fast, 'three_month_average_volume', None)

        result = {
            'symbol':       symbol,
            'price':        price,
            'change':       change,
            'changePct':    changePct,
            'high52':       high52,
            'low52':        low52,
            'volume':       volume,
            'mktCap':       mkt_cap,
            'liveYield':    live_yield,
            'dividendRate': dividend_rate,
            'divCagr5y':    div_cagr_5y,     # 배당 5년 CAGR (%)
            'price1yAgo':   price_1y_ago,
            'priceCagr1y':  price_cagr_1y,
            'priceCagr5y':  price_cagr_5y,
            'cachedAt':     datetime.now().strftime('%H:%M:%S'),
        }
        set_cached(symbol, result)
        return result

    except Exception as e:
        return {'symbol': symbol, 'error': str(e)}


# ── API 엔드포인트 ───────────────────────────────────────

@app.route('/')
def index():
    """브라우저에서 http://localhost:5000 으로 접속하면 HTML 바로 열림"""
    return send_from_directory(BASE_DIR, 'us_dividend_hub_v4.html')

@app.route('/health')
def health():
    return jsonify({'status': 'ok', 'time': datetime.now().isoformat()})


@app.route('/quote/<symbol>')
def quote(symbol):
    """단일 종목: GET /quote/KO"""
    data = fetch_quote(symbol.upper())
    return jsonify(data)


@app.route('/quotes', methods=['POST'])
def quotes():
    """
    배치 조회: POST /quotes
    Body: {"tickers": ["KO", "PG", "MSFT", ...]}
    Returns: {"KO": {...}, "PG": {...}, ...}
    """
    body = request.get_json()
    if not body or 'tickers' not in body:
        return jsonify({'error': 'tickers 필드가 필요합니다'}), 400

    tickers = [t.upper().strip() for t in body['tickers'] if t.strip()]
    if len(tickers) > 50:
        return jsonify({'error': '한 번에 최대 50개까지 조회 가능합니다'}), 400

    results = {}
    for i, sym in enumerate(tickers):
        results[sym] = fetch_quote(sym)
        # Yahoo Finance rate limit 방지 (캐시 없는 경우만)
        if not get_cached(sym) and i < len(tickers) - 1:
            time.sleep(0.3)

    return jsonify({
        'data': results,
        'count': len([v for v in results.values() if 'error' not in v]),
        'fetchedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    })


@app.route('/kr/quote/<code>')
def kr_quote(code):
    """한국 주식 단일 조회: GET /kr/quote/005930"""
    code = code.strip().zfill(6)
    data = fetch_kr_quotes([code])
    return jsonify(data.get(code) or {'symbol': code, 'krCode': code, 'error': '조회 실패'})


@app.route('/kr/quotes', methods=['POST'])
def kr_quotes():
    """
    한국 주식 배치 조회: POST /kr/quotes
    Body: {"codes": ["005930", "033780", ...]}
    현재가/등락은 네이버 금융 실시간 API 한 번으로 전부 받아옴
    """
    body = request.get_json()
    if not body or 'codes' not in body:
        return jsonify({'error': 'codes 필드가 필요합니다'}), 400

    codes = [c.strip().zfill(6) for c in body['codes'] if c.strip()]
    if len(codes) > 100:
        return jsonify({'error': '한 번에 최대 100개까지 조회 가능합니다'}), 400

    results = fetch_kr_quotes(codes)
    for code in codes:
        results.setdefault(code, {'symbol': code, 'krCode': code, 'error': '네이버에서 못 찾음'})

    return jsonify({
        'data':      results,
        'count':     len([v for v in results.values() if 'error' not in v and v.get('price')]),
        'fetchedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    })


# ── 네이버 금융 실시간 시세 ───────────────────────────────
# 2026-12 확인: 옛 finance.naver.com/item/main.nhn 크롤링은 네이버 개편으로
# stock.naver.com(Next.js)으로 리다이렉트되어 더 이상 가격을 못 긁습니다.
# 아래 polling API 로 교체. 한 번에 100종목까지 묶어서 조회됩니다.
NAVER_POLL_URL = 'https://polling.finance.naver.com/api/realtime/domestic/stock/'
NAVER_HEADERS  = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'),
    'Accept':     'application/json',
    'Referer':    'https://m.stock.naver.com/',
}
NAVER_CHUNK = 100


def _num(v):
    """'192,000' 또는 '192000' 또는 숫자 → float, 못 읽으면 None"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    s = str(v).replace(',', '').strip()
    if not s or s in ('-', 'null', 'N/A'):
        return None
    try:
        return float(s)
    except ValueError:
        return None


def fetch_kr_prices_naver(codes):
    """
    네이버 금융 실시간 API로 현재가/등락률을 한 번에 조회.
    codes: ['005930', '069500', ...]  →  {'005930': {...}, ...}
    상장폐지·오타 코드는 네이버가 조용히 빼고 주므로 결과에 안 들어옴.
    """
    import requests
    out = {}
    if not codes:
        return out

    for i in range(0, len(codes), NAVER_CHUNK):
        part = codes[i:i + NAVER_CHUNK]
        try:
            r = requests.get(NAVER_POLL_URL + ','.join(part),
                             headers=NAVER_HEADERS, timeout=15)
            r.raise_for_status()
            datas = r.json().get('datas') or []
        except Exception as e:
            print(f"[KR] 네이버 시세 조회 실패 ({part[0]}~{part[-1]}): {e}")
            continue

        for it in datas:
            code = str(it.get('itemCode') or '').strip().zfill(6)
            if not code:
                continue

            price = _num(it.get('closePriceRaw')) or _num(it.get('closePrice'))
            chg   = _num(it.get('compareToPreviousClosePriceRaw'))
            if chg is None:
                chg = _num(it.get('compareToPreviousClosePrice'))
            pct   = _num(it.get('fluctuationsRatioRaw'))
            if pct is None:
                pct = _num(it.get('fluctuationsRatio'))

            # 부호 보정: 네이버 raw 값은 이미 부호가 붙어 있지만, 혹시
            # 절댓값으로 올 경우에 대비해 등락 방향으로 한 번 더 맞춤
            direction = ((it.get('compareToPreviousPrice') or {}).get('name') or '').upper()
            sign = -1 if direction == 'FALLING' else (1 if direction == 'RISING' else 0)
            if sign:
                if chg is not None:
                    chg = abs(chg) * sign
                if pct is not None:
                    pct = abs(pct) * sign

            market = ((it.get('stockExchangeType') or {}).get('name') or '').upper() or None

            out[code] = {
                'price':        int(price) if price is not None else None,
                'change':       chg,
                'changePct':    pct,
                'name':         it.get('stockName'),
                'market':       market,
                'volume':       _num(it.get('accumulatedTradingVolumeRaw')),
                'mktCap':       _num(it.get('marketValueFullRaw')),
                'marketStatus': it.get('marketStatus'),
                'tradedAt':     it.get('localTradedAt'),
            }

    return out


def enrich_kr_yf(code, market, price):
    """yfinance로 주가 5년 CAGR·배당 5년 CAGR·배당수익률 보강 (실패해도 조용히 넘어감)"""
    res = {'priceCagr5y': None, 'divCagr5y': None, 'liveYield': None, 'dividendRate': None}
    try:
        import pandas as pd
        t = yf.Ticker(kr_to_yf(code, market))

        # 주가 5년 CAGR — 실제 데이터 기간으로 연환산 (상장 짧은 ETF 왜곡 방지)
        hist = t.history(period='5y', auto_adjust=True)['Close'].dropna()
        if len(hist) and price:
            p0    = float(hist.iloc[0])
            years = len(hist) / 252
            if p0 > 0 and years >= 1:
                cagr = round(((price / p0) ** (1 / years) - 1) * 100, 2)
                res['priceCagr5y'] = cagr if -50 <= cagr <= 100 else None

        # 배당 5년 CAGR + 배당수익률
        divs = t.dividends
        if divs is not None and not divs.empty:
            now    = pd.Timestamp.now(tz='UTC')
            recent = divs[divs.index >= now - pd.DateOffset(years=1)]
            # 5년 전 1년치. 최근 1년치와 같은 1년 구간이어야 비교가 됨
            old    = divs[(divs.index >= now - pd.DateOffset(years=6)) &
                          (divs.index <  now - pd.DateOffset(years=5))]
            recent_sum = float(recent.sum()) if not recent.empty else None
            old_sum    = float(old.sum())    if not old.empty    else None

            if recent_sum and old_sum and old_sum > 0 and recent_sum > 0:
                c = round(((recent_sum / old_sum) ** (1 / 5) - 1) * 100, 2)
                res['divCagr5y'] = c if -30 <= c <= 100 else None

            if recent_sum:
                res['dividendRate'] = round(recent_sum, 0)
                # ETF 분배금도 원화라 현재가로 나눔. 분배금이 주가보다 크면 데이터 오류
                if price and recent_sum < price:
                    res['liveYield'] = round(recent_sum / price * 100, 2)
    except Exception as e:
        print(f"[KR] yfinance 보강 실패 {code}: {e}")
    return res


def fetch_kr_quotes(codes):
    """
    한국 종목 배치 조회. 캐시에 있는 건 그대로, 없는 건
    네이버 시세 1회 + 종목별 yfinance 보강으로 채운다.
    """
    results = {}
    todo    = []

    for code in codes:
        cached = get_cached(f'KR:{code}')
        if cached:
            results[code] = cached
        else:
            todo.append(code)

    if not todo:
        return results

    prices = fetch_kr_prices_naver(todo)

    for code in todo:
        base = prices.get(code)
        if not base or base.get('price') is None:
            continue

        extra = enrich_kr_yf(code, base.get('market'), base['price'])

        result = {
            'symbol':       code,
            'krCode':       code,
            'name':         base.get('name'),
            'market':       base.get('market'),
            'price':        base['price'],
            'change':       base.get('change'),
            'changePct':    base.get('changePct'),
            'volume':       base.get('volume'),
            'mktCap':       base.get('mktCap'),
            'marketStatus': base.get('marketStatus'),
            'tradedAt':     base.get('tradedAt'),
            'priceCagr5y':  extra['priceCagr5y'],
            'divCagr5y':    extra['divCagr5y'],
            'liveYield':    extra['liveYield'],
            'dividendRate': extra['dividendRate'],
            'cachedAt':     datetime.now().strftime('%H:%M:%S'),
        }
        set_cached(f'KR:{code}', result)
        results[code] = result

    return results


def fetch_kr_quote_naver(code):
    """한국 종목 1개 조회 (예전 이름 유지)"""
    code = str(code).strip().zfill(6)
    return fetch_kr_quotes([code]).get(code) or {
        'symbol': code, 'krCode': code, 'error': '조회 실패'
    }


def kr_to_yf(code, market=None):
    """
    한국 종목코드 → Yahoo Finance 심볼.
    네이버가 알려준 시장(KOSPI/KOSDAQ)이 있으면 그걸 쓴다.
    없을 때만 코드 앞자리로 추정하는데, 이 추정은 정확하지 않다
    (KOSPI에도 3·4로 시작하는 코드가 있음).
    """
    code = str(code).strip().zfill(6)
    if market:
        m = str(market).upper()
        if 'KOSDAQ' in m or m == 'KQ':
            return f"{code}.KQ"
        if 'KOSPI' in m or m == 'KS':
            return f"{code}.KS"
    return f"{code}.KQ" if code[0] in ('2', '3', '4', '5', '6', '7', '8', '9') else f"{code}.KS"


@app.route('/kr')
def kr_index():
    """한국 배당 허브 HTML 서빙"""
    return send_from_directory(BASE_DIR, 'kr_dividend_hub.html')


# ── JSON 데이터 파일 서빙 ─────────────────────────────────
@app.route('/data/<filename>')
def serve_data(filename):
    """
    JSON 데이터 파일 서빙
    GET /data/analysis_tool_data.json
    GET /data/dart_dividend.json
    GET /data/market_data.json
    """
    allowed = {'analysis_tool_data.json', 'dart_dividend.json', 'market_data.json'}
    if filename not in allowed:
        return jsonify({'error': '허용되지 않는 파일입니다'}), 403
    filepath = os.path.join(BASE_DIR, filename)
    if not os.path.exists(filepath):
        return jsonify({'error': f'{filename} 파일이 서버에 없습니다'}), 404
    from flask import send_file
    return send_file(filepath, mimetype='application/json')


@app.route('/cache/clear')
def clear_cache():
    """캐시 초기화"""
    with _cache_lock:
        _cache.clear()
    return jsonify({'status': 'cleared'})


@app.route('/cache/status')
def cache_status():
    """캐시 현황"""
    with _cache_lock:
        items = [
            {'symbol': k, 'age': round(time.time() - v[1]), 'price': v[0].get('price')}
            for k, v in _cache.items()
        ]
    return jsonify({'cached': len(items), 'items': sorted(items, key=lambda x: x['symbol'])})


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 5000))
    is_local = port == 5000

    if is_local:
        print("=" * 50)
        print("  US Dividend Hub - 로컬 서버 시작")
        print("=" * 50)
        print(f"  ✅ 미국 허브: http://localhost:5000")
        print(f"  ✅ 한국 허브: http://localhost:5000/kr")
        print(f"  상태확인:    http://localhost:5000/health")
        print("  종료: Ctrl+C")
        print("=" * 50)

    app.run(host='0.0.0.0', port=port, debug=False)
