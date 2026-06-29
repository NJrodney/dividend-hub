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
                    # 5년 전 ~ 4년 전 배당 합산
                    div_1y_5yago  = div_hist[
                        (div_hist.index >= now - pd.DateOffset(years=6)) &
                        (div_hist.index <  now - pd.DateOffset(years=4))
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
    data = fetch_kr_quote_naver(code.zfill(6))
    return jsonify(data)


@app.route('/kr/quotes', methods=['POST'])
def kr_quotes():
    """
    한국 주식 배치 조회: POST /kr/quotes
    Body: {"codes": ["005930", "033780", ...]}
    네이버 금융 크롤링 사용
    """
    body = request.get_json()
    if not body or 'codes' not in body:
        return jsonify({'error': 'codes 필드가 필요합니다'}), 400

    codes = [c.strip().zfill(6) for c in body['codes'] if c.strip()]
    if len(codes) > 50:
        return jsonify({'error': '한 번에 최대 50개까지 조회 가능합니다'}), 400

    results = {}
    for i, code in enumerate(codes):
        data = fetch_kr_quote_naver(code)
        results[code] = data
        # 네이버 크롤링 속도 제한 (캐시 없는 경우만)
        if not get_cached(f'KR:{code}') and i < len(codes) - 1:
            time.sleep(0.5)

    return jsonify({
        'data':      results,
        'count':     len([v for v in results.values() if 'error' not in v and v.get('price')]),
        'fetchedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    })


def fetch_kr_quote_naver(code):
    """
    한국 주식/ETF 데이터 조회
    - 현재가/등락률: 네이버 금융 크롤링
    - 주가 CAGR 5Y, 배당 CAGR 5Y: yfinance (KS/KQ 형식)
    """
    cached = get_cached(f'KR:{code}')
    if cached:
        return cached

    try:
        import requests
        from bs4 import BeautifulSoup

        url = f'https://finance.naver.com/item/main.nhn?code={code}'
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept-Language': 'ko-KR,ko;q=0.9',
            'Referer': 'https://finance.naver.com',
        }
        r = requests.get(url, headers=headers, timeout=10)
        r.raise_for_status()
        r.encoding = 'euc-kr'
        soup = BeautifulSoup(r.text, 'html.parser')

        # 현재가
        price_el = soup.select_one('.no_today .blind')
        price = None
        if price_el:
            price_str = price_el.get_text(strip=True).replace(',', '')
            try:
                price = int(price_str)
            except:
                pass

        # 전일 대비 / 등락률
        change    = None
        changePct = None
        change_el = soup.select_one('.no_exday .blind')

        # 상승/하락 판단
        up_el   = soup.select_one('.no_exday .up')
        down_el = soup.select_one('.no_exday .down')
        sign = 1 if up_el else (-1 if down_el else 0)

        if change_el:
            try:
                change = sign * float(change_el.get_text(strip=True).replace(',', ''))
            except:
                pass

        # 등락률 직접 파싱
        rate_els = soup.select('.no_exday .blind')
        for el in rate_els:
            txt = el.get_text(strip=True).replace('%', '').replace(',', '')
            try:
                val = float(txt)
                if 0 < abs(val) < 30:
                    changePct = sign * abs(val)
                    break
            except:
                pass

        # ── yfinance로 CAGR 데이터 추가 ──────────────────────
        price_cagr_5y = None
        div_cagr_5y   = None
        live_yield    = None
        dividend_rate = None

        try:
            import pandas as pd
            # 코스피/코스닥 자동 판별
            yf_symbol = f"{code}.KQ" if code[0] in ('2','3','4','5','6','7','8','9') else f"{code}.KS"
            t = yf.Ticker(yf_symbol)

            # 5년 주가 CAGR
            hist5y = t.history(period='5y', auto_adjust=True)
            hist5y_clean = hist5y['Close'].dropna()
            if not hist5y_clean.empty and price:
                price_5y_ago = float(hist5y_clean.iloc[0])
                if price_5y_ago > 0:
                    price_cagr_5y = round(((price / price_5y_ago) ** (1/5) - 1) * 100, 2)

            # 배당 CAGR 5Y
            div_hist = t.dividends
            if not div_hist.empty:
                now = pd.Timestamp.now(tz='UTC')
                div_recent = div_hist[div_hist.index >= now - pd.DateOffset(years=1)]
                div_5yago  = div_hist[
                    (div_hist.index >= now - pd.DateOffset(years=6)) &
                    (div_hist.index <  now - pd.DateOffset(years=4))
                ]
                recent_sum = float(div_recent.sum()) if not div_recent.empty else None
                old_sum    = float(div_5yago.sum())  if not div_5yago.empty  else None
                if recent_sum and old_sum and old_sum > 0 and recent_sum > 0:
                    div_cagr_5y = round(((recent_sum / old_sum) ** (1/5) - 1) * 100, 2)
                    if div_cagr_5y < -30 or div_cagr_5y > 100:
                        div_cagr_5y = None
                # 배당수익률
                if recent_sum and price:
                    # ETF 분배금은 원화이므로 현재가로 나눔
                    live_yield = round(recent_sum / price * 100, 2) if recent_sum < price else None
                dividend_rate = round(recent_sum, 0) if recent_sum else None
        except Exception as ye:
            pass  # yfinance 실패해도 네이버 데이터는 반환

        result = {
            'symbol':       code,
            'krCode':       code,
            'price':        price,
            'change':       change,
            'changePct':    changePct,
            'priceCagr5y':  price_cagr_5y,
            'divCagr5y':    div_cagr_5y,
            'liveYield':    live_yield,
            'dividendRate': dividend_rate,
            'cachedAt':     datetime.now().strftime('%H:%M:%S'),
        }
        set_cached(f'KR:{code}', result)
        return result

    except Exception as e:
        return {'symbol': code, 'krCode': code, 'error': str(e)}


def kr_to_yf(code):
    """
    한국 종목코드 → Yahoo Finance 심볼 변환
    (미국 주식 조회 시에만 사용, 한국 주식은 네이버 크롤링 사용)
    """
    code = code.strip().zfill(6)
    kosdaq_prefixes = ('2', '3', '4', '5', '6', '7', '8', '9')
    if code[0] in kosdaq_prefixes:
        return f"{code}.KQ"
    return f"{code}.KS"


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
