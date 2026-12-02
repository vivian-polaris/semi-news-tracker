#!/usr/bin/env python3
"""夜盤解析：抓期交所台指期（TX）最近一場夜盤（盤後交易時段）與前一交易日日盤，輸出 night_session.json。

期交所網頁的標示：夜盤（前一個交易日 15:00 → 當日 05:00）掛在「當日」這個交易日名下。
例：查詢日 2026/12/03 的盤後 = 12/02 15:00 → 12/03 05:00 的夜盤，對應的前一交易日日盤是 12/02。
欄位（期貨每日交易行情表）：開 高 低 收 漲跌 漲跌% 盤後量 一般量 合計量 結算價 未沖銷量 …
用法：python scripts/fetch_night_session.py
"""
import datetime, html, json, os, re, sys, time, urllib.parse, urllib.request

TW = datetime.timezone(datetime.timedelta(hours=8))
URL = 'https://www.taifex.com.tw/cht/3/futDailyMarketReport'
OUT = 'night_session.json'


def query(date, market_code, cid='TX'):
    """回傳近月台指期該場次的欄位 dict；查無資料回傳 None。market_code: 0=一般(日盤) 1=盤後(夜盤)"""
    body = urllib.parse.urlencode({
        'queryType': '2', 'marketCode': str(market_code), 'MarketCode': str(market_code),
        'commodity_id': cid, 'commodity_idt': cid, 'queryDate': date.strftime('%Y/%m/%d'),
    }).encode()
    for i in range(3):
        try:
            req = urllib.request.Request(URL, data=body, headers={'User-Agent': 'Mozilla/5.0'})
            text = urllib.request.urlopen(req, timeout=40).read().decode('utf-8', 'replace')
            break
        except Exception:
            time.sleep(3 * (i + 1))
    else:
        return None
    best = None
    for tr in re.findall(r'<tr[^>]*>(.*?)</tr>', text, re.S):
        toks = re.sub(r'\s+', ' ', html.unescape(re.sub('<[^>]+>', ' ', tr))).strip().split(' ')
        if len(toks) >= 14 and toks[0] == cid and re.fullmatch(r'\d{6}', toks[1]):
            best = toks  # 第一個符合的就是最近月；成交量欄位在獨立儲存格，故用整列文字切詞
            break
    if not best:
        return None

    def num(s):
        s = re.sub(r'[▲▼△▽＋\s,%]', '', s).replace('−', '-').replace('－', '-')
        try:
            return float(s)
        except ValueError:
            return None

    o, h, l, c = (num(x) for x in best[2:6])
    if None in (o, h, l, c):
        return None
    # 切詞後：8=盤後量 9=一般量 10=合計量 11=結算價 12=未沖銷量（夜盤單獨一列時 9 之後是「-」，沒有結算價）
    full = len(best) >= 17
    return {
        'month': best[1], 'open': o, 'high': h, 'low': l, 'close': c,
        'chg': num(best[6]), 'chgPct': num(best[7]),
        'volNight': num(best[8]),
        'volDay': num(best[9]) if full else None,
        'volTotal': num(best[10]) if full else None,
        'settle': num(best[11]) if full else None,
        'oi': num(best[12]) if full else None,
    }


def find_night(now):
    """找最近一場有資料的夜盤：由明後天往回找；回傳 (標示日, 夜盤 dict)"""
    d = now.date() + datetime.timedelta(days=3)
    for _ in range(12):
        if d.weekday() < 5:
            r = query(d, 1)
            time.sleep(1)
            # 當日日盤尚未開始時，網頁對 mc=0/1 回傳同一份（只有夜盤）；有數字就當作夜盤
            if r:
                return d, r
        d -= datetime.timedelta(days=1)
    return None, None


def find_prev_day(label):
    """夜盤標示日的前一個有日盤資料的交易日"""
    d = label - datetime.timedelta(days=1)
    for _ in range(10):
        if d.weekday() < 5:
            r = query(d, 0)
            time.sleep(1)
            if r and r.get('volDay'):
                return d, r
        d -= datetime.timedelta(days=1)
    return None, None


def foreign_net_oi():
    """外資台指期淨未平倉（口）與其資料日（開放資料常落後一個交易日）。取不到回傳 (None, None)"""
    try:
        u = 'https://openapi.taifex.com.tw/v1/MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate'
        rows = json.loads(urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=40).read().decode('utf-8-sig'))
        for r in rows:
            if r.get('ContractCode', '').strip() == '臺股期貨' and r.get('Item', '').startswith('外資'):
                d = r['Date']
                return int(float(str(r['OpenInterest(Net)']).replace(',', ''))), f'{d[:4]}-{d[4:6]}-{d[6:]}'
    except Exception:
        pass
    return None, None


def analyze(night, day, fnet, fdate=None):
    """規則式解析。回傳 (偏向 label, 要點 list, 對日盤情境 list)"""
    gap = night['close'] - day['close']
    gap_pct = gap / day['close'] * 100
    rng = night['high'] - night['low']
    pos = (night['close'] - night['low']) / rng if rng else 0.5
    amp_pct = rng / day['close'] * 100
    vol_ratio = night['volNight'] / day['volDay'] if night.get('volNight') and day.get('volDay') else None

    pts = []
    pts.append(f"夜盤收 {night['close']:.0f}，較前日日盤收盤 {day['close']:.0f} {'上漲' if gap >= 0 else '下跌'} "
               f"{abs(gap):.0f} 點（{gap_pct:+.2f}%）；夜盤自身漲跌 {night['chg']:+.0f}（{night['chgPct']:+.2f}%，相對前日結算價）")
    pts.append(f"夜盤區間 {night['low']:.0f}–{night['high']:.0f}（振幅 {amp_pct:.2f}%），收在區間的 {pos * 100:.0f}% 位置"
               + ('，尾盤偏強' if pos >= 0.7 else '，尾盤偏弱' if pos <= 0.3 else '，收在中段'))
    if night['low'] < day['low']:
        pts.append(f"夜盤最低 {night['low']:.0f} 跌破前日日盤低點 {day['low']:.0f}"
                   + ('，之後收復' if night['close'] > day['low'] else '，收盤仍在其下，日盤開低後留意下檔支撐'))
    if night['high'] > day['high']:
        pts.append(f"夜盤最高 {night['high']:.0f} 突破前日日盤高點 {day['high']:.0f}"
                   + ('，收盤守住' if night['close'] > day['high'] else '，但收盤回落至其下，追價力道不足'))
    if vol_ratio is not None:
        pts.append(f"夜盤成交量 {night['volNight']:,.0f} 口，為前日日盤量的 {vol_ratio * 100:.0f}%"
                   + ('（量大，訊號較可信）' if vol_ratio >= 0.6 else '（量小，參考性較低）' if vol_ratio < 0.3 else ''))
    if fnet is not None:
        pts.append(f"外資台指期淨未平倉 {fnet:+,} 口（{'偏多' if fnet > 0 else '偏空'}；資料日 {fdate}）")

    if gap_pct >= 1.0:
        label, scen = '明顯偏多', ['預期日盤開高約 %d 點，開盤跳空缺口留意是否回補' % round(gap),
                              '若開高後量縮、無法站穩夜盤高點，容易變成開高走低', '強勢股可能直接跳空突破，已持有者不宜追高、可上移停利']
    elif gap_pct >= 0.3:
        label, scen = '溫和偏多', ['預期日盤小幅開高約 %d 點' % round(gap), '開盤後以夜盤高低點作為多空參考', '個股以量價結構佳者優先觀察']
    elif gap_pct > -0.3:
        label, scen = '中性', ['預期日盤平盤附近開出', '方向待日盤量能與外資買賣超確認', '夜盤無明確訊號時，以前日日盤高低點為參考區間']
    elif gap_pct > -1.0:
        label, scen = '溫和偏空', ['預期日盤小幅開低約 %d 點' % round(abs(gap)), '留意前日日盤低點是否失守', '突破型候選股建議等量能確認再看']
    else:
        label, scen = '明顯偏空', ['預期日盤開低約 %d 點，開盤賣壓可能集中' % round(abs(gap)),
                              '若開低後快速收復，反而是強勢訊號；若持續破低則風險擴大', '短線追突破風險較高，已持有者留意停損']
    if pos <= 0.3 and gap_pct > 0:
        scen.append('夜盤雖漲但尾盤回落，開盤後要提防漲多拉回')
    if pos >= 0.7 and gap_pct < 0:
        scen.append('夜盤雖跌但尾盤翻強，開盤後有機會跌幅收斂')
    return label, gap, gap_pct, pts, scen


def main():
    now = datetime.datetime.now(TW)
    label_day, night = find_night(now)
    if not night:
        print('[WARN] 取不到夜盤資料，保留舊檔')
        return 1
    prev_day, day = find_prev_day(label_day)
    if not day:
        print('[WARN] 取不到前一交易日日盤，保留舊檔')
        return 1
    fnet, fdate = foreign_net_oi()
    label, gap, gap_pct, pts, scen = analyze(night, day, fnet, fdate)
    # 日盤是否已開出：標示日當天 08:45 之後，這場夜盤的影響已有實際結果可對照
    day_actual = None
    if now.date() >= label_day and now.time() >= datetime.time(8, 50):
        r = query(label_day, 0)
        if r and r.get('volDay'):
            day_actual = {'open': r['open'], 'high': r['high'], 'low': r['low'], 'close': r['close'],
                          'openGap': r['open'] - day['close'], 'volDay': r['volDay'],
                          'final': now.time() >= datetime.time(13, 50)}
    out = {
        'generatedAt': now.isoformat(timespec='seconds'),
        'nightStart': prev_day.strftime('%Y-%m-%d'),   # 夜盤開始的日曆日（前一交易日 15:00）
        'nightEnd': (prev_day + datetime.timedelta(days=1)).strftime('%Y-%m-%d'),  # 夜盤結束的日曆日（05:00；週五夜盤是週六）
        'tradingDay': label_day.strftime('%Y-%m-%d'),  # 期交所標示的交易日（這場夜盤影響的日盤）
        'inProgress': now < datetime.datetime.combine(prev_day + datetime.timedelta(days=1), datetime.time(5, 5), TW),
        'contract': 'TX ' + night['month'],
        'night': night,
        'prevDay': {'date': prev_day.strftime('%Y-%m-%d'), **day},
        'gap': round(gap, 1), 'gapPct': round(gap_pct, 2),
        'foreignNetOI': fnet, 'foreignNetOIDate': fdate,
        'bias': label, 'points': pts, 'scenarios': scen,
        'dayActual': day_actual,
        'disclaimer': '依規則推算的情境參考，非投資建議；夜盤量能較日盤小，訊號可能被日盤推翻。',
    }
    tmp = OUT + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    print(f'night_session.json：夜盤 {out["nightStart"]}→{out["nightEnd"]} 收 {night["close"]:.0f}，'
          f'較日盤收 {gap:+.0f}（{gap_pct:+.2f}%），{label}；外資淨OI={fnet}；日盤實際={"有" if day_actual else "無"}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
