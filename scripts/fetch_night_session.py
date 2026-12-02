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
    """規則式解析：每一條都「數字＋白話意思」，價位直接寫出來。回傳 (偏向, gap, gap_pct, points, scenarios, terms)"""
    f0 = lambda x: f'{x:,.0f}'
    nc, nh, nl = night['close'], night['high'], night['low']
    dc, dh, dl = day['close'], day['high'], day['low']
    gap = nc - dc
    gap_pct = gap / dc * 100
    rng = nh - nl
    pos = (nc - nl) / rng if rng else 0.5
    amp_pct = rng / dc * 100
    vn, vd = night.get('volNight'), day.get('volDay')
    vol_ratio = vn / vd if vn and vd else None
    up = gap >= 0

    pts = []
    # 1 夜盤收盤 vs 昨天日盤收盤 → 開盤跳空
    pts.append(f"夜盤收在 {f0(nc)}，比昨天日盤收盤 {f0(dc)} {'高' if up else '低'} {f0(abs(gap))} 點（{gap_pct:+.2f}%）。"
               f"白話：夜盤是昨天收盤後的延續交易，這個差距通常就是今天日盤開盤會「跳空」的幅度，預期約在 {f0(nc)} 附近開出。")
    # 2 尾盤位置
    pos_txt = ('越接近 100% 代表尾盤買盤越強，目前偏強。' if pos >= 0.7 else
               '越接近 0% 代表尾盤賣壓越重，目前偏弱。' if pos <= 0.3 else '落在中段，多空拉鋸、沒有明顯偏向。')
    pts.append(f"夜盤最高 {f0(nh)}、最低 {f0(nl)}（來回 {f0(rng)} 點，振幅 {amp_pct:.2f}%），收盤落在這個區間的 {pos * 100:.0f}% 位置。"
               f"白話：{pos_txt}")
    # 3 破昨日日盤高低
    if nl < dl:
        pts.append(f"夜盤曾跌到 {f0(nl)}，低於昨天日盤最低點 {f0(dl)}；"
                   + (f"但收盤拉回 {f0(nc)}、站回去了。白話：先殺破低點、再被買回，代表低檔有人承接，是跌不下去的訊號。" if nc > dl
                      else f"收盤 {f0(nc)} 仍在它下方。白話：跌破後沒能收復，下檔支撐失守，日盤開低後要小心續跌。"))
    if nh > dh:
        pts.append(f"夜盤曾漲到 {f0(nh)}，高於昨天日盤最高點 {f0(dh)}；"
                   + (f"收盤 {f0(nc)} 守在上面。白話：突破後守住，多方氣勢強。" if nc > dh
                      else f"但收盤回落到 {f0(nc)}。白話：衝上去又被壓回，追價力道不足，開高後小心拉回。"))
    # 4 量能
    if vol_ratio is not None:
        v_txt = ('夜盤參與者比平常多，這次的漲跌方向比較可信。' if vol_ratio >= 0.6 else
                 '夜盤本來就比日盤冷清，量太小時可能只是少數人的動作，參考性較低。' if vol_ratio < 0.3 else
                 '量能普通，夜盤方向可以參考，但不要當成定論。')
        pts.append(f"夜盤成交 {f0(vn)} 口，約為昨天日盤（{f0(vd)} 口）的 {vol_ratio * 100:.0f}%。白話：{v_txt}")
    # 5 外資期貨淨未平倉
    if fnet is not None:
        side = '多' if fnet > 0 else '空'
        size = '很大' if abs(fnet) >= 50000 else '中等' if abs(fnet) >= 20000 else '不大'
        pts.append(f"外資台指期貨淨{side}單 {f0(abs(fnet))} 口（資料日 {fdate}）。"
                   f"白話：外資手上的期貨部位整體押大盤{'上漲' if fnet > 0 else '下跌'}，規模{size}；"
                   + ('反彈時上方容易有外資空單壓力，漲勢不一定好走。' if fnet < 0 and abs(fnet) >= 20000 else
                      '下跌時有外資多單撐盤，但仍要看日盤實際表現。' if fnet > 0 and abs(fnet) >= 20000 else '影響有限。'))

    # 情境：價位全部直接寫出來
    scen = []
    if gap_pct >= 1.0:
        label = '明顯偏多'
        scen.append(f"預期開高約 {f0(gap)} 點，在 {f0(nc)} 附近開出，留意「跳空缺口」{f0(dc)}–{f0(nc)} 會不會被回補")
    elif gap_pct >= 0.3:
        label = '溫和偏多'
        scen.append(f"預期小幅開高約 {f0(gap)} 點，在 {f0(nc)} 附近開出")
    elif gap_pct > -0.3:
        label = '中性'
        scen.append(f"預期在平盤附近（約 {f0(dc)}）開出，方向要等日盤量能與外資買賣超確認")
    elif gap_pct > -1.0:
        label = '溫和偏空'
        scen.append(f"預期小幅開低約 {f0(abs(gap))} 點，在 {f0(nc)} 附近開出")
    else:
        label = '明顯偏空'
        scen.append(f"預期開低約 {f0(abs(gap))} 點，在 {f0(nc)} 附近開出，開盤賣壓可能集中")
    scen.append(f"開盤後看夜盤高低點：站穩 {f0(nh)} 以上＝偏強、有機會續攻；跌破 {f0(nl)}＝偏弱、可能續跌；"
                f"在 {f0(nl)}–{f0(nh)} 之間＝區間震盪")
    if abs(gap) >= 1:
        scen.append((f"開高後若跌回昨天收盤 {f0(dc)} 以下，就是「開高走低」、缺口被補，偏空訊號"
                     if up else f"開低後若漲回昨天收盤 {f0(dc)} 以上，就是「開低走高」、缺口被補，偏多訊號"))
    scen.append(f"更外圍的參考：昨天日盤最高 {f0(dh)} 是上檔壓力、最低 {f0(dl)} 是下檔支撐")
    if pos <= 0.3 and up:
        scen.append('夜盤雖然收漲，但尾盤明顯回落，開高後要提防漲多拉回')
    if pos >= 0.7 and not up:
        scen.append('夜盤雖然收跌，但尾盤翻強，開低後跌幅有機會縮小')

    terms = ('名詞：夜盤＝期貨 15:00 至隔天 05:00 的交易時段；跳空＝開盤價與昨天收盤價之間的缺口；'
             '淨空單／淨多單＝外資期貨多空部位相抵後剩下的口數（台指期每跳 1 點，1 口賺賠 200 元）；'
             '口＝期貨的成交單位。')
    return label, gap, gap_pct, pts, scen, terms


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
    label, gap, gap_pct, pts, scen, terms = analyze(night, day, fnet, fdate)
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
        'bias': label, 'points': pts, 'scenarios': scen, 'terms': terms,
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
