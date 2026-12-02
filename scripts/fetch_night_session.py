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


def yahoo(sym, rng='5d'):
    """Yahoo 日線；回傳 {'bars': [(epoch, close)], 'partial': bool}，失敗回傳 None"""
    try:
        u = f'https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(sym)}?interval=1d&range={rng}'
        j = json.loads(urllib.request.urlopen(urllib.request.Request(u, headers={'User-Agent': 'Mozilla/5.0'}), timeout=30).read())
        r = j['chart']['result'][0]
        bars = [(t, c) for t, c in zip(r['timestamp'], r['indicators']['quote'][0]['close']) if c]
        reg = r['meta'].get('currentTradingPeriod', {}).get('regular', {})
        now = time.time()
        return {'bars': bars, 'partial': bool(reg and reg.get('start', 0) <= now < reg.get('end', 0))}
    except Exception:
        return None


def us_overnight(tsmc_close):
    """美股夜間表現 + 美元/台幣。回傳 (rows, summary, us_date)；全部失敗回傳 (None, None, None)"""
    spec = [('^SOX', '費城半導體'), ('^IXIC', '那斯達克'), ('^GSPC', 'S&P 500'), ('TSM', '台積電 ADR'), ('NVDA', '輝達'), ('^VIX', 'VIX 恐慌指數')]
    rows, chg = [], {}
    us_date, partial = None, False
    for sym, name in spec:
        y = yahoo(sym)
        time.sleep(0.5)
        if not y or len(y['bars']) < 2:
            continue
        (t0, c0), (t1, c1) = y['bars'][-2], y['bars'][-1]
        pct = (c1 / c0 - 1) * 100
        chg[sym] = pct
        d = datetime.datetime.fromtimestamp(t1, datetime.timezone(datetime.timedelta(hours=-5))).strftime('%Y-%m-%d')
        us_date = max(us_date or d, d)
        partial = partial or y['partial']
        if sym == '^SOX':
            why = '半導體風向，台股電子最直接'
        elif sym == '^IXIC':
            why = '科技股氣氛'
        elif sym == '^GSPC':
            why = '美股大盤方向'
        elif sym == 'TSM':
            ref = tsmc_close * (1 + pct / 100) if tsmc_close else None
            why = f'2330 參考價約 {ref:,.0f}（昨收 {tsmc_close:,.0f}）' if ref else '台積電開盤的領先指標'
        elif sym == 'NVDA':
            why = 'AI 供應鏈領頭羊'
        else:
            lv = '平靜' if c1 < 20 else '警戒' if c1 < 25 else '恐慌'
            why = f'{lv}（<20 平靜、20–25 警戒、>25 恐慌）'
        rows.append({'k': name, 'fact': f'{c1:,.2f}', 'pct': round(pct, 2), 'why': why, 'inverse': sym == '^VIX'})
    # 美元/台幣
    fx = yahoo('TWD=X', '1y')
    if fx and len(fx['bars']) > 30:
        vals = [c for _, c in fx['bars']]
        last, prev = vals[-1], vals[-2]
        mn, mx = min(vals), max(vals)
        pos = (last - mn) / (mx - mn) * 100 if mx > mn else 50
        pct = (last / prev - 1) * 100
        if pos >= 70:
            why = '偏高＝台幣弱：外資易匯出，出口股受惠'
        elif pos <= 30:
            why = '偏低＝台幣強：外資匯入利大盤，出口股匯損'
        else:
            why = '位於區間中段，影響中性'
        rows.append({'k': '美元/台幣', 'fact': f'{last:.3f}', 'pct': round(pct, 2), 'why': why,
                     'fxRange': [round(mn, 2), round(mx, 2)], 'fxPos': round(pos), 'fxNote': '升＝台幣貶、跌＝台幣升'})
    if not chg:
        return None, None, None
    keys = [k for k in ('^SOX', '^IXIC', 'TSM') if k in chg]
    avg = sum(chg[k] for k in keys) / len(keys)
    bias = '偏多' if avg > 0.5 else '偏空' if avg < -0.5 else '中性'
    return rows, {'bias': bias, 'avg': round(avg, 2), 'partial': partial}, us_date


def analyze(night, day, fnet, fdate=None, us_sum=None):
    """規則式解析，輸出表格列：每列 {k 項目, fact 事實, why 解釋(短), tone}。回傳 (偏向, gap, gap_pct, rows, levels, summary)"""
    f0 = lambda x: f'{x:,.0f}'
    nc, nh, nl = night['close'], night['high'], night['low']
    dc, dh, dl = day['close'], day['high'], day['low']
    gap = nc - dc
    gap_pct = gap / dc * 100
    rng = nh - nl
    pos = (nc - nl) / rng if rng else 0.5
    vn, vd = night.get('volNight'), day.get('volDay')
    ratio = vn / vd if vn and vd else None
    up = gap >= 0
    tone = lambda v: 'up' if v > 0 else 'down' if v < 0 else 'flat'

    if gap_pct >= 1.0:
        label = '明顯偏多'
    elif gap_pct >= 0.3:
        label = '溫和偏多'
    elif gap_pct > -0.3:
        label = '中性'
    elif gap_pct > -1.0:
        label = '溫和偏空'
    else:
        label = '明顯偏空'

    rows = [{'k': '夜盤收盤', 'fact': f"{f0(nc)}（{gap:+,.0f} 點／{gap_pct:+.2f}%，對昨日日盤收 {f0(dc)}）",
             'why': (f'日盤預期{"開高" if up else "開低"}約 {f0(abs(gap))} 點' if abs(gap_pct) >= 0.1 else '日盤預期平開'), 'tone': tone(gap)},
            {'k': '夜盤高／低', 'fact': f"{f0(nh)} ／ {f0(nl)}（振幅 {rng / dc * 100:.2f}%）", 'why': '開盤後的多空分界', 'tone': 'flat'},
            {'k': '收盤位置', 'fact': f'落在夜盤區間 {pos * 100:.0f}%',
             'why': '尾盤偏強（>70% 強）' if pos >= 0.7 else '尾盤偏弱（<30% 弱）' if pos <= 0.3 else '中段，多空拉鋸',
             'tone': 'up' if pos >= 0.7 else 'down' if pos <= 0.3 else 'flat'}]
    if nl < dl:
        rows.append({'k': '對昨日低點', 'fact': f'夜盤低 {f0(nl)} 跌破昨日日盤低 {f0(dl)}' + ('，收盤收復' if nc > dl else '，收盤仍在下'),
                     'why': '破低被買回，低檔有承接' if nc > dl else '支撐失守，小心續跌', 'tone': 'up' if nc > dl else 'down'})
    elif nh > dh:
        rows.append({'k': '對昨日高點', 'fact': f'夜盤高 {f0(nh)} 突破昨日日盤高 {f0(dh)}' + ('，收盤守住' if nc > dh else '，收盤回落'),
                     'why': '突破守住，多方強' if nc > dh else '衝高被壓回，追價弱', 'tone': 'up' if nc > dh else 'down'})
    else:
        rows.append({'k': '對昨日高低', 'fact': f'未突破昨日日盤高 {f0(dh)}／低 {f0(dl)}', 'why': '區間內整理', 'tone': 'flat'})
    if ratio is not None:
        rows.append({'k': '夜盤成交量', 'fact': f'{f0(vn)} 口（昨日日盤 {f0(vd)} 口的 {ratio * 100:.0f}%）',
                     'why': '量大，訊號較可信' if ratio >= 0.6 else '量小，僅供參考' if ratio < 0.3 else '量普通，僅供參考', 'tone': 'flat'})
    if fnet is not None:
        size = '很大' if abs(fnet) >= 50000 else '中等' if abs(fnet) >= 20000 else '不大'
        extra = '；反彈有壓' if fnet < 0 and abs(fnet) >= 20000 else '；下跌有撐' if fnet > 0 and abs(fnet) >= 20000 else ''
        rows.append({'k': '外資期貨淨部位', 'fact': f"淨{'多' if fnet > 0 else '空'} {f0(abs(fnet))} 口（資料日 {fdate}）",
                     'why': f"外資偏{'多' if fnet > 0 else '空'}，規模{size}{extra}", 'tone': tone(fnet)})

    # 價位表：由高到低，直接寫出今天要看的價位
    lv = [(nh, '夜盤高', '站穩＝偏強續攻'), (dh, '昨日日盤高', '上檔壓力'), (nc, '夜盤收', '預期開盤區'),
          (dc, '昨日日盤收', '開高後跌回＝缺口補、偏空' if up else '開低後漲回＝缺口補、偏多'),
          (dl, '昨日日盤低', '下檔支撐'), (nl, '夜盤低', '跌破＝偏弱續跌')]
    levels = [{'k': name, 'fact': f0(price), 'why': note, 'price': price}
              for price, name, note in sorted(lv, key=lambda x: -x[0])]

    summary = f'夜盤{label}（{gap:+,.0f} 點）'
    if us_sum:
        ub = us_sum['bias']
        summary += f'；美股夜間{ub}（費半／那指／ADR 平均 {us_sum["avg"]:+.2f}%）'
        if up and ub == '偏空' and gap_pct >= 0.1:
            summary += ' → 夜盤與美股方向相反，開高後留意電子股拉回'
        elif (not up) and ub == '偏多' and gap_pct <= -0.1:
            summary += ' → 夜盤與美股方向相反，開低後有機會收斂'
        elif (up and ub == '偏多') or ((not up) and ub == '偏空'):
            summary += ' → 方向一致，訊號較強'
    return label, gap, gap_pct, rows, levels, summary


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
    tsmc = None
    try:
        with open('stocks_tse.json', encoding='utf-8') as f:
            tsmc = json.load(f)['stocks']['2330']['c'][0]
    except Exception:
        pass
    us_rows, us_sum, us_date = us_overnight(tsmc)
    label, gap, gap_pct, rows, levels, summary = analyze(night, day, fnet, fdate, us_sum)
    day_actual = None
    if now.date() >= label_day and now.time() >= datetime.time(8, 50):
        r = query(label_day, 0)
        if r and r.get('volDay'):
            day_actual = {'open': r['open'], 'high': r['high'], 'low': r['low'], 'close': r['close'],
                          'openGap': r['open'] - day['close'], 'volDay': r['volDay'],
                          'final': now.time() >= datetime.time(13, 50)}
    out = {
        'generatedAt': now.isoformat(timespec='seconds'),
        'nightStart': prev_day.strftime('%Y-%m-%d'),
        'nightEnd': (prev_day + datetime.timedelta(days=1)).strftime('%Y-%m-%d'),
        'tradingDay': label_day.strftime('%Y-%m-%d'),
        'inProgress': now < datetime.datetime.combine(prev_day + datetime.timedelta(days=1), datetime.time(5, 5), TW),
        'contract': 'TX ' + night['month'],
        'night': night,
        'prevDay': {'date': prev_day.strftime('%Y-%m-%d'), **day},
        'gap': round(gap, 1), 'gapPct': round(gap_pct, 2),
        'foreignNetOI': fnet, 'foreignNetOIDate': fdate,
        'bias': label, 'summary': summary,
        'rows': rows, 'levels': levels,
        'us': us_rows, 'usSummary': us_sum, 'usDate': us_date,
        'dayActual': day_actual,
        'terms': '夜盤＝期貨 15:00–隔日 05:00；跳空＝開盤與昨收的缺口；淨空單＝外資期貨多空相抵後的空方口數；口＝期貨成交單位',
        'disclaimer': '規則式情境參考，非投資建議；夜盤量較日盤小，可能被日盤推翻。',
    }
    tmp = OUT + '.tmp'
    with open(tmp, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False, indent=1)
    os.replace(tmp, OUT)
    print(f'night_session.json：夜盤 {out["nightStart"]}→{out["nightEnd"]} 收 {night["close"]:.0f}，'
          f'較日盤收 {gap:+.0f}（{gap_pct:+.2f}%），{label}；美股列數={len(us_rows or [])}；日盤實際={"有" if day_actual else "無"}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
