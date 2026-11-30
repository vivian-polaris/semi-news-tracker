#!/usr/bin/env python3
"""內部人（董監、經理人、10% 大股東）持股變化。

本月：TWSE / TPEx 開放資料 t187ap11（全市場，僅最新一個月）
上月：公開資訊觀測站 stapap1（逐公司查詢，只在缺上月資料時回補）
輸出：
  insider_snapshots.json  每檔最近兩個月的 {姓名: 股數}
  insider_holdings.json   前端用的月變化摘要
只比較兩個月都在名單上的人，改選造成的新任/解任不算增減持。
用法：python scripts/fetch_insider.py [--backfill N] [--force]
"""
import argparse, datetime, html, json, os, re, ssl, sys, time

import requests
from requests.adapters import HTTPAdapter

BULK = {
    'sii': 'https://openapi.twse.com.tw/v1/opendata/t187ap11_L',
    'otc': 'https://www.tpex.org.tw/openapi/v1/mopsfin_t187ap11_O',
}
MOPS = 'https://mopsov.twse.com.tw/mops/web/ajax_stapap1'
SNAP = 'insider_snapshots.json'
OUT = 'insider_holdings.json'


class MopsAdapter(HTTPAdapter):
    # mopsov 部分節點只支援 RSA 金鑰交換，Python 預設加密套件會 handshake failure（憑證驗證照常）
    def init_poolmanager(self, *args, **kwargs):
        ctx = ssl.create_default_context()
        ctx.set_ciphers('DEFAULT')
        kwargs['ssl_context'] = ctx
        return super().init_poolmanager(*args, **kwargs)


session = requests.Session()
session.headers['User-Agent'] = 'Mozilla/5.0'
session.mount('https://mopsov.twse.com.tw/', MopsAdapter())


class Blocked(Exception):
    pass


def load(path, default):
    try:
        with open(path, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def save(path, data):
    with open(path + '.tmp', 'w', encoding='utf-8') as f:
        json.dump(data, f, ensure_ascii=False, separators=(',', ':'))
    os.replace(path + '.tmp', path)


def clean_name(s):
    return re.sub(r'\s+', '', s or '')


def to_int(s):
    s = re.sub(r'[,\s]', '', s or '')
    return int(s) if s.isdigit() else None


def prev_month(m):
    """民國年月 '11501' → '11412'"""
    y, mm = int(m[:-2]), int(m[-2:])
    return f'{y - 1}12' if mm == 1 else f'{y}{mm - 1:02d}'


def add_holder(holders, name, shares):
    # 同一人兼任多個身分會重複列示同一筆持股，取最大值避免重複加總
    if name and shares is not None:
        holders[name] = max(shares, holders.get(name, 0))


def fetch_bulk(market):
    r = session.get(BULK[market], timeout=180)
    r.raise_for_status()
    out = {}
    for row in r.json():
        row = {k.strip(): v for k, v in row.items()}
        code, month = row.get('公司代號', '').strip(), row.get('資料年月', '').strip()
        if not code or not month:
            continue
        rec = out.setdefault(code, {'month': month, 'holders': {}})
        add_holder(rec['holders'], clean_name(row.get('姓名')), to_int(row.get('目前持股')))
    return out


def fetch_mops(code, market, month):
    """回傳 {姓名: 股數}；查無資料回傳 {}；被限流丟 Blocked"""
    r = session.post(MOPS, timeout=30, data={
        'encodeURIComponent': 1, 'step': 1, 'firstin': 1, 'off': 1,
        'TYPEK': market, 'isnew': 'false', 'co_id': code,
        'year': month[:-2], 'month': month[-2:],
    })
    r.raise_for_status()
    text = r.content.decode('utf-8', errors='replace')
    if '查詢過於頻繁' in text or 'FOR SECURITY REASONS' in text.upper():
        raise Blocked()
    holders = {}
    for tr in re.findall(r"<tr class='(?:odd|even)'>(.*?)</tr>", text, re.I | re.S):
        cells = [html.unescape(re.sub(r'<[^>]+>', '', c)).strip()
                 for c in re.findall(r'<td[^>]*>(.*?)</td>', tr, re.I | re.S)]
        if len(cells) >= 4:  # 職稱, 姓名, 選任時持股, 目前持股, ...
            add_holder(holders, clean_name(cells[1]), to_int(cells[3]))
    if not holders and not re.search('查無|不存在|不繼續公開發行', text):
        raise Blocked()  # 非正常結果頁，視為限流，不可當成「沒有資料」
    return holders


def priority_codes():
    """網頁表格實際會出現的股票先補"""
    codes = []
    for r in load('buffett_daily.json', []):
        codes.append(str(r.get('sym', '')).split('.')[0])
    exdiv = load('exdiv_moneydj.json', [])
    for r in (exdiv if isinstance(exdiv, list) else exdiv.get('records', [])):
        codes.append(str(r.get('code') or r.get('stock_no') or ''))
    twse = load('twse_daily.json', {})
    codes += [str(g.get('code', '')) for g in twse.get('gdr', [])]
    codes += list(twse.get('borrow', {}))
    return codes


def summarize(snaps):
    data = {}
    for code, months in snaps.items():
        cur_m = max(months, key=int)
        pre_m = prev_month(cur_m)
        cur, pre = months[cur_m], months.get(pre_m)
        if not cur or not pre:
            continue
        common = cur.keys() & pre.keys()
        if not common:
            continue
        diffs = [cur[n] - pre[n] for n in common]
        base = sum(pre[n] for n in common)
        chg = sum(diffs)
        data[code] = {
            'm': cur_m, 'p': pre_m, 'chg': chg,
            'pct': round(chg / base * 100, 3) if base else None,
            'up': sum(d > 0 for d in diffs), 'dn': sum(d < 0 for d in diffs),
            'in': len(cur.keys() - pre.keys()), 'out': len(pre.keys() - cur.keys()),
        }
    return data


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--backfill', type=int, default=40, help='本次最多向 MOPS 回補幾檔上月資料')
    ap.add_argument('--delay', type=float, default=4.0, help='MOPS 查詢間隔秒數')
    ap.add_argument('--force', action='store_true', help='今天跑過也重跑')
    args = ap.parse_args()

    today = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime('%Y-%m-%d')
    # 月資料一天抓一次就夠（兩個檔案合計約 17MB）
    if not args.force and load(OUT, {}).get('checked') == today:
        print('insider: 今天已檢查過，略過')
        return

    snaps = load(SNAP, {})
    market_of = {}
    for market in BULK:
        try:
            bulk = fetch_bulk(market)
        except Exception as e:
            print(f'  [WARN] insider {market} 開放資料失敗: {e}')
            continue
        print(f'  insider {market}: {len(bulk)} 檔')
        for code, rec in bulk.items():
            market_of[code] = market
            months = snaps.setdefault(code, {})
            months[rec['month']] = rec['holders']
            for old in sorted(months, key=int)[:-2]:
                del months[old]
    if not market_of:
        sys.exit('insider: 兩個市場都抓不到，保留舊檔')

    def write():
        save(SNAP, snaps)
        data = summarize(snaps)
        save(OUT, {'checked': today, 'data': data})
        return data

    order = dict.fromkeys(priority_codes() + sorted(market_of))
    todo = [c for c in order if c in market_of
            and prev_month(max(snaps[c], key=int)) not in snaps[c]][:args.backfill]
    print(f'  insider: 回補上月 {len(todo)} 檔')
    failed = 0  # 連續失敗次數
    for i, code in enumerate(todo, 1):
        month = prev_month(max(snaps[code], key=int))
        while True:
            try:
                # 查無資料也記成 {}，避免每次重查
                snaps[code][month] = fetch_mops(code, market_of[code], month)
                failed = 0
                break
            except (Blocked, requests.RequestException) as e:
                failed += 1
                if failed >= 6:
                    break
                print(f'  {code}: {type(e).__name__}，暫停 {60 * failed} 秒', flush=True)
                time.sleep(60 * failed)
        if failed >= 6:
            print('  [WARN] MOPS 持續限流，下次再補')
            break
        if i % 25 == 0:
            write()
            print(f'  ...{i}/{len(todo)}', flush=True)
        time.sleep(args.delay)

    print(f'insider: 摘要 {len(write())} 檔')


if __name__ == '__main__':
    main()
