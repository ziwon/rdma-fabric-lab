#!/usr/bin/env bash
# Fleet-shaped proof on the ha profile, from wiped guests: three control planes joined behind a
# kube-vip VIP, a second run that changes nothing, Cilium, and the loss of the VIP holder.
# Logs land in .lab/acceptance-ha/<UTC time>/ with steps.tsv. The guests are stopped at the end.
set -euo pipefail

here=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=$(cd "$here/../../.." && pwd)
out=$repo/.lab/acceptance-ha/$(date -u +%Y%m%dT%H%M%SZ)
mkdir -p "$out"
cd "$repo"
export LAB_PROFILE=ha
# shellcheck disable=SC1091
source "$here/steps.sh"

joins() { grep -A3 -E 'TASK \[kubeadm : (Initialize the first control plane|Join the cluster)' "$(last_log k8s)" | grep -E '^(TASK|changed|ok|skipping)'; }

step lab-down 0 make lab-down
step lab-wipe 0 make lab-wipe
trap stop_on_error EXIT
step lab-up 0 make lab-up
step check-forwards 0 "$here/lab.sh" check-forwards
step inventory-check-ha 0 make inventory-check INVENTORY=tests/integration/qemu-lab/profiles/ha/inventory
step k8s 0 make k8s
step init-and-joins 0 joins
step k8s-again 0 make k8s
step k8s-again-unchanged 0 unchanged k8s-again
step addons 0 make addons ENV=lab KUBECONFIG_FILE=.lab/ha/kubeconfig
step k8s-ha-vip 0 make k8s-ha-test
step lab-down-end 0 make lab-down

printf 'k8s-ha-vip\t%s\n' "$(grep -oE 'results/[0-9]{8}T[0-9]{6}Z' "$(last_log k8s-ha-vip)" | head -n1 | cut -d/ -f2)" > "$out/runs.tsv"
printf '\nsteps: %s\nruns:  %s\n' "$out/steps.tsv" "$out/runs.tsv"
