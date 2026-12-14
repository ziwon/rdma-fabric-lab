#!/usr/bin/env bash
# Kubernetes acceptance on the QEMU harness lab profile, from wiped guests to validated runs: RXE, the kubeadm
# cluster, the Helm releases, k8s-baseline, two Cilium breaks and their repairs, and the reruns that must change nothing.
# Every step's output lands in .lab/acceptance-k8s/<UTC time>/NN-<step>.log and its exit code
# in steps.tsv next to the exit code the step should have.
# It deletes the lab profile guests first, so it never runs against anything else.
# LAB_DIR moves the guests' files, as for lab.sh.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/../../.." && pwd)
lab_dir=${LAB_DIR:-$repo/.lab}
out=$repo/.lab/acceptance-k8s/$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$out"
cd "$repo"
export LAB_PROFILE=lab
# shellcheck disable=SC1091
source "$here/steps.sh"

lab() { "$here/lab.sh" "$@"; }

kubectl_cp1() { lab ssh cp1 "sudo kubectl --kubeconfig /etc/kubernetes/admin.conf $*" < /dev/null; }
one_revision() {
  .tools/bin/helm history cilium -n kube-system --kubeconfig .lab/kubeconfig -o json \
    | .venv/bin/python -c 'import json, sys; h = json.load(sys.stdin); print(h); sys.exit([r["revision"] for r in h] != [1])'
}

# The harness sockets are AF_UNIX only, and the switch runs without capabilities.
harness_sockets() {
  ss -xlp | grep -F "$lab_dir/net/"
  grep -E '^Cap(Inh|Prm|Eff)' "/proc/$(cat "$lab_dir/net/mgmt/switch.pid")/status"
}

# sha256 of every release file the containerd role installed, and a byte comparison of each
# archive with the files unpacked from it, on every node.
# shellcheck disable=SC2016 # expands inside the guest
bytes='cd /var/cache/rfl/k8s && sha256sum *.tar.gz *.tgz /usr/local/sbin/runc && sudo tar -df containerd-*-linux-amd64.tar.gz -C /usr/local && sudo tar -df cni-plugins-linux-amd64-*.tgz -C /opt/cni/bin && echo "archives equal the unpacked files"'
installed_bytes() { for g in cp1 worker1 worker2; do echo "== $g"; lab ssh "$g" "$bytes" < /dev/null || return 1; done; }

vxlan_fault() { lab ssh worker1 "sudo iptables $1 INPUT -i \$(ip -o -4 addr show to 192.168.140.12 | awk '{print \$2}') -p udp --dport 8472 -m comment --comment rfl-fault -j DROP && sudo iptables -S INPUT" < /dev/null; }
delete_worker1_agent() { kubectl_cp1 "-n kube-system delete pod -l k8s-app=cilium --field-selector spec.nodeName=worker1 --wait=false"; }
agents_back() { kubectl_cp1 "-n kube-system rollout status daemonset/cilium --timeout=300s"; }

step lab-down 0 make lab-down
step lab-wipe 0 make lab-wipe
trap stop_on_error EXIT
step lab-up 0 make lab-up
step check-forwards 0 "$here/lab.sh" check-forwards
step harness-sockets 0 harness_sockets
step versions-k8s 0 make versions SCOPE=k8s
step bootstrap 0 make bootstrap
step rxe-up 0 make rxe-up
step k8s 0 make k8s
step kubeconfig-mode 0 stat -c '%a %n' .lab/kubeconfig
step installed-bytes 0 installed_bytes
step addons-template 0 make addons-template ENV=lab
step addons 0 make addons ENV=lab KUBECONFIG_FILE=.lab/kubeconfig
step k8s-baseline 0 make k8s-test
step k8s-again 0 make k8s
step k8s-again-unchanged 0 unchanged k8s-again
step addons-again 0 make addons ENV=lab KUBECONFIG_FILE=.lab/kubeconfig
step helm-history-one-revision 0 one_revision
step vm-rxe-baseline-on-k8s 0 make rxe-test
step inventory-check-lab 0 make inventory-check INVENTORY=lab

step break-delete-worker1-cilium-agent 0 delete_worker1_agent
bad=0
step k8s-baseline-agent-deleted 0 scenario_result cilium-agent-deleted broken \
  'the Cilium agent pod of worker1 was deleted just before the run' k8s-test || bad=1
step restore-cilium-agents 0 agents_back
step k8s-baseline-agents-back 0 scenario_result cilium-agent-deleted repaired k8s-test
(( bad == 0 ))

step break-drop-vxlan-on-worker1 0 vxlan_fault -I
step k8s-baseline-vxlan-dropped 0 scenario_result vxlan-dropped broken \
  'iptables on worker1 drops VXLAN on the management NIC' k8s-test || bad=1
step restore-vxlan-on-worker1 0 vxlan_fault -D
step k8s-baseline-vxlan-restored 0 scenario_result vxlan-dropped repaired k8s-test
(( bad == 0 ))

step validate 0 make validate
step report 0 make report

{
  printf 'k8s-baseline\t%s\n' "$(run_id_of k8s-baseline)"
  printf 'vm-rxe-baseline-on-k8s\t%s\n' "$(run_id_of vm-rxe-baseline-on-k8s)"
  printf 'agent-deleted\t%s\n' "$(run_id_of k8s-baseline-agent-deleted)"
  printf 'agents-back\t%s\n' "$(run_id_of k8s-baseline-agents-back)"
  printf 'vxlan-dropped\t%s\n' "$(run_id_of k8s-baseline-vxlan-dropped)"
  printf 'vxlan-restored\t%s\n' "$(run_id_of k8s-baseline-vxlan-restored)"
} > "$out/runs.tsv"
printf '\nsteps: %s\nruns:  %s\n' "$out/steps.tsv" "$out/runs.tsv"
