# 紙上執行器怎麼跑（第 2 階段，不送任何單）

規格：paper-spec.md（2026-12-17T16:21:38Z 凍結，sha256 見 paper-spec.sha256）。

## 上線前一次性
**自動安裝**：`git clone https://github.com/shihpc/taiwan-backtest ~/taiwan-backtest`（已有就略過），盤中跑 `bash ~/taiwan-backtest/paper/install_paper.sh`（取 token、跑測試、probe 列小台候選），確認代碼後跑 `bash ~/taiwan-backtest/paper/install_paper.sh --mtx <近月> --mtx-next <次月> --skip-tests`（寫 `~/.config/paper.env`（600）、包裝腳本 `~/.local/bin/paper_cron.sh`、依系統時區換算、區段內明寫 `CRON_TZ` 的四行 cron；主機時區只接受 UTC 或 Asia/Taipei，crontab 已有其他時區設定時停下不裝）。log 在 `/var/log/paper_runner.log`（非 root 時 `~/paper_runner.log`）。換月只要重跑第二段。以下為手動步驟。

1. 主機上 clone 本 repo（`paper/` 會自動讀上一層的 `walkforward/` 休市日與前推帳），輸出寫在 `paper/` 底下，可用 `PAPER_DIR` 改位置。
2. 環境變數：`FINMIND_TOKEN`（現有 sponsor token）。
3. `python3 paper_runner.py probe` 印出期貨快照原始資料，找出小台近月與次月的 `futures_id`，
   填進 `MTX_SNAPSHOT_ID`、`MTX_SNAPSHOT_ID_NEXT`（每月換月後更新）。

## 報價來源：暫用大台（2026-12-21 pc 裁定，偏離規格）
`paper-spec.md` 寫小台，但 FinMind `taiwan_futures_snapshot` 官方文件的 data_id 只列 TXF／TMF／CDF，2026-12-18 主機 probe 也只看到 TXF、TMF（當時 probe 只看前 400 筆，小台是否真的沒有尚未定案）。pc 裁定紙上執行器先用**大台近月／次月**（`MTX_SNAPSHOT_ID=TXFA7`、`MTX_SNAPSHOT_ID_NEXT=TXFB7`，變數名沿用）當報價來源，損益仍以點數計。規格凍結不改，以本節為記錄。影響：前推帳是小台 tick，對帳的 08:45 進場價容差只有 2 點，大小台開盤價差可能造成「不一致（進場價）」。確認快照有小台後應改回小台。

## 排程（台北時間）
```
CRON_TZ=Asia/Taipei
30 8 * * 1-5   cd ~/taiwan-backtest/paper && python3 paper_runner.py plan
44 8 * * 1-5   cd ~/taiwan-backtest/paper && flock -n /tmp/mtx-paper.lock python3 paper_runner.py run
*/10 9-13 * * 1-5 cd ~/taiwan-backtest/paper && flock -n /tmp/mtx-paper.lock python3 paper_runner.py run
30 22 * * 1-5  cd ~/taiwan-backtest && git pull -q; cd paper && python3 paper_runner.py reconcile
```
`run` 每輪寫 state 檔，當機後下一個 10 分鐘班會從檔案接續；flock 防止兩個同時跑。

## 輸出
- `plans/`、`state/`：每日計畫與狀態
- `paper_ledger.csv`：紙上帳冊（欄位同前推帳，加 pnl_cost3、source、flags）
- `reconcile.csv`：每天一致與否和原因，最後一欄是連續一致天數，滿 20 天過第 2 道門檻

## 測試
`python3 paper/test_paper.py`（需 pandas、pyarrow）：訊號邊界、重啟接續、停損與防護、對帳、
確認程式裡沒有下單碼，以及 2023-08 到 2026-08 共 734 天 1 分 K 回放與獨立算法逐日比對。

## CP2 影子紀錄（2026-12-25 新增，和上面的 v3-SL 紙上執行器各自獨立）
規格：cp2-shadow-spec.md（凍結，`cp2_shadow.py` 跑前核對 sha256）。收盤前順勢、13:44 整出場版；**只記錄、不下單、不連券商**。
收盤後用 FinMind 逐筆成交回算，所以不需要盤中輪詢，漏跑的日子下次會自動補。

- 安裝：`cd ~/taiwan-backtest && git pull && bash paper/install_cp2_shadow.sh`（檢查時區與 `~/.config/paper.env` → 離線測試 → 先實跑一次 → 加一行 cron：台北 23:20、一到五）。只動 crontab 裡自己的 `cp2-shadow` 區段。
- 移除：`bash paper/install_cp2_shadow.sh --uninstall`。
- 看結果：`cat ~/taiwan-backtest/paper/cp2_summary.md`；手動補跑：`~/.local/bin/cp2_shadow_cron.sh`。
- 輸出 `cp2_days.csv`（每個交易日一列）、`cp2_ledger.csv`（每筆交易一列）、`cp2_summary.md`，都在 .gitignore，不推公開 repo。
- 判定：2026-12-25 起最早的 30 筆，四項門檻寫在規格第六節；未滿 30 筆只顯示累計。
- 測試：`python3 paper/test_cp2_shadow.py`（合成逐筆、假 FinMind，不連網）；安裝腳本 `bash paper/test_install_cp2_shadow.sh`（假 crontab、暫存 HOME）。

## v3-SL 風控疊加紀錄（2026-12-27 新增，只記錄、不下單）
規格：risk-overlay-spec.md（凍結，`risk_overlay.py` 跑前核對 sha256）。從紙上帳或前推帳事後算出「週停損 −1%、回落 3% 減半、停機線 7.1%」的疊加帳，
基準 2 口微台；回落減半的恢復條件同時記兩版（A：回落 <3% 恢復；B：回到高點才恢復）。**不改紙上執行器、不動 cron、不碰任何帳冊。**

- 看紙上帳的疊加：`cd ~/taiwan-backtest && git pull && python3 paper/risk_overlay.py`（預設讀 `paper/paper_ledger.csv`、從 2026-12-21 起算，結果寫 `paper/risk_overlay_summary.md` 與 `paper/risk_overlay.csv`，都在 .gitignore）。
- 看前推帳的疊加（不用主機，repo 裡就有帳冊）：`python3 paper/risk_overlay.py --ledger walkforward/ledger.csv --start 2026-09-07 --out-dir /tmp/ro`。
- 測試：`python3 paper/test_risk_overlay.py`（合成帳冊，不連網）。

## 觀察級影子紀錄 OBS1（2026-12-30 新增，和 v3-SL 紙上執行器、CP2 影子紀錄各自獨立）
規格：obs-shadow-spec.md（凍結，`obs_shadow.py` 跑前核對 sha256）。三條規則：站回季線轉多 L、急跌搶反彈 B（加權指數日收盤）、09:45 突破 A（小台分 K）；**只記錄、不下單、不連券商**。
三條在歷史資料上都沒有通過下單級門檻；這裡只用放寬後的「觀察級」門檻決定要不要繼續記，通過也不構成下單依據。

- 安裝：`cd ~/taiwan-backtest && git pull && bash paper/install_obs_shadow.sh`（檢查時區與 `~/.config/paper.env` → 離線測試 → 先實跑一次 → 加一行 cron：台北 23:35、一到五）。只動 crontab 裡自己的 `obs-shadow` 區段，可重跑。
- 移除：`bash paper/install_obs_shadow.sh --uninstall`。
- 看結果：`cat ~/taiwan-backtest/paper/obs_summary.md`；手動補跑：`~/.local/bin/obs_shadow_cron.sh`。
- 輸出 `obs_ledger.csv`（L、B 進場與出場各一列，A 每筆一列）、`obs_a_days.csv`（A 每個交易日一列）、`obs_taiex.csv`（種子檔之後的加權指數收盤）、`obs_summary.md`，都在 .gitignore，不推公開 repo。
- 加權指數歷史收盤在 `obs_taiex_seed.csv`（2005-01-03～2026-12-29，和 L、B 原研究同一份）；第一次執行會拿 2026-12-29 對照資料來源，對不上就不記 L、B 並結束碼 1（安裝會停在實跑那一步）。
- A 還沒記到任何一天之前，每次執行會先抓一個 8 天以前的交易日確認小台分 K 完整（摘要「這次執行」會有「A 資料檢查」）；當日分 K 沒到齊就等，超過 30 天才記缺資料。結算日與結算次日不抓分 K、直接記下。
- 新舊分界 2026-12-31：之前進場的標「安裝前」（目前有一筆 B，12/17 進場），只列出、不列入判定。
- 判定：A 取最早 30 筆（扣 5 點為正、扣 10 點為正、拿掉最賺一筆仍為正、勝率 ≥50%；只算到 2029-12-31）；L、B 各取最早 5 筆（為正、拿掉最賺一筆仍為正、高於同持有天數任意進場；L 到 2032-12-31、B 到 2036-12-31）。
- 測試：`python3 paper/test_obs_shadow.py`（假 FinMind，不連網）；安裝腳本 `bash paper/test_install_obs_shadow.sh`（假 crontab、暫存 HOME）。
