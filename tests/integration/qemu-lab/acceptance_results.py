"""The failed checks expected from each environmental fault in the QEMU acceptance scripts."""

import argparse
from pathlib import Path

from rfl import expect, manifest

TRAFFIC = ("pod-to-pod-cross-node", "cluster-dns", "clusterip-service", "network-policy-blocks",
           "network-policy-allows", "vxlan-on-mgmt-nic", "no-pod-traffic-on-lab-nic")
RDMA = ("rping-verified", "rdma-read", "rdma-write", "rdma-send")
SCENARIOS = {
    "cilium-agent-deleted": "a-soft-roce/scenarios/k8s-baseline.yaml",
    "vxlan-dropped": "a-soft-roce/scenarios/k8s-baseline.yaml",
    "rsyslog-stopped": "cel1/scenarios/cel1-sim-baseline.yaml",
    "rxe-unit-disabled": "a-soft-roce/scenarios/vm-rxe-reboot.yaml",
    "lab-link-down": "a-soft-roce/scenarios/vm-rxe-baseline.yaml",
    "egress-loss": "a-soft-roce/scenarios/vm-rxe-baseline.yaml",
}


def verify(results: Path, run_id: str, name: str, repaired: bool) -> list[str]:
    spec = manifest.REPO_ROOT / "tracks" / SCENARIOS[name]
    directory = results / run_id / spec.parent.parent.name / spec.stem
    if repaired:
        return expect.problems(directory, spec)
    if name == "rsyslog-stopped":
        return expect.problems(directory, spec, name, ("syslog-to-central-address",))
    if name == "cilium-agent-deleted":
        return expect.problems(directory, spec, name, ("cilium-agents-ready",), may_fail=("test-pods-ready",),
                               classes={"test-pods-ready": ("timeout",)}, skip_after={"test-pods-ready": TRAFFIC})
    if name == "vxlan-dropped":
        return expect.problems(directory, spec, name, ("pod-to-pod-cross-node", "clusterip-service", "vxlan-on-mgmt-nic"),
                               may_fail=("cluster-dns",), skip_after={"clusterip-service": ("network-policy-blocks", "network-policy-allows")},
                               classes={"pod-to-pod-cross-node": ("timeout",), "clusterip-service": ("timeout",)})
    classes = {key: ("command-failed", "timeout") for key in RDMA}
    if name == "egress-loss":
        classes["rping-verified"] = ("timeout",)
        return expect.problems(directory, spec, name, ("rping-verified", "roce-on-lab-nic"), may_fail=RDMA, classes=classes)
    required = ("rxe-restored-without-ansible",) if name == "rxe-unit-disabled" else ("rxe-bound-to-lab-nic", "route-via-lab-nic")
    return expect.problems(directory, spec, name, required, classes=classes,
                           may_fail=(*RDMA, "rxe-bound-to-lab-nic", "route-via-lab-nic", "roce-on-lab-nic"))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_id")
    parser.add_argument("name", choices=SCENARIOS)
    parser.add_argument("phase", choices=["broken", "repaired"])
    args = parser.parse_args()
    found = verify(Path("results"), args.run_id, args.name, args.phase == "repaired")
    for problem in found:
        print(f"{args.run_id}: {problem}")
    raise SystemExit(int(bool(found)))
