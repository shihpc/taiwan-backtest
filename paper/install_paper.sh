#!/usr/bin/env bash
# install_paper.sh — 在主機上安裝 taiwan-backtest 紙上執行器（paper/），不送單、不連券商。
#
# 兩段式（因為小台代碼要看 probe 結果由人確認，不自動猜）：
#   第一段（盤中跑）：bash install_paper.sh
#       → clone/pull ~/taiwan-backtest → 從既有工具的 env 檔取 FINMIND_TOKEN → 跑測試 → probe 列出小台候選代碼
#   第二段：bash install_paper.sh --mtx <近月 futures_id> --mtx-next <次月 futures_id>
#       → 寫入代碼 → 裝 cron 包裝腳本與四行 cron → 印出 crontab 與下個交易日 08:30 會產生的檔案
#   換月時只要再跑一次第二段（加 --skip-tests 可略過測試）。
#
# 可覆寫：REPO_DIR（預設 ~/taiwan-backtest）、TOKEN_FILE（指定 token 來源檔）、
#         PAPER_ENV（本工具的 env 檔，預設 ~/.config/paper.env）、PAPER_LOG（log 位置）
# 全程不 echo token；FinMind 例外訊息裡的 token= 一律遮罩。
set -euo pipefail

REPO_DIR="${REPO_DIR:-$HOME/taiwan-backtest}"
PAPER_ENV="${PAPER_ENV:-$HOME/.config/paper.env}"
WRAPPER="$HOME/.local/bin/paper_cron.sh"
if [ -w /var/log ]; then PAPER_LOG="${PAPER_LOG:-/var/log/paper_runner.log}"; else PAPER_LOG="${PAPER_LOG:-$HOME/paper_runner.log}"; fi
MTX=""; MTX_NEXT=""; SKIP_TESTS=0

while [ $# -gt 0 ]; do
  case "$1" in
    --mtx|--mtx-next)
      [ $# -ge 2 ] && [ -n "$2" ] || { echo "$1 需要一個非空的代碼" >&2; exit 2; }
      if [ "$1" = --mtx ]; then MTX="$2"; else MTX_NEXT="$2"; fi
      shift 2 ;;
    --skip-tests) SKIP_TESTS=1; shift ;;
    *) echo "unknown argument: $1" >&2; exit 2 ;;
  esac
done
if { [ -n "$MTX" ] && [ -z "$MTX_NEXT" ]; } || { [ -z "$MTX" ] && [ -n "$MTX_NEXT" ]; }; then
  echo "--mtx 與 --mtx-next 要一起給" >&2; exit 2
fi
for v in "$MTX" "$MTX_NEXT"; do
  [[ -z "$v" || "$v" =~ ^[A-Za-z0-9_]+$ ]] || { echo "代碼只能含英數與底線：$v" >&2; exit 2; }
done
# 走哪一段只看「這次命令列有沒有給代碼」，不看 paper.env 裡的舊值（否則裝過一次後無參數重跑會變成重裝 cron）
PHASE2=0; [ -n "$MTX" ] && PHASE2=1

# 第二段：先判定主機時區，不支援就在寫任何檔之前停下
# 依系統時區（cron 用的是系統時區，不是這個 shell 的 TZ 變數）決定 cron 時間，並在區段內明寫 CRON_TZ
host_tz() {
  local n=""
  n="$(timedatectl show -p Timezone --value 2>/dev/null || true)"
  if [ -z "$n" ] && [ -L /etc/localtime ]; then n="$(readlink -f /etc/localtime | sed -n 's|.*/zoneinfo/||p')"; fi
  if [ -z "$n" ] && [ -f /etc/timezone ]; then n="$(head -n1 /etc/timezone)"; fi
  if [ -z "$n" ] && [ ! -e /etc/localtime ] && [ "$(env -u TZ date +%z)" = "+0000" ]; then n="UTC"; fi
  printf '%s' "$n"
}
if [ "$PHASE2" = 1 ]; then
  HOST_TZ="$(host_tz)"
  case "$HOST_TZ" in
    UTC|Etc/UTC|UCT|Etc/UCT|Universal|Etc/Universal|Zulu|Etc/Zulu|GMT|Etc/GMT|Etc/GMT0|GMT0)
      CRON_TZ_LINE="CRON_TZ=UTC"
      H_PLAN="30 0"; H_RUN="44 0"; H_LOOP="*/10 1-5"; H_REC="30 14"
      TZNOTE="主機時區 $HOST_TZ，已換算成 UTC（台北 08:30＝UTC 00:30，同一個星期幾）" ;;
    Asia/Taipei)
      CRON_TZ_LINE="CRON_TZ=Asia/Taipei"
      H_PLAN="30 8"; H_RUN="44 8"; H_LOOP="*/10 9-13"; H_REC="30 22"
      TZNOTE="主機時區 Asia/Taipei，照 RUN.md 原時間" ;;
    *) echo "主機時區「${HOST_TZ:-無法判定}」不是 UTC 或 Asia/Taipei，請手動換算 RUN.md 的時間；未寫入任何檔、未改動 crontab" >&2; exit 6 ;;
  esac
  command -v crontab >/dev/null || { echo "主機沒有 crontab 指令；未寫入任何檔" >&2; exit 6; }
fi

say()  { echo "== $*"; }
mask() { sed -E 's/(token=)[^&[:space:]"'"'"']+/\1***/g'; }

# ── 1. clone 或 pull ────────────────────────────────────────────────
say "1. repo：$REPO_DIR"
if [ -d "$REPO_DIR/.git" ]; then
  url="$(git -C "$REPO_DIR" config --get remote.origin.url || true)"
  case "${url,,}" in *shihpc/taiwan-backtest*) ;; *) echo "$REPO_DIR 不是 shihpc/taiwan-backtest（origin=$url），停止" >&2; exit 4 ;; esac
  git -C "$REPO_DIR" pull --ff-only -q || { echo "pull --ff-only 失敗（本地有分歧），停止" >&2; exit 4; }
elif [ -e "$REPO_DIR" ]; then
  echo "$REPO_DIR 已存在但不是 git repo，停止" >&2; exit 4
else
  git clone -q https://github.com/shihpc/taiwan-backtest "$REPO_DIR"
fi
echo "   commit $(git -C "$REPO_DIR" rev-parse --short HEAD)"
[ -f "$REPO_DIR/paper/paper_runner.py" ] || { echo "找不到 paper/paper_runner.py" >&2; exit 4; }

# ── 2. FINMIND_TOKEN ────────────────────────────────────────────────
say "2. FINMIND_TOKEN"
read_token() {  # 在子 shell 載入 env 檔，只把值傳回變數，不印出
  ( set +u; set -a; . "$1" >/dev/null 2>&1; printf '%s' "${FINMIND_TOKEN:-}" )
}
TOKEN=""; SRC=""
if [ -f "$PAPER_ENV" ]; then TOKEN="$(read_token "$PAPER_ENV")"; [ -n "$TOKEN" ] && SRC="$PAPER_ENV（沿用）"; fi
if [ -z "$TOKEN" ]; then
  for f in ${TOKEN_FILE:-} "$HOME/.config/aisc.env" "$HOME/.config/taiwan-stock-news.env"; do
    [ -f "$f" ] || continue
    t="$(read_token "$f")"
    if [ -n "$t" ]; then TOKEN="$t"; SRC="$f"; break; fi
  done
fi
[ -n "$TOKEN" ] || { echo "找不到含 FINMIND_TOKEN 的 env 檔；請用 TOKEN_FILE=<路徑> 指定" >&2; exit 3; }
[[ "$TOKEN" =~ ^[A-Za-z0-9._-]+$ ]] || { echo "token 含非預期字元（不印出），請手動檢查來源檔 $SRC" >&2; exit 3; }
echo "   來源：$SRC（值不印出，長度 ${#TOKEN}）"

# 保留既有代碼（第一段不會清掉第二段寫過的值）
OLD_MTX=""; OLD_NEXT=""
if [ -f "$PAPER_ENV" ]; then
  OLD_MTX="$( ( set +u; . "$PAPER_ENV" >/dev/null 2>&1; printf '%s' "${MTX_SNAPSHOT_ID:-}" ) )"
  OLD_NEXT="$( ( set +u; . "$PAPER_ENV" >/dev/null 2>&1; printf '%s' "${MTX_SNAPSHOT_ID_NEXT:-}" ) )"
fi
MTX="${MTX:-$OLD_MTX}"; MTX_NEXT="${MTX_NEXT:-$OLD_NEXT}"
mkdir -p "$(dirname "$PAPER_ENV")"
( umask 077
  tmp="$(mktemp "$PAPER_ENV.XXXXXX")"
  { printf "FINMIND_TOKEN='%s'\n" "$TOKEN"
    [ -n "$MTX" ]      && printf "MTX_SNAPSHOT_ID='%s'\n" "$MTX"
    [ -n "$MTX_NEXT" ] && printf "MTX_SNAPSHOT_ID_NEXT='%s'\n" "$MTX_NEXT"
    true; } > "$tmp"
  mv "$tmp" "$PAPER_ENV" )
chmod 600 "$PAPER_ENV"
echo "   已寫入 $PAPER_ENV（權限 $(stat -c '%a' "$PAPER_ENV")，cron 由包裝腳本載入）"
unset TOKEN

# ── 3. 測試 ────────────────────────────────────────────────────────
if [ "$SKIP_TESTS" = 1 ]; then
  say "3. 測試：略過（--skip-tests）"
else
  say "3. 測試：python3 paper/test_paper.py $REPO_DIR"
  python3 -c "import pandas, pyarrow, requests" 2>/dev/null || {
    echo "缺 pandas／pyarrow／requests，請先安裝（例：pip3 install pandas pyarrow requests）" >&2; exit 5; }
  if ! ( cd "$REPO_DIR" && python3 paper/test_paper.py "$REPO_DIR" ) 2>&1 | tail -6; then
    echo "測試失敗，停止（未裝 cron）" >&2; exit 5
  fi
fi

# ── 4. probe（第一段）或 5. 裝 cron（第二段）────────────────────────
if [ "$PHASE2" = 0 ]; then
  say "4. probe：列出小台候選 futures_id（需盤中）"
  set +e
  ( set -a; . "$PAPER_ENV"; set +a; cd "$REPO_DIR/paper" && python3 -u paper_runner.py probe ) 2>&1 | mask | python3 -c '
import json, sys
seen = {}
for line in sys.stdin:
    line = line.strip()
    try:
        r = json.loads(line)
    except ValueError:
        print("   ", line); continue
    fid = str(r.get("futures_id", ""))
    seen.setdefault(fid, r)
if not seen:
    print("   probe 沒有回傳任何 MX/MTX/TMF/TX 合約（非盤中或代碼格式不同），請盤中再跑")
    print("   若上面出現「FinMind 失敗: …」（token／權限相關），代表快照端點不接受標頭帶 token，先不要裝 cron，把那行貼回來")
for fid, r in sorted(seen.items()):
    tag = "  <- 小台候選" if ("MTX" in fid or fid.startswith("MX")) else ""
    print(f"   {fid}{tag}")
    print("      " + json.dumps(r, ensure_ascii=False))
'
  set -e
  cat <<EOF

下一步：從上面挑出小台「近月」與「次月」的 futures_id（看 date 是今天、close 合理、成交量大的那筆是近月），再跑：
  bash "$0" --mtx <近月> --mtx-next <次月> --skip-tests
EOF
  exit 0
fi

say "5. 小台代碼：近月 $MTX／次月 $MTX_NEXT；裝 cron"
mkdir -p "$(dirname "$WRAPPER")"
cat > "$WRAPPER" <<EOF
#!/usr/bin/env bash
# paper_cron.sh <plan|run|reconcile> — 由 install_paper.sh 產生；cron 入口，載入 env、遮罩 token 後寫 log
set -uo pipefail
cmd="\${1:?plan|run|reconcile}"
REPO_DIR="$REPO_DIR"; PAPER_ENV="$PAPER_ENV"; LOG="$PAPER_LOG"
[ -f "\$PAPER_ENV" ] && [ "\$(stat -c '%a' "\$PAPER_ENV")" = 600 ] || { echo "[\$(date -u +%FT%TZ)] \$PAPER_ENV 不存在或權限不是 600" >> "\$LOG"; exit 3; }
set -a; . "\$PAPER_ENV"; set +a
mask() { sed -u -E 's/(token=)[^&[:space:]"'"'"']+/\1***/g'; }
{
  echo "[\$(date -u +%FT%TZ)] paper \$cmd 開始"
  case "\$cmd" in
    plan)      cd "\$REPO_DIR/paper" && python3 -u paper_runner.py plan ;;
    run)       cd "\$REPO_DIR/paper" && flock -n /tmp/mtx-paper.lock python3 -u paper_runner.py run ;;
    reconcile) cd "\$REPO_DIR" && git pull -q; cd "\$REPO_DIR/paper" && python3 -u paper_runner.py reconcile ;;
    *) echo "unknown: \$cmd"; exit 2 ;;
  esac
  rc=\$?
  echo "[\$(date -u +%FT%TZ)] paper \$cmd 結束 rc=\$rc"
  exit \$rc
} 2>&1 | mask >> "\$LOG"
exit "\${PIPESTATUS[0]}"
EOF
chmod 700 "$WRAPPER"

# cron 區段：時間已依主機時區換算（見檔頭 host_tz），區段內再明寫 CRON_TZ＝主機時區。
# 支援 CRON_TZ 的 cron（cronie 等）會以它為準、蓋過前面別的 CRON_TZ；不支援的只當成一個環境變數，
# 值等於系統時區、無副作用。區段一律放在 crontab 最後。
BLOCK="# BEGIN paper-runner（install_paper.sh 產生；台北 08:30 plan／08:44 run／09-13 每 10 分 run／22:30 reconcile）
$CRON_TZ_LINE
$H_PLAN * * 1-5 $WRAPPER plan
$H_RUN * * 1-5 $WRAPPER run
$H_LOOP * * 1-5 $WRAPPER run
$H_REC * * 1-5 $WRAPPER reconcile
# END paper-runner"

current="$(crontab -l 2>/dev/null || true)"
nb="$(printf '%s\n' "$current" | grep -c '^# BEGIN paper-runner' || true)"
ne="$(printf '%s\n' "$current" | grep -c '^# END paper-runner' || true)"
if [ "$nb" != "$ne" ] || [ "$nb" -gt 1 ]; then
  echo "crontab 裡 paper-runner 的 BEGIN/END 標記不成對（BEGIN $nb、END $ne），請手動整理；未改動 crontab" >&2; exit 6
fi
# 區段外若有不同時區的 TZ／CRON_TZ 設定，cron 實作行為不一，停下來讓人看
tzlines="$(printf '%s\n' "$current" | sed '/^# BEGIN paper-runner/,/^# END paper-runner/d' \
  | grep -E '^[[:space:]]*(CRON_TZ|TZ)[[:space:]]*=' | grep -vxF "${CRON_TZ_LINE}" | grep -vx "TZ=${CRON_TZ_LINE#CRON_TZ=}" || true)"
if [ -n "$tzlines" ]; then
  echo "crontab 已有其他時區設定，會影響本區段的執行時間；請先確認後再裝。未改動 crontab：" >&2
  printf '%s\n' "$tzlines" | sed 's/^/  /' >&2; exit 6
fi
if [ -n "$current" ]; then
  bak="$HOME/crontab.bak.$(date +%Y%m%d%H%M%S)"
  printf '%s\n' "$current" > "$bak"; chmod 600 "$bak"
  echo "   舊 crontab 備份：$bak"
fi
others="$(printf '%s\n' "$current" | sed '/^# BEGIN paper-runner/,/^# END paper-runner/d')"
{ [ -n "$others" ] && printf '%s\n' "$others"; printf '%s\n' "$BLOCK"; } | crontab -
echo "   $TZNOTE"

# ── 6. 總結 ────────────────────────────────────────────────────────
say "6. 總結"
echo "   兩個小台代碼：MTX_SNAPSHOT_ID=$MTX、MTX_SNAPSHOT_ID_NEXT=$MTX_NEXT"
echo "   log：$PAPER_LOG"
echo "   目前 crontab："
crontab -l | sed 's/^/     /'
NEXT="$(cd "$REPO_DIR/paper" && python3 - "$REPO_DIR" <<'PY'
import datetime as dt, sys
from pathlib import Path
from zoneinfo import ZoneInfo
sys.path.insert(0, str(Path(sys.argv[1]) / "walkforward"))
try:
    from twse_holidays import skip_reason
except ImportError:
    skip_reason = lambda d: "週末" if d.weekday() >= 5 else None
now = dt.datetime.now(ZoneInfo("Asia/Taipei"))
d = now.date() if now.time() < dt.time(8, 30) else now.date() + dt.timedelta(days=1)
while skip_reason(d):
    d += dt.timedelta(days=1)
print(d)
PY
)"
echo "   下個交易日 08:30 會產生：$REPO_DIR/paper/plans/$NEXT.json（同時建立 state/ 目錄；run 之後寫 state/$NEXT.json 與 paper_ledger.csv）"
