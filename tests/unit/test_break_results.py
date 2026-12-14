"""Offline verdicts for deliberate faults and their repairs."""

import subprocess
import sys
from pathlib import Path

import pytest

from ns3 import run as ns3
from rfl import manifest

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tests/integration/qemu-lab"))

from acceptance_results import verify  # noqa: E402

RUN_ID = "20261116T202754Z"


def record(root, scenario, name, failures, skipped=(), run_id=RUN_ID):
    spec = next((ROOT / "tracks").glob(f"*/scenarios/{scenario}.yaml"))
    tag = {"name": name, "description": "test fault"} if name else None
    directory = manifest.init(spec, root / "results", run_id, tag)
    for item in ("raw/output", "commands.log", "resolved-config.yaml"):
        (directory / item).write_text("observed\n")
    data = manifest.read(directory)
    for check in data["checks"]:
        if check["id"] in skipped:
            continue
        failure = failures.get(check["id"])
        check.update(status="failed" if failure else "passed", failure_class=failure, evidence=["raw/output"])
    manifest.write(directory, data)
    manifest.finalize(directory)
    return directory


@pytest.mark.parametrize("fault", [None, "ordinary", "wrong-name", "wrong-check", "command", "cleanup", "missing",
                                   "unfinished", "no-evidence", "empty-evidence", "wrong-scenario", "stale"])
def test_syslog_fault_requires_its_own_finalized_assertion(tmp_path, fault):
    name = "rsyslog-stopped"
    tag = {"ordinary": None, "wrong-name": "other"}.get(fault, name)
    check = "cluster-dns" if fault == "wrong-check" else "syslog-to-central-address"
    failures = {check: "command-failed" if fault == "command" else "assertion-failed"}
    if fault == "cleanup":
        failures["no-process-left"] = "assertion-failed"
    if fault != "missing":
        scenario = "k8s-baseline" if fault == "wrong-scenario" else "cel1-sim-baseline"
        directory = record(tmp_path, scenario, tag, failures)
        data = manifest.read(directory)
        if fault == "unfinished":
            data["finished_at"] = None
        if fault == "no-evidence":
            next(c for c in data["checks"] if c["id"] == check)["evidence"] = []
        if fault == "empty-evidence":
            (directory / "raw/output").write_text("")
        if fault == "stale":
            data["checks"].pop()
        manifest.write(directory, data)
    assert bool(verify(tmp_path / "results", RUN_ID, name, repaired=False)) == bool(fault)


@pytest.mark.parametrize(("name", "scenario", "failures", "skipped"), [
    ("cilium-agent-deleted", "k8s-baseline", {"cilium-agents-ready": "assertion-failed"}, []),
    ("vxlan-dropped", "k8s-baseline", {"pod-to-pod-cross-node": "timeout", "clusterip-service": "timeout",
                                      "vxlan-on-mgmt-nic": "assertion-failed", "cluster-dns": "assertion-failed"},
     ["network-policy-blocks", "network-policy-allows"]),
    ("rxe-unit-disabled", "vm-rxe-reboot", {"rxe-restored-without-ansible": "assertion-failed"}, []),
    ("lab-link-down", "vm-rxe-baseline", {"rxe-bound-to-lab-nic": "assertion-failed", "route-via-lab-nic": "assertion-failed",
                                         "rdma-send": "command-failed"}, []),
    ("egress-loss", "vm-rxe-baseline", {"rping-verified": "timeout", "roce-on-lab-nic": "assertion-failed"}, []),
])
def test_breaks_require_the_named_checks_and_a_separate_passing_repair(tmp_path, name, scenario, failures, skipped):
    directory = record(tmp_path, scenario, name, failures, skipped)
    results = tmp_path / "results"
    assert verify(results, RUN_ID, name, repaired=False) == []
    assert verify(results, RUN_ID, name, repaired=True)
    data = manifest.read(directory)
    next(c for c in data["checks"] if c["id"] == next(iter(failures)))["failure_class"] = "command-failed"
    manifest.write(directory, data)
    assert verify(results, RUN_ID, name, repaired=False)
    repair = record(tmp_path, scenario, None, {}, run_id="20261116T203232Z")
    assert verify(results, repair.parents[1].name, name, repaired=True) == []
    (repair / "commands.log").unlink()
    assert verify(results, repair.parents[1].name, name, repaired=True)


@pytest.mark.parametrize("pods_timed_out", [True, False])
def test_cilium_fault_can_only_skip_traffic_when_pods_never_became_ready(tmp_path, pods_timed_out):
    failures = {"cilium-agents-ready": "assertion-failed"}
    if pods_timed_out:
        failures["test-pods-ready"] = "timeout"
    name = "cilium-agent-deleted"
    record(tmp_path, "k8s-baseline", name, failures, ["pod-to-pod-cross-node", "clusterip-service"])
    problems = verify(tmp_path / "results", RUN_ID, name, repaired=False)
    assert (problems == []) == pods_timed_out


@pytest.mark.parametrize("fault", [None, "ordinary", "wrong-name", "command", "cleanup", "extra", "missing", "no-evidence",
                                   "unfinished", "wrong-exit", "collision"])
def test_ns3_breaks_require_the_declared_failure_and_healthy_infrastructure(tmp_path, monkeypatch, fault):
    name = "flow-cut-short"
    monkeypatch.setattr(ns3.guest, "REPO_ROOT", tmp_path)
    monkeypatch.setattr(ns3, "BREAKS", {name: ns3.BREAKS[name]})

    def simulate(scenario, inventories, run_id, broken):
        assert broken == name
        if fault == "missing":
            return 1
        tag = {"ordinary": None, "wrong-name": "other"}.get(fault, name)
        failures = {"flow-completes": "command-failed" if fault == "command" else "assertion-failed",
                    "config-applied": "assertion-failed", "fct-lower-bound": "assertion-failed"}
        if fault == "cleanup":
            failures["no-container-left"] = "assertion-failed"
        if fault == "extra":
            failures["no-ecn-mark"] = "assertion-failed"
        directory = record(tmp_path, scenario, tag, failures, run_id=run_id)
        data = manifest.read(directory)
        if fault == "no-evidence":
            next(c for c in data["checks"] if c["id"] == "flow-completes")["evidence"] = []
        if fault == "unfinished":
            data["finished_at"] = None
        manifest.write(directory, data)
        if fault == "collision":
            raise ns3.rfl.RflError("this run already has a manifest")
        return 4 if fault == "wrong-exit" else 1

    monkeypatch.setattr(ns3, "main", simulate)
    assert ns3.run_breaks([], ["c-02-single-flow"]) == (1 if fault else 0)


@pytest.mark.parametrize("phase", ["broken", "repaired"])
@pytest.mark.parametrize("fault", [None, "no-run", "old-run", "wrong-exit"])
def test_acceptance_step_must_verify_a_fresh_result_from_its_own_make(tmp_path, phase, fault):
    name = "rsyslog-stopped"
    broken = phase == "broken"
    tools = tmp_path / ".venv/bin"
    tools.mkdir(parents=True)
    (tools / "python").symlink_to(sys.executable)
    (tmp_path / "scripts").symlink_to(ROOT / "scripts", target_is_directory=True)
    if fault != "no-run":
        record(tmp_path, "cel1-sim-baseline", name if broken else None,
               {"syslog-to-central-address": "assertion-failed"} if broken else {})
        if fault != "old-run":
            (tmp_path / "results").rename(tmp_path / "prepared")
    code = 2 if broken else 0
    make = tools / "make"
    make.write_text("""#!/bin/bash
set -eu
echo "$* ${RFL_BREAK:-none} ${RFL_BREAK_WHAT:-none}" > calls
if [[ -d prepared ]]; then mv prepared results; fi
exit "$CODE"
""")
    make.chmod(0o755)
    body = """
set -euo pipefail
repo=$PWD out=$PWD here=$1
source "$here/steps.sh"
date() { echo "$ID"; }
scenario_result rsyslog-stopped "$PHASE" """ + ("'service stopped' " if broken else "") + "fleet-sim-test"
    done = subprocess.run(["bash", "-c", body, "test", str(ROOT / "tests/integration/qemu-lab")],
                          cwd=tmp_path, capture_output=True, text=True,
                          env=dict(PATH=f"{tools}:/usr/bin:/bin", PHASE=phase, ID=RUN_ID, CODE=str(1 if fault == "wrong-exit" else code),
                                   RFL_BREAK="inherited", RFL_BREAK_WHAT="unrelated"))
    assert (done.returncode == 0) == (fault is None), done.stdout + done.stderr
    if fault == "old-run":
        assert not (tmp_path / "calls").exists()
    else:
        expected = "rsyslog-stopped service stopped" if broken else "none none"
        assert (tmp_path / "calls").read_text().strip() == f"fleet-sim-test RUN={RUN_ID} {expected}"
