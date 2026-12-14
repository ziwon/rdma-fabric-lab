#!/usr/bin/env bash
# Sourced by the acceptance scripts after setting repo and out.
export RFL_QEMU_ONLY=1
: "${out:?missing output directory}" "${repo:?missing repository root}"
n=0
timed=${1:-}
if [[ $timed == timed ]]; then
  printf 'step\texpect\texit\tstart\tend\tseconds\tlog\n' > "$out/steps.tsv"
else
  printf 'step\texpect\texit\tlog\n' > "$out/steps.tsv"
fi

step() {
  local name=$1 expect=$2 rc=0 log start end
  shift 2
  n=$((n + 1))
  log=$(printf '%s/%02d-%s.log' "$out" "$n" "$name")
  printf '$ %s\n' "$*" > "$log"
  start=$(date -u +%s)
  "$@" >> "$log" 2>&1 || rc=$?
  end=$(date -u +%s)
  {
    printf '%s\t%s\t%s\t' "$name" "$expect" "$rc"
    if [[ $timed == timed ]]; then
      printf '%s\t%s\t%s\t' "$(date -u -d "@$start" +%FT%TZ)" "$(date -u -d "@$end" +%FT%TZ)" "$((end - start))"
    fi
    printf '%s\n' "${log#"$repo"/}"
  } >> "$out/steps.tsv"
  printf '%02d %-40s expect %-7s exit %-3s %6ss ' "$n" "$name" "$expect" "$rc" "$((end - start))"
  if [[ $expect == "$rc" || ( $expect == nonzero && $rc != 0 ) ]]; then
    echo ok
  else
    echo "UNEXPECTED. See $log" >&2
    return 1
  fi
}

last_log() { local logs=("$out"/[0-9][0-9]-"$1".log); printf '%s\n' "${logs[-1]}"; }
run_id_of() { grep -om1 -E 'results/[0-9]{8}T[0-9]{6}Z' "$(last_log "$1")" | cut -d/ -f2; }

unchanged() {
  awk '/^PLAY RECAP/ { recap = 1; hosts = 0; bad = 0; next }
       recap && /changed=/ { hosts++; if ($0 !~ /changed=0 /) bad++ }
       END { printf "%d hosts, %d with changes\n", hosts, bad; exit (hosts == 0 || bad) }' "$(last_log "$1")"
}

stop_on_error() {
  local rc=$?
  if (( rc != 0 )); then
    if declare -F builder > /dev/null; then
      builder lab-down || true
    fi
    make lab-down || true
  fi
}

no_guests() {
  local running rc
  if running=$(pgrep -af '^qemu-system'); then
    printf 'QEMU processes still run:\n%s\n' "${running%% -drive *}"
    return 1
  else
    rc=$?
    [[ $rc == 1 ]] || { echo "pgrep exited $rc"; return "$rc"; }
  fi
  echo "no QEMU process runs"
}

only_lab_guests() {
  local running names
  running=$(pgrep -af '^qemu-system') || return 1
  names=$(sed -E 's/^([0-9]+) qemu-system-x86_64 -name (cp1|worker1|worker2),process=rfl-lab-\2 .*/\2/' <<< "$running" | sort)
  printf '%s\n' "$names"
  [[ $names == $'cp1\nworker1\nworker2' ]]
}

# Give make a fresh run id. Even a failed run must have finalized its own manifest.
scenario_result() {
  local fault=$1 phase=$2 id rc=0 expected=0
  shift 2
  id=$(date -u +%Y%m%dT%H%M%SZ) || return 1
  [[ ! -e results/$id ]] || { echo "results/$id already exists"; return 1; }
  if [[ $phase == broken ]]; then
    expected=2
    local what=$1
    shift
    RFL_BREAK=$fault RFL_BREAK_WHAT=$what make "$@" RUN="$id" || rc=$?
  else
    env -u RFL_BREAK -u RFL_BREAK_WHAT make "$@" RUN="$id" || rc=$?
  fi
  printf 'make exited %s for results/%s\n' "$rc" "$id"
  [[ $rc == "$expected" ]] || return 1
  PYTHONPATH=scripts .venv/bin/python "${here:?}/acceptance_results.py" "$id" "$fault" "$phase"
}
