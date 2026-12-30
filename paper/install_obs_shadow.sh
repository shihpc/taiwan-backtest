#!/usr/bin/env bash
# install_obs_shadow.sh — 在主機加一行 cron：每個交易日晚上跑觀察級影子紀錄 OBS1（paper/obs_shadow.py：站回季線轉多、急跌搶反彈、09:45 突破）。
# 只記錄、不送單、不連券商。不會動 crontab 裡別的區段（含 paper-runner、cp2-shadow）。
#
#   cd ~/taiwan-backtest && git pull && bash paper/install_obs_shadow.sh
#       → 檢查時區與 token 檔 → 跑離線測試 → 先實跑一次（成功才往下）→ 裝包裝腳本與一行 cron（台北 23:35，一到五）
#   移除：bash paper/install_obs_shadow.sh --uninstall   （只拿掉 obs-shadow 區段，帳冊檔留著）
#
# 可覆寫：REPO_DIR（預設 ~/taiwan-backtest）、PAPER_ENV（預設 ~/.config/paper.env，需含 FINMIND_TOKEN、權限 600）、OBS_LOG。
# --no-first-run：不先實跑（只給離線測試安裝流程用）。全程不印 token。
set -euo pipefail

REPO_DIR="${REPO_DIR:-$HOME/taiwan-backtest}"
PAPER_ENV="${PAPER_ENV:-$HOME/.config/paper.env}"
WRAPPER="$HOME/.local/bin/obs_shadow_cron.sh"
if [ -w /var/log ]; then OBS_LOG="${OBS_LOG:-/var/log/obs_shadow.log}"; else OBS_LOG="${OBS_LOG:-$HOME/obs_shadow.log}"; fi
FIRST_RUN=1; UNINSTALL=0
while [ $# -gt 0 ]; do
  case "$1" in
    --no-first-run) FIRST_RUN=0; shift ;;
    --uninstall) UNINSTALL=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done

say() { echo "== $*"; }
command -v crontab >/dev/null || { echo "主機沒有 crontab 指令；未寫入任何檔" >&2; exit 6; }

# 標記要整行相符：BEGIN 行以「# BEGIN obs-shadow（」開頭、END 行恰為「# END obs-shadow」，不會誤認別的區段
BEGIN_RE='^# BEGIN obs-shadow（'
END_RE='^# END obs-shadow$'
strip_block() { sed "/$BEGIN_RE/,/$END_RE/d"; }
read_crontab() {  # 讀目前 crontab 到變數 current；「沒有 crontab」當成空的，其他失敗就停
  local out rc=0
  local err; err="$(mktemp)"
  out="$(crontab -l 2>"$err")" || rc=$?      # 只收標準輸出；警告訊息不能混進 crontab 內容
  if [ "$rc" != 0 ]; then
    if grep -qi 'no crontab' "$err"; then rm -f "$err"; current=""; return 0; fi
    rm -f "$err"
    echo "讀不到目前的 crontab（crontab -l 失敗），未改動任何東西" >&2; exit 6
  fi
  rm -f "$err"
  current="$out"
}
check_markers() {  # 標記不成對、重複、或 END 在 BEGIN 前面就停，不改 crontab
  local cur="$1" nb ne lb le
  nb="$(printf '%s\n' "$cur" | grep -c "$BEGIN_RE" || true)"
  ne="$(printf '%s\n' "$cur" | grep -c "$END_RE" || true)"
  if [ "$nb" != "$ne" ] || [ "$nb" -gt 1 ]; then
    echo "crontab 裡 obs-shadow 的 BEGIN/END 標記不成對（BEGIN $nb、END $ne），請手動整理；未改動 crontab" >&2; exit 6
  fi
  if [ "$nb" = 1 ]; then
    lb="$(printf '%s\n' "$cur" | grep -n "$BEGIN_RE" | cut -d: -f1)"
    le="$(printf '%s\n' "$cur" | grep -n "$END_RE" | cut -d: -f1)"
    if [ "$le" -le "$lb" ]; then
      echo "crontab 裡 obs-shadow 的 END 在 BEGIN 前面，請手動整理；未改動 crontab" >&2; exit 6
    fi
  fi
}
backup_crontab() {
  local cur="$1" bak
  [ -n "$cur" ] || return 0
  bak="$HOME/crontab.bak.$(date +%Y%m%d%H%M%S)"
  printf '%s\n' "$cur" > "$bak"; chmod 600 "$bak"
  echo "   舊 crontab 備份：$bak"
}

if [ "$UNINSTALL" = 1 ]; then
  read_crontab
  check_markers "$current"
  if ! printf '%s\n' "$current" | grep -q "$BEGIN_RE"; then echo "crontab 裡沒有 obs-shadow 區段，沒有東西要移除"; exit 0; fi
  backup_crontab "$current"
  printf '%s\n' "$current" | strip_block | crontab -
  echo "已移除 obs-shadow 的 cron；帳冊檔（paper/obs_*.csv）與包裝腳本沒有刪"
  exit 0
fi

# ── 0. 主機時區（cron 用系統時區；只接受 UTC 或 Asia/Taipei），不支援就在寫任何檔之前停下 ──
host_tz() {
  local n=""
  n="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
  if [ -z "$n" ] && [ -L /etc/localtime ]; then n="$(readlink -f /etc/localtime | sed -n 's|.*/zoneinfo/||p')"; fi
  if [ -z "$n" ] && [ -f /etc/timezone ]; then n="$(head -n1 /etc/timezone)"; fi
  if [ -z "$n" ] && [ ! -e /etc/localtime ] && [ "$(env -u TZ date +%z)" = "+0000" ]; then n="UTC"; fi
  printf '%s' "$n"
}
HOST_TZ="${OBS_HOST_TZ:-$(host_tz)}"
case "$HOST_TZ" in
  UTC|Etc/UTC|UCT|Etc/UCT|Universal|Etc/Universal|Zulu|Etc/Zulu|GMT|Etc/GMT|Etc/GMT0|GMT0)
    CRON_TZ_LINE="CRON_TZ=UTC"; WHEN="35 15"
    TZNOTE="主機時區 $HOST_TZ，已換算成 UTC（台北 23:35＝UTC 15:35，同一個星期幾）" ;;
  Asia/Taipei)
    CRON_TZ_LINE="CRON_TZ=Asia/Taipei"; WHEN="35 23"
    TZNOTE="主機時區 Asia/Taipei，台北 23:35" ;;
  *) echo "主機時區「${HOST_TZ:-無法判定}」不是 UTC 或 Asia/Taipei；未寫入任何檔、未改動 crontab" >&2; exit 6 ;;
esac

# ── 1. repo 與 token 檔 ──
say "1. repo：$REPO_DIR"
[ -f "$REPO_DIR/paper/obs_shadow.py" ] || { echo "找不到 $REPO_DIR/paper/obs_shadow.py（先 git pull）" >&2; exit 4; }
echo "   commit $(git -C "$REPO_DIR" rev-parse --short HEAD 2>/dev/null || echo '?')"
say "2. FINMIND_TOKEN：$PAPER_ENV"
[ -f "$PAPER_ENV" ] || { echo "找不到 $PAPER_ENV（紙上執行器裝過就會有）" >&2; exit 3; }
[ "$(stat -c '%a' "$PAPER_ENV")" = 600 ] || { echo "$PAPER_ENV 權限不是 600，請先 chmod 600" >&2; exit 3; }
TOKLEN="$( ( set +u; set -a; . "$PAPER_ENV" >/dev/null 2>&1; printf '%s' "${FINMIND_TOKEN:-}" ) | wc -c )"
[ "$TOKLEN" -gt 0 ] || { echo "$PAPER_ENV 裡沒有 FINMIND_TOKEN" >&2; exit 3; }
echo "   有 token（值不印出，長度 $TOKLEN）"

# ── 2b. 先看 crontab 能不能安全改；不行就在寫任何檔之前停下 ──
tz_conflict() {  # 區段外若有不同時區的 TZ／CRON_TZ 設定，cron 實作行為不一，停下來讓人看
  local others="$1" tzlines
  tzlines="$(printf '%s\n' "$others" | grep -E '^[[:space:]]*(CRON_TZ|TZ)[[:space:]]*=' | grep -vxF "${CRON_TZ_LINE}" | grep -vx "TZ=${CRON_TZ_LINE#CRON_TZ=}" || true)"
  if [ -n "$tzlines" ]; then
    echo "crontab 已有其他時區設定，會影響本區段的執行時間；請先確認後再裝。未改動 crontab：" >&2
    printf '%s\n' "$tzlines" | sed 's/^/  /' >&2; exit 6
  fi
}
read_crontab
check_markers "$current"
tz_conflict "$(printf '%s\n' "$current" | strip_block)"

# ── 3. 離線測試 ──
say "3. 測試：python3 paper/test_obs_shadow.py"
if ! ( cd "$REPO_DIR" && python3 paper/test_obs_shadow.py ) 2>&1 | tail -1; then
  echo "測試失敗，停止（未裝 cron）" >&2; exit 5
fi

# ── 4. 包裝腳本 ──
say "4. 包裝腳本：$WRAPPER"
mkdir -p "$(dirname "$WRAPPER")"
cat > "$WRAPPER" <<EOF
#!/usr/bin/env bash
# obs_shadow_cron.sh — 由 install_obs_shadow.sh 產生；cron 入口，載入 env、遮罩 token 後寫 log。只記錄，不下單。
set -uo pipefail
REPO_DIR="$REPO_DIR"; PAPER_ENV="$PAPER_ENV"; LOG="$OBS_LOG"
[ -f "\$PAPER_ENV" ] && [ "\$(stat -c '%a' "\$PAPER_ENV")" = 600 ] || { echo "[\$(date -u +%FT%TZ)] \$PAPER_ENV 不存在或權限不是 600" >> "\$LOG"; exit 3; }
set -a; . "\$PAPER_ENV"; set +a
mask() { sed -u -E 's/(token=)[^&[:space:]"'"'"']+/\1***/g'; }
{
  echo "[\$(date -u +%FT%TZ)] obs shadow 開始"
  cd "\$REPO_DIR" && flock -n -E 75 /tmp/obs-shadow.lock python3 -u paper/obs_shadow.py run
  rc=\$?
  [ "\$rc" = 75 ] && echo "另一個 obs 影子紀錄正在跑，這次略過"
  echo "[\$(date -u +%FT%TZ)] obs shadow 結束 rc=\$rc"
  exit \$rc
} 2>&1 | mask >> "\$LOG"
exit "\${PIPESTATUS[0]}"
EOF
chmod 700 "$WRAPPER"

# ── 5. 先實跑一次：成功才裝 cron ──
if [ "$FIRST_RUN" = 1 ]; then
  say "5. 先實跑一次（抓 FinMind 的指數收盤與小台分 K，通常一分鐘內）"
  if ! "$WRAPPER"; then
    echo "實跑失敗，未裝 cron。log 最後幾行：" >&2
    tail -n 15 "$OBS_LOG" >&2 || true
    exit 7
  fi
  echo "   成功。摘要在 $REPO_DIR/paper/obs_summary.md"
else
  say "5. 略過實跑（--no-first-run）"
fi

# ── 6. cron：只動自己的區段 ──
say "6. 裝 cron"
BLOCK="# BEGIN obs-shadow（install_obs_shadow.sh 產生；台北 23:35、一到五，觀察級影子紀錄 OBS1，只記錄不下單）
$CRON_TZ_LINE
$WHEN * * 1-5 $WRAPPER
# END obs-shadow"
read_crontab
check_markers "$current"
others="$(printf '%s\n' "$current" | strip_block)"
tz_conflict "$others"
backup_crontab "$current"
{ [ -n "$others" ] && printf '%s\n' "$others"; printf '%s\n' "$BLOCK"; } | crontab -
echo "   $TZNOTE"

# ── 7. 總結 ──
say "7. 總結"
echo "   log：$OBS_LOG"
echo "   帳冊：$REPO_DIR/paper/obs_ledger.csv、obs_a_days.csv、obs_taiex.csv；摘要：$REPO_DIR/paper/obs_summary.md"
echo "   之後看結果：cat $REPO_DIR/paper/obs_summary.md"
echo "   磁碟：$(df -h "$REPO_DIR" 2>/dev/null | tail -n 1 | awk '{print $5" 已用，剩 "$4}')"
echo "   目前 crontab："
crontab -l | sed 's/^/     /'
if [ -f "$REPO_DIR/paper/obs_summary.md" ]; then
  echo "   目前摘要："
  sed 's/^/     /' "$REPO_DIR/paper/obs_summary.md"
fi
