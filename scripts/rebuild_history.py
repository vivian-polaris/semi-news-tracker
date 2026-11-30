#!/usr/bin/env python3
"""用 Yahoo 日線整批重建 stocks_tse.json / stocks_otc.json 的 OHLCV 歷史。

歷史檔沒有逐列日期，一旦插錯就無法就地修正，只能整批重建。
未還原股利（auto_adjust=False）。Yahoo 沒有資料的股票保留原內容並列出數量。
用法：python scripts/rebuild_history.py
"""
import json, time

import yfinance as yf

from fetch_twse_daily import atomic_write


def bars_of(frame):
    """回傳 [(日期, c, h, l, v)]，最新在前；去掉缺值與停市的空 K 線"""
    frame = frame.dropna(subset=['Close', 'High', 'Low'])
    out = []
    for day, r in frame.iterrows():
        v = int(r['Volume']) if r['Volume'] == r['Volume'] else 0
        if v == 0 and r['High'] == r['Low']:
            continue
        out.append((day.strftime('%Y-%m-%d'), round(float(r['Close']), 2),
                    round(float(r['High']), 2), round(float(r['Low']), 2), v))
    return out[::-1][:252]


def rebuild(path, suffix):
    with open(path, encoding='utf-8') as f:
        data = json.load(f)
    stocks, codes = data['stocks'], list(data['stocks'])
    done, latest = 0, {}
    for i in range(0, len(codes), 150):
        part = codes[i:i + 150]
        df = yf.download([c + suffix for c in part], period='14mo', auto_adjust=False,
                         group_by='ticker', progress=False, threads=True)
        for code in part:
            key = code + suffix
            if key not in df.columns.get_level_values(0):
                continue
            bars = bars_of(df[key])
            if not bars:
                continue
            stocks[code] = {'n': stocks[code].get('n', code), '_d': bars[0][0],
                            'c': [b[1] for b in bars], 'h': [b[2] for b in bars],
                            'l': [b[3] for b in bars], 'v': [b[4] for b in bars]}
            latest[bars[0][0]] = latest.get(bars[0][0], 0) + 1
            done += 1
        print(f'  {path}: {min(i + 150, len(codes))}/{len(codes)}，已重建 {done}', flush=True)
        time.sleep(2)
    if done < len(codes) * 0.9:
        raise SystemExit(f'{path}: 只抓到 {done}/{len(codes)}，不寫入')
    data['_price_date'] = max(latest, key=latest.get)
    atomic_write(path, data)
    print(f'{path}: 重建 {done}/{len(codes)}，主要最新日 {data["_price_date"]}，日期分布 {sorted(latest.items())[-4:]}')


if __name__ == '__main__':
    rebuild('stocks_tse.json', '.TW')
    rebuild('stocks_otc.json', '.TWO')
