#!/usr/bin/env python3
# -*- coding: utf-8 -*-
import sys, io
sys.stdout = io.TextIOWrapper(sys.stdout.buffer, encoding='utf-8', errors='replace')
"""
Fetch daily TWSE/TPEX data and write twse_daily.json.
Runs via GitHub Actions after market close.

Data collected:
  - sectors  : {code -> industry} for all TSE+OTC stocks
  - chips    : {code -> foreignNet/trustNet/dealerNet} TSE+OTC
  - bwibbu   : {code -> pe/pb/divYield} TSE+OTC
  - monthRevenue : {code -> yoy/current} TSE+OTC
  - income   : {code -> eps/revenue/operatingIncome/netIncome/year/quarter} TSE+OTC
  - gdr      : [{code,name,date,type,amount}] 最近 90 天 GDR 申請/發行
  - borrow   : {code -> {balance,prevBalance,changeAbs,changePct}} 借券賣出餘額全市場
"""

import json, sys, time, datetime, re, xml.etree.ElementTree as ET
import requests
from concurrent.futures import ThreadPoolExecutor, as_completed

SESSION = requests.Session()
SESSION.headers.update({'User-Agent': 'Mozilla/5.0', 'Accept': 'application/json'})

def get(url, timeout=30):
    try:
        r = SESSION.get(url, timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception as e:
        print(f'  [WARN] GET failed {url[:80]}: {e}')
        return None

# ── Industry code → name table (TWSE/TPEX 產業別代碼) ──────────────────────────
IND_CODE = {
    '01':'水泥','02':'食品','03':'塑膠','04':'紡織','05':'電機',
    '06':'電器電纜','07':'化學生技醫療','08':'玻璃陶瓷','09':'造紙','10':'鋼鐵',
    '11':'橡膠','12':'汽車','13':'電子','14':'建材','15':'航運',
    '16':'觀光','17':'金融','18':'貿易百貨','19':'綜合','20':'其他',
    '21':'化學','22':'生技醫療','23':'油電燃氣','24':'半導體','25':'電腦周邊',
    '26':'光電','27':'通信網路','28':'電子零組件','29':'電子通路','30':'資訊服務',
    '31':'其他電子','32':'文化創意','33':'農業科技','34':'電子商務','35':'綠能環保',
    '36':'數位雲端','37':'運動休閒','38':'居家生活',
}

# ── 1. Sectors ────────────────────────────────────────────────────────────────
def fetch_sectors():
    sectors = {}

    # t187ap03_L includes BOTH TSE and OTC companies with 產業別 (numeric code)
    data = get('https://openapi.twse.com.tw/v1/opendata/t187ap03_L')
    if data:
        for r in data:
            code = str(r.get('公司代號') or '').strip()
            ind_code = str(r.get('產業別') or '').strip()
            if code and ind_code:
                sectors[code] = IND_CODE.get(ind_code, ind_code)
        print(f'  sectors from t187ap03_L: {len(sectors)}')

    # Fallback: BWIBBU_d for any remaining TSE codes
    if len(sectors) < 100:
        data2 = get('https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_d')
        if data2:
            for r in data2:
                code = str(r.get('Code') or '').strip()
                ind  = str(r.get('產業別') or r.get('IndustryType') or '').strip()
                if code and ind and code not in sectors:
                    sectors[code] = re.sub(r'業$', '', ind)
            print(f'  sectors after BWIBBU_d fallback: {len(sectors)}')

    print(f'  Total sectors: {len(sectors)}')
    return sectors

# ── 1b. OTC stock list (code + name) for browser use ─────────────────────────
def fetch_otc_stocks():
    """Returns [{code, name}] for all mainboard OTC stocks."""
    otc = []
    data = get('https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes')
    if data:
        for r in data:
            code = str(r.get('SecuritiesCompanyCode') or '').strip()
            name = str(r.get('CompanyName') or code).strip()
            if re.match(r'^\d{4}$', code):
                otc.append({'code': code, 'name': name})
        print(f'  OTC stocks: {len(otc)}')
    else:
        print('  OTC stocks: API failed')
    return otc

# ── 1c. TSE stock list (code + name) for browser use ─────────────────────────
def fetch_tse_stocks():
    """Returns [{code, name}] for all mainboard TSE stocks."""
    tse = []
    data = get('https://openapi.twse.com.tw/v1/exchangeReport/STOCK_DAY_ALL')
    if data:
        for r in data:
            code = str(r.get('Code') or r.get('code') or '').strip()
            name = str(r.get('Name') or r.get('name') or code).strip()
            if re.match(r'^\d{4}$', code):
                tse.append({'code': code, 'name': name})
        print(f'  TSE stocks: {len(tse)}')
    else:
        print('  TSE stocks: API failed')
    return tse

# ── 2. BWIBBU (PE / PB / DividendYield) ──────────────────────────────────────
def fetch_bwibbu():
    bwibbu = {}

    # TSE
    data = get('https://openapi.twse.com.tw/v1/exchangeReport/BWIBBU_d')
    if data:
        for r in data:
            code = str(r.get('Code') or r.get('證券代號') or r.get('股票代號') or '').strip()
            pe   = _flt(r.get('PEratio') or r.get('本益比'))
            pb   = _flt(r.get('PBratio') or r.get('股價淨值比'))
            dy   = _flt(r.get('DividendYield') or r.get('殖利率'))
            if code and any(v is not None for v in [pe, pb, dy]):
                bwibbu[code] = {'pe': pe, 'pb': pb, 'divYield': dy}
        print(f'  TSE BWIBBU: {len(bwibbu)}')

    # OTC: tpex_mainboard_daily_close_quotes 包含本益比
    data_otc = get('https://www.tpex.org.tw/openapi/v1/tpex_mainboard_daily_close_quotes')
    if data_otc:
        added_otc = 0
        for r in data_otc:
            code = str(r.get('SecuritiesCompanyCode') or '').strip()
            pe   = _flt(r.get('PriceEarningRatio') or r.get('本益比'))
            pb   = _flt(r.get('PriceBookRatio') or r.get('股價淨值比'))
            dy   = _flt(r.get('DividendYield') or r.get('殖利率'))
            if code and re.match(r'^\d{4,6}$', code):
                if any(v is not None for v in [pe, pb, dy]) and code not in bwibbu:
                    bwibbu[code] = {'pe': pe, 'pb': pb, 'divYield': dy}
                    added_otc += 1
        print(f'  OTC BWIBBU: +{added_otc}')
    else:
        print('  OTC BWIBBU: API failed')

    print(f'  Total BWIBBU: {len(bwibbu)}')
    return bwibbu

# ── 3. Chips (institutional net buy/sell) ─────────────────────────────────────
def fetch_chips():
    chips = {}
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))

    # TSE T86 – try last 5 trading days
    for delta in range(15):
        dt = today - datetime.timedelta(days=delta)
        if dt.weekday() >= 5:
            continue
        yyyymmdd = dt.strftime('%Y%m%d')
        url = f'https://www.twse.com.tw/rwd/zh/fund/T86?date={yyyymmdd}&selectType=ALL&response=json'
        data = get(url)
        if not data or data.get('stat') not in ('OK', '成功'):
            continue
        fields = data.get('fields', [])
        rows   = data.get('data', [])
        try:
            ci = fields.index('證券代號')
            fi = fields.index('外陸資買賣超股數(不含外資自營商)')
            ti = fields.index('投信買賣超股數')
            di = fields.index('自營商買賣超股數(合計)')
        except ValueError:
            # fallback to positional
            ci, fi, ti, di = 0, 4, 10, 13
        for row in rows:
            if len(row) <= max(ci, fi, ti, di):
                continue
            code = str(row[ci]).strip()
            if not re.match(r'^\d{4,6}$', code):
                continue
            chips[code] = {
                'foreignNet': _int(row[fi]),
                'trustNet':   _int(row[ti]),
                'dealerNet':  _int(row[di]),
            }
        print(f'  TSE chips ({yyyymmdd}): {len(chips)}')
        if len(chips) > 100:
            break
        else:
            chips = {}  # 資料不足，嘗試前一交易日

    # OTC chips – TPEX equivalent
    for delta in range(15):
        dt = today - datetime.timedelta(days=delta)
        if dt.weekday() >= 5:
            continue
        yyyymmdd = dt.strftime('%Y%m%d')
        url = f'https://www.tpex.org.tw/web/stock/3insti/daily_trade/3itrade_hedge_result.php?l=zh-tw&se=EW&t=D&d={dt.strftime("%Y/%m/%d")}&s=0,asc'
        data = get(url)
        if not data:
            continue
        rows = data.get('aaData', [])
        added = 0
        for row in rows:
            if len(row) < 6:
                continue
            code = str(row[0]).strip()
            if not re.match(r'^\d{4,6}$', code):
                continue
            if code not in chips:
                chips[code] = {
                    'foreignNet': _int(row[2]) if len(row) > 2 else 0,
                    'trustNet':   _int(row[4]) if len(row) > 4 else 0,
                    'dealerNet':  _int(row[6]) if len(row) > 6 else 0,
                }
                added += 1
        if added > 50:
            print(f'  OTC chips ({yyyymmdd}): +{added}')
            break

    print(f'  Total chips: {len(chips)}')
    return chips

# ── 4. Monthly Revenue ────────────────────────────────────────────────────────
def fetch_month_revenue():
    rev = {}
    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8)))
    # Revenue is reported by the 10th of the following month
    # Try current and previous month
    for mo_delta in range(3):
        dt = today.replace(day=1) - datetime.timedelta(days=mo_delta * 28)
        year_tw = dt.year - 1911
        month   = dt.month
        # TSE monthly revenue
        url = f'https://mops.twse.com.tw/nas/t21/sii/t21sc03_{year_tw}_{month}_0.html'
        # We use the JSON API instead:
        url_json = f'https://openapi.twse.com.tw/v1/opendata/t187ap05_L?yearmonth={year_tw}{month:02d}'
        data = get(url_json)
        if data and isinstance(data, list) and len(data) > 50:
            added = 0
            for r in data:
                code   = str(r.get('公司代號') or r.get('股票代號') or '').strip()
                cur    = _flt(r.get('營業收入-當月營收') or r.get('當月營收') or r.get('revenue'))
                yoy    = _flt(r.get('營業收入-去年同月增減(%)') or r.get('上年同月增減(%)') or r.get('yoy'))
                if code and cur is not None:
                    rev[code] = {'current': int(cur) if cur else 0, 'yoy': round(yoy, 2) if yoy is not None else None}
                    added += 1
            print(f'  TSE revenue ({year_tw}/{month:02d}): {added}')
            if added > 100:
                break

    # OTC monthly revenue
    for mo_delta in range(3):
        dt = today.replace(day=1) - datetime.timedelta(days=mo_delta * 28)
        year_tw = dt.year - 1911
        month   = dt.month
        url_json = f'https://openapi.twse.com.tw/v1/opendata/t187ap05_L?yearmonth={year_tw}{month:02d}&market=OTC'
        data = get(url_json)
        if not data:
            # try TPEX
            url2 = f'https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap05_L?yearmonth={year_tw}{month:02d}'
            data = get(url2)
        if data and isinstance(data, list) and len(data) > 20:
            added = 0
            for r in data:
                code = str(r.get('公司代號') or r.get('股票代號') or r.get('SecuritiesCompanyCode') or '').strip()
                cur  = _flt(r.get('營業收入-當月營收') or r.get('當月營收') or r.get('revenue'))
                yoy  = _flt(r.get('營業收入-去年同月增減(%)') or r.get('上年同月增減(%)') or r.get('yoy'))
                if code and cur is not None and code not in rev:
                    rev[code] = {'current': int(cur) if cur else 0, 'yoy': round(yoy, 2) if yoy is not None else None}
                    added += 1
            print(f'  OTC revenue ({year_tw}/{month:02d}): +{added}')
            if added > 20:
                break

    print(f'  Total revenue: {len(rev)}')
    return rev

# ── 5. Income (Quarterly) ─────────────────────────────────────────────────────
def parse_income_rows(data):
    result = {}
    if not data or not isinstance(data, list):
        return result
    for r in data:
        code = str(r.get('公司代號') or '').strip()
        if not code or not re.match(r'^\d{4,6}$', code):
            continue
        eps = _flt(r.get('基本每股盈餘(元)'))
        rev = _int2(r.get('營業收入'))
        gp  = _int2(r.get('營業毛利（毛損）') or r.get('營業毛利(毛損)') or r.get('營業毛利'))
        oi  = _int2(r.get('營業利益'))
        ni  = _int2(r.get('稅後淨利'))
        result[code] = {
            'eps': eps, 'revenue': rev, 'grossProfit': gp,
            'operatingIncome': oi, 'netIncome': ni,
            'year': str(r.get('年度','')),
            'quarter': str(r.get('季別',''))
        }
    return result

def fetch_income():
    income = {}
    # 抓當季資料
    url = 'https://openapi.twse.com.tw/v1/opendata/t187ap14_L'
    income = parse_income_rows(get(url))
    print(f'  TSE income current: {len(income)}')

    # 抓前一年同季資料（計算 YoY EPS 成長）
    if income:
        sample = next(iter(income.values()))
        cur_year = int(sample.get('year', 0) or 0)
        cur_qtr  = sample.get('quarter', '')
        prev_year = cur_year - 1
        if prev_year > 100 and cur_qtr:
            # TWSE 有提供歷史季報的另一個端點格式
            prev_url = f'https://openapi.twse.com.tw/v1/opendata/t187ap14_L?year={prev_year}&season={cur_qtr}'
            prev_data = get(prev_url)
            if not prev_data:
                # 嘗試 MOPS API（公開資訊觀測站）
                tw_year = prev_year  # 民國年
                season_map = {'1':'Q1','2':'Q2','3':'Q3','4':'Q4'}
                mops_url = f'https://mops.twse.com.tw/mops/web/ajax_t05st09?encodeURIComponent=1&step=1&firstin=1&off=1&keyword4=&code1=&TYPEK=sii&co_id=&year={tw_year}&season={cur_qtr}'
                prev_data = get(mops_url)
            prev_income = parse_income_rows(prev_data) if prev_data else {}
            # 計算 YoY 成長率：EPS / 營業利益 / 毛利
            yoy_count = 0
            for code, cur in income.items():
                prev = prev_income.get(code)
                if not prev:
                    continue
                if str(prev.get('year')) == str(cur.get('year')) and str(prev.get('quarter')) == str(cur.get('quarter')):
                    continue   # API 忽略 year 參數時回傳的是同一季，不能當作去年同期（否則成長率全為假的 0.0）
                # EPS 成長
                p_eps, c_eps = prev.get('eps'), cur.get('eps')
                if p_eps and c_eps and p_eps != 0:
                    cur['earningsGrowth'] = round((c_eps - p_eps) / abs(p_eps), 4)
                    yoy_count += 1
                # 營業利益成長
                p_oi, c_oi = prev.get('operatingIncome'), cur.get('operatingIncome')
                if p_oi and c_oi and p_oi != 0:
                    cur['operatingIncomeGrowth'] = round((c_oi - p_oi) / abs(p_oi), 4)
                # 毛利成長
                p_gp, c_gp = prev.get('grossProfit'), cur.get('grossProfit')
                if p_gp and c_gp and p_gp != 0:
                    cur['grossProfitGrowth'] = round((c_gp - p_gp) / abs(p_gp), 4)
            print(f'  prev year income ({prev_year}Q{cur_qtr}): {len(prev_income)}, YoY computed: {yoy_count}')
    else:
        print('  ⚠️ t187ap14_L failed or empty')

    # t187ap14_L 已不含營業毛利 → 另抓損益表（t187ap06_*_ci）補 grossProfit；上櫃股也一併補進 income
    def _gp_of(r):
        return _int2(r.get('營業毛利（毛損）') or r.get('營業毛利(毛損)') or r.get('營業毛利（毛損）淨額') or r.get('營業毛利'))
    gp_added = 0
    pl = get('https://openapi.twse.com.tw/v1/opendata/t187ap06_L_ci')
    for r in (pl if isinstance(pl, list) else []):
        code = str(r.get('公司代號') or '').strip()
        gp = _gp_of(r)
        if code in income and gp is not None:
            income[code]['grossProfit'] = gp
            gp_added += 1
    # 上櫃：基本資料 + 損益表
    otc_rows = get('https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap14_O')
    otc_added = 0
    for r in (otc_rows if isinstance(otc_rows, list) else []):
        code = str(r.get('SecuritiesCompanyCode') or '').strip()
        if not re.match(r'^\d{4,6}$', code) or code in income:
            continue
        income[code] = {
            'eps': _flt(r.get('基本每股盈餘') or r.get('基本每股盈餘(元)')),
            'revenue': _int2(r.get('營業收入')), 'grossProfit': None,
            'operatingIncome': _int2(r.get('營業利益')), 'netIncome': _int2(r.get('稅後淨利')),
            'year': str(r.get('Year') or r.get('年度') or ''), 'quarter': str(r.get('季別') or r.get('Season') or ''),
        }
        otc_added += 1
    pl_o = get('https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap06_O_ci')
    for r in (pl_o if isinstance(pl_o, list) else []):
        code = str(r.get('SecuritiesCompanyCode') or '').strip()
        gp = _gp_of(r)
        if code in income and gp is not None and income[code].get('grossProfit') is None:
            income[code]['grossProfit'] = gp
            gp_added += 1
    print(f'  grossProfit filled: {gp_added}, OTC income added: {otc_added}')

    print(f'  Total income: {len(income)}')
    return income


# ── 6. Financial News (Google News RSS) ──────────────────────────────────────
def fetch_news():
    queries = [
        'Trump tariff trade policy statement',
        'Federal Reserve interest rate inflation CPI GDP',
        'semiconductor TSMC Nvidia AMD earnings supply chain',
        'Taiwan stock market economy',
        'China economy real estate policy',
    ]
    all_items = []
    seen = set()
    for q in queries:
        url = f'https://news.google.com/rss/search?q={requests.utils.quote(q)}&hl=en-US&gl=US&ceid=US:en'
        try:
            r = SESSION.get(url, timeout=20, headers={'Accept': 'application/rss+xml,application/xml,text/xml'})
            r.raise_for_status()
            root = ET.fromstring(r.content)
            for item in root.findall('.//item')[:8]:
                title = (item.findtext('title') or '').strip()
                link  = (item.findtext('link') or '').strip()
                pub   = (item.findtext('pubDate') or '').strip()
                src   = ''
                src_el = item.find('{https://news.google.com/rss}source')
                if src_el is None:
                    src_el = item.find('source')
                if src_el is not None:
                    src = src_el.text or ''
                if title and title not in seen:
                    seen.add(title)
                    all_items.append({'title': title, 'link': link, 'pubDate': pub, 'source': src})
        except Exception as e:
            print(f'  [WARN] news RSS failed "{q[:35]}": {e}')
    print(f'  Total news items: {len(all_items)}')
    return all_items

# ── 7. Stock Price OHLCV（批次抓取，存為靜態 JSON）──────────────────────────
def fetch_single_stock(args):
    code, ex = args
    sym = f'{code}.{ex}'
    for domain in ['query1', 'query2']:
        url = f'https://{domain}.finance.yahoo.com/v8/finance/chart/{sym}?interval=1d&range=1y&includePrePost=false'
        for attempt in range(2):
            try:
                r = SESSION.get(url, timeout=12)
                if r.status_code == 429:
                    time.sleep(2 ** attempt)
                    continue
                if not r.ok:
                    break
                j = r.json()
                res = j.get('chart', {}).get('result', [None])[0]
                if not res or not res.get('timestamp'):
                    break
                q = res['indicators']['quote'][0]
                ts_list = res['timestamp']
                closes  = q.get('close',  [])
                highs   = q.get('high',   [])
                lows    = q.get('low',    [])
                volumes = q.get('volume', [])
                rows = []
                for i, ts in enumerate(ts_list):
                    c = closes[i]  if i < len(closes)  else None
                    if not c or c <= 0: continue
                    h = highs[i]   if i < len(highs)   else c
                    l = lows[i]    if i < len(lows)    else c
                    v = volumes[i] if i < len(volumes) else 0
                    rows.append((ts, round(float(c),2), round(float(h or c),2),
                                     round(float(l or c),2), int(v or 0)))
                if len(rows) < 30:
                    break
                rows.sort(key=lambda x: x[0], reverse=True)
                rows = rows[:252]
                name = (res.get('meta',{}).get('longName') or
                        res.get('meta',{}).get('shortName') or '')[:15]
                return code, {'n': name,
                              'c': [r[1] for r in rows],
                              'h': [r[2] for r in rows],
                              'l': [r[3] for r in rows],
                              'v': [r[4] for r in rows]}
            except Exception:
                if attempt == 0: time.sleep(0.5)
    return code, None

def fetch_all_prices(stock_list, existing_tse=None, existing_otc=None, max_workers=25):
    tse_out = dict(existing_tse or {})
    otc_out = dict(existing_otc or {})
    total = len(stock_list)
    done = success = 0
    args = [(s['code'], s['ex']) for s in stock_list]
    with ThreadPoolExecutor(max_workers=max_workers) as ex:
        futures = {ex.submit(fetch_single_stock, a): a for a in args}
        for fut in as_completed(futures):
            code, data = fut.result()
            done += 1
            ex_type = futures[fut][1]
            if data:
                success += 1
                if ex_type == 'TW':
                    tse_out[code] = data
                else:
                    otc_out[code] = data
            if done % 200 == 0:
                print(f'  price progress: {done}/{total}，成功 {success}')
    print(f'  price done: {success}/{total} 支成功，TSE={len(tse_out)}，OTC={len(otc_out)}')
    return tse_out, otc_out

def _flt(v):
    if v is None: return None
    try:
        f = float(str(v).replace(',', ''))
        return f if f != 0 else None
    except: return None

def _int(v):
    if v is None: return 0
    try: return int(str(v).replace(',', ''))
    except: return 0

def _int2(v):
    if v is None: return None
    try:
        i = int(float(str(v).replace(',', '')))  # handle "149804135.00" style
        return i if i != 0 else None
    except: return None

# ── 8. GDR 發行偵測（MOPS 海外存託憑證申請 + 新聞搜尋雙重來源）──────────────
def fetch_gdr_list():
    """抓最近 90 天的 GDR 申請/發行股票清單，來源：TWSE OpenAPI + MOPS HTML"""
    import html as html_lib
    result = []
    seen_codes = set()

    tz_tw = datetime.timezone(datetime.timedelta(hours=8))
    now_tw = datetime.datetime.now(tz_tw)
    year_roc = now_tw.year - 1911  # 民國年

    # ── 來源 1：TWSE openapi t187ap13_L 海外有價證券募集 ──────────────────────
    try:
        d = get('https://openapi.twse.com.tw/v1/opendata/t187ap13_L')
        if d and isinstance(d, list):
            for row in d:
                code = str(row.get('公司代號') or '').strip()
                name = str(row.get('公司名稱') or '').strip()
                sec_type = str(row.get('有價證券種類') or row.get('種類') or '').strip()
                date_raw = str(row.get('申請日期') or row.get('日期') or '').strip()
                amount = str(row.get('募集金額') or row.get('金額') or '').strip()
                # 只抓 GDR/DR/存託憑證 相關
                if re.search(r'GDR|ADR|DR|存託憑證', sec_type, re.I):
                    if code and re.match(r'^\d{4,6}$', code) and code not in seen_codes:
                        # 轉西元日期
                        date_ad = ''
                        m = re.match(r'(\d{3})[/-]?(\d{2})[/-]?(\d{2})', date_raw)
                        if m:
                            date_ad = f'{int(m.group(1))+1911}-{m.group(2)}-{m.group(3)}'
                        result.append({'code': code, 'name': name, 'date': date_ad,
                                       'type': sec_type, 'amount': amount, 'src': 'TWSE-OpenAPI'})
                        seen_codes.add(code)
            print(f'  GDR from TWSE OpenAPI t187ap13_L: {len(result)}')
    except Exception as e:
        print(f'  [WARN] GDR TWSE OpenAPI failed: {e}')

    # ── 來源 2：MOPS ajax_t78sb01_q1 海外存託憑證申請 ──────────────────────────
    try:
        mops_url = 'https://mops.twse.com.tw/mops/web/ajax_t78sb01_q1'
        for yr_offset in range(2):  # 今年 + 去年
            yr = year_roc - yr_offset
            r = SESSION.post(mops_url, data={
                'encodeURIComponent': '1', 'step': '1', 'firstin': '1',
                'off': '1', 'queryName': 'co_id', 'inpuType': 'co_id',
                'TYPEK': 'all', 'isnew': 'false', 'co_id': '',
                'year': str(yr), 'month': '', 'type': '',
            }, timeout=20, headers={'Content-Type': 'application/x-www-form-urlencoded'})
            if not r.ok:
                continue
            text = r.text
            # 解析 HTML 表格（簡易 regex，MOPS 格式穩定）
            trs = re.findall(r'<tr[^>]*>(.*?)</tr>', text, re.S)
            for tr in trs:
                tds = re.findall(r'<td[^>]*>(.*?)</td>', tr, re.S)
                tds = [re.sub(r'<[^>]+>', '', td).strip() for td in tds]
                tds = [html_lib.unescape(td) for td in tds]
                if len(tds) < 3:
                    continue
                # 嘗試找股票代號（4-6 位數字）
                code = ''
                for td in tds[:3]:
                    m = re.match(r'^(\d{4,6})$', td.strip())
                    if m:
                        code = m.group(1)
                        break
                if not code or code in seen_codes:
                    continue
                name = tds[1] if len(tds) > 1 else ''
                date_raw = next((td for td in tds if re.match(r'\d{3}[/年]\d{1,2}', td)), '')
                date_ad = ''
                m2 = re.match(r'(\d{3})[/年](\d{1,2})[/月]?(\d{0,2})', date_raw)
                if m2:
                    date_ad = f'{int(m2.group(1))+1911}-{m2.group(2).zfill(2)}-{(m2.group(3) or "01").zfill(2)}'
                sec_type = next((td for td in tds if re.search(r'GDR|ADR|DR|存託', td, re.I)), 'GDR')
                result.append({'code': code, 'name': name, 'date': date_ad,
                               'type': sec_type, 'amount': '', 'src': 'MOPS'})
                seen_codes.add(code)
        print(f'  GDR total after MOPS: {len(result)}')
    except Exception as e:
        print(f'  [WARN] GDR MOPS failed: {e}')

    # ── 來源 3：Google News RSS 補充（關鍵字 "台灣 GDR 發行"）──────────────────
    try:
        keywords = ['台股 GDR 發行', '海外存託憑證 申請', 'DR 上市 台灣']
        for kw in keywords:
            rss_url = f'https://news.google.com/rss/search?q={requests.utils.quote(kw)}&hl=zh-TW&gl=TW&ceid=TW:zh-Hant'
            r = SESSION.get(rss_url, timeout=12)
            if not r.ok:
                continue
            root = ET.fromstring(r.content)
            for item in root.iter('item'):
                title = (item.findtext('title') or '').strip()
                # 從標題中提取股票代號
                for m in re.finditer(r'[（(「](\d{4,6})[）)」]|\b(\d{4,6})\b', title):
                    code = m.group(1) or m.group(2)
                    if code and code not in seen_codes and re.match(r'^\d{4,6}$', code):
                        pub = (item.findtext('pubDate') or '').strip()
                        result.append({'code': code, 'name': '', 'date': pub[:10],
                                       'type': 'GDR (新聞偵測)', 'amount': '', 'src': 'news',
                                       'title': title[:80]})
                        seen_codes.add(code)
    except Exception as e:
        print(f'  [WARN] GDR news RSS failed: {e}')

    # 只保留最近 180 天
    cutoff = (now_tw - datetime.timedelta(days=180)).strftime('%Y-%m-%d')
    result = [g for g in result if not g.get('date') or g['date'] >= cutoff or g['src'] == 'news']
    print(f'  GDR final: {len(result)} stocks → {[g["code"] for g in result]}')
    return result


# ── 9. 借券賣出餘額全市場掃描（每日更新，含昨日比較）───────────────────────────
def fetch_borrow_balance(existing_borrow=None):
    """抓 TWSE 全部股票借券賣出餘額，與前日比較計算暴增幅度"""
    prev = existing_borrow or {}
    borrow = {}

    # 主端點：MI_SLBK selectType=AL（全部股票借貸餘額）
    raw = None
    for url in [
        'https://www.twse.com.tw/rwd/zh/fund/MI_SLBK?response=json&selectType=AL',
        'https://www.twse.com.tw/fund/MI_SLBK?response=json&selectType=AL',
    ]:
        try:
            r = SESSION.get(url, timeout=30)
            if not r.ok:
                continue
            j = r.json()
            if j.get('stat') == 'OK' and j.get('data'):
                raw = j
                print(f'  borrow: MI_SLBK OK, {len(j["data"])} rows, date={j.get("date","")}')
                break
        except Exception as e:
            print(f'  [WARN] MI_SLBK {url[:50]}: {e}')

    # 備援：BFT41U 借券賣出餘額前20名
    if not raw:
        try:
            r = SESSION.get('https://www.twse.com.tw/rwd/zh/fund/BFT41U?response=json', timeout=20)
            if r.ok:
                j = r.json()
                if j.get('stat') == 'OK' and j.get('data'):
                    raw = j
                    print(f'  borrow: BFT41U fallback (top 20), date={j.get("date","")}')
        except Exception as e:
            print(f'  [WARN] BFT41U fallback: {e}')

    if not raw:
        print('  [WARN] 無法取得借券資料，保留舊資料')
        return prev

    date_str = raw.get('date', '')
    fields = raw.get('fields', [])

    # 判斷欄位對應（MI_SLBK vs BFT41U 欄位不同）
    # MI_SLBK: [代號,名稱,..合計出借數量(idx~6),合計借入數量(idx~7)]
    # BFT41U:  [代號,名稱,借券賣出成交量,借券買進量,借券賣出餘額(idx 4),借券買進餘額]
    # 用欄位名稱判斷
    balance_col = 4  # BFT41U 預設
    if fields:
        for i, f in enumerate(fields):
            if '合計出借' in f or '出借數量' in f:
                balance_col = i
                break
            if '賣出餘額' in f or '借券賣出餘額' in f:
                balance_col = i
                break

    for row in raw.get('data', []):
        code = str(row[0]).strip()
        if not re.match(r'^\d{4,6}$', code):
            continue
        name = str(row[1]).strip() if len(row) > 1 else ''
        try:
            balance = int(str(row[balance_col]).replace(',', ''))
        except:
            balance = 0

        prev_entry = prev.get(code, {})
        prev_bal = prev_entry.get('balance', 0) if isinstance(prev_entry, dict) else 0
        change_abs = balance - prev_bal
        change_pct = round(change_abs / prev_bal * 100, 2) if prev_bal > 0 else 0.0

        borrow[code] = {
            'name': name,
            'balance': balance,
            'prevBalance': prev_bal,
            'changeAbs': change_abs,
            'changePct': change_pct,
            'date': date_str,
        }

    # 統計暴增警示
    surge = [(c, v) for c, v in borrow.items() if v['changePct'] >= 20 and v['balance'] >= 500]
    surge.sort(key=lambda x: -x[1]['changePct'])
    print(f'  borrow: {len(borrow)} stocks，借券暴增(≥20%,≥500張): {len(surge)} 支')
    if surge[:5]:
        for c, v in surge[:5]:
            print(f'    {c} {v["name"]} 餘額={v["balance"]:,} 增{v["changePct"]:+.1f}%')
    return borrow


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    tz_tw = datetime.timezone(datetime.timedelta(hours=8))
    now_tw = datetime.datetime.now(tz_tw)
    date_str = now_tw.strftime('%Y%m%d')
    print(f'=== fetch_twse_daily.py  {now_tw.strftime("%Y-%m-%d %H:%M")} (Taipei) ===')

    print('\n1. Sectors...')
    sectors = fetch_sectors()

    print('\n1c. TSE stock list...')
    tse_stocks = fetch_tse_stocks()
    print('\n1b. OTC stock list...')
    otc_stocks = fetch_otc_stocks()

    print('\n1c. TSE stock list...')
    tse_stocks = fetch_tse_stocks()

    print('\n2. BWIBBU (PE/PB/DY)...')
    bwibbu = fetch_bwibbu()

    print('\n3. Chips (T86)...')
    chips = fetch_chips()

    # 讀取舊資料，避免 API 暫時失敗時覆蓋掉好的歷史資料
    existing = {}
    try:
        with open('twse_daily.json', encoding='utf-8') as f:
            existing = json.load(f)
        print(f'  Loaded existing twse_daily.json (date={existing.get("date","")})')
    except Exception:
        pass

    print('\n4. Monthly Revenue...')
    if len(chips) < 100:
        old_chips = existing.get('chips', {})
        if len(old_chips) > len(chips):
            print(f'  ⚠️ 籌碼資料不足（{len(chips)}筆），保留舊資料（{len(old_chips)}筆）')
            chips = old_chips

    month_revenue = fetch_month_revenue()
    if len(month_revenue) < 100:
        old_rev = existing.get('monthRevenue', {})
        if len(old_rev) > len(month_revenue):
            print(f'  ⚠️ 新資料不足（{len(month_revenue)}），保留舊資料（{len(old_rev)}）')
            month_revenue = old_rev

    print('\n5. Income (quarterly)...')
    income = fetch_income()
    if len(income) < 100:
        old_inc = existing.get('income', {})
        if len(old_inc) > len(income):
            print(f'  ⚠️ 新資料不足（{len(income)}），保留舊資料（{len(old_inc)}）')
            income = old_inc

    # 歷史季報輪替：quarter 改變時，把上一期存進 incomePrev，累積 YoY EPS 對比
    existing_income = existing.get('income', {})
    existing_qtr = next(iter(existing_income.values()), {}).get('quarter')
    current_qtr  = next(iter(income.values()), {}).get('quarter')
    if existing_qtr and current_qtr and existing_qtr != current_qtr:
        income_prev = existing_income
        print(f'  季報更新：{existing_qtr} → {current_qtr}，舊資料存入 incomePrev')
    else:
        income_prev = existing.get('incomePrev', {})

    # 計算 YoY EPS 成長率（需同季對比）
    for code, cur in income.items():
        prev = income_prev.get(code)
        if prev and prev.get('quarter') == cur.get('quarter') and prev.get('eps') and cur.get('eps'):
            p_eps, c_eps = prev['eps'], cur['eps']
            if p_eps != 0:
                cur['earningsGrowth'] = round((c_eps - p_eps) / abs(p_eps), 4)
    yoy_count = sum(1 for v in income.values() if v.get('earningsGrowth') is not None)
    print(f'  YoY EPS growth computed: {yoy_count} stocks')

    print('\n6. Stock Prices (OHLCV)...')
    # 讀取舊的價格快取，失敗的股票保留舊資料
    existing_tse_price, existing_otc_price = {}, {}
    try:
        with open('stocks_tse.json', encoding='utf-8') as f:
            existing_tse_price = json.load(f).get('stocks', {})
        print(f'  existing TSE price: {len(existing_tse_price)}')
    except Exception: pass
    try:
        with open('stocks_otc.json', encoding='utf-8') as f:
            existing_otc_price = json.load(f).get('stocks', {})
        print(f'  existing OTC price: {len(existing_otc_price)}')
    except Exception: pass

    # 建立股票清單：TSE from bwibbu, OTC from otc_stocks（備援：sectors - bwibbu）
    tse_codes = set(c for c in bwibbu.keys() if re.match(r'^\d{4,6}$', c))
    tse_list = [{'code': c, 'ex': 'TW'} for c in tse_codes]
    if otc_stocks:
        otc_list = [{'code': s['code'], 'ex': 'TWO'} for s in otc_stocks if re.match(r'^\d{4,6}$', s.get('code',''))]
    else:
        # 備援：sectors 裡不屬於 TSE 的代號，通常是 OTC
        otc_codes = [c for c in sectors.keys() if re.match(r'^\d{4,6}$', c) and c not in tse_codes]
        otc_list = [{'code': c, 'ex': 'TWO'} for c in otc_codes]
        print(f'  OTC 備援：從 sectors 推算 {len(otc_list)} 支')
    all_stock_list = tse_list + otc_list
    print(f'  stock list: TSE={len(tse_list)}, OTC={len(otc_list)}, total={len(all_stock_list)}')

    tse_prices, otc_prices = fetch_all_prices(
        all_stock_list,
        existing_tse=existing_tse_price,
        existing_otc=existing_otc_price,
    )

    with open('stocks_tse.json', 'w', encoding='utf-8') as f:
        json.dump({'date': date_str, 'stocks': tse_prices}, f, ensure_ascii=False, separators=(',', ':'))
    with open('stocks_otc.json', 'w', encoding='utf-8') as f:
        json.dump({'date': date_str, 'stocks': otc_prices}, f, ensure_ascii=False, separators=(',', ':'))
    print(f'  stocks_tse.json: {len(tse_prices)} stocks')
    print(f'  stocks_otc.json: {len(otc_prices)} stocks')

    print('\n7. Financial News (RSS)...')
    news = fetch_news()
    if len(news) < 3:
        old_news = existing.get('news', [])
        if len(old_news) > len(news):
            print(f'  ⚠️ 新聞抓取不足（{len(news)}），保留舊資料（{len(old_news)}筆）')
            news = old_news

    print('\n8. GDR 發行偵測（MOPS + TWSE OpenAPI + News）...')
    gdr_list = fetch_gdr_list()
    if not gdr_list:
        old_gdr = existing.get('gdr', [])
        if old_gdr:
            print(f'  ⚠️ GDR 資料空，保留舊資料（{len(old_gdr)}筆）')
            gdr_list = old_gdr

    print('\n9. 借券賣出餘額全市場掃描（TWSE MI_SLBK）...')
    existing_borrow = existing.get('borrow', {})
    borrow_data = fetch_borrow_balance(existing_borrow)
    if not borrow_data and existing_borrow:
        print(f'  ⚠️ 借券資料空，保留舊資料（{len(existing_borrow)}筆）')
        borrow_data = existing_borrow

    output = {
        'date':         date_str,
        'sectors':      sectors,
        'otcStocks':    otc_stocks,
        'tseStocks':    tse_stocks,
        'chips':        chips,
        'bwibbu':       bwibbu,
        'monthRevenue': month_revenue,
        'income':       income,
        'incomePrev':   income_prev,
        'news':         news,
        'gdr':          gdr_list,
        'borrow':       borrow_data,
    }

    with open('twse_daily.json', 'w', encoding='utf-8') as f:
        json.dump(output, f, ensure_ascii=False, separators=(',', ':'))

    print(f'\n✅ twse_daily.json written:')
    print(f'   sectors={len(sectors)}, chips={len(chips)}, bwibbu={len(bwibbu)}')
    print(f'   revenue={len(month_revenue)}, income={len(income)}, news={len(news)}')
    print(f'   gdr={len(gdr_list)}, borrow={len(borrow_data)}')

if __name__ == '__main__':
    main()
