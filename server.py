"""
US Dividend Hub - 로컬 백엔드 서버
실행: python server.py
접속: http://localhost:8080
"""

from flask import Flask, jsonify, request, send_from_directory, session, redirect
from flask_cors import CORS
import yfinance as yf
import time
import threading
import os
import json
import re
import secrets
from datetime import datetime, timedelta

app = Flask(__name__)
CORS(app)
app.json.ensure_ascii = False  # 한글이 \uXXXX 이스케이프 대신 그대로 나가도록
app.json.compact = False       # 콤마/콜론 뒤 공백을 넣어 조금 더 읽기 쉽게

# HTML 파일이 있는 폴더 (server.py와 같은 폴더)
BASE_DIR = os.path.dirname(os.path.abspath(__file__))

# ── 접속 인증 (로그인 페이지 + 세션 쿠키) ─────────────────
# 카카오톡 등 앱 내장 브라우저는 HTTP Basic Auth 팝업을 지원하지 않는 경우가 많아,
# 어떤 브라우저/웹뷰에서도 동일하게 동작하는 일반 로그인 폼 방식을 사용한다.
# 허가된 사용자 목록은 auth_users.local.json에 별도 보관 (git에는 올리지 않음)
AUTH_FILE = os.path.join(BASE_DIR, 'auth_users.local.json')

def _load_users():
    if not os.path.exists(AUTH_FILE):
        print(f"[auth] 경고: {AUTH_FILE} 이(가) 없어 인증 없이 실행됩니다.")
        return {}
    with open(AUTH_FILE, encoding='utf-8') as f:
        return json.load(f)

AUTH_USERS = _load_users()
# 관리자 아이디도 저장소에 남기지 않는다. admin_user.local.txt 에 한 줄로 적어둘 것.
# 파일이 없으면 관리자 전용 페이지(/admin/requests, /admin/logins)만 꺼지고
# 나머지 기능은 그대로 동작한다.
ADMIN_USER_FILE = os.path.join(BASE_DIR, 'admin_user.local.txt')
ADMIN_USER = ''
if os.path.exists(ADMIN_USER_FILE):
    # utf-8-sig: 메모장이나 PowerShell 이 BOM 을 붙여 저장해도 그대로 읽히게
    with open(ADMIN_USER_FILE, encoding='utf-8-sig') as f:
        ADMIN_USER = f.read().strip()
if not ADMIN_USER:
    print(f"[auth] 안내: {ADMIN_USER_FILE} 이(가) 없어 관리자 기능이 꺼집니다.")

# 세션 서명용 비밀키: 재시작해도 로그인이 풀리지 않도록 파일에 보관 (git 제외)
SECRET_KEY_FILE = os.path.join(BASE_DIR, 'secret_key.local.txt')
if os.path.exists(SECRET_KEY_FILE):
    with open(SECRET_KEY_FILE, encoding='utf-8') as f:
        app.secret_key = f.read().strip()
else:
    app.secret_key = secrets.token_hex(32)
    with open(SECRET_KEY_FILE, 'w', encoding='utf-8') as f:
        f.write(app.secret_key)
app.permanent_session_lifetime = timedelta(days=30)

# 같은 IP에서 로그인 5회 연속 실패 시 15분 잠금 (무차별 대입 방지)
MAX_ATTEMPTS = 5
LOCKOUT_SECONDS = 15 * 60
_login_fail = {}
_login_fail_lock = threading.Lock()

def _is_locked(ip):
    with _login_fail_lock:
        info = _login_fail.get(ip)
        if not info:
            return False
        count, last_fail = info
        if count < MAX_ATTEMPTS:
            return False
        if time.time() - last_fail < LOCKOUT_SECONDS:
            return True
        del _login_fail[ip]  # 잠금 시간 경과 → 초기화
        return False

def _record_fail(ip):
    with _login_fail_lock:
        count, _ = _login_fail.get(ip, (0, 0))
        _login_fail[ip] = (count + 1, time.time())

def _record_success(ip):
    with _login_fail_lock:
        _login_fail.pop(ip, None)

def _check_auth(username, password):
    expected = AUTH_USERS.get(username)
    return expected is not None and secrets.compare_digest(str(expected), password)


# 로그인 기록 (성공/실패 모두, 관리자만 확인 가능)
LOGIN_HISTORY_FILE = os.path.join(BASE_DIR, 'login_history.local.json')
LOGIN_HISTORY_MAX = 1000  # 최근 N건만 보관
_login_history_lock = threading.Lock()

def _load_login_history():
    if not os.path.exists(LOGIN_HISTORY_FILE):
        return []
    with open(LOGIN_HISTORY_FILE, encoding='utf-8') as f:
        return json.load(f)

def _append_login_history(username, ip, success):
    with _login_history_lock:
        items = _load_login_history()
        items.append({
            'username': username or '(빈 값)',
            'ip':       ip,
            'success':  success,
            'at':       datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        })
        items = items[-LOGIN_HISTORY_MAX:]  # 오래된 기록부터 잘라내 무한정 커지지 않게
        with open(LOGIN_HISTORY_FILE, 'w', encoding='utf-8') as f:
            json.dump(items, f, ensure_ascii=False, indent=2)


LOGIN_PAGE_HTML = """<!doctype html><html lang="ko"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>로그인 · Dividend Hub</title>
<style>
  body {{ font-family:-apple-system,"Segoe UI","Malgun Gothic",sans-serif; background:#f3f6ef; color:#1c231e;
    display:flex; align-items:center; justify-content:center; min-height:100vh; margin:0; padding:20px; box-sizing:border-box; }}
  form {{ background:#fff; border-radius:12px; padding:2rem; width:100%; max-width:320px; box-shadow:0 1px 3px rgba(0,0,0,.08); }}
  h1 {{ font-size:1.15rem; margin:0 0 1.2rem; }}
  input {{ width:100%; padding:.6rem .7rem; margin-bottom:.7rem; border:1px solid #dbe2d4; border-radius:6px; font-size:1rem; box-sizing:border-box; }}
  button {{ width:100%; padding:.65rem; background:#2d6a4a; color:#fff; border:none; border-radius:6px; font-size:1rem; font-weight:600; cursor:pointer; }}
  .err {{ color:#cf4e25; font-size:.85rem; margin:-0.3rem 0 .8rem; }}
</style></head><body>
<form method="POST" action="/login">
  <h1>📊 Dividend Hub 로그인</h1>
  <input type="hidden" name="next" value="{next_url}">
  <input type="text" name="username" placeholder="아이디" required autofocus autocapitalize="off" autocorrect="off">
  <input type="password" name="password" placeholder="비밀번호" required>
  {error_html}
  <button type="submit">로그인</button>
</form>
</body></html>"""


@app.route('/login', methods=['GET'])
def login_page():
    if session.get('user'):
        return redirect(request.args.get('next') or '/')
    error_html = '<div class="err">아이디 또는 비밀번호가 틀렸습니다</div>' if request.args.get('error') else ''
    next_url = request.args.get('next') or '/'
    return LOGIN_PAGE_HTML.format(next_url=next_url, error_html=error_html)


@app.route('/login', methods=['POST'])
def login_submit():
    ip = request.remote_addr
    next_url = request.form.get('next') or '/'
    if _is_locked(ip):
        return '로그인 시도가 너무 많습니다. 15분 후 다시 시도하세요.', 429
    username = request.form.get('username', '')
    password = request.form.get('password', '')
    success = _check_auth(username, password)
    _append_login_history(username, ip, success)
    if success:
        _record_success(ip)
        session.permanent = True
        session['user'] = username
        return redirect(next_url)
    _record_fail(ip)
    return redirect(f'/login?error=1&next={next_url}')


@app.route('/logout')
def logout():
    session.clear()
    return redirect('/login')


def _require_admin():
    return bool(ADMIN_USER) and session.get('user') == ADMIN_USER


@app.route('/whoami')
def whoami():
    """현재 로그인한 계정 확인 (프론트엔드에서 관리자 메뉴 노출 여부 판단용)"""
    user = session.get('user')
    return jsonify({'username': user,
                    'isAdmin': bool(ADMIN_USER) and user == ADMIN_USER})


@app.before_request
def require_login():
    if not AUTH_USERS:
        return  # 계정 파일이 없으면 인증 생략 (로컬 개발 편의)
    if request.path in ('/login', '/logout'):
        return
    if session.get('user'):
        return
    ip = request.remote_addr
    if _is_locked(ip):
        return jsonify({'error': '로그인 시도가 너무 많습니다. 15분 후 다시 시도하세요.'}), 429
    # 페이지 이동(브라우저 주소창/링크)이면 로그인 페이지로, API 호출이면 401 JSON
    if 'text/html' in (request.headers.get('Accept') or ''):
        return redirect(f'/login?next={request.path}')
    return jsonify({'error': '인증이 필요합니다'}), 401

# ── 캐시 (같은 종목 반복 조회 방지, 기본 24시간 유효) ──────
# 하루 한 번 서버가 자동으로 전체 종목을 갱신하므로, 그 사이에는
# 사용자가 몇 명이 접속하든 캐시된 값을 그대로 재사용한다.
# 단, 한국 주식은 장중(평일 09:00~15:30)에는 24시간 캐시를 그대로 쓰면
# "실시간 조회"를 눌러도 아침 6시 갱신 값만 계속 나오므로, 장중에는
# 캐시 유효시간을 짧게 둬서 실제로 다시 크롤링하도록 한다.
_cache = {}
_cache_lock = threading.Lock()
CACHE_TTL = 24 * 3600            # 기본(장외) 캐시 유효시간
KR_MARKET_CACHE_TTL = 5 * 60     # 한국 장중 캐시 유효시간 (5분)
KR_MARKET_OPEN  = (9, 0)
KR_MARKET_CLOSE = (15, 30)

def _is_kr_market_hours():
    now = datetime.now()
    if now.weekday() >= 5:  # 토(5)/일(6)요일
        return False
    open_t  = now.replace(hour=KR_MARKET_OPEN[0],  minute=KR_MARKET_OPEN[1],  second=0, microsecond=0)
    close_t = now.replace(hour=KR_MARKET_CLOSE[0], minute=KR_MARKET_CLOSE[1], second=0, microsecond=0)
    return open_t <= now <= close_t

def get_cached(ticker):
    ttl = KR_MARKET_CACHE_TTL if ticker.startswith('KR:') and _is_kr_market_hours() else CACHE_TTL
    with _cache_lock:
        if ticker in _cache:
            data, ts = _cache[ticker]
            if time.time() - ts < ttl:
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
                    # 5년 전 1년치 배당 합산 (최근 1년치와 같은 1년 구간이어야 비교가 된다)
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
            name    = full_info.get('shortName') or full_info.get('longName') or symbol
        except:
            fast = t.fast_info
            live_yield    = None
            dividend_rate = None
            high52  = getattr(fast, 'year_high', None)
            low52   = getattr(fast, 'year_low',  None)
            mkt_cap = getattr(fast, 'market_cap', None)
            volume  = getattr(fast, 'three_month_average_volume', None)
            name    = symbol

        result = {
            'symbol':       symbol,
            'name':         name,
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
    """한국 주식 단일 조회: GET /kr/quote/005930 (개별 조회라 yfinance 사용)"""
    data = fetch_kr_quote_yfinance(code.zfill(6))
    return jsonify(data)


@app.route('/kr/quotes', methods=['POST'])
def kr_quotes():
    """
    한국 주식 배치 조회: POST /kr/quotes
    Body: {"codes": ["005930", "033780", ...], "source": "naver"|"yfinance"}
    - source 생략/"naver": 네이버 금융 크롤링 (706개 전체 일괄 갱신용, 기본값)
    - source "yfinance": 관심종목·벤치마크처럼 소수 종목을 자주 조회할 때 (더 안정적)
    """
    body = request.get_json()
    if not body or 'codes' not in body:
        return jsonify({'error': 'codes 필드가 필요합니다'}), 400

    codes = [c.strip().zfill(6) for c in body['codes'] if c.strip()]
    if len(codes) > 100:
        return jsonify({'error': '한 번에 최대 100개까지 조회 가능합니다'}), 400

    use_yfinance = body.get('source') == 'yfinance'

    if use_yfinance:
        results = {}
        for i, code in enumerate(codes):
            results[code] = fetch_kr_quote_yfinance(code)
            # yfinance 속도 제한 (캐시 없는 경우만)
            if not get_cached(f'KR:{code}') and i < len(codes) - 1:
                time.sleep(0.3)
    else:
        # 네이버 실시간 API는 한 번에 100종목까지 묶어서 받으므로 종목별 대기가 필요 없다
        results = fetch_kr_quotes_naver(codes)
        for code in codes:
            results.setdefault(code, {'symbol': code, 'krCode': code,
                                      'error': '네이버에서 못 찾음'})

    return jsonify({
        'data':      results,
        'count':     len([v for v in results.values() if 'error' not in v and v.get('price')]),
        'fetchedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
    })


# ── 네이버 금융 실시간 시세 ───────────────────────────────
# 2026-12 확인: 옛 finance.naver.com/item/main.nhn 크롤링은 네이버 개편으로
# stock.naver.com(Next.js)으로 리다이렉트되어 더 이상 가격을 못 긁는다.
# 아래 polling API로 교체했다. 한 번에 100종목까지 묶어서 조회된다.
NAVER_POLL_URL = 'https://polling.finance.naver.com/api/realtime/domestic/stock/'
NAVER_HEADERS  = {
    'User-Agent': ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
                   '(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36'),
    'Accept':     'application/json',
    'Referer':    'https://m.stock.naver.com/',
}
NAVER_CHUNK = 100

# 종목별 시장 구분(KOSPI/KOSDAQ) 기억용.
# 코드 앞자리로 시장을 추측하면 틀린다 (예: F&F 383220은 3으로 시작하지만 KOSPI).
_kr_market_cache = {}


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
    상장폐지·오타 코드는 네이버가 조용히 빼고 주므로 결과에 안 들어온다.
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

            # 부호 보정: raw 값에 이미 부호가 붙어 오지만, 절댓값으로 오는 경우에 대비
            direction = ((it.get('compareToPreviousPrice') or {}).get('name') or '').upper()
            sign = -1 if direction == 'FALLING' else (1 if direction == 'RISING' else 0)
            if sign:
                if chg is not None:
                    chg = abs(chg) * sign
                if pct is not None:
                    pct = abs(pct) * sign

            market = ((it.get('stockExchangeType') or {}).get('name') or '').upper() or None
            if market:
                _kr_market_cache[code] = market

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


def _enrich_kr_yf(code, market, price):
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
            # 5년 전 1년치. 최근 1년치와 같은 1년 구간이어야 비교가 된다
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


def fetch_kr_quotes_naver(codes):
    """
    한국 종목 배치 조회. 캐시에 있는 건 그대로 쓰고, 없는 건
    네이버 시세 1회(최대 100종목) + 종목별 yfinance 보강으로 채운다.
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

        extra = _enrich_kr_yf(code, base.get('market'), base['price'])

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
            'source':       'naver',
        }
        set_cached(f'KR:{code}', result)
        results[code] = result

    return results


def fetch_kr_quote_naver(code):
    """한국 종목 1개 조회 (warm_kr 등 기존 호출부를 위해 이름 유지)"""
    code = str(code).strip().zfill(6)
    return fetch_kr_quotes_naver([code]).get(code) or {
        'symbol': code, 'krCode': code, 'error': '네이버에서 못 찾음'
    }


def fetch_kr_quote_yfinance(code):
    """
    개별 종목/관심종목 조회용 — 네이버 크롤링 없이 yfinance만으로 현재가+CAGR 계산.
    706개 전체 일괄 갱신(warm_kr, "전체 시세" 버튼)은 네이버 크롤링(fetch_kr_quote_naver)을 그대로 쓰고,
    이 함수는 관심종목·벤치마크처럼 소수 종목을 자주 조회할 때만 사용해 안정성을 높인다.
    """
    cached = get_cached(f'KR:{code}')
    if cached:
        return cached

    try:
        import pandas as pd
        # 시장 구분을 모르면 네이버에 한 번 물어 .KS/.KQ 를 정확히 고른다
        if code not in _kr_market_cache:
            fetch_kr_prices_naver([code])
        yf_symbol = kr_to_yf(code)
        t = yf.Ticker(yf_symbol)

        # 현재가/전일대비 (미국 종목의 fetch_quote와 동일하게 최근 5거래일로 계산)
        hist = t.history(period='5d', auto_adjust=True)
        hist_clean = hist['Close'].dropna()
        price = round(float(hist_clean.iloc[-1]), 2) if not hist_clean.empty else None
        prev  = round(float(hist_clean.iloc[-2]), 2) if len(hist_clean) >= 2 else None
        change    = round(price - prev, 2)               if price and prev else None
        changePct = round((price - prev) / prev * 100, 2) if price and prev else None

        price_cagr_5y = None
        div_cagr_5y   = None
        live_yield    = None
        dividend_rate = None
        try:
            hist5y = t.history(period='5y', auto_adjust=True)
            hist5y_clean = hist5y['Close'].dropna()
            if not hist5y_clean.empty and price:
                price_5y_ago = float(hist5y_clean.iloc[0])
                years = len(hist5y_clean) / 252   # 상장 5년 미만이면 실제 기간으로 연환산
                if price_5y_ago > 0 and years >= 1:
                    price_cagr_5y = round(((price / price_5y_ago) ** (1/years) - 1) * 100, 2)
                    if price_cagr_5y < -50 or price_cagr_5y > 100:
                        price_cagr_5y = None

            div_hist = t.dividends
            if not div_hist.empty:
                now = pd.Timestamp.now(tz='UTC')
                div_recent = div_hist[div_hist.index >= now - pd.DateOffset(years=1)]
                # 5년 전 1년치. 최근 1년치와 같은 1년 구간이어야 비교가 된다
                div_5yago  = div_hist[
                    (div_hist.index >= now - pd.DateOffset(years=6)) &
                    (div_hist.index <  now - pd.DateOffset(years=5))
                ]
                recent_sum = float(div_recent.sum()) if not div_recent.empty else None
                old_sum    = float(div_5yago.sum())  if not div_5yago.empty  else None
                if recent_sum and old_sum and old_sum > 0 and recent_sum > 0:
                    div_cagr_5y = round(((recent_sum / old_sum) ** (1/5) - 1) * 100, 2)
                    if div_cagr_5y < -30 or div_cagr_5y > 100:
                        div_cagr_5y = None
                if recent_sum and price:
                    live_yield = round(recent_sum / price * 100, 2) if recent_sum < price else None
                dividend_rate = round(recent_sum, 0) if recent_sum else None
        except Exception:
            pass  # CAGR/배당 계산 실패해도 현재가는 반환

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
            'source':       'yfinance',
        }
        set_cached(f'KR:{code}', result)
        return result

    except Exception as e:
        return {'symbol': code, 'krCode': code, 'error': str(e)}


def kr_to_yf(code, market=None):
    """
    한국 종목코드 → Yahoo Finance 심볼 변환.
    네이버가 알려준 시장(KOSPI/KOSDAQ)이 있으면 그걸 쓴다.
    없을 때만 코드 앞자리로 추정하는데, 이 추정은 정확하지 않다
    (예: F&F 383220은 3으로 시작하지만 KOSPI).
    """
    code = str(code).strip().zfill(6)
    m = str(market or _kr_market_cache.get(code) or '').upper()
    if 'KOSDAQ' in m or m == 'KQ':
        return f"{code}.KQ"
    if 'KOSPI' in m or m == 'KS':
        return f"{code}.KS"
    kosdaq_prefixes = ('2', '3', '4', '5', '6', '7', '8', '9')
    return f"{code}.KQ" if code[0] in kosdaq_prefixes else f"{code}.KS"


@app.route('/kr')
def kr_index():
    """한국 배당 허브 HTML 서빙"""
    return send_from_directory(BASE_DIR, 'kr_dividend_hub.html')


@app.route('/ddm_valuation_7_11.html')
@app.route('/ddm')
def ddm_index():
    """DDM 밸류에이션 HTML 서빙.

    허브의 'DDM 상세분석 열기' 버튼이 이 주소를 연다. 전에는 서버가
    안 내줘서 404 였다.
    """
    return send_from_directory(BASE_DIR, 'ddm_valuation_7_11.html')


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


# ── 종목 추가 요청 큐 ─────────────────────────────────────
# 사용자가 브라우저에서 "이 종목 추가해주세요" 요청을 남기면 파일에 쌓아두고,
# 관리자(ADMIN_USER)만 볼 수 있는 페이지에서 나중에 확인해서 처리한다.
REQUESTS_FILE = os.path.join(BASE_DIR, 'stock_requests.local.json')
_requests_lock = threading.Lock()

def _load_requests():
    if not os.path.exists(REQUESTS_FILE):
        return []
    with open(REQUESTS_FILE, encoding='utf-8') as f:
        return json.load(f)

def _save_requests(items):
    with open(REQUESTS_FILE, 'w', encoding='utf-8') as f:
        json.dump(items, f, ensure_ascii=False, indent=2)


@app.route('/requests', methods=['POST'])
def submit_request():
    """
    종목 추가 요청 제출
    Body: {"hub": "us"|"kr", "ticker": "DIS", "note": "디즈니 배당 재개했어요"}
    """
    body = request.get_json() or {}
    hub    = body.get('hub', '')
    ticker = (body.get('ticker') or '').strip().upper()
    note   = (body.get('note') or '').strip()
    if hub not in ('us', 'kr') or not ticker:
        return jsonify({'error': 'hub, ticker 필드가 필요합니다'}), 400

    auth = request.authorization
    with _requests_lock:
        items = _load_requests()
        items.append({
            'id':          (max([r['id'] for r in items], default=0) + 1),
            'hub':         hub,
            'ticker':      ticker,
            'note':        note,
            'requestedBy': auth.username if auth else 'unknown',
            'status':      'pending',
            'createdAt':   datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        })
        _save_requests(items)
    return jsonify({'status': 'ok'})


@app.route('/requests', methods=['GET'])
def list_requests():
    """관리자 전용: 요청 목록 JSON 조회"""
    if not _require_admin():
        return jsonify({'error': '관리자만 접근 가능합니다'}), 403
    return jsonify(_load_requests())


@app.route('/requests/<int:req_id>', methods=['POST'])
def update_request(req_id):
    """관리자 전용: 요청 상태 변경. Body: {"status": "done"|"rejected"|"pending"}"""
    if not _require_admin():
        return jsonify({'error': '관리자만 접근 가능합니다'}), 403
    body = request.get_json() or {}
    new_status = body.get('status')
    if new_status not in ('pending', 'done', 'rejected'):
        return jsonify({'error': 'status 값이 올바르지 않습니다'}), 400
    with _requests_lock:
        items = _load_requests()
        for r in items:
            if r['id'] == req_id:
                r['status'] = new_status
                break
        else:
            return jsonify({'error': '해당 요청을 찾을 수 없습니다'}), 404
        _save_requests(items)
    return jsonify({'status': 'ok'})


@app.route('/admin/requests')
def admin_requests_page():
    """관리자 전용 종목 추가 요청 관리 페이지"""
    if not _require_admin():
        return jsonify({'error': '관리자만 접근 가능합니다'}), 403
    return '''<!doctype html><html lang="ko"><head><meta charset="utf-8">
<title>종목 추가 요청 관리</title>
<style>
  body{font-family:-apple-system,"Segoe UI","Malgun Gothic",sans-serif;background:#f3f6ef;color:#1c231e;margin:0;padding:2rem}
  h1{font-size:1.3rem;margin:0 0 1rem}
  table{width:100%;border-collapse:collapse;background:#fff;border-radius:10px;overflow:hidden;box-shadow:0 1px 3px rgba(0,0,0,.08)}
  th,td{padding:.6rem .8rem;text-align:left;font-size:.85rem;border-bottom:1px solid #dbe2d4}
  th{background:#e3ede6;font-size:.75rem;text-transform:uppercase;letter-spacing:.05em;color:#5c6a5f}
  .pill{padding:.15rem .5rem;border-radius:8px;font-size:.75rem;font-weight:600}
  .pending{background:#fef3c7;color:#92400e}
  .done{background:#dcfce7;color:#166534}
  .rejected{background:#fee2e2;color:#991b1b}
  button{font-size:.78rem;padding:.3rem .6rem;border-radius:6px;border:1px solid #dbe2d4;background:#fff;cursor:pointer;margin-right:.3rem}
  button:hover{background:#f3f6ef}
</style></head><body>
<h1>종목 추가 요청 관리</h1>
<table id="tbl"><thead><tr><th>ID</th><th>허브</th><th>티커</th><th>메모</th><th>요청자</th><th>시각</th><th>상태</th><th>처리</th></tr></thead>
<tbody id="tb"></tbody></table>
<script>
async function load() {
  const res = await fetch('/requests');
  const items = await res.json();
  const tb = document.getElementById('tb');
  if (!items.length) { tb.innerHTML = '<tr><td colspan="8" style="text-align:center;color:#5c6a5f">요청 없음</td></tr>'; return; }
  tb.innerHTML = items.slice().reverse().map(r => `
    <tr>
      <td>${r.id}</td>
      <td>${r.hub === 'us' ? '🇺🇸 미국' : '🇰🇷 한국'}</td>
      <td><b>${r.ticker}</b></td>
      <td>${r.note || ''}</td>
      <td>${r.requestedBy}</td>
      <td>${r.createdAt}</td>
      <td><span class="pill ${r.status}">${r.status}</span></td>
      <td>
        <button onclick="setStatus(${r.id},'done')">완료</button>
        <button onclick="setStatus(${r.id},'rejected')">거절</button>
        <button onclick="setStatus(${r.id},'pending')">대기로</button>
      </td>
    </tr>`).join('');
}
async function setStatus(id, status) {
  await fetch(`/requests/${id}`, { method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({status}) });
  load();
}
load();
</script>
</body></html>'''


@app.route('/admin/logins-data')
def admin_logins_data():
    """관리자 전용: 로그인 기록 JSON (최근 것부터)"""
    if not _require_admin():
        return jsonify({'error': '관리자만 접근 가능합니다'}), 403
    return jsonify(list(reversed(_load_login_history())))


@app.route('/admin/logins')
def admin_logins_page():
    """관리자 전용 로그인 기록 페이지"""
    if not _require_admin():
        return jsonify({'error': '관리자만 접근 가능합니다'}), 403
    return '''<!doctype html><html lang="ko"><head><meta charset="utf-8">
<title>로그인 기록</title>
<style>
  body{font-family:-apple-system,"Segoe UI","Malgun Gothic",sans-serif;background:#f3f6ef;color:#1c231e;margin:0;padding:2rem}
  h1{font-size:1.3rem;margin:0 0 1rem}
  table{width:100%;border-collapse:collapse;background:#fff;border-radius:10px;overflow:hidden;box-shadow:0 1px 3px rgba(0,0,0,.08)}
  th,td{padding:.6rem .8rem;text-align:left;font-size:.85rem;border-bottom:1px solid #dbe2d4}
  th{background:#e3ede6;font-size:.75rem;text-transform:uppercase;letter-spacing:.05em;color:#5c6a5f}
  .pill{padding:.15rem .5rem;border-radius:8px;font-size:.75rem;font-weight:600}
  .ok{background:#dcfce7;color:#166534}
  .fail{background:#fee2e2;color:#991b1b}
</style></head><body>
<h1>로그인 기록 <span style="font-size:.8rem;color:#5c6a5f;font-weight:400">(최근 1,000건 보관)</span></h1>
<table><thead><tr><th>시각</th><th>아이디</th><th>결과</th><th>IP</th></tr></thead>
<tbody id="tb"></tbody></table>
<script>
async function load() {
  const res = await fetch('/admin/logins-data');
  const items = await res.json();
  const tb = document.getElementById('tb');
  if (!items.length) { tb.innerHTML = '<tr><td colspan="4" style="text-align:center;color:#5c6a5f">기록 없음</td></tr>'; return; }
  tb.innerHTML = items.map(r => `
    <tr>
      <td>${r.at}</td>
      <td><b>${r.username}</b></td>
      <td><span class="pill ${r.success ? 'ok' : 'fail'}">${r.success ? '성공' : '실패'}</span></td>
      <td style="font-family:ui-monospace,monospace;font-size:.8rem">${r.ip}</td>
    </tr>`).join('');
}
load();
</script>
</body></html>'''


# ── 자동 전체 갱신 (하루 1회, 미국/한국 독립 실행) ─────────
# 사용자가 각자 "실시간 조회"를 누르면 매번 yfinance/네이버에 요청이
# 나가므로, 서버가 하루 한 번 전체 종목을 미리 조회해 캐시(24시간
# 유효)를 채워두고 사용자 요청은 캐시만 읽도록 한다.
# 미국(Yahoo Finance)이 요청 제한에 걸려도 한국(네이버) 쪽 갱신이
# 함께 멈추지 않도록 두 개의 독립된 스레드로 분리한다.
_last_warm_us = None
_last_warm_kr = None


def _extract_us_tickers():
    """us_dividend_hub_v4.html의 UNI/ETF_UNI 배열에서 티커 목록 추출"""
    import re
    path = os.path.join(BASE_DIR, 'us_dividend_hub_v4.html')
    with open(path, encoding='utf-8') as f:
        html = f.read()
    return sorted(set(re.findall(r'\{t:"([A-Z.]+)"', html)))


def _extract_kr_codes():
    """
    한국 종목코드 목록 추출.
    market_data.json(스크리너가 실제로 쓰는 종목 목록, collectors/ 스크립트가 매월 갱신)을
    우선 사용하고, 없으면 kr_dividend_hub.html에 내장된 MARKET 객체로 폴백한다.
    """
    market_path = os.path.join(BASE_DIR, 'market_data.json')
    if os.path.exists(market_path):
        with open(market_path, encoding='utf-8') as f:
            market = json.load(f).get('market', {})
        codes = {v.get('c') for v in market.values() if isinstance(v, dict) and v.get('c')}
        if codes:
            return sorted(codes)

    import re
    path = os.path.join(BASE_DIR, 'kr_dividend_hub.html')
    with open(path, encoding='utf-8') as f:
        html = f.read()
    return sorted(set(re.findall(r'"c":"(\d{6})"', html)))


# ── 배당주 발굴: 매력도 스냅샷 ────────────────────────────
# "어제보다 오늘 더 매력적인 종목"을 찾으려면 기준(어제) 값이 있어야 한다.
# 매일 자동 가격 갱신 직후 종목별 매력도 점수를 계산해 스냅샷으로 남기고,
# 다음 갱신 때 직전 스냅샷과 비교해 상승분을 계산한다.
SNAPSHOT_FILE = os.path.join(BASE_DIR, 'attract_snapshot.local.json')
_snapshot_lock = threading.Lock()

def _load_snapshot():
    if not os.path.exists(SNAPSHOT_FILE):
        return {}
    with open(SNAPSHOT_FILE, encoding='utf-8') as f:
        return json.load(f)

def _save_snapshot(snap):
    with open(SNAPSHOT_FILE, 'w', encoding='utf-8') as f:
        json.dump(snap, f, ensure_ascii=False)


def _extract_us_valuation_meta():
    """UNI 배열에서 티커별 y(수익률 시드값)/yAvg/yHigh/yLow 추출 (밸류에이션 판정용)"""
    path = os.path.join(BASE_DIR, 'us_dividend_hub_v4.html')
    with open(path, encoding='utf-8') as f:
        html = f.read()
    m = re.search(r'const UNI = \[(.*?)\n\]', html, re.DOTALL)
    if not m:
        return {}
    meta = {}
    for line in m.group(1).split('\n'):
        tm = re.search(r'\{t:"([A-Z.]+)"', line)
        if not tm:
            continue
        def grab(field):
            fm = re.search(field + r':(-?[\d.]+)', line)
            return float(fm.group(1)) if fm else None
        meta[tm.group(1)] = {
            'y': grab('y'), 'yAvg': grab('yAvg'),
            'yHigh': grab('yHigh'), 'yLow': grab('yLow'),
        }
    return meta


def _calc_us_valuation(y, y_avg, y_high, y_low, live_yield):
    """미국 허브의 calcValuation()(JS)과 동일한 저평가/고평가 판정을 서버에서 재현"""
    cur = live_yield if live_yield is not None else y
    if not y_avg or not y_high or not y_low or cur is None:
        return None
    pct = round((cur - y_low) / (y_high - y_low) * 100)
    pct = max(0, min(100, pct))
    mid_up = y_avg + (y_high - y_avg) * 0.4
    mid_dn = y_avg - (y_avg - y_low) * 0.4
    if cur >= mid_up:
        signal = 'under'
    elif cur <= mid_dn:
        signal = 'over'
    else:
        signal = 'fair'
    return {'cur': round(cur, 2), 'pct': pct, 'signal': signal}


def capture_us_snapshot():
    """미국 종목 전체의 오늘자 매력도(밸류에이션 백분위) 점수를 스냅샷에 반영"""
    meta = _extract_us_valuation_meta()
    today = datetime.now().strftime('%Y-%m-%d')
    scores = {}
    for ticker, m in meta.items():
        cached = get_cached(ticker)
        live_yield = cached.get('liveYield') if cached else None
        v = _calc_us_valuation(m['y'], m['yAvg'], m['yHigh'], m['yLow'], live_yield)
        if v:
            scores[ticker] = v
    with _snapshot_lock:
        snap = _load_snapshot()
        hub_snap = snap.get('us', {})
        if hub_snap.get('current', {}).get('date') != today:
            hub_snap['prev'] = hub_snap.get('current')
        hub_snap['current'] = {'date': today, 'scores': scores}
        snap['us'] = hub_snap
        _save_snapshot(snap)
    print(f"[snapshot-us] {len(scores)}종목 매력도 스냅샷 저장")


def _kr_dps_latest(years_data):
    """dart_dividend.json의 연도별 데이터에서 최신 유효 DPS 추출 (최근연도 미공시시 직전연도 폴백)"""
    years = sorted(int(y) for y in years_data.keys())
    if not years:
        return None
    for y in reversed(years[-2:]):
        d = years_data.get(str(y), {})
        if d.get('dps'):
            return d['dps']
    return None


def capture_kr_snapshot():
    """한국 종목 전체의 오늘자 매력도(국채시가배당률/DDM갭) 점수를 스냅샷에 반영"""
    dart_path     = os.path.join(BASE_DIR, 'dart_dividend.json')
    analysis_path = os.path.join(BASE_DIR, 'analysis_tool_data.json')
    if not os.path.exists(dart_path) or not os.path.exists(analysis_path):
        return
    with open(dart_path, encoding='utf-8') as f:
        dividends = json.load(f).get('dividends', {})
    with open(analysis_path, encoding='utf-8') as f:
        analysis = json.load(f)
    br_recent = analysis.get('BR_RECENT')
    if not br_recent or br_recent <= 0:
        return

    today = datetime.now().strftime('%Y-%m-%d')
    scores = {}
    for name, d in dividends.items():
        code = d.get('stock_code')
        if not code:
            continue
        cached = get_cached(f'KR:{code}')
        price = cached.get('price') if cached else None
        dps = _kr_dps_latest(d.get('years_data', {}))
        if not price or not dps or price <= 0:
            continue
        dy = dps / price * 100
        ratio = dy / br_recent

        ddm_gap = None
        r, g = 10, 2.5  # 배당할인모형 기본 파라미터 (할인율 10%, 성장률 2.5%) — KR 허브 JS와 동일
        d1 = dps * (1 + g / 100)
        intrinsic = d1 / ((r - g) / 100)
        ddm_gap = round((intrinsic - price) / price * 100, 1)

        scores[code] = {
            'name': name, 'price': price, 'dy': round(dy, 2),
            'ratio': round(ratio, 2), 'ddmGap': ddm_gap,
        }
    with _snapshot_lock:
        snap = _load_snapshot()
        hub_snap = snap.get('kr', {})
        if hub_snap.get('current', {}).get('date') != today:
            hub_snap['prev'] = hub_snap.get('current')
        hub_snap['current'] = {'date': today, 'scores': scores}
        snap['kr'] = hub_snap
        _save_snapshot(snap)
    print(f"[snapshot-kr] {len(scores)}종목 매력도 스냅샷 저장")


@app.route('/discover')
def discover():
    """
    배당 매력도가 오른 종목 찾기 (배당주 발굴)
    GET /discover?hub=us|kr&min_delta=0
    """
    hub = request.args.get('hub', 'us')
    if hub not in ('us', 'kr'):
        return jsonify({'error': 'hub는 us 또는 kr 이어야 합니다'}), 400
    try:
        min_delta = float(request.args.get('min_delta', 0))
    except ValueError:
        min_delta = 0

    hub_snap = _load_snapshot().get(hub, {})
    cur = hub_snap.get('current')
    prev = hub_snap.get('prev')
    if not cur:
        return jsonify({'asOf': None, 'comparedTo': None, 'items': []})

    score_key = 'pct' if hub == 'us' else 'ratio'
    prev_scores = (prev or {}).get('scores', {})
    results = []
    for ticker, c in cur.get('scores', {}).items():
        score = c.get(score_key)
        if score is None:
            continue
        p = prev_scores.get(ticker)
        prev_score = p.get(score_key) if p else None
        delta = round(score - prev_score, 2) if prev_score is not None else 0
        if delta >= min_delta:
            results.append({'ticker': ticker, 'delta': delta, 'prevScore': prev_score, **c})

    results.sort(key=lambda x: x['delta'], reverse=True)
    return jsonify({
        'asOf': cur.get('date'),
        'comparedTo': (prev or {}).get('date'),
        'items': results,
    })


def _call_with_timeout(fn, args, timeout):
    """
    fn(*args)를 별도 스레드에서 실행하고 timeout초 안에 끝나지 않으면
    포기하고 다음 종목으로 넘어간다 (yfinance/네이버가 요청 제한 등으로
    오래 멈춰도 전체 갱신 작업이 함께 멈추지 않도록 하기 위함).
    """
    box = {}
    def target():
        try:
            box['data'] = fn(*args)
        except Exception as e:
            box['error'] = str(e)
    th = threading.Thread(target=target, daemon=True)
    th.start()
    th.join(timeout)
    if th.is_alive():
        return None  # 시간 초과 (스레드는 백그라운드에서 계속 진행되다 소멸)
    if 'data' in box:
        return box['data']
    return {'error': box.get('error', 'unknown error')}


def warm_us():
    """미국 종목 시세를 순회 조회해 캐시를 채운다"""
    global _last_warm_us
    started = datetime.now()
    tickers = _extract_us_tickers()
    print(f"[warm-us] {len(tickers)}종목 갱신 시작")
    ok = fail = 0
    for i, sym in enumerate(tickers):
        data = _call_with_timeout(fetch_quote, (sym,), timeout=15)
        if data is None or 'error' in data:
            fail += 1
        else:
            ok += 1
        if i < len(tickers) - 1:
            time.sleep(0.3)  # Yahoo Finance rate limit 방지
    _last_warm_us = {
        'startedAt':  started.strftime('%Y-%m-%d %H:%M:%S'),
        'finishedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'ok': ok, 'fail': fail, 'total': len(tickers),
    }
    print(f"[warm-us] 완료: {ok}/{len(tickers)}")
    try:
        capture_us_snapshot()
    except Exception as e:
        print(f"[snapshot-us] 실패: {e}")


def warm_kr():
    """한국 종목 시세를 순회 조회해 캐시를 채운다"""
    global _last_warm_kr
    started = datetime.now()
    codes = _extract_kr_codes()
    print(f"[warm-kr] {len(codes)}종목 갱신 시작")
    ok = fail = 0
    for i, code in enumerate(codes):
        data = _call_with_timeout(fetch_kr_quote_naver, (code,), timeout=10)
        if data is None or 'error' in data:
            fail += 1
        else:
            ok += 1
        if i < len(codes) - 1:
            time.sleep(0.5)  # 네이버 크롤링 속도 제한
    _last_warm_kr = {
        'startedAt':  started.strftime('%Y-%m-%d %H:%M:%S'),
        'finishedAt': datetime.now().strftime('%Y-%m-%d %H:%M:%S'),
        'ok': ok, 'fail': fail, 'total': len(codes),
    }
    print(f"[warm-kr] 완료: {ok}/{len(codes)}")
    try:
        capture_kr_snapshot()
    except Exception as e:
        print(f"[snapshot-kr] 실패: {e}")


WARM_HOUR, WARM_MINUTE = 6, 0  # 매일 자동 갱신 시각 (오전 6시)

def _seconds_until_next(hour, minute):
    now = datetime.now()
    target = now.replace(hour=hour, minute=minute, second=0, microsecond=0)
    if target <= now:
        target += timedelta(days=1)
    return (target - now).total_seconds()


def _scheduler_loop(fn, label, has_run_flag):
    # 캐시가 비어 있는 최초 기동 시에는 바로 한 번 실행해 콜드스타트를 피하고,
    # 이후로는 매일 정해진 시각(기본 06:00)에 맞춰 실행한다.
    if not has_run_flag():
        try:
            fn()
        except Exception as e:
            print(f"[{label}] 실패: {e}")

    while True:
        wait = _seconds_until_next(WARM_HOUR, WARM_MINUTE)
        print(f"[{label}] 다음 자동 갱신까지 {wait/3600:.1f}시간 대기 (매일 {WARM_HOUR:02d}:{WARM_MINUTE:02d})")
        time.sleep(wait)
        try:
            fn()
        except Exception as e:
            print(f"[{label}] 실패: {e}")


@app.route('/warm/status')
def warm_status():
    """마지막 자동 갱신 결과 확인 (미국/한국 독립)"""
    return jsonify({
        'us': _last_warm_us or {'status': '아직 실행되지 않음'},
        'kr': _last_warm_kr or {'status': '아직 실행되지 않음'},
    })


# 캐시가 비어있으면 즉시 1회, 이후 매일 06:00에 자동 반복 (미국/한국 독립 스레드)
threading.Thread(
    target=_scheduler_loop,
    args=(warm_us, 'warm-us', lambda: _last_warm_us is not None),
    daemon=True,
).start()
threading.Thread(
    target=_scheduler_loop,
    args=(warm_kr, 'warm-kr', lambda: _last_warm_kr is not None),
    daemon=True,
).start()


if __name__ == '__main__':
    port = int(os.environ.get('PORT', 8080))
    is_local = port == 8080

    if is_local:
        print("=" * 50)
        print("  US Dividend Hub - 로컬 서버 시작")
        print("=" * 50)
        print(f"  ✅ 미국 허브: http://localhost:{port}")
        print(f"  ✅ 한국 허브: http://localhost:{port}/kr")
        print(f"  상태확인:    http://localhost:{port}/health")
        print("  종료: Ctrl+C")
        print("=" * 50)

    app.run(host='0.0.0.0', port=port, debug=False)
