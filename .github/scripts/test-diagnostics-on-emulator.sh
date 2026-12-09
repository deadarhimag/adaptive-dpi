#!/usr/bin/env bash
set -euo pipefail

sdk="${ANDROID_HOME:?}/cmdline-tools/latest/bin"
emulator="$ANDROID_HOME/emulator/emulator"
adb="$ANDROID_HOME/platform-tools/adb"
image='system-images;android-34;default;x86_64'
mode="${1:-baseline}"
case "$mode" in
  baseline) avd_name=diagnostics-ci; port=5554; log_dir="${RUNNER_TEMP:?}/tun-ci" ;;
  --scope) avd_name=diagnostics-ci; port=5554; log_dir="${RUNNER_TEMP:?}/tun-ci-scope" ;;
  --extended) avd_name=transport-ci; port=5556; log_dir="${RUNNER_TEMP:?}/tun-ci-extended" ;;
  *) echo "Неизвестный набор Android-тестов: $mode" >&2; exit 2 ;;
esac
serial="emulator-$port"
mkdir -p "$log_dir"
emulator_log="$log_dir/emulator.log"
emulator_pid=
fixture_pid=
tls_dir=
avd_dir=
consent_in_progress=false
blackhole_installed=false

fail() {
  echo "::error::$*" >&2
  exit 1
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

# Jobspecs refer to children of this shell. A reused PID is never a signal target.
owned_emulator() { exec "$emulator" "$@"; }
owned_fixture() { exec python3 "$@"; }

owned_live() {
  grep -Fxq "$1" < <(jobs -pr; jobs -ps)
}

stop_owned() {
  local name=$1 pid=$2 deadline=$((SECONDS + 12)) status=0
  if owned_live "$pid"; then
    if ! kill -TERM "%?$name" 2>/dev/null && owned_live "$pid"; then
      printf '%s signal_failed\n' "$name"
      return 1
    fi
    while owned_live "$pid"; do
      if (( SECONDS >= deadline )); then
        printf '%s timeout\n' "$name"
        return 1
      fi
      sleep 0.1
    done
  fi
  wait "$pid" || status=$?
  printf '%s exited %s\n' "$name" "$status"
  (( status != 127 ))
}

await_avd_absence() {
  local deadline=$((SECONDS + 8)) devices
  while (( SECONDS < deadline )); do
    devices=$(timeout 2s "$adb" devices) || return 1
    if ! grep -Eq "^$serial[[:space:]]" <<< "$devices"; then
      return 0
    fi
    sleep 0.1
  done
  return 1
}

capture_blocked_syn() {
  sudo -n iptables -w 5 -nvxL OUTPUT |
    awk -v tag="$blackhole_tag" '$(NF-1) == tag { count++; packets = $1 }
      END { if (count != 1) exit 2; print packets }'
}

cleanup() {
  local status=$? released=0 rules avd_released=true
  set +e
  if (( status != 0 )); then
    printf 'Код выхода шага: %s\n' "$status" > "$log_dir/status.txt"
    if [[ -n "$emulator_pid" ]]; then
      if $consent_in_progress; then
        capture_consent_diagnostics
      fi
      timeout 10s "$adb" devices -l > "$log_dir/adb-devices.txt" 2>&1 || true
      timeout 10s "$adb" -s "$serial" logcat -d -t 5000 -v threadtime \
        TunTransportTest:I AppTransportTest:I ExtendedTunTest:I VpnLifecycleTest:I AdaptiveHev:I AdaptiveTun:I Vpn:I AndroidRuntime:E TestRunner:I '*:S' \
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
  {
    printf 'test_status %s\n' "$status"
    if [[ -n "$fixture_pid" ]]; then
      stop_owned owned_fixture "$fixture_pid" || released=1
      if grep -qx ready "$fixture_log"; then
        grep -Fx 'FIXTURE_RELEASE closed' "$fixture_log" || released=1
      fi
    fi
    if [[ -n "$emulator_pid" ]]; then
      if stop_owned owned_emulator "$emulator_pid" && await_avd_absence; then
        echo 'avd absent'
      else
        echo 'avd release_unconfirmed'
        avd_released=false
        released=1
      fi
      sed -i '/Sending adb public key/d; /androidboot\.qemu\.adb\.pubkey=/d' "$emulator_log" || released=1
    fi
    if $blackhole_installed; then
      if [[ ! -s "$log_dir/blocked-syn-count.txt" ]]; then
        capture_blocked_syn > "$log_dir/blocked-syn-count.txt" || echo 'blocked_syn_count unavailable'
      fi
      sudo -n iptables -w 5 -D OUTPUT "${blackhole[@]}" || released=1
      if rules=$(sudo -n iptables -w 5 -S OUTPUT) && ! grep -Fq -- "$blackhole_tag" <<< "$rules"; then
        echo 'blocked_syn_rule absent'
      else
        echo 'blocked_syn_rule release_unconfirmed'
        released=1
      fi
    fi
    if [[ -n "$tls_dir" ]]; then
      rm -f -- "$tls_dir/key.pem" "$tls_dir/cert.pem" || released=1
      rmdir -- "$tls_dir" || released=1
    fi
    if [[ -n "$avd_dir" ]] && $avd_released; then
      rm -rf -- "$avd_dir" || released=1
    fi
    printf 'cleanup_status %s\n' "$released"
  } > "$log_dir/release.txt" 2>&1
  if (( status != 0 )); then exit "$status"; fi
  exit "$released"
}
trap cleanup EXIT

[[ -c /dev/kvm ]] || fail "На runner отсутствует /dev/kvm."
if [[ "${ADAPTIVE_REQUIRE_PREINSTALLED_SDK:-0}" == 1 ]]; then
  [[ -x "$emulator" && -x "$adb" && -x "$sdk/avdmanager" &&
     -r "$ANDROID_HOME/system-images/android-34/default/x86_64/package.xml" &&
     -r /dev/kvm && -w /dev/kvm ]] || fail 'Требуются установленный API 34 и действующий доступ к KVM.'
else
  "$sdk/sdkmanager" "emulator" "platform-tools" "$image" || fail "Не удалось установить системный образ $image."
  sudo chown "$(id -u)" /dev/kvm || fail "Не удалось настроить доступ к /dev/kvm."
fi
"$emulator" -accel-check || fail "Эмулятору недоступно аппаратное ускорение KVM."

devices=$(timeout 8s "$adb" devices) || fail 'Недоступна проверка занятости AVD.'
if grep -Eq "^$serial[[:space:]]" <<< "$devices"; then
  fail 'Тестовый serial уже занят, прежний AVD не принадлежит этому запуску.'
fi
avd_dir=$(mktemp -d "$RUNNER_TEMP/diagnostics-avd.XXXXXX")
ANDROID_AVD_HOME="$avd_dir"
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

owned_emulator -avd "$avd_name" -port "$port" -no-window -no-audio \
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
      fail 'Авария процесса при предварительной проверке SAF. См. saf-fixture/crash.log.'
    fi
    sleep 1
  done
  wait "$process" || status=$?
  timeout 3s "$adb" -s "$serial" logcat -b crash -d -v brief AndroidRuntime:E '*:S' \
    > "$directory/crash.log" 2>&1 || true
  if grep -Eq 'Process: org\.adaptivedpi\.android(\.test)?,' "$directory/crash.log"; then
    fail 'Авария процесса при предварительной проверке SAF. См. saf-fixture/crash.log.'
  fi
  if (( status != 0 )); then
    fail "Не завершился запуск предварительной проверки SAF (код $status). См. saf-fixture/."
  fi
  python3 .github/scripts/verify-extended-transport-results.py --saf-fixture \
    "$directory/instrumentation.log" "$directory/TEST-SafFixture.xml" "$directory/results.json" ||
    fail 'Предварительная проверка SAF не пройдена. См. saf-fixture/.'
}
if [[ "$mode" != --scope ]]; then run_saf_preflight; fi
"$adb" -s "$serial" shell pm grant org.adaptivedpi.android android.permission.POST_NOTIFICATIONS
consent_in_progress=true
timeout 60s "$adb" -s "$serial" shell am instrument -w -r \
  -e class org.adaptivedpi.android.VpnConsentInstrumentedTest#grantsVpnThroughAndroidConfirmationDialog \
  -e verifyFreshVpnConsent true -e captureVpnConsentFailure true \
  org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner \
  | tr -d '\r' | tee "$log_dir/consent.log"
grep -Fxq 'OK (1 test)' "$log_dir/consent.log" || fail 'Системный диалог согласия VPN не пройден.'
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
# 10.0.2.2 в госте — адрес loopback хоста для обоих сценариев TUN.
tls_dir=$(mktemp -d "$RUNNER_TEMP/transport-tls.XXXXXX")
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=10.0.2.2' \
  -addext 'subjectAltName=IP:10.0.2.2' -keyout "$tls_dir/key.pem" -out "$tls_dir/cert.pem" \
  2> "$log_dir/openssl.log"
fixture_certificate=$(openssl x509 -in "$tls_dir/cert.pem" -outform DER | base64 -w0)
fixture_args=()
if [[ "$mode" == --extended ]]; then
  fixture_args+=(--extended)
else
  fixture_args+=(--trace-tcp --scope-probes)
fi
owned_fixture scripts/transport-fixture.py --bind 127.0.0.1 "${fixture_args[@]}" \
  --https-certificate "$tls_dir/cert.pem" --https-key "$tls_dir/key.pem" > "$fixture_log" 2>&1 &
fixture_pid=$!
for ((attempt=0; attempt<20; attempt++)); do
  if grep -qx ready "$fixture_log"; then break; fi
  if ! kill -0 "$fixture_pid" 2>/dev/null; then break; fi
  sleep 1
done
if ! grep -qx ready "$fixture_log" || ! owned_live "$fixture_pid"; then
  cat "$fixture_log" >&2
  fail "Локальный стенд TCP/UDP/DNS не запустился."
fi
if [[ "$mode" == --extended ]]; then
  # Только исходящие SYN к выделенному loopback-порту стенда. Android работает без root.
  mapfile -t counter_ports < <(awk '/^COUNTER_PORT / {print $2}' "$fixture_log")
  (( ${#counter_ports[@]} == 1 )) || fail 'Требуется единственная квитанция порта счётчика.'
  counter_port="${counter_ports[0]}"
  [[ "$counter_port" =~ ^[1-9][0-9]{0,4}$ ]] &&
    (( counter_port <= 65535 && counter_port != 39056 )) || fail 'Недопустимый порт счётчика.'
  blackhole_tag="adaptive-tun-connect-ci-${tls_dir##*.}"
  blackhole=(-o lo -d 127.0.0.1 -p tcp --dport 39056 --syn -m comment --comment "$blackhole_tag" -j DROP)
  sudo -n iptables -w 5 -I OUTPUT 1 "${blackhole[@]}"
  blackhole_installed=true
  extended_status=0
  timeout 540s "$adb" -s "$serial" shell am instrument -w -r \
    -e class org.adaptivedpi.android.ExtendedTunTransportInstrumentedTest \
    -e transportTarget 10.0.2.2 -e fixtureCounterPort "$counter_port" \
    org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner \
    | tr -d '\r' | tee "$log_dir/extended-instrumentation.log" || extended_status=$?
  syn_status=0
  capture_blocked_syn > "$log_dir/blocked-syn-count.txt" || syn_status=$?
  if (( extended_status != 0 )); then exit "$extended_status"; fi
  python3 .github/scripts/verify-extended-transport-results.py \
    "$log_dir/extended-instrumentation.log" "$log_dir/TEST-ExtendedTunTransportInstrumentedTest.xml" "$log_dir/results.json"
  (( syn_status == 0 )) && grep -Exq '^[1-9][0-9]*$' "$log_dir/blocked-syn-count.txt" || fail 'Стенд не зафиксировал SYN блокируемого connect.'
  timeout 10s "$adb" -s "$serial" logcat -d -t 5000 -v brief ExtendedTunTest:I AdaptiveTun:I '*:S' \
    > "$log_dir/extended-android.log" || true
  check_app_anr
  exit 0
fi
if [[ "$mode" == baseline ]]; then
  test_filter=$(python3 .github/scripts/verify-android-test-results.py --filter)
  gradle_args=()
  if [[ "${ADAPTIVE_CI_GRADLE_OFFLINE:-false}" == true ]]; then gradle_args+=(--offline); fi
  ANDROID_SERIAL="$serial" ./gradlew --no-daemon --no-configuration-cache "${gradle_args[@]}" :app:connectedDebugAndroidTest \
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

  # Маркер относится только к исходному набору этого AVD.
  if [[ -n "${GITHUB_OUTPUT:-}" ]]; then
    printf 'original_complete=true\n' >> "$GITHUB_OUTPUT"
  fi
fi

# Отдельный набор на том же базовом AVD, после завершения проверки восстановления VPN.
scope_dir="$log_dir/application-scope"
mkdir -p "$scope_dir"
scope_filter=$(python3 .github/scripts/verify-extended-transport-results.py --scope-filter)
[[ -n "$fixture_certificate" ]] && kill -0 "$fixture_pid" || fail 'Стенд изоляции приложений недоступен.'
scope_status=0
timeout 260s "$adb" -s "$serial" shell am instrument -w -r \
  -e class "$scope_filter" -e scopeProbeFixture true -e scopeTraceFixture true -e transportTarget 10.0.2.2 \
  -e transportCertificate "$fixture_certificate" -e requireTransportFixture true \
  org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner \
  | tr -d '\r' | tee "$scope_dir/instrumentation.log" || scope_status=$?
uid_log_status=0
timeout 10s "$adb" -s "$serial" logcat -d -t 5000 -v brief AppTransportTest:I '*:S' > "$scope_dir/uid-attribution.log" ||
  uid_log_status=$?
# Preserve an empty or partial fixture trace on failure for portable diagnosis.
awk '/^TCP_EVENT / && /"attempt":/' "$fixture_log" > "$scope_dir/fixture-trace.log"
if (( scope_status != 0 )); then exit "$scope_status"; fi
(( uid_log_status == 0 )) || fail 'Первичная квитанция UID недоступна.'
python3 .github/scripts/verify-extended-transport-results.py \
  --application-scope-fixture "$scope_dir/fixture-trace.log" --application-scope-uid "$scope_dir/uid-attribution.log" \
  "$scope_dir/instrumentation.log" \
  "$scope_dir/TEST-ApplicationScope.xml" "$scope_dir/results.json"
check_app_anr
