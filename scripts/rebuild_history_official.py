#!/usr/bin/env python3
"""用官方逐日全市場資料（證交所 MI_INDEX、櫃買 dailyQuotes）重建 stocks_tse/otc.json 的 OHLCV 歷史。

取代 rebuild_history.py（Yahoo 在舊資料上有缺日／錯值）。
- 日期清單取自 2330 月成交資訊（STOCK_DAY），休市日自然不在內
- 每個交易日一份快取於 --cache（可中斷續跑）
- 成交量單位：股（證交所 MI_INDEX 成交股數、櫃買 dailyQuotes 成交股數）
- 官方沒有資料的股票保留原內容並列出數量
用法：python scripts/rebuild_history_official.py [--cache DIR] [--days 252]
"""
import argparse, datetime, json, os, re, sys, time, urllib.request

sys.path.insert(0, os.path.dirname(__file__))
from fetch_twse_daily import atomic_write


def get(url, tries=4):
    for i in range(tries):
        try:
            req = urllib.request.Request(url, headers={'User-Agent': 'Mozilla/5.0'})
            return json.load(urllib.request.urlopen(req, timeout=40))
        except Exception:
            time.sleep(4 * (i + 1))
    return None


def num(x):
    s = str(x).replace(',', '').strip()
    return float(s) if re.fullmatch(r'\d+(\.\d+)?', s) else None


def trading_dates(days):
    today = datetime.date.today()
    out, k = set(), 0
    while len(out) < days + 15 and k < 20:
        y, m = today.year, today.month - k
        while m <= 0:
            m += 12
            y -= 1
        j = get(f'https://www.twse.com.tw/exchangeReport/STOCK_DAY?response=json&date={y}{m:02d}01&stockNo=2330')
        for r in (j or {}).get('data', []):
            a = r[0].split('/')
            out.add(datetime.date(int(a[0]) + 1911, int(a[1]), int(a[2])))
        time.sleep(3)
        k += 1
    return sorted(out, reverse=True)[:days]


def day_tse(d):
    j = get(f'https://www.twse.com.tw/rwd/zh/afterTrading/MI_INDEX?date={d:%Y%m%d}&type=ALLBUT0999&response=json')
    tabs = [t for t in (j or {}).get('tables', []) if len(t.get('data', [])) > 500]
    if not tabs:
        return None
    res = {}
    for r in tabs[0]['data']:
        c, h, l, cl, v = r[0].strip(), num(r[6]), num(r[7]), num(r[8]), num(r[2])
        if cl and h and l:
            res[c] = [cl, h, l, int(v or 0)]
    return res


def day_otc(d):
    j = get(f'https://www.tpex.org.tw/www/zh-tw/afterTrading/dailyQuotes?date={d.year}/{d.month:02d}/{d.day:02d}&id=&response=json')
    tabs = (j or {}).get('tables') or []
    rows = tabs[0].get('data', []) if tabs else []
    if len(rows) < 500:
        return None
    res = {}
    for r in rows:
        c, cl, h, l, v = r[0].strip(), num(r[2]), num(r[5]), num(r[6]), num(r[8])
        if cl and h and l:
            res[c] = [cl, h, l, int(v or 0)]
    return res


def cached(cache, kind, d, fn):
    p = os.path.join(cache, f'{kind}_{d:%Y%m%d}.json')
    if os.path.exists(p):
        with open(p, encoding='utf-8') as f:
            return json.load(f)
    res = fn(d)
    time.sleep(3)
    if res is not None:
        with open(p, 'w', encoding='utf-8') as f:
            json.dump(res, f)
    return res


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', default=os.path.join(os.environ.get('TEMP', '.'), 'official_cache'))
    ap.add_argument('--days', type=int, default=252)
    a = ap.parse_args()
    os.makedirs(a.cache, exist_ok=True)
    dates = trading_dates(a.days)
    print('交易日', len(dates), dates[0], dates[-1], flush=True)
    per = {'tse': {}, 'otc': {}}
    for i, d in enumerate(dates):
        for kind, fn in (('tse', day_tse), ('otc', day_otc)):
            r = cached(a.cache, kind, d, fn)
            if r is None:
                if d == datetime.date.today():
                    continue  # 今天尚未收盤，官方還沒有資料
                raise SystemExit(f'{kind} {d} 取得失敗，已快取的不會重抓，重跑即可續做')
            per[kind][d] = r
        print(f'  {i + 1}/{len(dates)} {d}', flush=True)
    for kind, path in (('tse', 'stocks_tse.json'), ('otc', 'stocks_otc.json')):
        with open(path, encoding='utf-8') as f:
            data = json.load(f)
        stocks, done, kept = data['stocks'], 0, []
        ds = sorted(per[kind], reverse=True)
        for code, s in stocks.items():
            bars = [(d, per[kind][d][code]) for d in ds if code in per[kind][d]]
            if not bars:
                kept.append(code)
                continue
            s['c'] = [b[1][0] for b in bars]
            s['h'] = [b[1][1] for b in bars]
            s['l'] = [b[1][2] for b in bars]
            s['v'] = [b[1][3] for b in bars]
            s['_d'] = bars[0][0].strftime('%Y-%m-%d')
            done += 1
        if done < len(stocks) * 0.8:
            raise SystemExit(f'{path}: 只重建 {done}/{len(stocks)}，不寫入')
        data['_price_date'] = ds[0].strftime('%Y-%m-%d')
        atomic_write(path, data)
        print(f'{path}: 重建 {done}/{len(stocks)}，保留原內容 {len(kept)} 檔 {kept[:10]}，最新日 {data["_price_date"]}', flush=True)


if __name__ == '__main__':
    main()
