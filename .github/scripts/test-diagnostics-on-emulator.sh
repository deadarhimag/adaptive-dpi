#!/usr/bin/env bash
set -euo pipefail

sdk="${ANDROID_HOME:?}/cmdline-tools/latest/bin"
emulator="$ANDROID_HOME/emulator/emulator"
adb="$ANDROID_HOME/platform-tools/adb"
image='system-images;android-34;default;x86_64'
mode="${1:-baseline}"
case "$mode" in
  baseline) avd_name=diagnostics-ci; port=5554; log_dir="${RUNNER_TEMP:?}/tun-ci" ;;
  --extended) avd_name=transport-ci; port=5556; log_dir="${RUNNER_TEMP:?}/tun-ci-extended" ;;
  *) echo "Неизвестный набор Android-тестов: $mode" >&2; exit 2 ;;
esac
serial="emulator-$port"
mkdir -p "$log_dir"
emulator_log="$log_dir/emulator.log"
emulator_pid=
fixture_pid=
extended_log_pid=
long_dial_dir=
long_dial_pipeline_completed=false
tcp_read_pair_dir=
tcp_read_pair_enabled=false
extended_filter_pid=
extended_verifier_failed=false
extended_invocation_started=false
extended_new_projection_ready=false
extended_startup_failure=
tls_dir=
consent_in_progress=false
blackhole_installed=false
blackhole=(-o lo -d 127.0.0.1 -p tcp --dport 39056 --syn -m comment --comment adaptive-tun-connect-ci -j DROP)

fail() {
  echo "::error::$*" >&2
  exit 1
}

extended_annotation_checkout_matches() {
  [[ "$mode" == --extended && "${GITHUB_ACTIONS:-}" == true &&
    "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] &&
    [[ "$(git rev-parse HEAD 2>/dev/null)" == "$GITHUB_SHA" ]]
}

extended_startup_fail() {
  extended_startup_failure=$1
  shift
  if extended_annotation_checkout_matches; then
    printf '%s\n' "$*" >&2
    exit 1
  fi
  fail "$@"
}

capture_consent_diagnostics() {
  timeout 8s "$adb" -s "$serial" logcat -d -t 5000 -v threadtime \
    VpnConsentTest:I VpnConfirm:V VpnDialogs:V VpnService:V Vpn:V ActivityTaskManager:I TestRunner:I '*:S' 2>/dev/null \
    | awk '!/ActivityTaskManager:/ || /org\.adaptivedpi\.android|com\.android\.vpndialogs/' \
    | head -c 131072 > "$log_dir/consent-system.log" || true
  {
    timeout 6s "$adb" -s "$serial" shell dumpsys window windows \
      | grep -E 'Window #[0-9]+ Window|mCurrentFocus=|mFocusedApp=' || true
    timeout 6s "$adb" -s "$serial" shell dumpsys activity activities \
      | grep -E 'mResumedActivity:|topResumedActivity=' || true
  } | head -c 16384 > "$log_dir/consent-foreground.txt" || true

  # Снимок со стороны теста сделан до закрытия Activity. При жёстком тайм-ауте
  # пробуем получить текущее состояние с живого эмулятора.
  local file limit
  for file in consent-screen.jpg consent-windows.xml; do
    limit=524288
    if [[ "$file" == consent-windows.xml ]]; then limit=65536; fi
    if ! timeout 6s "$adb" -s "$serial" exec-out run-as org.adaptivedpi.android \
        cat "cache/vpn-consent-ci/$file" 2>/dev/null | head -c "$((limit + 1))" > "$log_dir/$file" \
        || [[ ! -s "$log_dir/$file" || $(wc -c < "$log_dir/$file") -gt "$limit" ]]; then
      rm -f -- "$log_dir/$file"
    fi
  done
  if [[ ! -s "$log_dir/consent-screen.jpg" ]]; then
    if ! timeout 6s "$adb" -s "$serial" exec-out screencap -p | head -c 8388609 > "$log_dir/consent-screen.png" \
        || [[ ! -s "$log_dir/consent-screen.png" || $(wc -c < "$log_dir/consent-screen.png") -gt 8388608 ]]; then
      rm -f -- "$log_dir/consent-screen.png"
    fi
  fi
  if [[ ! -s "$log_dir/consent-windows.xml" ]] &&
      timeout 8s "$adb" -s "$serial" shell uiautomator dump /data/local/tmp/consent-window.xml >/dev/null 2>&1; then
    # В артефакт попадают только структурные атрибуты, без текста элементов.
    if ! timeout 6s "$adb" -s "$serial" exec-out cat /data/local/tmp/consent-window.xml \
        | head -c 262145 | python3 -c '
import re
import sys
from xml.etree import ElementTree as ET

raw = sys.stdin.buffer.read(262145)
if len(raw) > 262144:
    sys.exit(1)
source = ET.fromstring(raw)
root = ET.Element("hierarchy", capture="after-test")
keys = ("package", "class", "resource-id", "clickable", "enabled", "bounds")
remaining = 96

def copy_nodes(source, destination, depth):
    global remaining
    for node in source.findall("node"):
        if not remaining or depth == 12:
            break
        remaining -= 1
        attrs = {k: re.sub(r"[^a-zA-Z0-9_.:/\[\],$-]", "", node.get(k, "")[:96]) for k in keys}
        copy_nodes(node, ET.SubElement(destination, "node", attrs), depth + 1)

copy_nodes(source, root, 0)
sys.stdout.buffer.write(ET.tostring(root, encoding="utf-8", xml_declaration=True))
' > "$log_dir/consent-windows.xml" 2>/dev/null; then
      rm -f -- "$log_dir/consent-windows.xml"
    fi
    timeout 5s "$adb" -s "$serial" shell rm -f /data/local/tmp/consent-window.xml >/dev/null 2>&1 || true
  fi
}

capture_vpn_journal() {
  local user paths
  if ! user=$(timeout 6s "$adb" -s "$serial" shell am get-current-user | tr -d '\r') ||
      [[ ! "$user" =~ ^[0-9]+$ ]]; then
    echo 'Не удалось определить текущего пользователя Android.'
    return
  fi
  echo "Пользователь Android: $user"
  if ! paths=$(timeout 6s "$adb" -s "$serial" shell pm path --user "$user" org.adaptivedpi.android) ||
      [[ "$paths" != package:* ]]; then
    echo 'Установку APK Adaptive DPI у текущего пользователя подтвердить не удалось.'
    return
  fi
  echo 'APK Adaptive DPI установлен.'
  if ! timeout 10s "$adb" -s "$serial" exec-out run-as org.adaptivedpi.android --user "$user" \
      cat no_backup/vpn-events/journal | head -c 65537 > "$log_dir/vpn-journal.txt" \
      || [[ $(wc -c < "$log_dir/vpn-journal.txt") -gt 65536 ]]; then
    rm -f -- "$log_dir/vpn-journal.txt"
    echo 'Журнал недоступен. См. снимок VpnLifecycleTest в android.log.'
  fi
}

cleanup() {
  local status=$? log_status=0 filter_status=0 log_stop=already_exited annotation=
  local basic_head
  if (( status != 0 )) && [[ "$mode" == baseline && "${GITHUB_ACTIONS:-}" == true &&
      "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] &&
      basic_head=$(git rev-parse HEAD 2>/dev/null) && [[ "$basic_head" == "$GITHUB_SHA" ]]; then
    local basic_stage=unknown
    case "$extended_startup_failure" in
      saf-preflight|vpn-consent|fixture-ready) basic_stage=$extended_startup_failure ;;
    esac
    printf 'Basic failure stage=%s\n' "$basic_stage" >&2 || true
  fi
  if [[ -n "$extended_log_pid" ]]; then
    if kill "$extended_log_pid" 2>/dev/null; then log_stop=requested; fi
    wait "$extended_log_pid" || log_status=$?
    wait "$extended_filter_pid" || filter_status=$?
    printf 'stop=%s\nexit=%s\nfilter=%s\n' "$log_stop" "$log_status" "$filter_status" \
      > "$log_dir/extended-live-log-status.txt" || true
    if (( status != 0 )) && $extended_verifier_failed &&
        [[ "$mode" == --extended && "${GITHUB_ACTIONS:-}" == true &&
          "$log_stop" == requested && "$filter_status" == 0 &&
          ( "$log_status" == 0 || "$log_status" == 143 ) ]]; then
      # Только итог из фиксированных полей. Ошибка диагностики не меняет исход прогона.
      annotation=$(python3 .github/scripts/verify-extended-transport-results.py \
          --failure-annotation "$log_dir/extended-live.log" "$log_dir/extended-instrumentation.log" 2>/dev/null) || annotation=
    fi
  fi
  if [[ -n "$long_dial_dir" ]]; then
    local long_dial_head long_dial_result
    if $long_dial_pipeline_completed &&
        [[ "$mode" == --extended && "${GITHUB_ACTIONS:-}" == true && "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ &&
          "$log_stop" == requested && "$filter_status" == 0 && ( "$log_status" == 0 || "$log_status" == 143 ) ]] &&
        long_dial_head=$(git rev-parse HEAD 2>/dev/null) && [[ "$long_dial_head" == "$GITHUB_SHA" ]] &&
        long_dial_result=$(python3 .github/scripts/verify-extended-transport-results.py \
          --long-dial-witness "$long_dial_dir/witness" "$log_dir/extended-instrumentation.log" 2>/dev/null) &&
        [[ "$long_dial_result" == 'Extended long dial qualification=socketCreated' ]]; then
      printf '%s\n' "$long_dial_result" || true
    fi
    rm -f -- "$long_dial_dir/witness" || true
    rmdir -- "$long_dial_dir" || true
  fi
  if [[ -z "$annotation" ]] && (( status != 0 )) && extended_annotation_checkout_matches; then
    if ! $extended_invocation_started && [[ -z "$extended_log_pid" && ! -e "$log_dir/extended-instrumentation.log" ]]; then
      case "$extended_startup_failure" in
        saf-preflight|vpn-consent|fixture-ready) annotation="classification=startup-failure stage=$extended_startup_failure" ;;
      esac
    elif $extended_invocation_started && $extended_verifier_failed && $extended_new_projection_ready &&
        [[ "$log_stop" == requested && "$filter_status" == 0 &&
          ( "$log_status" == 0 || "$log_status" == 143 ) ]]; then
      annotation=$(python3 -B .github/scripts/project-extended-failure.py "$log_dir" 2>/dev/null) || annotation=
    fi
    annotation=${annotation:-classification=unavailable}
  fi
  if [[ -n "$annotation" ]]; then
    printf '::error title=Extended::%s\n' "$annotation" >&2 || true
  fi
  # Snapshot the flushed fixture milestones before either process is stopped.
  local pair_ready=false
  if (( status != 0 && filter_status == 0 )) && $extended_verifier_failed &&
      [[ "$mode" == --extended && "$log_stop" == requested &&
        ( "$log_status" == 0 || "$log_status" == 143 ) && -n "$tcp_read_pair_dir" && -s "$tcp_read_pair_dir/client.log" ]]; then
    pair_ready=true
  fi
  local pair_head
  if (( status != 0 )) && $extended_verifier_failed &&
      [[ "$mode" == --extended && "${GITHUB_ACTIONS:-}" == true && "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] &&
      pair_head=$(git rev-parse HEAD 2>/dev/null) && [[ "$pair_head" == "$GITHUB_SHA" ]] &&
      [[ "$annotation" == 'method=repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources classification=test-failure stage=tcpReadFully' ]]; then
    local pair_line pair_status=gate-not-produced
    if $pair_ready && $tcp_read_pair_enabled; then
      pair_status=reducer-rejected
      local pair_pattern='^Extended TCP read pair=same-exchange clientOutcome=(eof|timeout|socket|io) fixtureProgress=(request-observed|reply-written fixtureLocalReply=complete|handler-finished fixtureLocalReply=(none|partial|complete) handlerOutcome=(eof|timeout|reset|io|other))$'
      if pair_line=$(python3 .github/scripts/project-extended-tcp-read.py \
          "$tcp_read_pair_dir/client.log" "$fixture_log" --pair-json "$tcp_read_pair_dir/pair.json" 2>/dev/null); then
        case "$pair_line" in
          'Extended TCP read pairStatus=client-unconfirmed') pair_status=client-unconfirmed ;;
          'Extended TCP read pairStatus=fixture-unconfirmed') pair_status=fixture-unconfirmed ;;
          *)
            if [[ "$pair_line" =~ $pair_pattern ]]; then
              printf '%s\n' "$pair_line" || true
              pair_status=
            fi
            ;;
        esac
      fi
    fi
    if [[ -n "$pair_status" ]]; then
      printf 'Extended TCP read pairStatus=%s\n' "$pair_status" || true
    fi
  elif $pair_ready; then
    python3 .github/scripts/project-extended-tcp-read.py \
      "$tcp_read_pair_dir/client.log" "$fixture_log" > "$tcp_read_pair_dir/pair.json" 2>/dev/null || true
  fi
  if (( status != 0 )); then
    printf 'Код выхода шага: %s\n' "$status" > "$log_dir/status.txt"
    if [[ -n "$emulator_pid" ]]; then
      if $consent_in_progress; then
        capture_consent_diagnostics
      fi
      timeout 10s "$adb" devices -l > "$log_dir/adb-devices.txt" 2>&1 || true
      timeout 10s "$adb" -s "$serial" logcat -d -t 5000 -v threadtime \
        TunTransportTest:I AppTransportTest:I VpnLifecycleTest:I AdaptiveHev:I AdaptiveTun:I Vpn:I AndroidRuntime:E TestRunner:I '*:S' \
        > "$log_dir/android.log" 2>&1 || true
      timeout 10s "$adb" -s "$serial" logcat -b main -d -v threadtime RelayWaitDiag:I '*:S' \
        > "$log_dir/relay-wait.log" 2>&1 || true
      capture_vpn_journal > "$log_dir/vpn-journal-status.txt" 2>&1 || true
      echo 'Последние строки журнала эмулятора:' >&2
      sed -i '/Sending adb public key/d; /androidboot\.qemu\.adb\.pubkey=/d' "$emulator_log" || true
      tail -n 100 "$emulator_log" >&2 || true
      echo 'Диагностика инструментального теста:' >&2
      tail -n 100 "$log_dir/android.log" >&2 || true
    fi
  fi
  if [[ -n "$emulator_pid" ]]; then
    kill "$emulator_pid" 2>/dev/null || true
    sed -i '/Sending adb public key/d; /androidboot\.qemu\.adb\.pubkey=/d' "$emulator_log" || true
  fi
  if [[ -n "$fixture_pid" ]]; then
    kill "$fixture_pid" 2>/dev/null || true
  fi
  if $blackhole_installed; then
    sudo iptables -w -nvxL OUTPUT | awk '/adaptive-tun-connect-ci/ {print $1}' > "$log_dir/blocked-syn-count.txt" || true
    sudo iptables -w -D OUTPUT "${blackhole[@]}" || true
  fi
  if [[ -n "$tls_dir" ]]; then
    rm -f -- "$tls_dir/key.pem" "$tls_dir/cert.pem" "$tls_dir/held-tcp-port"
    rmdir -- "$tls_dir"
  fi
}
trap cleanup EXIT

"$sdk/sdkmanager" "emulator" "platform-tools" "$image" || fail "Не удалось установить системный образ $image."
[[ -c /dev/kvm ]] || fail "На runner отсутствует /dev/kvm."
sudo chown "$(id -u)" /dev/kvm || fail "Не удалось настроить доступ к /dev/kvm."
"$emulator" -accel-check || fail "Эмулятору недоступно аппаратное ускорение KVM."

ANDROID_AVD_HOME=$(mktemp -d "$RUNNER_TEMP/diagnostics-avd.XXXXXX")
export ANDROID_AVD_HOME
avd_path="$ANDROID_AVD_HOME/$avd_name.avd"
echo "Создание AVD $avd_name в $ANDROID_AVD_HOME"
if ! "$sdk/avdmanager" --verbose create avd --name "$avd_name" --package "$image" \
    --device medium_phone --path "$avd_path" <<< 'no'; then
  fail "avdmanager не смог создать AVD $avd_name из образа $image."
fi
if [[ ! -s "$ANDROID_AVD_HOME/$avd_name.ini" || ! -s "$avd_path/config.ini" ]]; then
  ls -la "$ANDROID_AVD_HOME" >&2
  fail "avdmanager не записал конфигурацию AVD $avd_name в $ANDROID_AVD_HOME."
fi
df -h "$avd_path" > "$log_dir/disk-space.txt"

avds=$("$emulator" -list-avds) || fail "Эмулятор не смог прочитать каталог AVD $ANDROID_AVD_HOME."
if ! grep -Fxq "$avd_name" <<< "$avds"; then
  printf 'Эмулятор видит следующие AVD:\n%s\n' "$avds" >&2
  fail "Эмулятор не видит AVD $avd_name в $ANDROID_AVD_HOME."
fi

"$emulator" -avd "$avd_name" -port "$port" -no-window -no-audio \
  -no-boot-anim -no-snapshot -gpu swiftshader > "$emulator_log" 2>&1 &
emulator_pid=$!
echo "Ожидание Android на $serial"
deadline=$((SECONDS + 300))
boot_completed=
until [[ "$boot_completed" == 1 ]]; do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then
    status=0
    wait "$emulator_pid" || status=$?
    fail "Эмулятор $avd_name завершился до загрузки Android (код $status)."
  fi
  (( SECONDS < deadline )) || fail "Android на $serial не загрузился за 300 секунд."
  boot_completed=$(timeout 5s "$adb" -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r' || true)
  if [[ "$boot_completed" != 1 ]]; then sleep 2; fi
done

# Сохраняем несколько снимков стеков даже при шумном выводе инструментальных тестов.
timeout 10s "$adb" -s "$serial" logcat -b main -G 2M || echo '::warning::Не удалось увеличить буфер logcat.' >&2
"$adb" -s "$serial" shell input keyevent 82 || fail "ADB не смог разблокировать экран $serial."
# Эмулятор после загрузки перегружен: системный диалог ANR лаунчера перекрывал окно согласия VPN.
"$adb" -s "$serial" shell settings put global hide_error_dialogs 1 || fail "ADB не смог скрыть диалоги ошибок на $serial."
"$adb" -s "$serial" install -r app/build/outputs/apk/debug/app-debug.apk
"$adb" -s "$serial" install -r app/build/outputs/apk/androidTest/debug/app-debug-androidTest.apk
run_saf_preflight() {
  local directory="$log_dir/saf-fixture" process status=0
  mkdir -p "$directory"
  timeout -k 3s 25s "$adb" -s "$serial" shell am instrument -w -r \
    -e class org.adaptivedpi.android.SafFixtureInstrumentedTest \
    org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner \
    > "$directory/instrumentation.log" 2>&1 &
  process=$!
  while kill -0 "$process" 2>/dev/null; do
    if timeout 3s "$adb" -s "$serial" logcat -b crash -d -v brief AndroidRuntime:E '*:S' \
        > "$directory/crash.log" 2>&1 &&
        grep -Eq 'Process: org\.adaptivedpi\.android(\.test)?,' "$directory/crash.log"; then
      kill "$process" 2>/dev/null || true
      wait "$process" 2>/dev/null || true
      extended_startup_fail saf-preflight 'Авария процесса при предварительной проверке SAF. См. saf-fixture/crash.log.'
    fi
    sleep 1
  done
  wait "$process" || status=$?
  timeout 3s "$adb" -s "$serial" logcat -b crash -d -v brief AndroidRuntime:E '*:S' \
    > "$directory/crash.log" 2>&1 || true
  if grep -Eq 'Process: org\.adaptivedpi\.android(\.test)?,' "$directory/crash.log"; then
    extended_startup_fail saf-preflight 'Авария процесса при предварительной проверке SAF. См. saf-fixture/crash.log.'
  fi
  if (( status != 0 )); then
    extended_startup_fail saf-preflight "Не завершился запуск предварительной проверки SAF (код $status). См. saf-fixture/."
  fi
  python3 .github/scripts/verify-extended-transport-results.py --saf-fixture \
    "$directory/instrumentation.log" "$directory/TEST-SafFixture.xml" "$directory/results.json" ||
    extended_startup_fail saf-preflight 'Предварительная проверка SAF не пройдена. См. saf-fixture/.'
}
run_saf_preflight
"$adb" -s "$serial" shell pm grant org.adaptivedpi.android android.permission.POST_NOTIFICATIONS
consent_in_progress=true
timeout 60s "$adb" -s "$serial" shell am instrument -w -r \
  -e class org.adaptivedpi.android.VpnConsentInstrumentedTest#grantsVpnThroughAndroidConfirmationDialog \
  -e verifyFreshVpnConsent true -e captureVpnConsentFailure true \
  org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner \
  | tr -d '\r' | tee "$log_dir/consent.log" || {
  status=$?
  extended_startup_failure=vpn-consent
  exit "$status"
}
grep -Fxq 'OK (1 test)' "$log_dir/consent.log" ||
  extended_startup_fail vpn-consent 'Системный диалог согласия VPN не пройден.'
consent_in_progress=false
# Диалоги ANR скрыты, поэтому ANR приложения проверяется по журналу событий отдельно от лаунчера.
check_app_anr() {
  # Сначала подтверждённое чтение журнала: ошибка ADB не должна выглядеть как "ANR не было".
  local status=0
  timeout 10s "$adb" -s "$serial" logcat -d -b events -s am_anr \
    > "$log_dir/am-anr-events.txt" 2> "$log_dir/am-anr-adb.txt" || status=$?
  if [ "$status" -ne 0 ]; then
    fail "Журнал событий ANR на $serial не прочитан (код $status), вывод ADB в am-anr-adb.txt."
  fi
  # am_anr: (User),(pid),(Package Name),(Flags),(reason) - сравнивается третье поле, а не вся строка.
  awk -v package='org.adaptivedpi.android' '
    / am_anr *: \[/ {
      fields = substr($0, index($0, "[") + 1)
      split(fields, part, ",")
      name = part[3]
      if (name == package || index(name, package ":") == 1) print
    }' "$log_dir/am-anr-events.txt" > "$log_dir/app-anr.txt"
  if [ -s "$log_dir/app-anr.txt" ]; then
    fail "ANR приложения на $serial, подробности в app-anr.txt."
  fi
}
fixture_log="$log_dir/fixture.log"
if [[ "$mode" == --extended ]] &&
    pair_dir=$(mktemp -d "$log_dir/tcp-read-pair.XXXXXXXX") &&
    { : > "$fixture_log"; } 2>/dev/null; then
  tcp_read_pair_dir=$pair_dir
  tcp_read_pair_enabled=true
fi
# 10.0.2.2 в госте — адрес loopback хоста для обоих сценариев TUN.
tls_dir=$(mktemp -d "$RUNNER_TEMP/transport-tls.XXXXXX")
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=10.0.2.2' \
  -addext 'subjectAltName=IP:10.0.2.2' -keyout "$tls_dir/key.pem" -out "$tls_dir/cert.pem" \
  2> "$log_dir/openssl.log"
fixture_certificate=$(openssl x509 -in "$tls_dir/cert.pem" -outform DER | base64 -w0)
fixture_args=()
if [[ "$mode" == --extended ]]; then
  fixture_args+=(--extended --held-tcp-port-file "$tls_dir/held-tcp-port")
fi
python3 scripts/transport-fixture.py --bind 127.0.0.1 "${fixture_args[@]}" \
  --https-certificate "$tls_dir/cert.pem" --https-key "$tls_dir/key.pem" > "$fixture_log" 2>&1 &
fixture_pid=$!
for ((attempt=0; attempt<20; attempt++)); do
  if grep -qx ready "$fixture_log"; then break; fi
  if ! kill -0 "$fixture_pid" 2>/dev/null; then break; fi
  sleep 1
done
if ! grep -qx ready "$fixture_log"; then
  cat "$fixture_log" >&2
  extended_startup_fail fixture-ready "Локальный стенд TCP/UDP/DNS не запустился."
fi
if [[ "$mode" == --extended ]]; then
  # Файл принадлежит этому запуску. Стенд удерживает сокет до конца теста.
  held_port_file="$tls_dir/held-tcp-port"
  if [[ ! -r "$held_port_file" ]] ||
      ! IFS= read -r held_tcp_port < "$held_port_file" ||
      [[ ! "$held_tcp_port" =~ ^[1-9][0-9]{0,4}$ ]] ||
      ! (( held_tcp_port >= 1024 && held_tcp_port <= 65535 &&
        (held_tcp_port < 39052 || held_tcp_port > 39058) )) ||
      ! cmp -s -- "$held_port_file" <(printf '%s\n' "$held_tcp_port") ||
      ! kill -0 "$fixture_pid" 2>/dev/null; then
    fail "Стенд не подтвердил порт сценария held TCP."
  fi
  # Только исходящие SYN к выделенному loopback-порту стенда. Android работает без root.
  sudo iptables -w -I OUTPUT 1 "${blackhole[@]}"
  blackhole_installed=true
  if { : > "$log_dir/repeated-worker-failure.log" && : > "$log_dir/repeated-session-timeouts.log"; } 2>/dev/null; then
    extended_new_projection_ready=true
  fi
  # Сохраняем только структурированные маркеры отказа. Raw logcat и stderr не выгружаются.
  long_dial_nonce=
  long_dial_args=()
  long_dial_file=
  if [[ "${GITHUB_ACTIONS:-}" == true ]] &&
      long_dial_nonce=$(python3 -c 'import secrets; print(secrets.token_hex(16))' 2>/dev/null) &&
      [[ "$long_dial_nonce" =~ ^[0-9a-f]{32}$ ]] &&
      long_dial_dir=$(mktemp -d "$RUNNER_TEMP/long-dial.XXXXXXXX"); then
    long_dial_args=(-e longDialQualification "$long_dial_nonce")
    long_dial_file="$long_dial_dir/witness"
  fi
  tcp_read_client_log=
  if $tcp_read_pair_enabled; then tcp_read_client_log="$tcp_read_pair_dir/client.log"; fi
  exec {extended_log_fd}> >(LC_ALL=C awk -v long_dial_nonce="$long_dial_nonce" -v long_dial_file="$long_dial_file" \
      -v tcp_client="$tcp_read_client_log" -v session_timeout_log="$log_dir/repeated-session-timeouts.log" -v worker_failure_log="$log_dir/repeated-worker-failure.log" '
    BEGIN {
      n = "[0-9]{1,19}"
      b = "(true|false)"
      ordinal = "([0-9]|[1-9][0-9]|1[01][0-9]|12[0-7])"
      tcp_read = "^TCP_READ_CLIENT attempt=" ordinal " outcome=(eof|timeout|socket|io)$"
      iteration = "(warmup|measured)/" n
      upload = "^tcpUpload phase=writeInt failedOrdinal=" n " completedWrites=" n "$"
      # SAMPLES is 281. The failing read can follow 0 through 280 completed reads.
      reads = "([0-9]|[1-9][0-9]|1[0-9][0-9]|2[0-7][0-9]|280)"
      download = "^tcpDownload phase=readInt outcome=(eof|timeout|socket|io) completedReads=" reads "$"
      exchange = "^repeatedSessions (phase=(tcpConnect|tcpWrite|tcpReadFully)|phase=udpReceive kind=(UDP_ECHO|DNS_UDP)) iteration=" iteration " worker=" n " exchange=" n "$"
      prepare = "^raceStop phase=prepareWait mode=(held|blocking) dial=(notStarted|connecting|connected|ioFailure)$"
      stopudp = "^udpStop phase=journal receive=" b " expected=" b " cancelOther=" b " timeout=" b " other=" b " dropped=" b " storageError=" b "$"
      sessionIteration = "(preflight|warmup/[12]|measured/([1-9]|10))"
      sessionTimeout = "^repeatedSessionTimeout (phase=(engineRunning|fixtureRoute|sessionIdle) iteration=" sessionIteration \
        "|phase=(preflightReceiverWait|preflightSnapshot|preflightJournal) iteration=preflight" \
        "|phase=resourceSettle iteration=measured/([1-9]|10)" \
        "|phase=activityCleanupIdle iteration=activity)$"
      workerFailure = "^repeatedWorkerFailure area=(TCP|UDP|DNS) cause=(connect|socketTimeout|eof|socket|io|assertion)$"
      prefix = "^repeatedSessions phase=verifyCounters iteration=" iteration " snapshot="
      counters = prefix "examined sameSession=" b " beforeSessionKnown=" b " lastSessionKnown=" b \
        " tunSent=" n ">" n ":" b " tunReceived=" n ">" n ":" b \
        " payloadSent=" n "==" n ":" b " payloadReceived=" n "==" n ":" b "$"
    }
    /^longDialQualification / {
      key = "longDialQualification nonce=" long_dial_nonce
      if (length(long_dial_file) && index($0, key) == 1 && ++long_dial_count <= 2) {
        print ($0 == key " outcome=socketCreated" ? "socketCreated" : "invalid") > long_dial_file
        fflush(long_dial_file)
      }
      next
    }
    $0 ~ tcp_read {
      if (!length(tcp_client)) next
      if (++paired <= 128) print > tcp_client
      else if (paired == 129) print "overflow" > tcp_client
      fflush(tcp_client)
      next
    }
    $0 ~ upload || $0 ~ download || $0 ~ exchange || $0 ~ prepare || $0 ~ stopudp || $0 ~ (prefix "none$") || $0 ~ counters || $0 ~ sessionTimeout || $0 ~ workerFailure {
      if (++accepted <= 1024) {
        if ($0 ~ sessionTimeout) { print > session_timeout_log; fflush(session_timeout_log) }
        else if ($0 ~ workerFailure) { print > worker_failure_log; fflush(worker_failure_log) }
        else { print; fflush() }
      }
    }
    END { if (accepted > 1024) exit 3 }
  ' > "$log_dir/extended-live.log" 2>/dev/null)
  extended_filter_pid=$!
  timeout -k 3s 550s "$adb" -s "$serial" logcat -b main -T 200 -v raw \
    ExtendedTunTest:E LongDialQual47:E '*:S' >&"$extended_log_fd" 2>/dev/null &
  extended_log_pid=$!
  exec {extended_log_fd}>&-
  extended_invocation_started=true
  timeout 540s "$adb" -s "$serial" shell am instrument -w -r \
    -e class org.adaptivedpi.android.ExtendedTunTransportInstrumentedTest \
    -e pairTcpRead "$tcp_read_pair_enabled" \
    "${long_dial_args[@]}" \
    -e heldTcpPort "$held_tcp_port" \
    -e transportTarget 10.0.2.2 \
    org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner \
    | tr -d '\r' | tee "$log_dir/extended-instrumentation.log"
  long_dial_pipeline_completed=true
  python3 .github/scripts/verify-extended-transport-results.py \
    "$log_dir/extended-instrumentation.log" "$log_dir/TEST-ExtendedTunTransportInstrumentedTest.xml" "$log_dir/results.json" || {
    status=$?
    extended_verifier_failed=true
    exit "$status"
  }
  sudo iptables -w -nvxL OUTPUT | awk '/adaptive-tun-connect-ci/ {print $1}' > "$log_dir/blocked-syn-count.txt"
  grep -Eq '^[1-9][0-9]*$' "$log_dir/blocked-syn-count.txt" || fail 'Стенд не зафиксировал SYN блокируемого connect.'
  timeout 10s "$adb" -s "$serial" logcat -d -t 5000 -v brief AdaptiveTun:I '*:S' \
    > "$log_dir/extended-android.log" || true
  check_app_anr
  exit 0
fi
test_filter=$(python3 .github/scripts/verify-android-test-results.py --filter)
ANDROID_SERIAL="$serial" ./gradlew --no-daemon --no-configuration-cache :app:connectedDebugAndroidTest \
  -Pandroid.injected.androidTest.leaveApksInstalledAfterRun=true \
  -Pandroid.testInstrumentationRunnerArguments.class="$test_filter" \
  -Pandroid.testInstrumentationRunnerArguments.transportTarget=10.0.2.2 \
  -Pandroid.testInstrumentationRunnerArguments.transportCertificate="$fixture_certificate" \
  -Pandroid.testInstrumentationRunnerArguments.requireTransportFixture=true \
  2>&1 | tee "$log_dir/gradle-tests.log"
python3 .github/scripts/verify-android-test-results.py app/build/outputs/androidTest-results/connected \
  "$log_dir/consent.log" "$log_dir/results.json"
timeout 10s "$adb" -s "$serial" logcat -d -t 5000 -v brief TunTransportTest:I AppTransportTest:I AdaptiveTun:I KernelCaps:I '*:S' || true
check_app_anr
bash .github/scripts/test-vpn-process-recovery.sh "$serial" "$log_dir/process-recovery"
check_app_anr
