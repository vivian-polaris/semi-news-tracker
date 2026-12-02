# Vivian Edge · VCP Finder — 技術規格

> 此文件是系統設計的權威定義。修改架構或模組介面時必須同步更新。

## 系統架構

```
使用者瀏覽器
    │
    ├── VCPfinder.html（主應用，單一 HTML 檔）
    │       │
    │       ├── 資料來源 A：本地 JSON（快取，最快）
    │       │   ├── twse_daily.json     籌碼/財報/產業
    │       │   ├── stocks_tse.json     上市股票清單+歷史價格
    │       │   └── stocks_otc.json     上櫃股票清單+歷史價格
    │       │
    │       ├── 資料來源 B：Yahoo Finance（即時，CORS proxy）
    │       │   └── 個股歷史 OHLCV（個股快查用）
    │       │
    │       ├── 資料來源 C：TWSE T86 API（籌碼備援）
    │       │
    │       └── AI：/api/groq（Cloudflare Pages Function）
    │               └── 代理 Groq API（隱藏 API Key）
    │
    ├── index-pro.html（半導體新聞追蹤，次要產品）
    │
    └── [廢棄] index.html, better.html, index-card-n-list.html,
              index-sentence.html, index_time_period.html

GitHub Actions（自動排程）
    ├── fetch_daily.yml → scripts/fetch_twse_daily.py
    │   每天 16:45 台灣時間執行，更新 twse_daily.json
    │
    └── deploy.yml → 每次 push 自動部署到 Cloudflare Pages
```

## 主要模組（VCPfinder.html 內）

### 1. VCP 計算引擎 `calcVCP(data)`
- **輸入**：OHLCV 日線資料陣列（最新在前，至少 55 天）
- **輸出**：`{ score, price, ma50, ma150, ma200, stage2, atrL, atrS, atrRat, volL, volS, vRat, pctH, rsi, contractions, vcpPivot, distVcpPivot, pivotStatus, pivotNote, pp, ppR1, ppR2, ppS1, ppS2 }`
- **評分邏輯**：
  - Stage 2（MA排列）：+20 分
  - 距52週高 <15%：+15 分；<25%：+10 分
  - ATR收縮 <0.75：+30 分；<0.90：+15 分
  - 量縮 <0.70：+20 分；<0.85：+10 分
  - RSI 40–65：+5 分
  - 多段收縮 ≥3：+8 分；≥2：+4 分
- **Pivot**：近15個交易日最高點（壓縮形態頂部）
- **PP**：樞軸點（前日 H+L+C / 3）

### 2. CANSLIM 計算 `calcCANSLIM(vcp, fund, chips)`
- **C**：EPS YoY ≥25%（fallback 到月營收 YoY）
- **A**：ROE ≥15%（fallback 到 operatingMargin ≥12%）
- **N**：距52週高 <5%
- **S**：量縮（vRat <0.85）且收縮 ≥1 段
- **L**：VCP分數 ≥70
- **I**：外資或投信買超 >0
- **M**：Stage 2
- **輸出**：`{ C, A, N, S, L, I, M, total, letters }`（各項為 `true/false/null`）

### 3. 基本面計算 `calcFundGrade(fund)`
- ROE（30分）、毛利率（15分）、營業利益率（15分）、EPS成長（20分）、營收成長（15分）
- 回傳 0–100 分

### 4. 資料取得流程（掃描）
```
1. 優先從 stocks_tse.json / stocks_otc.json 取得歷史價格（2026-12-01 起停用 D1 `/api/d1prices`，因資料庫有錯位列）
2. 失敗時 fallback 到 Yahoo Finance CORS proxy（3個輪流）
3. 籌碼：A) localStorage快取 → B) twse_daily.json → C) TWSE T86 直連
4. 基本面：twse_daily.json（月營收/季報）+ Yahoo Finance quoteSummary
5. 借券賣出餘額（fetch_twse_daily.py）：A) TWSE `TWT93U`（第二組『前日餘額/當日餘額』，股→張）→ B) CF Worker /api/borrow → C) MI_SLBK（被封鎖）→ D) BFT41U → E) OpenAPI
6. 掃描名單代號規則：4 碼股票 或 ETF（`00` 開頭 + 3~4 碼數字 + 可選結尾英文字母，如 0050、00878、00679B、00981A）；ETF 產業標為「ETF」，無基本面/CANSLIM 資料
7. 啟動行為：每次開啟頁面自動呼叫 startScan()；有快取時先顯示快取
```

### 5. AI 新聞 `loadTrump()`
- RSS 新聞 → Groq API（via /api/groq）→ 繁中摘要 Top 10
- 強制要求：以色列-伊朗戰爭、川普表態、霍爾木茲海峽

### 6. 個股快查 `buildStockCard(vcpData, stockInfo, fund, chips, cs)`
- 顯示：買入潛力 / Pivot位置 / 賣出壓力（3欄同行）
- 買入潛力：VCP分數（0–100）
- Pivot位置：現價距突破線 %（綠=0~+3%，黃=±2%，紅=>+8%）
- 賣出壓力：超買信號（0–100）

### 6.5 綜合推薦 Top 3 `renderTop3()`（VCPfinder.html 最上方）
- 候選：buffett_daily.json 內且有掃描結果（allResults）者；評分＝CANSLIM 通過數/7×40 ＋ 護城河通過數/6×35 ＋ 合理價折價（40% 為滿分）×25，規則計算、不呼叫 AI；每 3 秒檢查資料簽章，變動才重畫
- 近期除息日曆含 CANSLIM 評分欄（`_udCanslimCell`）；舊的「近期除息提醒橫幅」已移除，日曆保留
- 掃描 Yahoo 備援：`fetchYahoo(sym,{scan:true})` 有斷路器（連續失敗 6 次整輪停用）與單檔 12 秒預算，避免 proxy 全死時掃描卡數小時

### 6.6 今日買點的巴菲特邏輯
- 「今日買點」表新增「巴菲特」欄（護城河 n/6 色點＋合格/偏貴/護城河弱＋現價 vs 合理價），可點標題排序；標題旁可勾「只看巴菲特合格」（護城河≥4/6 且現價不高於合理價）
- 已分析（buffett_daily.json）且年度 EPS≤0 或 ROE<0 的股票一律從今日買點排除（顯示「🚫 虧損/ROE負」）；查不到財報者視為未分析，不算虧損
- 原因：前端基本面只有「營益率＋單月營收年增」兩項（TWSE 無 ROE/毛利率/EPS），單月營收暴增會灌高分（例：中鴻營收年增+59%、營益率≈0 → 63 分，實際 ROE −2%、EPS −0.19）
- `scan_vcp.py --buffett` 改用「基本面篩選前」VCP≥75 前 120 檔＋近期除息個股，涵蓋所有今日買點候選（VCP≥80）

### 7. 巴菲特護城河 + 十年收益率 `scripts/buffett_yoc.py`
- **介面**：`BuffettValuationModule(risk_free, discount_rate, growth).analyze(sym, price, ticker)`；函式版 `analyze_buffett_yield_on_cost()`；批次 `run_on_vcp_results()`
- **資料**：yfinance 年度財報（income_stmt/balance_sheet/cashflow + info）；買入價沿用 `vcp_daily.json` 的 `vcp.price`，可傳入現成 Ticker 物件共用快取
- **護城河 6 項**：ROE>20%、ROIC>15%、CapEx/OCF<30%、FCF/淨利≥0.9、長債/FCF<3、毛利率>50%（缺資料為 null，不算通過）
- **十年收益率**：逐年 EPS×(1+g)^n / 買入價；累積股息 vs 公債單利；黃金交叉年（收益率>rf）；15/20/25x 退場 IRR 與以折現率（預設=rf）計的安全邊際
- **入口**：`python scripts/buffett_yoc.py --from-vcp --min-vcp 70 --only-pass`；`python scripts/scan_vcp.py --buffett` 輸出 `buffett_daily.json`（vcp_scan.yml 已加此旗標，每次掃描更新）
- **前端**：VCPfinder.html 個股快查下方「巴菲特護城河 + 十年持有收益率」折疊卡，讀 `./buffett_daily.json`（VCP≥70 前 40 檔），可勾「只看 6 項全過」；新增「合理價」（買在此價以下十年 IRR≥要求報酬，預設 10%、退場 15x，可調）與「現價 vs 合理價」；所有欄位點標題可排序；近期除息日曆多「巴菲特原則」欄（6 色點＋n/6，全過顯示「✔ 符合」，ETF 不適用）；`--buffett` 會一併分析 exdiv_moneydj.json 內的個股；個股快查結果最後附同款卡片（`buffettLookupHtml(code, livePrice)`，用即時價比合理價；不在清單內的股票顯示說明）

### 8. 內部人持股變化 `scripts/fetch_insider.py`
- **本月**：TWSE `t187ap11_L`、TPEx `mopsfin_t187ap11_O`（董監、經理人、10% 大股東；只提供最新一個月）
- **上月**：MOPS `ajax_stapap1` 逐公司回補（限缺上月資料者，預設每次最多 40 檔、間隔 2 秒；`--backfill N` 可調）
- **計算**：同公司同名者只計一次；只加總兩個月都在名單上的人的增減，新任/解任另計人數
- **輸出**：`insider_snapshots.json`（每檔最近兩個月 {姓名: 股數}）、`insider_holdings.json`（`{checked, data:{代號:{m,p,chg(股),pct,up,dn,in,out}}}`，m/p 為民國年月）
- **排程**：fetch_daily.yml 內執行，一天實際抓一次（`--force` 可重跑）
- **前端**：`loadInsider()` / `insiderHtml(code)`；主表格、今日買點、坡段候選、盤中大跌、爛股警示、除息日曆、巴菲特卡片皆有「內部人持股變化」欄；排序依增減百分比，無資料排最後；ETF 顯示「—」

### 9. 各表格共通欄位
- 所有股票表格（主表格、今日買點、坡段、盤中大跌、爛股警示、除息日曆、巴菲特卡片）皆有 CANSLIM、巴菲特、內部人持股變化三欄
- 共用儲存格：`bfCellHtml(code,price)`、`csTdHtml(code)`、`insiderHtml(code)`
- 巴菲特資料：`scan_vcp.py --buffett` 分析 VCP≥75 前 120 檔＋除息個股＋爛股警示個股（`watch_items`）；Yahoo 回空值時沿用上次有資料的紀錄（`merge_previous`，紀錄含 `asOf`）。不在清單的股票顯示「未分析」

### 10. 今日重點新聞多空判斷
- 更新：`.github/workflows/news.yml` 每 30 分鐘（台北 06:00–23:30）跑 `scripts/fetch_news.py`，前五則（id＋多空）有變才 commit 並部署；前端每 10 分鐘重讀 `news_daily.json`。時間一律用台北時區（GitHub 機器是 UTC）
- 分流：`news_daily.json` 的 `items`＝一般重點（≤5，總經／資金／產業），`geo`＝主要類別為「關稅/地緣」者（≤3）。前端把 `geo` 顯示在「地緣政治事件」區塊（`#geoCnyes`），`items` 顯示在「今日重點新聞」，兩邊不重複；兩份清單互相去重（同主題只留分數最高者）
- 「黑天鵝警告」不再顯示「市場溫度」（VIX／美元台幣已在夜盤解析顯示；`black_swan.json` 仍保留 `market` 欄位但前端不用）
- `fetch_news.py` `stance_of(title)`：標題關鍵字規則（不呼叫 AI），輸出 `stance`（看多/看空/多空互見/中性）與 `stanceWhy`

### 11. 地緣政治事件解讀與通用排序
- `GEO_EXPLAIN` / `geoExplainHtml(title)`：每則事件標看多/看空/待觀察＋「發生什麼事 → 對台股影響」（關鍵字規則，中英文標題）
- 通用排序：沒有 `onclick` 的 `thead th` 一律可點，直接重排 DOM 列；分組標題列固定、無資料排最後、重畫後維持排序（MutationObserver）。排序值可用 `data-sort` 指定

### 12. 黑天鵝警告（試用版）`scripts/black_swan.py`
- 監控台股/美股權值各 20 家（名單寫死，需定期校正）；Google News RSS 標題關鍵字，訊號類型 short/gov/congress/exec，同類 7 天內需 2 家媒體；帳本保留 365 天
- 燈號（嚴格版）：紅＝負責人事件且另有一類訊號；橙＝兩類；黃＝一類
- `update`（6 小時節流）輸出 `black_swan.json`；關稅日期手動維護於 `black_swan_calendar.json`；Telegram 需 secrets `TELEGRAM_BOT_TOKEN`、`TELEGRAM_CHAT_ID`
- 負責人事件須「本人是主角」（`boss_is_subject`）；`gov` 類排除地方治安案件（有聯邦機關/總部搜索字樣除外）；`update` 會依現行規則清掉帳本舊訊號
- 回測：`fetch` / `backtest`（2025-01～2026-11）。原規則紅燈推播 7 次；2026-12-01 收緊後 1 次（輝達，事件見報後才亮）。規則依同一批誤報調整，漏報率未量測，仍標「試用版」

### 13. 夜盤解析 `scripts/fetch_night_session.py`（VCPfinder.html 最上方 `#nightWrap`）
- 來源：期交所「期貨每日交易行情表」網頁（`/cht/3/futDailyMarketReport`，POST；盤後 `marketCode=1`、一般 `marketCode=0`），台指期 TX 近月；外資台指期淨未平倉取開放資料（`MarketDataOfMajorInstitutionalTradersDetailsOfFuturesContractsBytheDate`，常落後一個交易日，欄位 `foreignNetOIDate` 標示）
- 期交所標示：夜盤（前一交易日 15:00 → 05:00）掛在**次一交易日**名下。例：查詢日 12/03 的盤後＝12/02 夜盤；週五夜盤掛在下週一
- 輸出 `night_session.json`：`nightStart`/`nightEnd`/`tradingDay`、`night`/`prevDay` OHLC 與量（口）、`gap`/`gapPct`、`bias`、`summary`（一句話綜合）、`rows`（台指期夜盤表：項目／事實／解釋／tone）、`levels`（今日觀察價位表，高到低）、`us`（美股夜間：費半、那指、S&P、台積電 ADR、輝達、VIX、美元/台幣，含漲跌%）、`usSummary`（費半／那指／ADR 平均 → 偏多/偏空/中性）、`usDate`、`dayActual`（日盤開出後補）、`inProgress`
- 解析為規則式（跳空幅度、尾盤位置、破前日高低、量比、外資淨 OI、美股平均漲跌、台幣位於近一年區間的位置），結論只寫成情境，不寫買賣建議
- 前端顯示：價位圖＋「事實｜解釋」兩欄表格；解釋保持短句。美股／匯率來源為 Yahoo 日線（美股取不到時該區塊顯示「暫時取不到」，不影響其餘）。台積電 ADR 參考價＝2330 昨收 ×（1＋ADR 漲跌%）
- 排程：`.github/workflows/night_session.yml`（05:20、06:40、08:05、08:55、14:00 台北時間），自行 commit 並部署
- 網頁解析以整列文字切詞：日盤列 17 欄（含盤後/一般/合計量、結算價、未沖銷），夜盤單獨一列欄位較少

## 資料結構

### twse_daily.json
```json
{
  "date": "20260419",
  "chips": { "2330": { "foreignNet": 1234, "trustNet": 56, "dealerNet": -78 } },
  "monthRevenue": { "2330": { "yoy": 12.5, "current": 1234567 } },
  "income": { "2330": { "eps": 9.58, "revenue": 628000, "operatingIncome": 230000, "netIncome": 195000, "year": "113", "quarter": "4" } }
}
```

### stocks_tse.json / stocks_otc.json
```json
{
  "date": "20261201",
  "_price_date": "2026-11-30",
  "stocks": { "2330": { "n": "台積電", "_d": "2026-11-30", "c": [2280, 2180], "h": [], "l": [], "v": [67300182] } }
}
```
- 陣列最新在前、最多 252 根、**沒有逐列日期**；成交量單位為股
- 寫入規則（`fetch_twse_daily.py`）：日期以報價列自帶 `Date` 為準；比現有舊的資料一律丟棄；八成以上股票收高低量與前一根完全相同視為休市重播（`is_replay`）丟棄
- 插錯無法就地修正，需用 `python scripts/rebuild_history_official.py`（證交所 MI_INDEX＋櫃買 dailyQuotes 逐日全市場資料、未還原股利、成交量為股）整批重建；舊的 Yahoo 版 `rebuild_history.py` 舊資料有缺日／錯值，已停用

## 部署架構

| 服務 | 用途 |
|------|------|
| Cloudflare Pages | 靜態 HTML 托管 + Pages Functions |
| `functions/api/groq.js` | Groq API Key 代理（server-side，Key 不暴露） |
| `functions/api/rss.js` | RSS 伺服器端代理（僅允許 news.google.com），`/api/rss?url=`，取代不穩定的免費 CORS proxy |
| GitHub Actions `deploy.yml` | push → 自動部署 |
| GitHub Actions `fetch_daily.yml` | 每天 16:45 更新資料 JSON |

## 安全約束

- Groq API Key 存在 Cloudflare Pages 環境變數，不得寫入前端
- 不得直接 call Groq API from browser（必須走 /api/groq）

## 修改此規格的規則

- 任何架構變更、新增模組、修改資料結構 → 必須先更新此文件
- 修改前端計算邏輯（VCP/CANSLIM公式）→ 必須更新「主要模組」章節
