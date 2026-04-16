from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Dict, List, Tuple

import requests
from flask import Flask, jsonify, render_template, request

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
app = Flask(__name__, template_folder=os.path.join(BASE_DIR, 'templates'), static_folder=os.path.join(BASE_DIR, 'static'))

NSE_HEADERS = {
    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36',
    'Accept': 'application/json,text/plain,*/*',
    'Accept-Language': 'en-US,en;q=0.9',
    'Referer': 'https://www.nseindia.com/option-chain',
    'Connection': 'keep-alive',
}
INDEX_SYMBOLS = {'NIFTY', 'BANKNIFTY', 'FINNIFTY', 'MIDCPNIFTY', 'NIFTYNXT50'}


def safe_num(v: Any) -> float:
    try:
        if v is None or v == '-':
            return 0.0
        return float(v)
    except Exception:
        return 0.0


def get_nse_session() -> requests.Session:
    s = requests.Session()
    s.headers.update(NSE_HEADERS)
    # Warm-up to get cookies required by NSE.
    home = s.get('https://www.nseindia.com/option-chain', timeout=20)
    home.raise_for_status()
    return s


def fetch_option_chain(symbol: str) -> Dict[str, Any]:
    symbol = symbol.upper().strip()
    endpoint = (
        f'https://www.nseindia.com/api/option-chain-indices?symbol={symbol}'
        if symbol in INDEX_SYMBOLS
        else f'https://www.nseindia.com/api/option-chain-equities?symbol={symbol}'
    )

    last_error = None
    for _ in range(2):
        try:
            s = get_nse_session()
            resp = s.get(endpoint, timeout=25)
            if resp.status_code == 401:
                continue
            resp.raise_for_status()
            data = resp.json()
            if not isinstance(data, dict) or 'records' not in data:
                raise RuntimeError('NSE returned an unexpected response format.')
            return data
        except Exception as e:
            last_error = e

    raise RuntimeError(f'NSE data fetch failed: {last_error}')


def pcr_and_oi(data_rows: List[Dict[str, Any]]) -> Tuple[float, float, float]:
    total_ce_oi = total_pe_oi = total_ce_chg = total_pe_chg = 0.0
    for row in data_rows:
        ce = row.get('CE') or {}
        pe = row.get('PE') or {}
        total_ce_oi += safe_num(ce.get('openInterest'))
        total_pe_oi += safe_num(pe.get('openInterest'))
        total_ce_chg += safe_num(ce.get('changeinOpenInterest'))
        total_pe_chg += safe_num(pe.get('changeinOpenInterest'))
    pcr = total_pe_oi / total_ce_oi if total_ce_oi else 0.0
    return pcr, total_ce_chg, total_pe_chg


def strongest_walls(data_rows: List[Dict[str, Any]], spot: float) -> Dict[str, Any]:
    strikes = []
    for row in data_rows:
        strike = safe_num(row.get('strikePrice'))
        ce = row.get('CE') or {}
        pe = row.get('PE') or {}
        strikes.append({
            'strike': strike,
            'ce_oi': safe_num(ce.get('openInterest')),
            'pe_oi': safe_num(pe.get('openInterest')),
            'ce_chg': safe_num(ce.get('changeinOpenInterest')),
            'pe_chg': safe_num(pe.get('changeinOpenInterest')),
        })
    above = [x for x in strikes if x['strike'] >= spot]
    below = [x for x in strikes if x['strike'] <= spot]
    resistance = max(above, key=lambda x: x['ce_oi'], default=None)
    support = max(below, key=lambda x: x['pe_oi'], default=None)
    return {'support': support, 'resistance': resistance}


def nearest_strikes(data_rows: List[Dict[str, Any]], spot: float, count: int = 9) -> List[Dict[str, Any]]:
    ordered = sorted(data_rows, key=lambda r: abs(safe_num(r.get('strikePrice')) - spot))
    return ordered[:count]


def option_ltp_bias(near_rows: List[Dict[str, Any]]) -> Dict[str, float]:
    call_ltp = put_ltp = call_iv = put_iv = 0.0
    nce = npe = 0
    for row in near_rows:
        ce = row.get('CE') or {}
        pe = row.get('PE') or {}
        if ce:
            call_ltp += safe_num(ce.get('lastPrice'))
            call_iv += safe_num(ce.get('impliedVolatility'))
            nce += 1
        if pe:
            put_ltp += safe_num(pe.get('lastPrice'))
            put_iv += safe_num(pe.get('impliedVolatility'))
            npe += 1
    return {
        'call_ltp_avg': call_ltp / nce if nce else 0.0,
        'put_ltp_avg': put_ltp / npe if npe else 0.0,
        'call_iv_avg': call_iv / nce if nce else 0.0,
        'put_iv_avg': put_iv / npe if npe else 0.0,
    }


def riga_signal(payload: Dict[str, Any]) -> Dict[str, Any]:
    records = payload.get('records', {})
    rows = records.get('data', [])
    if not rows:
        return {'signal': 'NO TRADE', 'confidence': 0, 'reasons': ['No option-chain rows returned.']}

    spot = safe_num(records.get('underlyingValue'))
    pcr, ce_chg, pe_chg = pcr_and_oi(rows)
    walls = strongest_walls(rows, spot)
    near = nearest_strikes(rows, spot, count=9)
    bias = option_ltp_bias(near)

    buy = sell = 0
    reasons: List[str] = []
    support = (walls.get('support') or {}).get('strike') or 0.0
    resistance = (walls.get('resistance') or {}).get('strike') or 0.0

    if pcr >= 1.15:
        buy += 18
        reasons.append(f'PCR is bullish at {pcr:.2f}.')
    elif 0 < pcr <= 0.85:
        sell += 18
        reasons.append(f'PCR is bearish at {pcr:.2f}.')
    else:
        reasons.append(f'PCR is neutral at {pcr:.2f}.')

    if pe_chg > abs(ce_chg) * 1.1:
        buy += 14
        reasons.append('Put-side OI buildup is stronger than call-side buildup.')
    elif ce_chg > abs(pe_chg) * 1.1:
        sell += 14
        reasons.append('Call-side OI buildup is stronger than put-side buildup.')

    if support and spot and abs(spot - support) / spot < 0.004:
        buy += 12
        reasons.append(f'Spot is trading close to major support near {support:.0f}.')
    if resistance and spot and abs(resistance - spot) / spot < 0.004:
        sell += 12
        reasons.append(f'Spot is trading close to major resistance near {resistance:.0f}.')

    if resistance and spot > resistance:
        buy += 16
        reasons.append(f'Spot has moved above the strongest call wall at {resistance:.0f}.')
    if support and spot < support:
        sell += 16
        reasons.append(f'Spot has moved below the strongest put wall at {support:.0f}.')

    if bias['call_ltp_avg'] > bias['put_ltp_avg'] * 1.2:
        buy += 10
        reasons.append('Near-ATM call premiums are expanding faster than puts.')
    elif bias['put_ltp_avg'] > bias['call_ltp_avg'] * 1.2:
        sell += 10
        reasons.append('Near-ATM put premiums are expanding faster than calls.')

    if bias['call_iv_avg'] + 2 < bias['put_iv_avg']:
        buy += 6
        reasons.append('Put IV is richer than call IV, often seen in defensive markets with bounce potential.')
    elif bias['put_iv_avg'] + 2 < bias['call_iv_avg']:
        sell += 6
        reasons.append('Call IV is richer than put IV, often seen near upside resistance.')

    dominant = max(buy, sell)
    opposite = min(buy, sell)
    spread = dominant - opposite
    confidence = min(95, max(0, int(dominant + min(10, spread // 2))))

    if dominant >= 70 and spread >= 12:
        signal = 'BUY' if buy > sell else 'SELL'
    else:
        signal = 'NO TRADE'
        reasons.append('RIGA filter blocked the trade because confidence or directional edge was not strong enough.')

    return {
        'signal': signal,
        'confidence': confidence,
        'spot': spot,
        'pcr': round(pcr, 2),
        'support': support,
        'resistance': resistance,
        'buy_score': buy,
        'sell_score': sell,
        'reasons': reasons[:8],
        'generated_at': datetime.utcnow().isoformat() + 'Z',
    }


@app.get('/')
def index():
    return render_template('index.html')


@app.get('/health')
def health():
    return jsonify({'ok': True, 'service': 'riga-auto-options-webapp'})


@app.get('/api/analyze')
def analyze():
    symbol = request.args.get('symbol', 'NIFTY').upper().strip()
    try:
        data = fetch_option_chain(symbol)
        result = riga_signal(data)
        result['symbol'] = symbol
        return jsonify({'ok': True, 'result': result})
    except Exception as e:
        return jsonify({'ok': False, 'error': str(e)}), 502


if __name__ == '__main__':
    port = int(os.getenv('PORT', '8000'))
    app.run(host='0.0.0.0', port=port, debug=True)
