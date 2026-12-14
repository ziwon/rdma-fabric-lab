#!/usr/bin/env bash
# Track A acceptance on the QEMU harness lab profile, from wiped guests to validated runs: RXE, Kubernetes,
# Cilium, Multus and Whereabouts with Multus's file alone in /etc/cni/net.d, the CNI migration as a no-op,
# the RDMA test image built in a wiped builder guest, k8s-hostnet-rdma and k8s-multus-net1,
# the RXE and k8s-baseline scenarios on the same guests in alternation, with net1 pods on the lab NIC during the RXE
# runs, and every idempotency rerun. Steps land in .lab/acceptance-track-a/<UTC time>/NN-<step>.log, with
# steps.tsv and runs.tsv. LAB_DIR moves the lab guests' files, as for lab.sh. The builder guest lives in
# BUILDER_LAB_DIR, by default next to them, never in the Track B guest's own directory.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/../../.." && pwd)
out=$repo/.lab/acceptance-track-a/$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$out"
cd "$repo"
export LAB_PROFILE=lab PATH=$repo/.venv/bin:$PATH
export BUILDER_LAB_DIR=${BUILDER_LAB_DIR:-${LAB_DIR:-$repo/.lab}/builder}
[[ $(realpath -m "$BUILDER_LAB_DIR") != "$(realpath -m "$repo/.lab/ibsim")" ]] \
  || { echo "BUILDER_LAB_DIR is the Track B guest's directory. Choose another." >&2; exit 2; }
# shellcheck disable=SC1091
source "$here/steps.sh"

lab() { "$here/lab.sh" "$@"; }
builder() { env LAB_PROFILE=ibsim LAB_DIR="$BUILDER_LAB_DIR" make "$@"; }
kc() { lab ssh cp1 "sudo kubectl --kubeconfig /etc/kubernetes/admin.conf $*"; }

# Every lab release reports unchanged in the log of step $1.
releases_unchanged() {
  local release ok=0
  for release in cilium multus whereabouts; do
    grep -E "^$release: unchanged, chart .* at revision 1$" "$(last_log "$1")" || { echo "$release did not stay unchanged"; ok=1; }
  done
  return "$ok"
}

one_revision_each() {
  local release
  for release in cilium multus whereabouts; do
    .tools/bin/helm history "$release" -n kube-system --kubeconfig .lab/kubeconfig -o json \
      | python3 -c 'import json, sys; h = json.load(sys.stdin); print(sys.argv[1], [r["revision"] for r in h]); sys.exit([r["revision"] for r in h] != [1])' "$release" \
      || return 1
  done
}

read -r -a pair <<< "$(lab inventories)"
hold_id=""
# Two net1 pods on the lab NIC while the RXE scenarios run, so RXE shares lab0 with macvlan children.
net1_hold() {
  local ns
  hold_id=$(date -u +%Y%m%dT%H%M%SZ)
  ns=$(ansible-inventory -i "${pair[0]}" -i "${pair[1]}" --host worker1 | python3 -c 'import json, sys; print(json.load(sys.stdin)["lab_k8s_namespace"])')
  PYTHONPATH=scripts python -m run.multus render --with-pods "$hold_id" -i "${pair[0]}" -i "${pair[1]}" | kc "apply -f -"
  kc "-n $ns wait --for=condition=Ready pod --all --timeout=180s" < /dev/null
}
net1_release() { make cleanup RUN="$hold_id"; }
# A rebooted node's Cilium agent turns Ready at its readiness probe's next tick, up to 30 s after it is healthy. So after
# a step that reboots workers the run waits for the rollouts, as acceptance-k8s.sh does after it deletes an agent.
settled() {
  kc "-n kube-system rollout status daemonset/cilium --timeout=300s" < /dev/null \
    && kc "-n kube-system rollout status daemonset/kube-multus-ds --timeout=300s" < /dev/null \
    && kc "wait --for=condition=Ready node --all --timeout=300s" < /dev/null
}
cni_dirs() {
  local d
  for g in cp1 worker1 worker2; do
    echo "== $g"
    for d in /etc/cni/net.d "$(python3 -c 'import yaml; print(yaml.safe_load(open("helm/cilium/values-lab.yaml"))["cni"]["confPath"])')"; do
      lab ssh "$g" "echo '-- $d'; sudo ls -1A $d; sudo cat $d/00-multus.conf 2>/dev/null; echo" < /dev/null
    done
  done
}
gids() { for w in worker1 worker2; do echo "== $w"; lab ssh "$w" 'cat /sys/class/infiniband/*/ports/1/gid_attrs/ndevs/* 2>/dev/null | sort | uniq -c' < /dev/null; done; }

step lab-down 0 make lab-down
step builder-down 0 builder lab-down
step lab-wipe 0 make lab-wipe
step builder-wipe 0 builder lab-wipe
trap stop_on_error EXIT
step lab-up 0 make lab-up
step check-forwards 0 "$here/lab.sh" check-forwards
step versions-k8s-rdma 0 make versions SCOPE=k8s-rdma
step bootstrap 0 make bootstrap
step rxe-up 0 make rxe-up
step k8s 0 make k8s
step addons-template 0 make addons-template ENV=lab
step addons 0 make addons ENV=lab KUBECONFIG_FILE=.lab/kubeconfig
step cni-dirs 0 cni_dirs
step cni-migrate 0 make cni-migrate
step cni-migrate-unchanged 0 unchanged cni-migrate
step rdma-tools-image 0 make rdma-tools-image
step builder-down 0 builder lab-down
step rdma-tools-load 0 make rdma-tools-load
step guests-before-k8s-hostnet-rdma 0 only_lab_guests
step k8s-hostnet-rdma 0 make k8s-hostnet-test
step k8s-multus-net1 0 make k8s-multus-test
step settled-after-k8s-multus-net1 0 settled
step k8s-baseline 0 make k8s-test
step guests-before-vm-rxe-baseline 0 only_lab_guests
step vm-rxe-baseline 0 make rxe-test
step net1-hold 0 net1_hold
step gids-with-net1 0 gids
step guests-before-vm-rxe-baseline-net1-held 0 only_lab_guests
step vm-rxe-baseline-net1-held 0 make rxe-test
step vm-rxe-rerun-net1-held 0 make rxe-test SCENARIO=vm-rxe-rerun
step net1-release 0 net1_release
step guests-before-vm-rxe-reboot 0 only_lab_guests
step vm-rxe-reboot 0 make rxe-test SCENARIO=vm-rxe-reboot
step settled-after-vm-rxe-reboot 0 settled
step k8s-baseline-after-reboot 0 make k8s-test
step guests-before-k8s-hostnet-rdma-after-reboot 0 only_lab_guests
step k8s-hostnet-rdma-after-reboot 0 make k8s-hostnet-test
step k8s-again 0 make k8s
step k8s-again-unchanged 0 unchanged k8s-again
step addons-again 0 make addons ENV=lab KUBECONFIG_FILE=.lab/kubeconfig
step addons-again-unchanged 0 releases_unchanged addons-again
step helm-history-one-revision 0 one_revision_each
step rdma-tools-load-again 0 make rdma-tools-load
step rdma-tools-load-again-unchanged 0 unchanged rdma-tools-load-again
step validate 0 make validate
step report 0 make report

{
  for s in k8s-hostnet-rdma k8s-multus-net1 k8s-baseline vm-rxe-baseline vm-rxe-baseline-net1-held vm-rxe-rerun-net1-held \
    vm-rxe-reboot k8s-baseline-after-reboot k8s-hostnet-rdma-after-reboot; do
    printf '%s\t%s\n' "$s" "$(run_id_of "$s")"
  done
} > "$out/runs.tsv"
printf '\nsteps: %s\nruns:  %s\n' "$out/steps.tsv" "$out/runs.tsv"
