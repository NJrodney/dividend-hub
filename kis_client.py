"""
kis_client.py
=============
한국투자증권 KIS API 연결 및 시세 데이터 수신 모듈.
"""

import os
import requests
import pandas as pd
import yaml
from datetime import datetime, timedelta
from pathlib import Path


# ──────────────────────────────────────────
# watchlist.txt 읽기
# ──────────────────────────────────────────
def load_watchlist(path: str = "watchlist.txt") -> tuple:
    """
    watchlist.txt에서 종목코드와 종목명 읽기.
    형식: 종목코드   종목명  (스페이스 구분)
    # 으로 시작하는 줄은 주석으로 무시.
    반환: (tickers 리스트, names 딕셔너리 {코드: 이름})
    """
    if not Path(path).exists():
        return [], {}

    tickers = []
    names   = {}
    with open(path, "r", encoding="utf-8") as f:
        for line in f:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split()
            if not parts:
                continue
            code = parts[0].strip()
            name = parts[1].strip() if len(parts) > 1 else code
            if code:
                tickers.append(code)
                names[code] = name

    print(f"[watchlist] {len(tickers)}개 종목 로드: {tickers}")
    return tickers, names


# ──────────────────────────────────────────
# 설정 로드 (환경변수 우선, 없으면 config.yaml)
# ──────────────────────────────────────────
def load_config(path: str = "config.yaml") -> dict:
    env_key       = os.environ.get("KIS_APP_KEY")
    env_secret    = os.environ.get("KIS_APP_SECRET")
    env_account   = os.environ.get("KIS_ACCOUNT_NO")
    env_mode      = os.environ.get("KIS_MODE", "real")
    env_tg_token  = os.environ.get("TELEGRAM_TOKEN")
    env_tg_chatid = os.environ.get("TELEGRAM_CHAT_ID")
    env_watchlist = os.environ.get("WATCHLIST", "")
    env_timeframe = os.environ.get("TIMEFRAME", "D")

    # watchlist.txt 우선 로드
    tickers, names = load_watchlist()

    if env_key and env_secret:
        print("[설정] 환경변수에서 로드")
        if not tickers:
            tickers = [t.strip() for t in env_watchlist.split(",") if t.strip()]
            names   = {t: t for t in tickers}

        return {
            "kis": {
                "app_key":    env_key,
                "app_secret": env_secret,
                "account_no": env_account or "",
                "mode":       env_mode,
            },
            "telegram": {
                "token":   env_tg_token or "",
                "chat_id": env_tg_chatid or "",
            },
            "watchlist": tickers,
            "names":     names,
            "timeframe": env_timeframe,
            "schedule": {
                "start_time":   os.environ.get("START_TIME", "09:00"),
                "end_time":     os.environ.get("END_TIME",   "15:30"),
                "interval_min": int(os.environ.get("INTERVAL_MIN", "1")),
            },
        }

    # config.yaml 모드 (로컬)
    print("[설정] config.yaml에서 로드")
    with open(path, "r", encoding="utf-8") as f:
        config = yaml.safe_load(f)

    if tickers:
        config["watchlist"] = tickers
    config["names"] = names
    return config


# ──────────────────────────────────────────
# KIS API 클라이언트
# ──────────────────────────────────────────
class KISClient:
    DOMAIN = {
        "real": "https://openapi.koreainvestment.com:9443",
        "mock": "https://openapivts.koreainvestment.com:29443",
    }

    def __init__(self, config: dict):
        self.app_key    = config["kis"]["app_key"]
        self.app_secret = config["kis"]["app_secret"]
        self.account_no = config["kis"]["account_no"]
        self.mode       = config["kis"].get("mode", "real")
        self.base_url   = self.DOMAIN[self.mode]
        self.token      = None
        self.token_exp  = None

    def get_access_token(self) -> str:
        now = datetime.now()
        if self.token and self.token_exp and now < self.token_exp:
            return self.token

        url  = f"{self.base_url}/oauth2/tokenP"
        body = {
            "grant_type": "client_credentials",
            "appkey":     self.app_key,
            "appsecret":  self.app_secret,
        }
        res  = requests.post(url, json=body)
        res.raise_for_status()
        data = res.json()

        self.token     = data["access_token"]
        self.token_exp = now + timedelta(hours=23)
        print(f"[KIS] 토큰 발급 완료 (만료: {self.token_exp.strftime('%H:%M')})")
        return self.token

    def _headers(self, tr_id: str) -> dict:
        return {
            "Content-Type":  "application/json",
            "authorization": f"Bearer {self.get_access_token()}",
            "appkey":        self.app_key,
            "appsecret":     self.app_secret,
            "tr_id":         tr_id,
            "custtype":      "P",
        }

    def get_current_price(self, ticker: str) -> dict:
        url    = f"{self.base_url}/uapi/domestic-stock/v1/quotations/inquire-price"
        tr_id  = "FHKST01010100"
        params = {
            "fid_cond_mrkt_div_code": "J",
            "fid_input_iscd": ticker,
        }
        res  = requests.get(url, headers=self._headers(tr_id), params=params)
        res.raise_for_status()
        out  = res.json().get("output", {})

        name = (
            out.get("hts_kor_isnm") or
            out.get("prdt_abrv_name") or
            ticker
        )

        return {
            "ticker":  ticker,
            "price":   int(out.get("stck_prpr", 0)),
            "open":    int(out.get("stck_oprc", 0)),
            "high":    int(out.get("stck_hgpr", 0)),
            "low":     int(out.get("stck_lwpr", 0)),
            "volume":  int(out.get("acml_vol", 0)),
            "name":    name,
        }

    def get_daily_ohlcv(self, ticker: str, days: int = 60) -> pd.DataFrame:
        url      = f"{self.base_url}/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
        tr_id    = "FHKST03010100"
        end_dt   = datetime.now().strftime("%Y%m%d")
        start_dt = (datetime.now() - timedelta(days=days * 2)).strftime("%Y%m%d")

        params = {
            "fid_cond_mrkt_div_code": "J",
            "fid_input_iscd":         ticker,
            "fid_input_date_1":       start_dt,
            "fid_input_date_2":       end_dt,
            "fid_period_div_code":    "D",
            "fid_org_adj_prc":        "0",
        }
        res  = requests.get(url, headers=self._headers(tr_id), params=params)
        res.raise_for_status()
        rows = res.json().get("output2", [])

        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows)
        df = df.rename(columns={
            "stck_bsop_date": "date",
            "stck_oprc":      "open",
            "stck_hgpr":      "high",
            "stck_lwpr":      "low",
            "stck_clpr":      "close",
            "acml_vol":       "volume",
        })[["date", "open", "high", "low", "close", "volume"]]

        df["date"] = pd.to_datetime(df["date"])
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")

        return df.sort_values("date").reset_index(drop=True).tail(days)

    def get_weekly_ohlcv(self, ticker: str, weeks: int = 40) -> pd.DataFrame:
        url      = f"{self.base_url}/uapi/domestic-stock/v1/quotations/inquire-daily-itemchartprice"
        tr_id    = "FHKST03010100"
        end_dt   = datetime.now().strftime("%Y%m%d")
        start_dt = (datetime.now() - timedelta(weeks=weeks * 2)).strftime("%Y%m%d")

        params = {
            "fid_cond_mrkt_div_code": "J",
            "fid_input_iscd":         ticker,
            "fid_input_date_1":       start_dt,
            "fid_input_date_2":       end_dt,
            "fid_period_div_code":    "W",
            "fid_org_adj_prc":        "0",
        }
        res  = requests.get(url, headers=self._headers(tr_id), params=params)
        res.raise_for_status()
        rows = res.json().get("output2", [])

        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows)
        df = df.rename(columns={
            "stck_bsop_date": "date",
            "stck_oprc":      "open",
            "stck_hgpr":      "high",
            "stck_lwpr":      "low",
            "stck_clpr":      "close",
            "acml_vol":       "volume",
        })[["date", "open", "high", "low", "close", "volume"]]

        df["date"] = pd.to_datetime(df["date"])
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")

        return df.sort_values("date").reset_index(drop=True).tail(weeks)

    def get_minute_ohlcv(self, ticker: str, interval: str = "60") -> pd.DataFrame:
        url   = f"{self.base_url}/uapi/domestic-stock/v1/quotations/inquire-time-itemchartprice"
        tr_id = "FHKST03010200"
        params = {
            "fid_cond_mrkt_div_code": "J",
            "fid_input_iscd":         ticker,
            "fid_input_hour_1":       datetime.now().strftime("%H%M%S"),
            "fid_etc_cls_code":       "",
            "fid_pw_data_incu_yn":    "Y",
            "fid_period_div_code":    interval,
        }
        res  = requests.get(url, headers=self._headers(tr_id), params=params)
        res.raise_for_status()
        rows = res.json().get("output2", [])

        if not rows:
            return pd.DataFrame()

        df = pd.DataFrame(rows)
        df = df.rename(columns={
            "stck_bsop_date": "date",
            "stck_cntg_hour": "time",
            "stck_oprc":      "open",
            "stck_hgpr":      "high",
            "stck_lwpr":      "low",
            "stck_prpr":      "close",
            "cntg_vol":       "volume",
        })[["date", "time", "open", "high", "low", "close", "volume"]]

        df["date"] = pd.to_datetime(df["date"] + df["time"], format="%Y%m%d%H%M%S")
        for col in ["open", "high", "low", "close", "volume"]:
            df[col] = pd.to_numeric(df[col], errors="coerce")

        return df.sort_values("date").reset_index(drop=True)
