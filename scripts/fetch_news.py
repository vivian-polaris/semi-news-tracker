#!/usr/bin/env python3
"""
fetch_news.py — 抓鉅亨網（cnyes）新聞，只挑「最重要、可能影響股市」的 ≤5 則，輸出 news_daily.json

重要：新聞無法可靠預測股市。這裡只挑兩類：
  ① 有明確日期、市場會提前定價的總經事件（利率決策、非農/CPI、關稅…）
  ② 已經在驅動資金的政策／產業訊號（國安基金、MSCI、DRAM 缺貨、AI 伺服器…）
規則完全可檢查（關鍵字權重 + 跨篇重複度 + 時效），不呼叫 AI，不預測個股漲跌，只標示「相關」。
只存標題／時間／代號／連結，不存全文。

用法：python scripts/fetch_news.py [--out news_daily.json] [--top 5] [--hours 36]
"""
import argparse, datetime, json, re, time
from difflib import SequenceMatcher
from pathlib import Path

# GitHub Actions 機器是 UTC：日期與時間一律明確轉成台北時間，不能用機器本地時間
TW = datetime.timezone(datetime.timedelta(hours=8))


def tw(ts, fmt):
    return datetime.datetime.fromtimestamp(ts, TW).strftime(fmt)

import requests

API = 'https://news.cnyes.com/api/v3/news/category/{cat}?limit={n}'
CATS = [('wd_macro', 2), ('headline', 1), ('tw_stock_news', 1)]   # (分類, 分類加分)

# (類別, 權重, 關鍵字 regex, 為什麼重要)
RULES = [
    ('利率/央行', 5, r'聯準會|Fed\b|FOMC|降息|升息|利率決策|鮑爾|央行|理監事', '利率預期是估值的折現率，決策日前後市場通常提前反應'),
    ('經濟數據', 5, r'非農|CPI|PCE|PPI|失業率|通膨|GDP|景氣燈號|外銷訂單', '數據直接改寫降息預期，公布日波動大'),
    ('關稅/地緣', 4, r'關稅|貿易戰|制裁|出口管制|台海|戰爭|地緣|川普|301條款', '影響出口與供應鏈，台股高度依賴出口'),
    ('資金/政策', 4, r'國安基金|平準基金|融資|斷頭|MSCI|外資連|外資.{0,3}賣超|證交稅|保證金|穩定基金', '直接影響台股資金面與籌碼'),
    ('匯率/債/油', 3, r'新台幣|美元指數|日圓|美債|殖利率|油價|黃金', '匯率與利率影響外資進出與成本'),
    ('產業供需', 3, r'DRAM|NAND|PCB|AI伺服器|輝達|NVIDIA|台積電|財報|缺貨|漲價|CoWoS|HBM|ABF', '產業供需改變會連動相關個股獲利預期'),
]
RULES = [(n, w, re.compile(p, re.I), why) for n, w, p, why in RULES]


# 多空判斷（對台股大盤／相關族群）：只看標題字面，逐條可檢查。(方向, regex, 理由)
# 順序重要：先比對到的詞會從標題移除，避免「降息預期降溫」又被當成「降息」利多
STANCE = [
    (-1, r'降息.{0,4}(降溫|落空|延後|無望)', '降息預期降溫，資金成本偏高，壓抑估值'),
    (1, r'升息.{0,4}(降溫|暫停|結束|放緩)', '升息壓力減輕，有利估值'),
    (1, r'(關稅|制裁|管制).{0,6}(暫緩|豁免|取消|下調|鬆綁|延後)|(暫緩|豁免|取消|下調|延後).{0,4}(關稅|制裁|管制)|降關稅|貿易協議', '貿易限制放寬，出口股壓力減輕'),
    (-1, r'關稅|貿易戰|貿易保護', '貿易障礙墊高成本、壓抑出口，台股高度依賴出口'),
    (-1, r'制裁|出口管制|禁令|封鎖', '供應鏈與出貨受限'),
    (-1, r'戰爭|開戰|空襲|攻擊|襲船|遇襲|武力攔截|飛彈|無人機|軍演|威脅|(?<!利益)衝突', '地緣風險升高，資金傾向避險'),
    (-1, r'升息|通膨(升溫|回升|飆)|殖利率(飆|急升|創高)', '利率走高壓抑股票估值'),
    (1, r'降息|通膨(降溫|放緩)', '利率下行預期有利估值與資金面'),
    (-1, r'賣超|提款|撤出|斷頭|追繳', '籌碼面賣壓'),
    (1, r'買超|回補|國安基金|平準基金', '資金進場支撐股價'),
    (-1, r'重挫|大跌|暴跌|崩|大怒神|下殺|破底|探底|走低|警鐘', '股價急跌，市場信心轉弱'),
    (1, r'大漲|飆漲|噴出|創新高|反彈|築底|止跌|走高|走揚', '股價轉強或出現止穩訊號'),
    (-1, r'砍單|下修|衰退|虧損|裁員|供過於求|跌價|疲弱|泡沫', '需求或獲利預期轉差'),
    (1, r'需求.{0,3}(引爆|爆發|強勁|大增)|缺貨|吃緊|供應緊張|供不應求|漲價|上修|獲利創|營收創|大單', '需求強或供給緊，供應商獲利預期上修（下游成本會增加）'),
]
STANCE = [(d, re.compile(p, re.I), why) for d, p, why in STANCE]


def stance_of(title):
    """回傳 (標籤, 理由)。標籤：看多 / 看空 / 多空互見 / 中性"""
    rest, hits = title, {}
    for d, rx, why in STANCE:
        m = rx.search(rest)
        if m:
            hits.setdefault(d, []).append(f'「{m.group(0)}」{why}')
            rest = rx.sub(' ', rest)
    if not hits:
        return '中性', '標題沒有明確方向（多為事件預告或一般報導），等結果公布再判斷'
    if len(hits) == 2:
        return '多空互見', f'利多：{hits[1][0]}；利空：{hits[-1][0]}'
    d = next(iter(hits))
    return ('看多' if d > 0 else '看空'), '；'.join(hits[d][:2])


def fetch(cat, n=40):
    r = requests.get(API.format(cat=cat, n=n), headers={'User-Agent': 'Mozilla/5.0'}, timeout=25)
    r.raise_for_status()
    return r.json()['items']['data']


def codes_of(it):
    out = []
    for m in it.get('market') or []:
        c = str(m.get('code') or m.get('symbol') or '').split('-')[0]
        if re.fullmatch(r'\d{4,6}', c) and c not in out:
            out.append(c)
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--out', default='news_daily.json')
    ap.add_argument('--top', type=int, default=5)
    ap.add_argument('--hours', type=int, default=36)
    a = ap.parse_args()

    now = time.time()
    items = {}
    for cat, bonus in CATS:
        try:
            for it in fetch(cat):
                nid = it.get('newsId')
                if not nid or now - it.get('publishAt', 0) > a.hours * 3600:
                    continue
                cur = items.setdefault(nid, {'it': it, 'bonus': 0})
                cur['bonus'] = max(cur['bonus'], bonus)
        except Exception as e:
            print(f'  [WARN] {cat}: {e}')
    print(f'candidates: {len(items)}')
    if not items:
        print('[WARN] 鉅亨網全部取不到，保留舊的 news_daily.json')
        return

    scored = []
    for nid, o in items.items():
        it = o['it']
        title = it.get('title') or ''
        text = title + ' ' + ' '.join(it.get('keyword') or [])
        hit = [(n, w, why) for n, w, rx, why in RULES if rx.search(text)]
        if not hit:
            continue
        hit.sort(key=lambda x: -x[1])
        base = hit[0][1] + (len(hit) - 1)            # 最高權重 + 每多一類 +1
        scored.append({'nid': nid, 'it': it, 'title': title, 'hit': hit, 'base': base + o['bonus'],
                       'kw': set(it.get('keyword') or [])})

    # 跨篇重複度：同一主題被多篇報導（關鍵字交集 ≥2 或標題相似）代表市場關注
    for s in scored:
        dup = sum(1 for t in scored if t is not s and (len(s['kw'] & t['kw']) >= 2 or
                  SequenceMatcher(None, s['title'], t['title']).ratio() > 0.55))
        s['dup'] = dup
        age_h = (now - s['it']['publishAt']) / 3600
        s['score'] = s['base'] + min(dup, 3) + (1 if codes_of(s['it']) else 0) + (1 if age_h <= 12 else 0)

    scored.sort(key=lambda s: (-s['score'], -s['it']['publishAt']))
    # 「關稅/地緣」類另放一個清單（網頁顯示在「地緣政治事件」區塊），避免同一件事在兩個地方各出現一次
    GEO_MAX = 3
    picked, geo = [], []
    for s in scored:                                  # 去除重複主題，保留分數最高者
        if any(len(s['kw'] & p['kw']) >= 2 or SequenceMatcher(None, s['title'], p['title']).ratio() > 0.55 for p in picked + geo):
            continue
        is_geo = s['hit'][0][0] == '關稅/地緣'
        bucket, limit = (geo, GEO_MAX) if is_geo else (picked, a.top)
        if len(bucket) >= limit:
            continue
        bucket.append(s)
        if len(picked) >= a.top and len(geo) >= GEO_MAX:
            break

    def fmt(s):
        return {
            'id': s['nid'], 'title': s['title'],
            'time': tw(s['it']['publishAt'], '%m/%d %H:%M'),
            'tags': [h[0] for h in s['hit']][:3], 'why': s['hit'][0][2],
            'codes': codes_of(s['it'])[:4], 'score': s['score'],
            # 事件日期已知（可提前準備），但結果無法預測
            'scheduled': bool(re.search(r'本週|下週|將公布|將於|聽證會|法說|財報|FOMC|決議|登場|前瞻', s['title'])),
            **dict(zip(('stance', 'stanceWhy'), stance_of(s['title']))),
        }

    out = {
        'generated': tw(now, '%Y-%m-%d %H:%M'),
        'note': '新聞無法可靠預測股市；僅列有明確日期的總經事件與已在驅動資金的政策／產業訊號',
        'items': [fmt(s) for s in picked],
        'geo': [fmt(s) for s in geo],
    }
    Path(a.out).write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding='utf-8')
    print(f'wrote {a.out}: {len(out["items"])} items + {len(out["geo"])} geo')
    for i in out['items']:
        print(' ', i['score'], i['time'], i['tags'], i['title'][:40])
    for i in out['geo']:
        print('  [geo]', i['score'], i['time'], i['tags'], i['title'][:40])


if __name__ == '__main__':
    main()
