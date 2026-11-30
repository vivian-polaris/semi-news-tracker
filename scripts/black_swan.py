#!/usr/bin/env python3
"""黑天鵝警告引擎（網站資料 black_swan.json 由 update 產生）。

對台股/美股權值股收集新聞標題訊號，累積 12 個月，依規則升級警告。
用法：
  python scripts/black_swan.py fetch --cache DIR --from 2025-01 --to 2026-11
  python scripts/black_swan.py backtest --cache DIR
  python scripts/black_swan.py update [--seed DIR] [--force]
update：抓近 14 天標題併入 12 個月帳本，另產生關稅行事曆/突發消息與市場溫度。
若設定環境變數 TELEGRAM_BOT_TOKEN、TELEGRAM_CHAT_ID，新的紅燈會推播。
"""
import argparse, datetime as dt, json, os, re, sys, time
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from pathlib import Path
from urllib.parse import urlencode

import requests

# (代號, 顯示名, 市場, 標題比對, 執行長/董事長比對)。台股名單 2026-12-01 依證交所股本×11/30 收盤價校正（董事長姓名取自 t187ap03_L）；需定期校正
TW = [
    ('2330', '台積電', '台積電|TSMC', '魏哲家'), ('2317', '鴻海', '鴻海|Foxconn', '劉揚偉'),
    ('2454', '聯發科', '聯發科', '蔡明介|蔡力行'), ('2308', '台達電', '台達電', '鄭平'),
    ('2881', '富邦金', '富邦金', '蔡明興|蔡明忠'), ('2382', '廣達', '廣達', '林百里'),
    ('2891', '中信金', '中信金', '顏文隆'), ('2882', '國泰金', '國泰金', '蔡宏圖'),
    ('3711', '日月光', '日月光', '張虔生'), ('2412', '中華電', '中華電', '簡志誠'),
    ('1303', '南亞塑膠', r'南亞塑膠|(?<!東)南亞(?=董事長|公司|[（(]1303)', '吳嘉昭'), ('2408', '南亞科', '南亞科', '鄒明仁'),
    ('2303', '聯電', '聯電', '洪嘉聰'), ('6669', '緯穎', '緯穎', '洪麗甯'),
    ('3037', '欣興', '欣興', '簡山傑'), ('2885', '元大金', '元大金', '翁健'),
    ('2887', '台新新光金', '台新新光|台新金', '吳東亮'), ('2345', '智邦', '智邦', '黃國修|李訓德'),
    ('2383', '台光電', '台光電', '董定宇'), ('3017', '奇鋐', '奇鋐', '沈慶行'),
]
US = [
    ('AAPL', 'Apple', r'\bApple\b', 'Tim Cook|Ternus'), ('MSFT', 'Microsoft', 'Microsoft', 'Nadella'),
    ('NVDA', 'Nvidia', 'Nvidia|輝達', 'Jensen Huang|黃仁勳'), ('AMZN', 'Amazon', r'\bAmazon\b', 'Jassy'),
    ('GOOGL', 'Google', 'Google|Alphabet', 'Pichai'), ('AVGO', 'Broadcom', 'Broadcom', 'Hock Tan'),
    ('META', 'Meta', r'\bMeta\b', 'Zuckerberg'), ('TSLA', 'Tesla', 'Tesla', r'\bMusk\b'),
    ('LLY', 'Eli Lilly', r'\bLilly\b', 'Ricks'), ('BRK', 'Berkshire', 'Berkshire Hathaway', 'Buffett|Greg Abel'),
    ('JPM', 'JPMorgan', 'JPMorgan|JP Morgan', 'Dimon'), ('V', 'Visa Inc', r'\bVisa Inc\b|\bVisa\'s\b', 'McInerney'),
    ('MU', 'Micron', 'Micron', 'Mehrotra'), ('AMD', 'AMD', r'\bAMD\b', 'Lisa Su'),
    ('JNJ', 'Johnson & Johnson', r'Johnson & Johnson|\bJ&J\b', 'Duato'), ('XOM', 'Exxon', 'Exxon', 'Darren Woods'),
    ('WMT', 'Walmart', 'Walmart', 'McMillon|Furner'), ('MA', 'Mastercard', 'Mastercard', 'Miebach'),
    ('ABBV', 'AbbVie', 'AbbVie', 'Michael'), ('COST', 'Costco', 'Costco', 'Vachris'),
]
COMPANIES = [(c, n, 'TW', m, boss) for c, n, m, boss in TW] + [(c, n, 'US', m, boss) for c, n, m, boss in US]

# 律師事務所招攬、股價評論等雜訊
NOISE = re.compile(r'class action|law firm|investor alert|shareholder rights|reminds investors|deadline|Rosen|Pomerantz|'
                   r'short interest|price target|股價目標|目標價|調查顯示|調查發現|大調查|民調|問卷|討論牆|經濟調查|信心調查|國民.{0,6}調查|apple (cider|orchard|valley|county|pie)|investors with|investors who|encourages (stock|share)holders|LLC (initiates|investigates)', re.I)
SIGNALS = {
    'short': re.compile(r'short[- ]seller|\bshorts\b.{0,40}\bover\b|short report|做空報告|做空機構|放空報告', re.I),
    'gov': re.compile(r'investigat|\bprobes?\b|subpoena|indict|\braid(ed|s)?\b|blacklist|entity list|antitrust|espionage|'
                      r'調查|搜索|約談|起訴|傳票|禁售|實體清單|反壟斷|反托拉斯|間諜', re.I),
    'congress': re.compile(r'lawmakers|senators?\b|House (committee|panel)|congressional|國會|眾議員|參議員|立委質詢', re.I),
}
# 與公司經營無關的地方治安事件（只套用在 gov 類）；有聯邦機關或總部/辦公室搜索字樣者不排除
LOCAL = re.compile(r'parking lot|shot dead|shooting|stabb|homicide|murder|death investigation|medical emergency|suspicious package|'
                   r'bomb (squad|threat)|shoplift|theft|robbery|stolen|arson|police (investigation|investigate|are investigating|probe)|'
                   r'(fatal|deadly) .{0,30}crash', re.I)
NOT_LOCAL = re.compile(r'\b(SEC|DOJ|FTC|FAA|NHTSA|NTSB|FBI|federal|raid\w*|headquarters|offices?)\b', re.I)


def boss_is_subject(title, boss_rx):
    """負責人本身是出事的主角才算；發言者、告人者、評論別人醜聞、被外界要求下台都不算。"""
    b = rf'(?:{boss_rx})'
    if re.search(rf'(?:demand\w*|calls? for|calling for|want\w*|urg\w*)\s+(?:\w+\s+){{0,2}}{b}', title, re.I):
        return False
    gap = r'(?:(?![告訴爆批轟喊談])[^\s，,。！!？?；;：:｜|「」、…]){0,6}'
    patterns = (
        # 負責人 + 自己的動作/遭遇
        rf'{b}(?:,[^,]{{0,40}},)?\s+(?:(?:has|is|was|to|will|reportedly|abruptly|just|officially)\s+){{0,2}}'
        rf'(?:resign(?:s|ed|ing)?\b|steps? down|stepping down|quits?\b|ousted|arrested|indicted|charged\b|under (?:\w+ )?investigation|'
        rf'faces? (?:\w+ ){{0,3}}(?:probe|investigation|charges|indictment|subpoena)|admits? (?:\w+ ){{0,2}}affair)',
        # 負責人的醜聞/下台
        rf"{b}(?:['’]s|-\w+)?\s+(?:(?:alleged|reported|china|spy|sex|secret)\s+){{0,3}}"
        rf'(?:affairs?\b|scandal|resignation|ouster|arrest|indictment|misconduct)',
        # 針對負責人的調查/起訴
        rf'(?:investigation into|probe into|charges against|indictment of|arrest of|ouster of|(?:is|are) investigating|subpoenas?)\s+'
        rf"(?:(?:\w+\s+)?CEO\s+)?(?:[A-Z]\w+\s+)?{b}(?!['’]s)",  # 「probe into Musk's 產品」查的是產品
        rf'{b}{gap}(?:請辭|辭任|下台|解任|外遇|婚外情|醜聞|羈押|交保|(?:遭|被|涉){gap}(?:約談|起訴|搜索|調查))',
        rf'(?:約談|(?<!不)起訴|搜索|羈押|拘提|解任|撤換){gap}{b}',
    )
    return any(re.search(p, title, re.I) for p in patterns)


FORMAL = re.compile(r'subpoena|indict|\braid(ed|s)?\b|criminal|傳票|起訴|搜索|約談|羈押', re.I)
QUERY = {
    'US': '"{n}" (investigation OR probe OR "short seller" OR lawmakers OR resign OR scandal OR subpoena)',
    'TW': '"{n}" (調查 OR 檢調 OR 起訴 OR 做空 OR 國會 OR 辭任 OR 醜聞 OR 約談)',
}


def months(a, b):
    d = dt.date.fromisoformat(a + '-01')
    end = dt.date.fromisoformat(b + '-01')
    while d <= end:
        nxt = (d.replace(day=28) + dt.timedelta(days=4)).replace(day=1)
        yield d, nxt
        d = nxt


def news(session, query, market):
    loc = ({'hl': 'zh-TW', 'gl': 'TW', 'ceid': 'TW:zh-Hant'} if market == 'TW'
           else {'hl': 'en-US', 'gl': 'US', 'ceid': 'US:en'})
    r = session.get('https://news.google.com/rss/search?' + urlencode({'q': query, **loc}), timeout=30)
    r.raise_for_status()
    out = []
    for it in ET.fromstring(r.content).findall('.//item'):
        title, src = it.findtext('title') or '', it.findtext('source') or ''
        if src and title.endswith(' - ' + src):
            title = title[:-len(src) - 3]
        out.append({'d': parsedate_to_datetime(it.findtext('pubDate')).date().isoformat(), 't': title, 's': src})
    return out


def fetch(cache, start, end):
    cache.mkdir(parents=True, exist_ok=True)
    session = requests.Session()
    session.headers['User-Agent'] = 'Mozilla/5.0'
    jobs = [(c, a, b) for c in COMPANIES for a, b in months(start, end)]
    failed = 0
    for i, ((code, name, market, _, _), a, b) in enumerate(jobs, 1):
        f = cache / f'{code}_{a:%Y-%m}.json'
        if f.exists():
            continue
        q = QUERY[market].format(n=name) + f' after:{a - dt.timedelta(days=1)} before:{b}'
        try:
            items = news(session, q, market)
            f.write_text(json.dumps(items, ensure_ascii=False), encoding='utf-8')
            failed = 0
        except Exception as e:
            failed += 1
            print(f'  {code} {a:%Y-%m}: {type(e).__name__}', flush=True)
            if failed >= 8:
                sys.exit('連續失敗，稍後重跑（已抓的會略過）')
            time.sleep(30 * failed)
        if i % 100 == 0:
            print(f'...{i}/{len(jobs)}', flush=True)
        time.sleep(1.2)
    print('fetch done', len(list(cache.glob('*.json'))), '/', len(jobs))


def classify(item, name_rx, boss_rx):
    """回傳這則標題命中的訊號類型。公司或負責人必須出現在標題。"""
    t = item['t']
    boss = re.search(boss_rx, t)
    if NOISE.search(t) or not (re.search(name_rx, t) or boss):
        return []
    if re.search(rf'(?:{name_rx})(?:[（(]\d+[）)])?(?:最新)?調查(?!局)', t):  # 公司自己發布的調查報告
        return []
    kinds = [k for k, rx in SIGNALS.items() if rx.search(t)]
    if LOCAL.search(t) and not NOT_LOCAL.search(t):
        kinds = [k for k in kinds if k != 'gov']
    if boss and boss_is_subject(t, boss_rx):
        kinds.append('exec')
    return kinds


def signals_for(items, name_rx, boss_rx, min_sources=2):
    """同一類型在 7 天內有 ≥min_sources 家媒體報導才算數。回傳 [(日期, 類型, 標題, 是否正式司法程序)]"""
    by_kind = {}
    for it in items:
        for k in classify(it, name_rx, boss_rx):
            by_kind.setdefault(k, []).append(it)
    out = []
    for k, lst in by_kind.items():
        lst.sort(key=lambda x: x['d'])
        for i, it in enumerate(lst):
            lo = (dt.date.fromisoformat(it['d']) - dt.timedelta(days=7)).isoformat()
            window = [x for x in lst[:i + 1] if x['d'] >= lo]
            if len({x['s'] for x in window}) >= min_sources:
                out.append((it['d'], k, it['t'], any(FORMAL.search(x['t']) for x in window)))
    return sorted(out)


def level_of(active, strict):
    """active: 12 個月內的訊號。0 無 / 1 黃 / 2 橙 / 3 紅"""
    kinds = {k for _, k, _, _ in active}
    if not kinds:
        return 0
    if strict:  # 負責人出事，且另有至少一類訊號
        red = 'exec' in kinds and len(kinds) >= 2
    else:       # 原方案：負責人出事，或進入正式司法程序
        red = 'exec' in kinds or any(f for _, k, _, f in active if k == 'gov')
    return 3 if red else 2 if len(kinds) >= 2 else 1


def red_pushes(sigs, strict, cooldown=90):
    """模擬手機推播：處於紅燈且出現負責人/正式司法訊號時推一次，之後冷卻 cooldown 天。"""
    pushes, last = [], None
    for d, k, title, formal in sigs:
        day = dt.date.fromisoformat(d)
        active = [s for s in sigs if 0 <= (day - dt.date.fromisoformat(s[0])).days <= 365]
        trigger = k == 'exec' or (not strict and k == 'gov' and formal)
        if trigger and level_of(active, strict) == 3 and (last is None or (day - last).days >= cooldown):
            pushes.append((d, title))
            last = day
    return pushes


def backtest(cache):
    all_sigs = {}
    for code, name, market, name_rx, boss_rx in COMPANIES:
        items = []
        for f in sorted(cache.glob(f'{code}_*.json')):
            items += json.loads(f.read_text(encoding='utf-8'))
        uniq = {(i['t'], i['s']): i for i in items}
        all_sigs[code] = signals_for(list(uniq.values()), name_rx, boss_rx)

    print('=== NVDA 升級時間點（原方案）===')
    sigs, seen_level, seen_kind = all_sigs['NVDA'], 0, set()
    for d, k, title, formal in sigs:
        day = dt.date.fromisoformat(d)
        active = [s for s in sigs if 0 <= (day - dt.date.fromisoformat(s[0])).days <= 365]
        lv = level_of(active, False)
        if k not in seen_kind or lv > seen_level:
            print(f'{d} 燈號{lv} +{k}: {title[:110]}')
            seen_kind.add(k)
            seen_level = max(seen_level, lv)

    for strict in (False, True):
        label = '嚴格版' if strict else '原方案'
        print(f'\n=== {label}：紅色推播 ===')
        total = []
        for code, name, *_ in COMPANIES:
            for d, title in red_pushes(all_sigs[code], strict):
                total.append((d, code, name, title))
        total.sort()
        n_months = len({f.stem.split('_')[1] for f in cache.glob('*.json')})
        print(f'共 {len(total)} 次，平均每月 {len(total) / max(n_months, 1):.1f} 次，涉及 {len({t[1] for t in total})} 家')
        for d, code, name, title in total:
            print(f'  {d} {code} {name}: {title[:90]}')

    print('\n=== 目前（近 12 個月）燈號分布 ===')
    today = dt.date.today()
    for strict in (False, True):
        count = [0, 0, 0, 0]
        for sigs in all_sigs.values():
            count[level_of([s for s in sigs if (today - dt.date.fromisoformat(s[0])).days <= 365], strict)] += 1
        print('嚴格版' if strict else '原方案', dict(zip(['無', '黃', '橙', '紅'], count)))


OUT = Path('black_swan.json')
STRICT = True  # 紅燈規則，依回測結果選定
TARIFF_RX = re.compile(r'關稅|貿易戰|出口管制|稀土|232條款|301條款|tariff|trade war|export controls?|rare earth', re.I)
TARIFF_ACT = re.compile(r'加徵|宣布|祭出|生效|威脅|豁免|暫緩|禁止|管制|impose|announce|threaten|exempt|pause|ban|restrict', re.I)
SECTORS = [(r'半導體|晶片|chip|semiconductor', '半導體'), (r'稀土|rare earth', '電機、車用零組件'),
           (r'鋼|鋁|steel|alumin', '鋼鐵、金屬'), (r'汽車|auto|car\b', '汽車零組件'),
           (r'伺服器|server|AI', 'AI 伺服器'), (r'藥|pharma|drug', '生技醫療'), (r'太陽能|矽|solar|polysilicon', '太陽能、矽晶圓')]


def load(path, default):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except (OSError, ValueError):
        return default


def merge_ledger(old, new, today):
    """帳本以 (日期, 類型) 去重，保留 365 天"""
    seen = {(x[0], x[1]): x for x in old}
    for x in new:
        seen.setdefault((x[0], x[1]), list(x))
    return sorted(x for x in seen.values()
                  if (today - dt.date.fromisoformat(x[0])).days <= 365)


def tariff_news(session):
    """近 3 天、有 2 家以上媒體的關稅/出口管制動作"""
    items = []
    for q, m in (('川普 關稅 OR 出口管制 when:3d', 'TW'), ('Trump tariff OR "export controls" when:3d', 'US')):
        items += news(session, q, m)
    items = [i for i in items if TARIFF_RX.search(i['t']) and TARIFF_ACT.search(i['t'])]
    items.sort(key=lambda i: i['d'], reverse=True)
    out = []
    for i in items:
        words = set(re.findall(r'[A-Za-z]{4,}|[\u4e00-\u9fff]{2}', i['t']))
        same = [j for j in items if len(words & set(re.findall(r'[A-Za-z]{4,}|[\u4e00-\u9fff]{2}', j['t']))) >= 3]
        if len({j['s'] for j in same}) < 2 or any(len(words & o['_w']) >= 3 for o in out):
            continue
        out.append({'d': i['d'], 't': i['t'], 's': i['s'], '_w': words,
                    'sectors': [n for rx, n in SECTORS if re.search(rx, i['t'], re.I)]})
        if len(out) >= 5:
            break
    return [{k: v for k, v in o.items() if k != '_w'} for o in out]


def market_temp(previous):
    """恐慌指數、匯率、外資買賣超；抓不到就沿用舊值"""
    temp = dict(previous or {})
    try:
        import yfinance as yf
        for key, sym in (('vix', '^VIX'), ('twd', 'TWD=X')):
            h = yf.Ticker(sym).history(period='1mo')['Close'].dropna()
            if len(h) >= 6:
                temp[key] = {'v': round(float(h.iloc[-1]), 2), 'chg5': round(float(h.iloc[-1] / h.iloc[-6] - 1) * 100, 2),
                             'date': h.index[-1].date().isoformat()}
    except Exception as e:
        print(f'  [WARN] market temp: {e}')
    twse = load('twse_daily.json', {})
    chips = twse.get('chips', {})
    if chips:
        temp['foreign'] = {'lots': round(sum((v.get('foreignNet') or 0) for v in chips.values()) / 1000),
                           'date': twse.get('date', '')}
    return temp


def telegram(session, lines):
    token, chat = os.environ.get('TELEGRAM_BOT_TOKEN'), os.environ.get('TELEGRAM_CHAT_ID')
    if not (token and chat and lines):
        return
    try:
        session.post(f'https://api.telegram.org/bot{token}/sendMessage', timeout=20,
                     data={'chat_id': chat, 'text': '黑天鵝紅色警告\n' + '\n'.join(lines)}).raise_for_status()
    except Exception as e:
        print(f'  [WARN] telegram: {type(e).__name__}')  # 不印網址，避免 token 外洩


def update(seed=None, force=False):
    today = dt.date.today()
    old = load(OUT, {})
    now = dt.datetime.now(dt.timezone.utc)
    if not force and old.get('checkedAt'):
        if (now - dt.datetime.fromisoformat(old['checkedAt'])).total_seconds() < 6 * 3600:
            print('black_swan: 6 小時內已更新，略過')
            return
    session = requests.Session()
    session.headers['User-Agent'] = 'Mozilla/5.0'
    ledger, pushes, ok = {}, [], 0
    for code, name, market, name_rx, boss_rx in COMPANIES:
        # 規則改版後，帳本裡不再符合的舊訊號一併清掉
        prev = [x for x in old.get('ledger', {}).get(code, [])
                if x[1] in classify({'t': x[2]}, name_rx, boss_rx)]
        if seed:
            items = [i for f in seed.glob(f'{code}_*.json') for i in load(f, [])]
            prev = merge_ledger(prev, signals_for(list({(i['t'], i['s']): i for i in items}.values()),
                                                  name_rx, boss_rx), today)
        new = []
        try:
            new = signals_for(news(session, QUERY[market].format(n=name) + ' when:14d', market), name_rx, boss_rx)
            ok += 1
        except Exception as e:
            print(f'  [WARN] {code}: {type(e).__name__}')
        known = {(x[0], x[1]) for x in prev}
        ledger[code] = merge_ledger(prev, new, today)
        fresh = [x for x in ledger[code] if (x[0], x[1]) not in known
                 and (today - dt.date.fromisoformat(x[0])).days <= 7
                 and (x[1] == 'exec' or (not STRICT and x[1] == 'gov' and x[3]))]
        if old and fresh and level_of(ledger[code], STRICT) == 3:
            pushes.append(f'{code} {name}：{fresh[-1][2]}')
        time.sleep(1.2)
    if not ok:
        sys.exit('black_swan: 新聞全部抓取失敗，保留舊檔')

    companies = []
    for code, name, market, *_ in COMPANIES:
        sigs = ledger[code]
        lv = level_of(sigs, STRICT)
        if lv:
            companies.append({'lastExec': next(([x[0], x[2]] for x in sigs[::-1] if x[1] == 'exec'), None),
                              'code': code, 'name': name, 'market': market, 'level': lv,
                              'kinds': sorted({x[1] for x in sigs}), 'last': sigs[-1][0],
                              'signals': [{'d': x[0], 'k': x[1], 't': x[2]} for x in sigs[::-1][:5]]})
    companies.sort(key=lambda c: c['last'], reverse=True)
    companies.sort(key=lambda c: -c['level'])
    try:
        tariffs = tariff_news(session)
    except Exception as e:
        print(f'  [WARN] tariff news: {type(e).__name__}')
        tariffs = old.get('tariffNews', [])
    OUT.write_text(json.dumps({
        'checkedAt': now.isoformat(timespec='seconds'), 'scanned': ok, 'total': len(COMPANIES),
        'companies': companies, 'tariffNews': tariffs,
        'calendar': load('black_swan_calendar.json', {}).get('events', []),
        'market': market_temp(old.get('market')), 'ledger': ledger,
    }, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    telegram(session, pushes)
    print(f'black_swan: {ok}/{len(COMPANIES)} 家，警示 {len(companies)} 家，紅 {sum(c["level"] == 3 for c in companies)}')


def main():
    sys.stdout.reconfigure(encoding='utf-8')
    ap = argparse.ArgumentParser()
    ap.add_argument('cmd', choices=['fetch', 'backtest', 'update'])
    ap.add_argument('--cache', type=Path)
    ap.add_argument('--seed', type=Path)
    ap.add_argument('--force', action='store_true')
    ap.add_argument('--from', dest='start', default='2025-01')
    ap.add_argument('--to', dest='end', default='2026-11')
    a = ap.parse_args()
    if a.cmd == 'update':
        update(a.seed, a.force)
        return
    if not a.cache:
        ap.error('--cache 必填')
    fetch(a.cache, a.start, a.end) if a.cmd == 'fetch' else backtest(a.cache)


if __name__ == '__main__':
    main()
