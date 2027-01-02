#!/usr/bin/env bash
set -euo pipefail

mode="${1:-baseline}"
ci_runner_area=
ci_runner_stage=setup
ci_runner_reported=false
ci_runner_progress() {
  if [[ -n "$ci_runner_area" ]] && declare -F ci_progress >/dev/null; then
    ci_progress "$ci_runner_area" "$@"
  fi
}
ci_runner_transition() {
  ci_runner_progress done "$ci_runner_stage"
  ci_runner_stage=$1
  ci_runner_progress start "$ci_runner_stage" "${2:-}"
}
ci_runner_fail() {
  ci_runner_reported=true
  ci_runner_progress failure "$1"
}
ci_runner_cleanup_failure() {
  if (( $1 == 0 )); then
    ci_runner_progress failure cleanup
  else
    ci_runner_progress secondary cleanup
  fi
}
ci_runner_finish() {
  if (( $1 == 0 )); then
    ci_runner_progress finish-pass run
  else
    ci_runner_progress finish-fail run
  fi
}
case "$mode" in
  baseline) ci_runner_area=basic ;;
  --scope) ci_runner_area=scope ;;
  --extended) ci_runner_area=extended ;;
  --d01) ci_runner_area=d01-runner ;;
esac
if [[ -f .github/scripts/ci-progress.sh ]]; then
  source .github/scripts/ci-progress.sh
  if [[ -n "$ci_runner_area" ]]; then
    ci_progress_enable_checks
    ci_runner_progress start run
    ci_runner_progress start setup
  fi
fi
android_failure_phase=setup
basic_failure_operation=
basic_phase_output=
extended_phase_output=
if [[ "$mode" == --extended && "${GITHUB_ACTIONS:-}" == true ]]; then
  # The workflow owns this step output. Child tools only receive the existing logs.
  extended_phase_output=${GITHUB_OUTPUT:-}
  unset GITHUB_OUTPUT
elif [[ "$mode" == baseline && "${GITHUB_ACTIONS:-}" == true ]]; then
  basic_phase_output=${GITHUB_OUTPUT:-}
  unset GITHUB_OUTPUT
fi

report_android_failure_phase() {
  local status=$1 phase=$2 head connected_kind
  if (( status == 0 )) || [[ "$mode" != baseline && "$mode" != --extended ]]; then
    return 0
  fi
  case "$phase" in
    setup|saf-preflight|vpn-consent|fixture-setup|instrumentation|verification|post-verification|resource-release) ;;
    *) return 0 ;;
  esac
  if [[ "${GITHUB_ACTIONS:-}" == true && "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] &&
      head=$(git rev-parse HEAD 2>/dev/null) && [[ "$head" == "$GITHUB_SHA" ]]; then
    printf 'Android CI failure phase=%s\n' "$phase" >&2 || true
    if [[ -n "$basic_phase_output" ]]; then
      { printf 'basic_failure_phase=%s\n' "$phase" >> "$basic_phase_output"; } 2>/dev/null || true
      if [[ "$phase" == instrumentation ]]; then
        case "$basic_failure_operation" in
          filter|gradle|tee)
            { printf 'basic_failure_operation=%s\n' "$basic_failure_operation" >> "$basic_phase_output"; } 2>/dev/null || true
            ;;
        esac
        if [[ "$basic_failure_operation" == gradle ]] &&
            connected_kind=$(python3 -B .github/scripts/verify-android-test-results.py --connected-failure-kind \
              app/build/outputs/androidTest-results/connected 2>/dev/null); then
          if [[ "$connected_kind" =~ ^(no-junit|junit-test-failed(-(export|other|both)-(failure|error|mixed))?)$ ]]; then
            { printf 'basic_gradle_result=%s\n' "$connected_kind" >> "$basic_phase_output"; } 2>/dev/null || true
          fi
        fi
      elif [[ "$phase" == post-verification ]]; then
        case "$basic_failure_operation" in
          first-anr-check|process-recovery|second-anr-check)
            { printf 'basic_failure_operation=%s\n' "$basic_failure_operation" >> "$basic_phase_output"; } 2>/dev/null || true
            ;;
        esac
      fi
    fi
    if [[ -n "$extended_phase_output" && "$phase" != resource-release ]]; then
      { printf 'extended_failure_phase=%s\n' "$phase" >> "$extended_phase_output"; } 2>/dev/null || true
    fi
  fi
}

report_basic_failure_stage() {
  local status=$1 basic_head
  if (( status != 0 )) && [[ "$mode" == baseline && "${GITHUB_ACTIONS:-}" == true &&
      "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] &&
      basic_head=$(git rev-parse HEAD 2>/dev/null) && [[ "$basic_head" == "$GITHUB_SHA" ]]; then
    local basic_stage=unknown
    case "${extended_startup_failure:-}" in
      saf-preflight|vpn-consent|fixture-ready) basic_stage=$extended_startup_failure ;;
    esac
    printf 'Basic failure stage=%s\n' "$basic_stage" >&2 || true
  fi
}

if [[ "$mode" == baseline || "$mode" == --extended || "$mode" == --scope || "$mode" == --d01 ]]; then
  trap 'status=$?; if (( status != 0 )); then ci_runner_fail "$ci_runner_stage"; fi; ci_runner_finish "$status"; report_android_failure_phase "$status" "$android_failure_phase"; report_basic_failure_stage "$status"; exit "$status"' EXIT
fi

sdk="${ANDROID_HOME:?}/cmdline-tools/latest/bin"
emulator="$ANDROID_HOME/emulator/emulator"
adb="$ANDROID_HOME/platform-tools/adb"
image='system-images;android-34;default;x86_64'
readonly fixture_transport_host='10.0.2.2'
d01_dir=
d01_instrument_pid=
extended_observer_pid=
d01_avd_dir=
scope_avd_dir=
qualification_avd_dir=
qualification_dispatched=false
qualification_progress_area=
case "$mode:${ADAPTIVE_HOSTED_EXPORT_SCENARIO:-}" in
  --export-qualification:session) qualification_progress_area=hosted-session ;;
  --export-qualification:diagnostics) qualification_progress_area=hosted-export ;;
esac
qualification_progress() {
  if [[ -n "$qualification_progress_area" ]] && declare -F ci_progress >/dev/null; then
    ci_progress "$qualification_progress_area" "$@"
  fi
}
basic_avd_dir=
basic_release=false
case "$mode" in
  baseline) avd_name=diagnostics-ci; port=5554; log_dir="${RUNNER_TEMP:?}/tun-ci" ;;
  --extended) avd_name=transport-ci; port=5556; log_dir="${RUNNER_TEMP:?}/tun-ci-extended" ;;
  --scope) avd_name=application-scope-ci; port=5560; log_dir="${ADAPTIVE_SCOPE_RESULTS_DIR:?}" ;;
  --blocking-admission|--appearance-qualification)
    avd_name=addressed-qualification-ci
    port=5558
    if [[ "$mode" == --blocking-admission ]]; then
      log_dir="${ADAPTIVE_BLOCKING_RESULTS_DIR:?}"
    else
      log_dir="${ADAPTIVE_APPEARANCE_DIR:?}"
    fi
    ;;
  --export-qualification)
    avd_name=addressed-qualification-ci
    port=5558
    log_dir="${ADAPTIVE_EXPORT_QUALIFICATION_DIR:?}"
    ;;
  --d01)
    avd_name=d01-ci
    port=5558
    d01_dir=$(mktemp -d "${RUNNER_TEMP:?}/d01-private.XXXXXXXX")
    log_dir="$d01_dir"
    ;;
  *) echo "Неизвестный набор Android-тестов: $mode" >&2; exit 2 ;;
esac
serial="emulator-$port"
if [[ "$mode" == baseline && "${ADAPTIVE_CI_VERIFY_BASIC_RELEASE:-false}" == true ]]; then
  basic_release=true
  [[ ! -e "$log_dir/release.txt" && ! -L "$log_dir/release.txt" ]] || {
    echo 'Квитанция Basic уже существует.' >&2
    exit 1
  }
fi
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

repeated_origin_checkout_matches() {
  local head_sha
  [[ "$mode" == --extended && "${GITHUB_ACTIONS:-}" == true &&
    "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] &&
    head_sha=$(git rev-parse HEAD 2>/dev/null) &&
    [[ "$head_sha" == "$GITHUB_SHA" ]]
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

confirm_d01_teardown() {
  local original_status=$1 pid attempt running adb_result
  d01_teardown_stage=producer-scope
  [[ "$serial" == emulator-5556 && ! -e "$D01_HANDOFF/extended-teardown" ]] || return 1
  d01_teardown_stage=owned-processes
  for pid in "$emulator_pid" "$fixture_pid"; do
    [[ -n "$pid" ]] || continue
    for ((attempt=0; attempt<40; attempt++)); do
      running=$(jobs -pr && jobs -ps) || return 1
      if [[ $'\n'$running$'\n' != *$'\n'"$pid"$'\n'* ]] && ! kill -0 "$pid" 2>/dev/null; then break; fi
      sleep 0.1
    done
    running=$(jobs -pr && jobs -ps) || return 1
    [[ $'\n'$running$'\n' != *$'\n'"$pid"$'\n'* ]] && ! kill -0 "$pid" 2>/dev/null || return 1
    wait "$pid" 2>/dev/null || true
  done
  adb_result=$(bash .github/scripts/check-d01-runner-idle.sh --wait-for-extended-serial) || {
    d01_teardown_stage=$adb_result
    return 1
  }
  d01_teardown_stage=adb-invalid
  [[ "$adb_result" == adb-absent || "$adb_result" == adb-disappeared ]] || return 1
  d01_teardown_stage=receipt-write
  printf '%s\n' "serial=$serial" "emulatorPid=${emulator_pid:-none}" \
    "fixturePid=${fixture_pid:-none}" "extendedExit=$original_status" "adb=$adb_result" > "$D01_HANDOFF/extended-teardown.partial" &&
    mv -- "$D01_HANDOFF/extended-teardown.partial" "$D01_HANDOFF/extended-teardown"
}

wait_basic_child() {
  local pid=$1 tick
  for ((tick=0; tick<50; tick++)); do
    if ! kill -0 "$pid" 2>/dev/null; then
      wait "$pid" 2>/dev/null
      return $?
    fi
    sleep 0.1
  done
  return 124
}

basic_serial_absent() {
  local state
  state=$(bash .github/scripts/check-d01-runner-idle.sh --basic-serial-state) &&
    [[ "$state" == adb-absent ]]
}

write_basic_release() {
  local original_status=$1 fixture_closed=false fixture_gone=false avd_absent=false avd_removed=false tls_removed=false result=1
  local tmp deadline
  if [[ -z "$fixture_pid" ]]; then
    fixture_gone=true
  else
    if wait_basic_child "$fixture_pid" &&
        [[ $(grep -Fxc 'FIXTURE_RELEASE closed' "$log_dir/fixture.log") == 1 ]]; then
      fixture_closed=true
    fi
    if ! kill -0 "$fixture_pid" 2>/dev/null; then fixture_gone=true; fi
  fi
  if [[ -n "$emulator_pid" ]]; then wait_basic_child "$emulator_pid" || true; fi
  if [[ -z "$emulator_pid" ]] || ! kill -0 "$emulator_pid" 2>/dev/null; then
    deadline=$((SECONDS + 8))
    while (( SECONDS < deadline )); do
      if basic_serial_absent; then
        avd_absent=true
        break
      fi
      sleep 0.1
    done
  fi
  if $fixture_gone && $avd_absent &&
      [[ "$basic_avd_dir" == "$RUNNER_TEMP"/diagnostics-avd.?????? &&
         -d "$basic_avd_dir" && ! -L "$basic_avd_dir" ]] &&
      timeout -k 2s 20s rm -rf -- "$basic_avd_dir" &&
      [[ ! -e "$basic_avd_dir" && ! -L "$basic_avd_dir" ]]; then
    avd_removed=true
  fi
  if [[ -z "$tls_dir" ]]; then
    tls_removed=true
  elif $fixture_gone &&
      [[ "$tls_dir" == "$RUNNER_TEMP"/transport-tls.?????? && -d "$tls_dir" && ! -L "$tls_dir" ]] &&
      rm -f -- "$tls_dir/key.pem" "$tls_dir/cert.pem" &&
      rmdir -- "$tls_dir"; then
    tls_removed=true
  fi
  if $fixture_closed && $avd_removed && $tls_removed; then result=0; fi
  tmp=$(mktemp "$log_dir/release.XXXXXXXX") || return 1
  {
    printf 'test_status %s\n' "$original_status"
    if $fixture_closed; then printf '%s\n' 'FIXTURE_RELEASE closed'; fi
    if $avd_absent; then printf '%s\n' 'avd absent'; fi
    printf 'cleanup_status %s\n' "$result"
  } > "$tmp" && mv -- "$tmp" "$log_dir/release.txt" || return 1
  return "$result"
}

cleanup() {
  local status=$? log_status=0 filter_status=0 log_stop=already_exited annotation=
  local connect_category_line= tls_status=0 d01_cleanup_status=0
  if (( status == 0 )); then
    ci_runner_progress done "$ci_runner_stage"
  elif ! $ci_runner_reported; then
    ci_runner_fail "$ci_runner_stage"
  fi
  ci_runner_progress start cleanup
  if [[ -n "$extended_observer_pid" ]]; then
    kill "$extended_observer_pid" 2>/dev/null || true
    wait "$extended_observer_pid" 2>/dev/null || true
  fi
  report_android_failure_phase "$status" "$android_failure_phase"
  report_basic_failure_stage "$status"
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
      # Only the existing terminal annotation and an allowlisted connect category may leave the collector.
      local connect_head connect_annotation connect_pattern
      local -a connect_args=()
      if $extended_invocation_started && [[ "${GITHUB_SHA:-}" =~ ^[0-9a-f]{40}$ ]] &&
          connect_head=$(git rev-parse HEAD 2>/dev/null) && [[ "$connect_head" == "$GITHUB_SHA" ]]; then
        connect_args=(--include-tcp-connect-category)
      fi
      annotation=$(python3 .github/scripts/verify-extended-transport-results.py \
          "${connect_args[@]}" --failure-annotation "$log_dir/extended-live.log" \
          "$log_dir/extended-instrumentation.log" 2>/dev/null) || annotation=
      if [[ "$annotation" == *$'\n'* ]]; then
        connect_annotation='method=repeatedSessionsCarryTcpUdpAndDnsWithoutAccumulatingResources classification=test-failure stage=tcpConnect'
        connect_pattern='^Extended TCP connect category=(ECONNREFUSED|ECONNRESET|ECONNABORTED|ETIMEDOUT|ENETUNREACH|EHOSTUNREACH|EADDRNOTAVAIL|EACCES|EPERM|java-timeout|other-errno)$'
        if (( ${#connect_args[@]} == 1 )) && [[ "${annotation%%$'\n'*}" == "$connect_annotation" &&
            "${annotation#*$'\n'}" =~ $connect_pattern ]]; then
          connect_category_line=${annotation#*$'\n'}
          annotation=$connect_annotation
        else
          annotation=
        fi
      fi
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
        [[ "$long_dial_result" =~ ^Extended\ long\ dial\ qualification=(socketCreated|bindUnavailable|armUnavailable|admissionUnconfirmed|markerMissing)$ ]]; then
      printf '%s\n' "$long_dial_result" || true
      if (( status == 0 )) && [[ -n "$extended_phase_output" &&
          "$long_dial_result" == 'Extended long dial qualification=socketCreated' ]]; then
        { printf '%s\n' 'extended_long_dial=socketCreated' >> "$extended_phase_output"; } 2>/dev/null || true
      fi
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
    if [[ -n "$connect_category_line" ]]; then
      printf '%s\n' "$connect_category_line" >&2 || true
    fi
  fi
  if (( status != 0 )) && $extended_invocation_started && $extended_verifier_failed &&
      repeated_origin_checkout_matches && [[ "${repeated_origin_slot:-}" =~ ^[0-9a-f]{32}$ ]]; then
    if [[ "$log_stop" == requested && "$filter_status" == 0 &&
          ( "$log_status" == 0 || "$log_status" == 143 ) ]]; then
      local repeated_origin_value
      repeated_origin_value=$(python3 -B .github/scripts/project-repeated-origin.py \
          "$log_dir/extended-instrumentation.log" "$log_dir/extended-live.log" \
          "$adb" "$serial" "$repeated_origin_slot" 2>/dev/null) || repeated_origin_value=
      case "$repeated_origin_value" in
        complete|unknown) printf 'Extended repeated origin=%s\n' "$repeated_origin_value" || true ;;
      esac
    fi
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
  if (( status != 0 )) && [[ "$mode" != --d01 && "$mode" != --blocking-admission && "$mode" != --appearance-qualification && "$mode" != --export-qualification ]]; then
    { printf 'Код выхода шага: %s\n' "$status" > "$log_dir/status.txt"; } 2>/dev/null || true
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
  if [[ "$mode" == --blocking-admission || "$mode" == --appearance-qualification || "$mode" == --export-qualification ]]; then
    local released=true
    if [[ "$mode" == --export-qualification ]]; then
      if (( status == 0 )); then
        qualification_progress done guest
      elif ! $qualification_dispatched; then
        qualification_progress failure guest
      fi
      qualification_progress start resource-release
    fi
    if [[ -n "$emulator_pid" ]]; then
      kill "$emulator_pid" 2>/dev/null || true
      for ((tick=0; tick<50; tick++)); do
        if ! jobs -p | grep -Fxq "$emulator_pid"; then break; fi
        sleep 0.1
      done
      if jobs -p | grep -Fxq "$emulator_pid"; then kill -KILL "$emulator_pid" 2>/dev/null || true; fi
      wait "$emulator_pid" 2>/dev/null || true
      if [[ "$mode" == --export-qualification ]]; then
        bash .github/scripts/check-d01-runner-idle.sh --wait-for-qualification-idle >/dev/null 2>&1 || released=false
      fi
    fi
    if [[ -n "$qualification_avd_dir" ]]; then
      if [[ "$qualification_avd_dir" != "$RUNNER_TEMP"/diagnostics-avd.?????? || -L "$qualification_avd_dir" ]] ||
          ! timeout -k 2s 20s rm -rf -- "$qualification_avd_dir" ||
          [[ -e "$qualification_avd_dir" || -L "$qualification_avd_dir" ]]; then
        released=false
      fi
    fi
    if [[ "$mode" == --export-qualification ]]; then
      if $released; then
        if (( status != 0 )) && ! $qualification_dispatched; then
          printf '%s\n' guest >"$log_dir/qualification-failure-stage" || true
        fi
        if printf '%s\n' 'qualification_cleanup pass' >"$log_dir/qualification-cleanup"; then
          qualification_progress done resource-release
        fi
      else
        printf '%s\n' 'qualification_cleanup fail' >"$log_dir/qualification-cleanup" || true
        if (( status == 0 )); then
          qualification_progress failure resource-release
          status=1
        else
          qualification_progress secondary resource-release
        fi
      fi
      exit "$status"
    fi
    if $released && bash .github/scripts/check-d01-runner-idle.sh --wait-for-qualification-idle >/dev/null 2>&1 &&
        printf '%s\n' 'qualification_cleanup pass' > "$log_dir/qualification-cleanup"; then
      exit "$status"
    fi
    exit 1
  fi
  if [[ -n "$emulator_pid" ]]; then
    kill "$emulator_pid" 2>/dev/null || true
    sed -i '/Sending adb public key/d; /androidboot\.qemu\.adb\.pubkey=/d' "$emulator_log" || true
  fi
  if [[ -n "$fixture_pid" ]]; then
    kill "$fixture_pid" 2>/dev/null || true
  fi
  if $blackhole_installed; then
    timeout 8s sudo iptables -w -nvxL OUTPUT | awk '/adaptive-tun-connect-ci/ {print $1}' > "$log_dir/blocked-syn-count.txt" || true
    timeout 8s sudo iptables -w -D OUTPUT "${blackhole[@]}" || true
  fi
  if [[ -n "$d01_instrument_pid" ]]; then
    kill "$d01_instrument_pid" 2>/dev/null || true
    wait "$d01_instrument_pid" 2>/dev/null || true
  fi
  if [[ -n "$d01_dir" ]]; then
    for pid in "$emulator_pid" "$fixture_pid"; do
      [[ -n "$pid" ]] || continue
      for ((tick=0; tick<30; tick++)); do
        if ! jobs -p | grep -Fxq "$pid"; then break; fi
        sleep 0.1
      done
      if jobs -p | grep -Fxq "$pid"; then kill -KILL "$pid" 2>/dev/null || true; fi
      wait "$pid" 2>/dev/null || true
    done
    if [[ -n "$d01_avd_dir" ]]; then rm -rf -- "$d01_avd_dir" || d01_cleanup_status=$?; fi
    rm -rf -- "$d01_dir" || {
      local remove_status=$?
      if (( d01_cleanup_status == 0 )); then d01_cleanup_status=$remove_status; fi
    }
    if (( d01_cleanup_status != 0 )); then
      ci_runner_cleanup_failure "$status"
      if (( status == 0 )); then status=$d01_cleanup_status; fi
    fi
  fi
  if $basic_release; then
    local release_status=0
    ci_runner_progress start resource-release
    write_basic_release "$status" || release_status=$?
    if (( release_status == 0 )); then
      ci_runner_progress done resource-release
      ci_runner_progress done cleanup
    elif (( status == 0 )); then
      ci_runner_progress failure resource-release
    else
      ci_runner_progress secondary resource-release
    fi
    if (( status == 0 )); then
      status=$release_status
      report_android_failure_phase "$status" resource-release
    fi
    ci_runner_finish "$status"
    exit "$status"
  fi
  if ! $basic_release && [[ -n "$tls_dir" ]]; then
    if [[ -n "$ci_runner_area" ]]; then
      { rm -f -- "$tls_dir/key.pem" "$tls_dir/cert.pem" "$tls_dir/held-tcp-port" "$tls_dir/counter-port" &&
        rmdir -- "$tls_dir"; } || tls_status=$?
      if (( tls_status != 0 )); then
        ci_runner_cleanup_failure "$status"
        if (( status == 0 )); then status=$tls_status; fi
      fi
    else
      rm -f -- "$tls_dir/key.pem" "$tls_dir/cert.pem" "$tls_dir/held-tcp-port" "$tls_dir/counter-port"
      rmdir -- "$tls_dir"
    fi
  fi
  if [[ "$mode" == --scope ]]; then
    local scope_pid scope_tick scope_owned_closed=true scope_avd_removed=true
    for scope_pid in "$emulator_pid" "$fixture_pid"; do
      [[ -n "$scope_pid" ]] || continue
      for ((scope_tick=0; scope_tick<50; scope_tick++)); do
        if ! kill -0 "$scope_pid" 2>/dev/null; then break; fi
        sleep 0.1
      done
      if kill -0 "$scope_pid" 2>/dev/null; then
        scope_owned_closed=false
      else
        wait "$scope_pid" 2>/dev/null || true
      fi
    done
    if [[ -n "$scope_avd_dir" ]]; then
      if $scope_owned_closed &&
          [[ "$scope_avd_dir" == "$RUNNER_TEMP"/diagnostics-avd.?????? &&
             -d "$scope_avd_dir" && ! -L "$scope_avd_dir" ]] &&
          timeout -k 2s 20s rm -rf -- "$scope_avd_dir" &&
          [[ ! -e "$scope_avd_dir" ]]; then
        :
      else
        scope_avd_removed=false
      fi
    fi
    if $scope_owned_closed && $scope_avd_removed &&
        [[ $(grep -Fxc 'FIXTURE_RELEASE closed' "$log_dir/fixture.log" 2>/dev/null) == 1 ]]; then
      if (( tls_status == 0 )); then ci_runner_progress done cleanup; fi
    else
      if (( tls_status == 0 )); then
        ci_runner_cleanup_failure "$status"
      else
        ci_runner_progress secondary resource-release
      fi
      if (( status == 0 )); then status=1; fi
    fi
    ci_runner_finish "$status"
    exit "$status"
  fi
  if [[ "$mode" == --extended && -n "${D01_HANDOFF:-}" ]]; then
    # Observe and wait for children from their owning shell.
    local d01_teardown_stage=unavailable
    if (( tls_status != 0 )); then
      # The previous cleanup failure prevented the handoff receipt.
      ci_runner_finish "$status"
      exit "$status"
    fi
    if ! confirm_d01_teardown "$status" 2>/dev/null; then
      case "$d01_teardown_stage" in
        producer-scope|owned-processes|adb-query|adb-invalid|adb-serial-device|adb-serial-offline|adb-serial-other|syn-rule|listeners|receipt-write)
          { printf '%s\n' "$d01_teardown_stage" > "$D01_HANDOFF/extended-teardown-stage"; } 2>/dev/null || true
          ;;
      esac
      ci_runner_progress secondary cleanup
      if (( status == 0 )); then
        ci_runner_progress finish-incomplete run
      else
        ci_runner_finish "$status"
      fi
      exit "$status"
    fi
    ci_runner_progress done cleanup
    ci_runner_finish "$status"
    exit "$status"
  fi
  if [[ "$mode" == --extended ]]; then
    if (( tls_status == 0 )); then ci_runner_progress done cleanup; fi
    ci_runner_finish "$status"
    exit "$status"
  fi
  if [[ "$mode" == --d01 ]]; then
    if (( d01_cleanup_status == 0 && tls_status == 0 )); then ci_runner_progress done cleanup; fi
    ci_runner_finish "$status"
    exit "$status"
  fi
  if [[ "$mode" == baseline ]]; then
    if (( tls_status == 0 )); then ci_runner_progress done cleanup; fi
    ci_runner_finish "$status"
    exit "$status"
  fi
}
trap cleanup EXIT

if [[ "$mode" == --blocking-admission || "$mode" == --appearance-qualification || "$mode" == --export-qualification ]]; then
  trap 'exit 130' INT
  trap 'exit 143' TERM
  if [[ "$mode" == --appearance-qualification ]]; then
    printf '%s\n' guest >"$log_dir/appearance-failure-stage"
  fi
  bash .github/scripts/check-d01-runner-idle.sh --qualification-idle >/dev/null 2>&1 || fail 'The qualification AVD port is unavailable.'
else
  "$sdk/sdkmanager" "emulator" "platform-tools" "$image" || fail "Не удалось установить системный образ $image."
fi
[[ -c /dev/kvm ]] || fail "На runner отсутствует /dev/kvm."
sudo chown "$(id -u)" /dev/kvm || fail "Не удалось настроить доступ к /dev/kvm."
"$emulator" -accel-check || fail "Эмулятору недоступно аппаратное ускорение KVM."

ANDROID_AVD_HOME=$(mktemp -d "$RUNNER_TEMP/diagnostics-avd.XXXXXX")
if [[ "$mode" == --scope ]]; then scope_avd_dir=$ANDROID_AVD_HOME; fi
if [[ "$mode" == --blocking-admission || "$mode" == --appearance-qualification || "$mode" == --export-qualification ]]; then qualification_avd_dir=$ANDROID_AVD_HOME; fi
if $basic_release; then basic_avd_dir=$ANDROID_AVD_HOME; fi
export ANDROID_AVD_HOME
if [[ "$mode" == --d01 ]]; then d01_avd_dir=$ANDROID_AVD_HOME; fi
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
ci_runner_transition guest-boot 300
deadline=$((SECONDS + 300))
boot_completed=
until [[ "$boot_completed" == 1 ]]; do
  if ! kill -0 "$emulator_pid" 2>/dev/null; then
    status=0
    wait "$emulator_pid" || status=$?
    fail "Эмулятор $avd_name завершился до загрузки Android (код $status)."
  fi
  (( SECONDS < deadline )) || fail "Android на $serial не загрузился за 300 секунд."
  boot_completed=$(timeout 5s "$adb" -s "$serial" shell getprop sys.boot_completed 2>/dev/null | tr -d '\r') || boot_completed=
  if [[ "$boot_completed" != 1 ]]; then sleep 2; fi
done

# Сохраняем несколько снимков стеков даже при шумном выводе инструментальных тестов.
timeout 10s "$adb" -s "$serial" logcat -b main -G 2M || echo '::warning::Не удалось увеличить буфер logcat.' >&2
"$adb" -s "$serial" shell input keyevent 82 || fail "ADB не смог разблокировать экран $serial."
# Эмулятор после загрузки перегружен: системный диалог ANR лаунчера перекрывал окно согласия VPN.
"$adb" -s "$serial" shell settings put global hide_error_dialogs 1 || fail "ADB не смог скрыть диалоги ошибок на $serial."
if [[ "$mode" == --blocking-admission ]]; then
  bash .github/scripts/run-blocking-admission-on-emulator.sh "$adb" "$serial" "$log_dir"
  exit
elif [[ "$mode" == --appearance-qualification ]]; then
  bash .github/scripts/run-startup-appearance-on-emulator.sh "$adb" "$serial" "$log_dir"
  exit
elif [[ "$mode" == --export-qualification ]]; then
  qualification_dispatched=true
  case "${ADAPTIVE_HOSTED_EXPORT_SCENARIO:?}" in
    session) bash .github/scripts/run-hosted-session-export-on-emulator.sh "$adb" "$serial" "$log_dir" "$fixture_transport_host" ;;
    diagnostics) bash .github/scripts/run-hosted-export-on-emulator.sh "$adb" "$serial" "$log_dir" ;;
    *) fail 'Unknown addressed export scenario.' ;;
  esac
  exit
fi
ci_runner_transition install-app
"$adb" -s "$serial" install -r app/build/outputs/apk/debug/app-debug.apk
ci_runner_transition install-tests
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
if [[ "$mode" != --d01 && "$mode" != --scope ]]; then
  android_failure_phase=saf-preflight
  if [[ -n "$ci_runner_area" ]]; then ci_runner_transition saf-preflight; fi
  run_saf_preflight
  android_failure_phase=setup
fi
"$adb" -s "$serial" shell pm grant org.adaptivedpi.android android.permission.POST_NOTIFICATIONS
consent_in_progress=true
android_failure_phase=vpn-consent
if [[ -n "$ci_runner_area" ]]; then ci_runner_transition vpn-consent; fi
run_fresh_consent() {
timeout 60s "$adb" -s "$serial" shell am instrument -w -r \
  -e class org.adaptivedpi.android.VpnConsentInstrumentedTest#grantsVpnThroughAndroidConfirmationDialog \
  -e verifyFreshVpnConsent true -e captureVpnConsentFailure true \
  org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner
}
if [[ "$mode" == --d01 ]]; then
  run_fresh_consent 2> "$d01_dir/consent-error.log" | tr -d '\r' > "$log_dir/consent.log"
else
  run_fresh_consent | tr -d '\r' | tee "$log_dir/consent.log" || {
    status=$?
    extended_startup_failure=vpn-consent
    exit "$status"
  }
fi
grep -Fxq 'OK (1 test)' "$log_dir/consent.log" || extended_startup_fail vpn-consent 'Системный диалог согласия VPN не пройден.'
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
android_failure_phase=fixture-setup
if [[ -n "$ci_runner_area" ]]; then ci_runner_transition fixture-setup; fi
fixture_log="$log_dir/fixture.log"
if [[ "$mode" == --extended ]] &&
    pair_dir=$(mktemp -d "$log_dir/tcp-read-pair.XXXXXXXX") &&
    { : > "$fixture_log"; } 2>/dev/null; then
  tcp_read_pair_dir=$pair_dir
  tcp_read_pair_enabled=true
fi
# fixture_transport_host в госте — адрес loopback хоста для обоих сценариев TUN.
tls_dir=$(mktemp -d "$RUNNER_TEMP/transport-tls.XXXXXX")
openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj "/CN=$fixture_transport_host" \
  -addext "subjectAltName=IP:$fixture_transport_host" -keyout "$tls_dir/key.pem" -out "$tls_dir/cert.pem" \
  2> "$log_dir/openssl.log"
fixture_certificate=$(openssl x509 -in "$tls_dir/cert.pem" -outform DER | base64 -w0)
fixture_args=()
if $basic_release; then fixture_args+=(--confirm-basic-release); fi
case "$mode" in
  --extended)
    fixture_args+=(--extended --held-tcp-port-file "$tls_dir/held-tcp-port"
      --counter-port-file "$tls_dir/counter-port")
    ;;
  --d01) fixture_args+=(--d01-peer-evidence "$d01_dir/peer.log") ;;
  --scope) fixture_args+=(--trace-tcp --scope-probes) ;;
esac
repeated_origin_args=()
if [[ "$mode" == --extended && "${ADAPTIVE_REPEATED_ORIGIN:-}" == 1 ]]; then
  repeated_origin_slot=$(python3 -c 'import secrets; print(secrets.token_hex(16))')
  repeated_origin_args=(-e repeatedOrigin true -e repeatedOriginSlot "$repeated_origin_slot")
  fixture_args+=(--repeated-origin)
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
  if [[ "$mode" != --d01 ]]; then cat "$fixture_log" >&2; fi
  extended_startup_fail fixture-ready "Локальный стенд TCP/UDP/DNS не запустился."
fi
if [[ "$mode" == --d01 ]]; then
  # The dedicated AVD has already obtained system VPN consent on the exact Debug pair.
  timeout 10s "$adb" -s "$serial" shell am force-stop org.adaptivedpi.android
  timeout 10s "$adb" -s "$serial" logcat -b main -c
  timeout 10s "$adb" -s "$serial" shell log -p i -t D01ReceiptBoundary begin
  ci_runner_transition instrumentation 75
  ( timeout 75s "$adb" -s "$serial" shell am instrument -w -r \
    -e class 'org.adaptivedpi.android.D01OutboundCloseInstrumentedTest#outboundRetryKeepsStartBlockedUntilSocketRelease' \
    -e d01OwnedEcho true -e transportTarget "$fixture_transport_host" \
    org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner \
    2>&1 | tr -d '\r' | head -c 65537 > "$d01_dir/instrumentation.log" ) &
  d01_instrument_pid=$!
  d01_pid=
  while kill -0 "$d01_instrument_pid" 2>/dev/null; do
    if d01_pid=$(timeout 3s "$adb" -s "$serial" shell pidof org.adaptivedpi.android 2>> "$d01_dir/pidof-error.log" | tr -d '\r') &&
       [[ "$d01_pid" =~ ^[1-9][0-9]{0,9}$ ]]; then
      break
    fi
    d01_pid=
    sleep 0.1
  done
  wait "$d01_instrument_pid" || fail 'The D01 instrumentation command failed.'
  d01_instrument_pid=
  [[ "$d01_pid" =~ ^[1-9][0-9]{0,9}$ ]] || fail 'The D01 target process was not observed.'
  [[ $(wc -c < "$d01_dir/instrumentation.log") -le 65536 ]] || fail 'D01 instrumentation output exceeded its limit.'
  ci_runner_transition protocol
  python3 .github/scripts/verify-extended-transport-results.py --d01 \
    "$d01_dir/instrumentation.log" "$d01_dir/junit.xml" "$d01_dir/protocol.json" \
    > "$d01_dir/protocol.log" 2>&1 || fail 'The exact D01 selector did not pass.'
  ci_runner_transition capture
  timeout 10s "$adb" -s "$serial" shell log -p i -t D01ReceiptBoundary end
  timeout 10s "$adb" -s "$serial" logcat -b main -d -v brief \
    ExtendedTunTest:I RelayWaitDiag:I D01ReceiptBoundary:I '*:S' \
    2> "$d01_dir/logcat-error.log" | tr -d '\r' | LC_ALL=C awk '
      /^I\/D01ReceiptBoundary\([[:space:]]*[1-9][0-9]*\): begin$/ {
        if (state != 0) { invalid = 1; exit }
        state = 1
        next
      }
      /^I\/D01ReceiptBoundary\([[:space:]]*[1-9][0-9]*\): end$/ {
        if (state != 1) { invalid = 1; exit }
        state = 2
        next
      }
      /D01_OWNED_ECHO|D01_RETRY_HELD|D01_NEXT_EXCHANGE|S1_TERMINAL_V1/ {
        total += length($0) + 1
        if (state != 1 || total > 4096) { invalid = 1; exit }
        print
      }
      END { if (invalid || state != 2) exit 3 }
    ' > "$d01_dir/android.log"
  ci_runner_transition anr-check
  check_app_anr
  ci_runner_transition stop-start-proof
  python3 .github/scripts/verify-d01-stop-start.py --expected-pid "$d01_pid" "$d01_dir/android.log" "$d01_dir/peer.log"
  exit 0
fi
if [[ "$mode" == --scope ]]; then
  scope_dir="$log_dir/application-scope"
  mkdir -p "$scope_dir"
  scope_filter=$(python3 .github/scripts/verify-extended-transport-results.py --scope-filter)
  [[ -n "$fixture_certificate" ]] && kill -0 "$fixture_pid" || fail 'Стенд изоляции приложений недоступен.'
  scope_status=0
  ci_runner_transition instrumentation 260
  timeout 260s "$adb" -s "$serial" shell am instrument -w -r \
    -e class "$scope_filter" -e scopeProbeFixture true -e scopeTraceFixture true -e transportTarget "$fixture_transport_host" \
    -e transportCertificate "$fixture_certificate" -e requireTransportFixture true \
    org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner \
    | tr -d '\r' > "$scope_dir/instrumentation.log" || scope_status=$?
  if (( scope_status != 0 )); then
    ci_runner_fail instrumentation
    ci_runner_stage=uid-capture
    ci_runner_progress start uid-capture
  else
    ci_runner_transition uid-capture
  fi
  uid_log_status=0
  timeout 10s "$adb" -s "$serial" logcat -d -t 5000 -v brief AppTransportTest:I '*:S' > "$scope_dir/uid-attribution.log" ||
    uid_log_status=$?
  if (( uid_log_status != 0 )); then
    if (( scope_status != 0 )); then ci_runner_progress secondary uid-capture; fi
    ci_runner_stage=fixture-trace
    ci_runner_progress start fixture-trace
  else
    ci_runner_transition fixture-trace
  fi
  # Keep collecting the fixture trace without replacing an earlier instrumentation failure.
  fixture_trace_status=0
  awk '/^TCP_EVENT / && /"attempt":/' "$fixture_log" > "$scope_dir/fixture-trace.log" ||
    fixture_trace_status=$?
  write_scope_failure_stage() {
    local receipt="$log_dir/scope-failure-stage"
    # Append so a repeated or contradictory receipt cannot replace earlier evidence.
    if [[ ! -L "$receipt" && ( ! -e "$receipt" || -f "$receipt" ) ]]; then
      { printf '%s\n' "$1" >> "$receipt"; } 2>/dev/null || true
    fi
  }
  if (( scope_status != 0 )); then
    if (( fixture_trace_status != 0 )); then
      ci_runner_progress secondary fixture-trace
    else
      ci_runner_progress done fixture-trace
    fi
    write_scope_failure_stage instrumentation-pipeline
    exit "$scope_status"
  fi
  if (( fixture_trace_status != 0 )); then
    ci_runner_fail fixture-trace
    if (( uid_log_status != 0 )); then ci_runner_progress secondary uid-capture; fi
    write_scope_failure_stage fixture-trace
    exit "$fixture_trace_status"
  fi
  if (( uid_log_status != 0 )); then
    ci_runner_progress done fixture-trace
    ci_runner_fail uid-capture
    write_scope_failure_stage uid-capture
    fail 'Первичная квитанция UID недоступна.'
  fi
  ci_runner_transition verification
  scope_verification_receipt="$log_dir/scope-failure-stage"
  if [[ -e "$scope_verification_receipt" || -L "$scope_verification_receipt" ]]; then
    scope_verification_receipt=
  fi
  ADAPTIVE_SCOPE_VERIFICATION_OUTPUT="$scope_verification_receipt" \
    python3 .github/scripts/verify-extended-transport-results.py \
    --application-scope-fixture "$scope_dir/fixture-trace.log" --application-scope-uid "$scope_dir/uid-attribution.log" \
    "$scope_dir/instrumentation.log" \
    "$scope_dir/TEST-ApplicationScope.xml" "$scope_dir/results.json" || {
    status=$?
    if [[ -n "$scope_verification_receipt" && -f "$scope_verification_receipt" &&
          ! -L "$scope_verification_receipt" ]]; then
      for kind in protocol protocol-incomplete interrupted fixture-evidence uid-evidence test-result tests-incomplete junit-xml io; do
        if cmp -s -- "$scope_verification_receipt" <(printf 'verification-%s\n' "$kind"); then
          ci_runner_progress detail "$kind"
          break
        fi
      done
      for kind in fixture-evidence uid-evidence; do
        for test_outcome in passed failed incomplete; do
          if cmp -s -- "$scope_verification_receipt" <(printf 'verification-%s\ntest-outcome=%s\n' "$kind" "$test_outcome"); then
            ci_runner_progress detail "$kind" "$test_outcome"
            break 2
          fi
        done
      done
    fi
    ci_runner_fail verification
    exit "$status"
  }
  ci_runner_transition post-verification
  check_app_anr
  exit 0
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
  counter_port_file="$tls_dir/counter-port"
  if [[ ! -r "$counter_port_file" ]] ||
      ! IFS= read -r counter_port < "$counter_port_file" ||
      [[ ! "$counter_port" =~ ^[1-9][0-9]{0,4}$ ]] ||
      ! (( counter_port >= 1024 && counter_port <= 65535 &&
        (counter_port < 39052 || counter_port > 39058) && counter_port != held_tcp_port )) ||
      ! cmp -s -- "$counter_port_file" <(printf '%s\n' "$counter_port") ||
      ! kill -0 "$fixture_pid" 2>/dev/null; then
    fail "Стенд не подтвердил отдельный порт счётчика Extended."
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
      if (length(long_dial_file)) {
        printf "%s", "" > long_dial_file
        if (fflush(long_dial_file) != 0) exit 3
      }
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
        "|phase=(preflightReceiverWait|preflightReceiverReleased|preflightSnapshot|preflightJournal) iteration=preflight" \
        "|phase=resourceSettle iteration=measured/([1-9]|10)" \
        "|phase=activityCleanupIdle iteration=activity)$"
      workerFailure = "^repeatedWorkerFailure area=(TCP|UDP|DNS) cause=(connect|socketTimeout|eof|socket|io|assertion)$"
      prefix = "^repeatedSessions phase=verifyCounters iteration=" iteration " snapshot="
      counters = prefix "examined sameSession=" b " beforeSessionKnown=" b " lastSessionKnown=" b \
        " tunSent=" n ">" n ":" b " tunReceived=" n ">" n ":" b \
        " payloadSent=" n "==" n ":" b " payloadReceived=" n "==" n ":" b "$"
    }
    /^longDialQualification([[:space:]]|$)/ {
      if (!length(long_dial_file)) next
      observed_nonce = substr($2, 7)
      if ($2 ~ /^nonce=[0-9a-f]+$/ && length(observed_nonce) == 32 && observed_nonce != long_dial_nonce) {
        long_dial_foreign = 1
        next
      }
      if (++long_dial_count <= 2) {
        result = "invalid"
        if ($2 == "nonce=" long_dial_nonce && NF == 3 &&
            $3 ~ /^outcome=(socketCreated|bindUnavailable|armUnavailable|admissionUnconfirmed)$/) {
          outcome = substr($3, 9)
          if ($0 == "longDialQualification nonce=" long_dial_nonce " outcome=" outcome) result = outcome
        }
        print result > long_dial_file
        if (fflush(long_dial_file) != 0) exit 3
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
    END {
      if (accepted > 1024) exit 3
      if (long_dial_foreign && !long_dial_count) {
        print "invalid" > long_dial_file
        if (fflush(long_dial_file) != 0) exit 3
      }
    }
  ' > "$log_dir/extended-live.log" 2>/dev/null)
  extended_filter_pid=$!
  timeout -k 3s 550s "$adb" -s "$serial" logcat -b main -T 200 -v raw \
    ExtendedTunTest:E LongDialQual47:E '*:S' >&"$extended_log_fd" 2>/dev/null &
  extended_log_pid=$!
  exec {extended_log_fd}>&-
  extended_invocation_started=true
  android_failure_phase=instrumentation
  extended_limit=540
  ci_runner_transition instrumentation "$extended_limit"
  extended_results_channel=local
  if [[ "${GITHUB_ACTIONS:-}" == true ]]; then
    extended_results_channel=
    if [[ "${ADPI_CI_PROGRESS_CHECKS:-false}" == true ]]; then extended_results_channel=checks; fi
  fi
  if [[ -n "$extended_results_channel" && ! -e "$log_dir/extended-instrumentation.log" &&
        ! -L "$log_dir/extended-instrumentation.log" ]]; then
    ADAPTIVE_EXTENDED_RESULTS="$extended_results_channel" python3 -B .github/scripts/verify-extended-transport-results.py \
      --observe-extended --observe-limit "$extended_limit" "$log_dir/extended-instrumentation.log" &
    extended_observer_pid=$!
  fi
  timeout "${extended_limit}s" "$adb" -s "$serial" shell am instrument -w -r \
    -e class org.adaptivedpi.android.ExtendedTunTransportInstrumentedTest \
    -e pairTcpRead "$tcp_read_pair_enabled" \
    "${repeated_origin_args[@]}" \
    "${long_dial_args[@]}" \
    -e heldTcpPort "$held_tcp_port" -e fixtureCounterPort "$counter_port" \
    -e transportTarget "$fixture_transport_host" \
    org.adaptivedpi.android.test/androidx.test.runner.AndroidJUnitRunner \
    | tr -d '\r' | tee "$log_dir/extended-instrumentation.log" || {
    status=$? pipeline_status=("${PIPESTATUS[@]}")
    if (( pipeline_status[0] == 0 )); then
      ci_runner_fail capture
    elif (( pipeline_status[1] == 0 && pipeline_status[2] == 0 )); then
      ci_runner_fail instrumentation
    else
      ci_runner_fail instrumentation
      ci_runner_progress secondary capture
    fi
    exit "$status"
  }
  long_dial_pipeline_completed=true
  android_failure_phase=verification
  if [[ -n "$extended_observer_pid" ]]; then
    kill "$extended_observer_pid" 2>/dev/null || true
    wait "$extended_observer_pid" 2>/dev/null || true
    extended_observer_pid=
  fi
  ci_runner_transition verification
  ADAPTIVE_EXTENDED_RESULTS="$extended_results_channel" ADAPTIVE_EXTENDED_VERIFIER_OUTPUT="$extended_phase_output" \
    python3 .github/scripts/verify-extended-transport-results.py \
      "$log_dir/extended-instrumentation.log" "$log_dir/TEST-ExtendedTunTransportInstrumentedTest.xml" "$log_dir/results.json" || {
    status=$?
    extended_verifier_failed=true
    exit "$status"
  }
  android_failure_phase=post-verification
  ci_runner_transition post-verification
  sudo iptables -w -nvxL OUTPUT | awk '/adaptive-tun-connect-ci/ {print $1}' > "$log_dir/blocked-syn-count.txt"
  grep -Eq '^[1-9][0-9]*$' "$log_dir/blocked-syn-count.txt" || fail 'Стенд не зафиксировал SYN блокируемого connect.'
  timeout 10s "$adb" -s "$serial" logcat -d -t 5000 -v brief AdaptiveTun:I '*:S' \
    > "$log_dir/extended-android.log" || true
  check_app_anr
  exit 0
fi
android_failure_phase=instrumentation
ci_runner_transition prepare
test_filter=$(python3 .github/scripts/verify-android-test-results.py --filter) || {
  status=$?
  basic_failure_operation=filter
  ci_runner_fail prepare
  exit "$status"
}
gradle_args=()
if [[ "${ADAPTIVE_CI_GRADLE_OFFLINE:-false}" == true ]]; then gradle_args+=(--offline); fi
ci_runner_transition instrumentation
ANDROID_SERIAL="$serial" ./gradlew --no-daemon --no-configuration-cache "${gradle_args[@]}" :app:connectedDebugAndroidTest \
  -Pandroid.injected.androidTest.leaveApksInstalledAfterRun=true \
  -Pandroid.testInstrumentationRunnerArguments.class="$test_filter" \
  -Pandroid.testInstrumentationRunnerArguments.transportTarget="$fixture_transport_host" \
  -Pandroid.testInstrumentationRunnerArguments.transportCertificate="$fixture_certificate" \
  -Pandroid.testInstrumentationRunnerArguments.requireTransportFixture=true \
  2>&1 | tee "$log_dir/gradle-tests.log" || {
  pipeline_status=("${PIPESTATUS[@]}")
  if (( pipeline_status[1] == 0 )); then
    ci_runner_fail instrumentation
    basic_failure_operation=gradle
    exit "${pipeline_status[0]}"
  fi
  # With two failures the rightmost exit is authoritative, but the operation is ambiguous.
  if (( pipeline_status[0] == 0 )); then
    ci_runner_fail capture
    basic_failure_operation=tee
  else
    ci_runner_fail instrumentation
    ci_runner_progress secondary capture
  fi
  exit "${pipeline_status[1]}"
}
android_failure_phase=verification
ci_runner_transition verification
python3 .github/scripts/verify-android-test-results.py app/build/outputs/androidTest-results/connected \
  "$log_dir/consent.log" "$log_dir/results.json" || {
    status=$?
    ci_runner_fail verification
    exit "$status"
  }
android_failure_phase=post-verification
timeout 10s "$adb" -s "$serial" logcat -d -t 5000 -v brief TunTransportTest:I AppTransportTest:I AdaptiveTun:I KernelCaps:I '*:S' || true
# Set the operation before each standalone command so errexit preserves its status.
basic_failure_operation=first-anr-check
ci_runner_transition first-anr-check
check_app_anr
basic_failure_operation=process-recovery
ci_runner_transition process-recovery
bash .github/scripts/test-vpn-process-recovery.sh "$serial" "$log_dir/process-recovery" || {
  status=$?
  ci_runner_fail process-recovery
  exit "$status"
}
basic_failure_operation=second-anr-check
ci_runner_transition second-anr-check
check_app_anr
basic_failure_operation=
