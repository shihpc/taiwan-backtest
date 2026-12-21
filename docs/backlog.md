# 待辦與已知事項（backlog）

依鐵律第 5 條：範圍外問題記在這裡，不只寫在 PR 說明。每筆寫明來源與登錄日；處理完就刪掉該筆（歷史看 git）。
「現況未查證」表示該筆抄自既有文件，登錄時沒有重新確認。

## 待處理
- `index.html` 仍有無效的 `<meta http-equiv="Cache-Control">`。
- 四支離線測試沒有任何 CI 在跑，只能手動執行。
- `aisc/` 的 R1 排名待回測。
以上抄自接手文件，現況未查證。
- `paper/test_paper.py` 同樣沒有 CI，只能手動跑（2026-12-17 登錄）。
- 結算日（每月第三個週三）近月 13:30 收盤，v3-SL 與前推帳都沒有換月規則，需另訂規格並回測；`paper/` 目前只標 settlement 旗標（2026-12-17 登錄）。
- FinMind `taiwan_futures_snapshot` 的小台代碼格式官方文件未列，上線前要在主機跑 `paper_runner.py probe` 確認（2026-12-17 登錄）。
- `paper/install_paper.sh` 驗收留下的小問題（2026-12-18 登錄，PR #12 獨立驗收）：wrapper 未設 PATH，cron 的 python3 可能不是安裝時檢查過 pandas 的那支；flock 拿不到鎖與真失敗在 log 都是 rc=1，盤中每 10 分一行；log 無輪替；`paper.env` 已存在時 `TOKEN_FILE` 不生效（換 token 要先刪）；同一秒重跑備份檔名相同；repo 身分檢查是子字串比對；pull 失敗一律說「分歧」；摘要的 python 片段失敗時無訊息結束（crontab 已裝好）；第二段遇到 crontab 時區衝突時 `paper.env`／wrapper 已先寫入（無害）。
- `paper/install_paper.sh` 第二輪驗收（51791a1）的小問題（2026-12-18 登錄）：crontab 裡 END 標記在 BEGIN 之前時成對檢查會放行、sed 會刪到檔尾（有備份）；休市行事曆讀不到時 `::warning::`（含例外與網址）會混進「下個交易日」摘要；RUN.md 寫「非 root 時」而程式實際看 `/var/log` 可不可寫；時區衝突判定偏保守（`CRON_TZ=Etc/UTC` 等同值寫法也會擋）。
- `paper/paper_runner.py` 的 `cmd_probe` 先截前 400 筆（`[:400]`）才篩期貨代碼，快照若含全市場合約，小台可能排在 400 筆後而看不到；2026-12-18 主機首次 probe 只看到大台 TXF、一度誤設成大台代碼（12-20 已改 MXFA7／MXFB7，代碼格式待 12-21 盤中 `PROBE_ID=MXFA7` 確認）。修法：先篩再截，或預設帶 `PROBE_ID`（2026-12-20 登錄）。
- 紙上執行器暫用大台 TXF 報價（2026-12-21 pc 裁定，見 `paper/RUN.md`「報價來源」）。待辦：①不截 400 筆直接查快照 `data_id=MXF`／全部，確認有無小台；有就改回小台 ②量大小台 08:45 開盤價差，評估對帳 2 點容差會被打掉多少天（2026-12-21 登錄）。
