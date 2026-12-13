"""make cleanup removes only what carries the run id: by label in the cluster, by RFL_RUN on this host."""

import os
import subprocess
import sys
from unittest.mock import Mock

import pytest

from cleanup import __main__ as cleanup
from run.base import check_leftovers
from run.k8s import RUN_LABEL
from run.remote import CommandLog, Done, Remote

RUN_ID = "20261117T010203Z"
OTHER = "20261117T020304Z"
FORBIDDEN = ("kubeadm", "reset", "delete node", "netplan", "ip link", "ip addr", "virsh", "rdma link", "docker", "systemctl")


class FakeCluster:
    """A control plane whose kubectl answers from a table of label selectors and records every command."""

    def __init__(self, namespaces: list[str], stray_pods: list[str]):
        self.namespaces, self.stray_pods, self.commands = list(namespaces), list(stray_pods), []

    def __call__(self, command: str, timeout: float) -> Done:
        self.commands.append(command)
        if command.startswith("sudo test -f"):
            return Done(0, "", "")
        if " get namespace -l " in command:
            return Done(0, "".join(f"{n}\n" for n in self.namespaces), "")
        if " get pods -A -l " in command:
            return Done(0, "".join(f"{p}\n" for p in self.stray_pods), "")
        if " delete namespace -l " in command:
            self.namespaces = []
        if " delete pods -A -l " in command:
            self.stray_pods = []
        if "get pods,network-attachment-definitions" in command:
            return Done(0, "pod/server\nnetwork-attachment-definition.k8s.cni.cncf.io/rdma-lab-net\n", "")
        return Done(0, "", "")


def test_cluster_cleanup_deletes_only_by_the_run_label():
    cluster = FakeCluster(["namespace/rdma-lab"], ["pod/stray"])
    outcome = cleanup.clean_cluster(cluster, "cp1", RUN_ID)
    assert outcome.left == []
    changes = [c for c in cluster.commands if " delete " in c]
    assert changes == [c for c in changes if f"-l {RUN_LABEL}={RUN_ID} " in c] and len(changes) == 2
    assert not [c for c in cluster.commands for word in FORBIDDEN if word in c]
    assert any("rdma-lab-net" in line for line in outcome.lines)


def test_cluster_cleanup_reports_what_is_left():
    class Stuck(FakeCluster):
        def __call__(self, command, timeout):
            done = super().__call__(command, timeout)
            self.namespaces = ["namespace/rdma-lab"]
            return done

    outcome = cleanup.clean_cluster(Stuck(["namespace/rdma-lab"], []), "cp1", RUN_ID)
    assert outcome.left == ["namespace/rdma-lab"]


def test_without_a_cluster_nothing_is_deleted():
    commands = []

    def no_cluster(command, timeout):
        commands.append(command)
        return Done(1, "", "")

    outcome = cleanup.clean_cluster(no_cluster, "ibsim1", RUN_ID)
    assert outcome.left == [] and commands == ["sudo test -f /etc/kubernetes/admin.conf"]


@pytest.mark.parametrize("operation", ["sudo test", "get namespace", "get pods -A", "delete namespace", "delete pods -A"])
def test_cluster_cleanup_reports_failed_commands(operation):
    cluster = FakeCluster(["namespace/rdma-lab"], ["pod/stray"])

    def sh(command, timeout):
        done = cluster(command, timeout)
        return Done(255, "", "connection lost") if operation in command else done

    outcome = cleanup.clean_cluster(sh, "cp1", RUN_ID)
    assert any("connection lost" in line for line in outcome.left)


def test_cluster_cleanup_must_be_able_to_verify_deletion():
    cluster = FakeCluster(["namespace/rdma-lab"], [])

    def sh(command, timeout):
        if "get namespace" in command and not cluster.namespaces:
            return Done(1, "", "API unavailable")
        return cluster(command, timeout)

    assert any("API unavailable" in line for line in cleanup.clean_cluster(sh, "cp1", RUN_ID).left)


def guest_with_scan_error(fail_at):
    remote = Remote(cleanup.Host("worker1", ()), RUN_ID, CommandLog(None))
    scans = 0

    def sh(command):
        nonlocal scans
        if command.startswith("sudo sh -c"):
            scans += 1
            if scans == fail_at:
                return Done(255, "", "SSH disconnected")
        return Done(1 if command.startswith("test -d") else 0, "", "")

    remote.sh = sh
    return remote


@pytest.mark.parametrize("fail_at", [1, 2])
def test_failed_process_scan_fails_the_run_and_cleanup(fail_at):
    run = Mock(remote={"worker1": guest_with_scan_error(fail_at)})
    result = check_leftovers(run)
    assert result.status == "failed" and result.failure_class == "command-failed"
    assert "SSH disconnected" in run.raw.call_args.args[1]
    outcome = cleanup.clean_guest_processes(guest_with_scan_error(fail_at))
    assert any("SSH disconnected" in line for line in outcome.left)


def test_successful_empty_process_scan_still_passes():
    assert check_leftovers(Mock(remote={"worker1": guest_with_scan_error(None)})).status == "passed"
    assert cleanup.clean_guest_processes(guest_with_scan_error(None)).left == []


@pytest.mark.parametrize("operation", ["sudo rm", "test -d"])
def test_guest_directory_errors_prevent_a_clean_result(operation):
    remote = guest_with_scan_error(None)
    original = remote.sh
    remote.sh = lambda cmd: Done(124, "", "timed out") if cmd.startswith(operation) else original(cmd)
    assert any("timed out" in line for line in cleanup.clean_guest_processes(remote).left)


def test_the_run_marker_must_match_exactly():
    environ = b"HOME=/home/u\0RFL_RUN=" + RUN_ID.encode() + b"\0PATH=/bin\0"
    assert cleanup.carries_run(environ, RUN_ID)
    assert not cleanup.carries_run(environ, OTHER)
    assert not cleanup.carries_run(b"RFL_RUN=" + RUN_ID.encode() + b"X\0", RUN_ID)
    assert not cleanup.carries_run(b"NOT_RFL_RUN=" + RUN_ID.encode() + b"\0", RUN_ID)


def test_host_cleanup_stops_only_the_processes_of_the_run():
    def sleeper(run_id: str) -> subprocess.Popen:
        return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"], env={**os.environ, "RFL_RUN": run_id})

    mine, other = sleeper(RUN_ID), sleeper(OTHER)
    try:
        found = dict(cleanup.host_processes(RUN_ID))
        assert mine.pid in found and other.pid not in found
        outcome = cleanup.clean_host(RUN_ID)
        assert outcome.left == []
        assert mine.wait(timeout=10) == -9
        assert other.poll() is None
    finally:
        for process in (mine, other):
            process.kill()
            process.wait()


def test_host_cleanup_removes_only_the_temp_directories_named_after_the_run(tmp_path):
    mine, other, similar = tmp_path / f"rfl-ns3-decoy-{RUN_ID}-abc", tmp_path / f"rfl-ns3-decoy-{OTHER}-abc", tmp_path / f"x-{RUN_ID}-abc"
    for d in (mine, other, similar):
        d.mkdir()
        (d / "SimAI_simulator").write_text("")
    outcome = cleanup.clean_host(RUN_ID, temp_root=tmp_path)
    assert outcome.left == [] and f"removed {mine}" in outcome.lines
    assert not mine.exists() and other.exists() and similar.exists()
