#!/usr/bin/env bash
# install_obs_shadow.sh 的離線測試：用假的 crontab 指令與暫存 HOME，不碰真的 crontab、不連網。
#   bash paper/test_install_obs_shadow.sh
set -uo pipefail
HERE="$(cd "$(dirname "$0")" && pwd)"; REPO="$(dirname "$HERE")"
T="$(mktemp -d)"; trap 'rm -rf "$T"' EXIT
mkdir -p "$T/home/.config" "$T/bin"
cat > "$T/bin/crontab" <<'EOS'
#!/usr/bin/env bash
if [ -n "${FAKE_CRON_FAIL:-}" ]; then echo "crontab: permission denied" >&2; exit 1; fi
if [ "${1:-}" = "-l" ]; then [ -f "$FAKE_CRON" ] && cat "$FAKE_CRON" || { echo "no crontab for user" >&2; exit 1; }
elif [ "${1:-}" = "-" ]; then cat > "$FAKE_CRON"; else exit 2; fi
EOS
chmod +x "$T/bin/crontab"
printf "FINMIND_TOKEN='s3cr3tTOKENvalue'\n" > "$T/home/.config/paper.env"; chmod 600 "$T/home/.config/paper.env"
export FAKE_CRON="$T/cron.txt"
inst() { env HOME="$T/home" PATH="$T/bin:$PATH" REPO_DIR="$REPO" OBS_LOG="$T/obs.log" OBS_HOST_TZ="${TZNAME:-UTC}" bash "$HERE/install_obs_shadow.sh" "$@"; }
n=0; fail() { echo "FAIL: $*" >&2; exit 1; }; ok() { n=$((n+1)); }
seed() { cat > "$FAKE_CRON" <<'EOS'
MAILTO=""
5 1 * * * /usr/bin/true  # 這行提到 obs-shadow 只是註解
# BEGIN paper-runner（install_paper.sh 產生）
CRON_TZ=UTC
30 0 * * 1-5 /root/.local/bin/paper_cron.sh plan
# END paper-runner
# BEGIN cp2-shadow（install_cp2_shadow.sh 產生；台北 23:20、一到五，CP2 影子紀錄，只記錄不下單）
CRON_TZ=UTC
20 15 * * 1-5 /root/.local/bin/cp2_shadow_cron.sh
# END cp2-shadow
# BEGIN obs-shadow-v2（別的區段，不能被動到）
1 2 * * * /usr/bin/true
# END obs-shadow-v2
EOS
}

# 1. 安裝：其他行逐字不變，多出一個區段，時間是 UTC 15:35 一到五
seed; cp "$FAKE_CRON" "$T/orig"
out="$(inst --no-first-run 2>&1)" || fail "install rc: $out"
head -n "$(wc -l < "$T/orig")" "$FAKE_CRON" | cmp -s - "$T/orig" || fail "其他行被改動"
grep -qx "35 15 \* \* 1-5 $T/home/.local/bin/obs_shadow_cron.sh" "$FAKE_CRON" || fail "cron 行不對"
[ "$(grep -c '^# BEGIN obs-shadow（' "$FAKE_CRON")" = 1 ] || fail "區段數"; ok
# 2. 重裝不重複
inst --no-first-run >/dev/null 2>&1 || fail "reinstall"
[ "$(grep -c '^# BEGIN obs-shadow（' "$FAKE_CRON")" = 1 ] && [ "$(grep -c 'obs_shadow_cron.sh' "$FAKE_CRON")" = 1 ] || fail "重裝後重複"; ok
# 3. token 不外洩；包裝腳本語法正確、權限 700
printf '%s' "$out" | grep -q 's3cr3tTOKENvalue' && fail "token 出現在輸出"
grep -rq 's3cr3tTOKENvalue' "$T/home/.local" "$FAKE_CRON" && fail "token 寫進檔案"
bash -n "$T/home/.local/bin/obs_shadow_cron.sh" || fail "wrapper 語法"
[ "$(stat -c '%a' "$T/home/.local/bin/obs_shadow_cron.sh")" = 700 ] || fail "wrapper 權限"; ok
# 4. 移除：回到原樣
inst --uninstall >/dev/null 2>&1 || fail "uninstall"
cmp -s "$FAKE_CRON" "$T/orig" || fail "移除後和原本不同"; ok
# 5. 台北時區、空 crontab
rm -f "$FAKE_CRON"; TZNAME=Asia/Taipei inst --no-first-run >/dev/null 2>&1 || fail "taipei install"
grep -qx "CRON_TZ=Asia/Taipei" "$FAKE_CRON" && grep -q '^35 23 \* \* 1-5 ' "$FAKE_CRON" || fail "台北時間不對"
[ "$(wc -l < "$FAKE_CRON")" = 4 ] || fail "空 crontab 應只有 4 行"; ok
# 6. 不支援的時區、別的 CRON_TZ、權限不對、標記錯亂、crontab -l 失敗 → 都不改 crontab
check_untouched() { # $1=描述，其餘=指令
  local d="$1"; shift; cp "$FAKE_CRON" "$T/before"; rm -rf "$T/home/.local"
  if "$@" >/dev/null 2>&1; then fail "$d：應該失敗"; fi
  cmp -s "$FAKE_CRON" "$T/before" || fail "$d：crontab 被改了"
  [ ! -e "$T/home/.local/bin/obs_shadow_cron.sh" ] || fail "$d：不該寫包裝腳本"; ok
}
seed
TZNAME=America/New_York check_untouched "時區" inst --no-first-run
printf 'CRON_TZ=Asia/Tokyo\n' >> "$FAKE_CRON"; check_untouched "別的 CRON_TZ" inst --no-first-run
seed; chmod 644 "$T/home/.config/paper.env"; check_untouched "env 權限" inst --no-first-run; chmod 600 "$T/home/.config/paper.env"
seed; printf '# END obs-shadow\n# BEGIN paper-runner2\n9 9 * * * x\n# BEGIN obs-shadow（x）\n' >> "$FAKE_CRON"; check_untouched "END 在 BEGIN 前" inst --no-first-run
check_untouched "END 在 BEGIN 前（移除）" inst --uninstall
seed; printf '# BEGIN obs-shadow（x）\n' >> "$FAKE_CRON"; check_untouched "只有 BEGIN" inst --no-first-run
seed; FAKE_CRON_FAIL=1 check_untouched "crontab -l 失敗" env FAKE_CRON_FAIL=1 HOME="$T/home" PATH="$T/bin:$PATH" REPO_DIR="$REPO" OBS_LOG="$T/obs.log" OBS_HOST_TZ=UTC bash "$HERE/install_obs_shadow.sh" --no-first-run
# 7. crontab -l 成功但在 stderr 印警告：警告不能被寫進 crontab
cat > "$T/bin/crontab" <<'EOS'
#!/usr/bin/env bash
if [ "${1:-}" = "-l" ]; then echo "warning: something noisy" >&2; cat "$FAKE_CRON"; elif [ "${1:-}" = "-" ]; then cat > "$FAKE_CRON"; else exit 2; fi
EOS
seed; cp "$FAKE_CRON" "$T/orig"
inst --no-first-run >/dev/null 2>&1 || fail "noisy install"
grep -q 'something noisy' "$FAKE_CRON" && fail "stderr 警告被寫進 crontab"
inst --uninstall >/dev/null 2>&1 || fail "noisy uninstall"
cmp -s "$FAKE_CRON" "$T/orig" || fail "noisy：移除後和原本不同"; ok
# 8. 別的 obs-shadow-v2 區段在安裝與移除後都還在
grep -q '^# BEGIN obs-shadow-v2' "$FAKE_CRON" && grep -q '^# END obs-shadow-v2' "$FAKE_CRON" || fail "v2 區段被動到"; ok
# 9. 既有的 cp2-shadow 與 paper-runner 區段逐字還在
grep -qx '20 15 \* \* 1-5 /root/.local/bin/cp2_shadow_cron.sh' "$FAKE_CRON" && grep -q '^# BEGIN cp2-shadow（' "$FAKE_CRON" && grep -q 'paper_cron.sh plan' "$FAKE_CRON" || fail "cp2-shadow 或 paper-runner 被動到"; ok
echo "$n 項安裝測試通過"
