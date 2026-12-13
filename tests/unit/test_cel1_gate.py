import copy
import json
import subprocess
from pathlib import Path

import pytest

from addons import __main__ as addons
from fleet import gate

FIXTURE = json.loads((Path(__file__).resolve().parents[1] / "fixtures/fleet/cel1-inventory-list.json").read_text())
INVENTED = {"cel1"}


def simulated(listing=FIXTURE):
    merged = copy.deepcopy(listing)
    for n, (host, own) in enumerate(sorted(merged["_meta"]["hostvars"].items())):
        own.update(ansible_host="127.0.0.1", ansible_port=22301 + n)
    merged["_meta"]["hostvars"]["cel1-cp-01"]["rfl_kubeconfig_server"] = "https://127.0.0.1:22340"
    return merged


def test_the_site_inventory_alone_is_refused_for_every_host():
    found = gate.inventory_refusals(FIXTURE, INVENTED)
    assert len([f for f in found if "ansible_host is unset" in f]) == 13
    assert any(f.startswith("cel1-cp-01: rfl_kubeconfig_server is unset") for f in found)


def test_the_simulation_override_passes():
    assert gate.inventory_refusals(simulated(), INVENTED) == []


def test_one_host_pointed_elsewhere_is_named():
    merged = simulated()
    merged["_meta"]["hostvars"]["cel1-dgx-04"]["ansible_host"] = "10.140.0.24"
    assert gate.inventory_refusals(merged, INVENTED) == ["cel1-dgx-04: ansible_host is 10.140.0.24, not 127.0.0.1"]


def test_a_kubeconfig_server_inside_the_site_is_refused_even_when_the_hosts_are_simulated():
    merged = simulated()
    merged["_meta"]["hostvars"]["cel1-cp-01"]["rfl_kubeconfig_server"] = "https://10.140.0.10:6443"
    assert gate.inventory_refusals(merged, INVENTED)[0].startswith("cel1-cp-01: rfl_kubeconfig_server is https://10.140.0.10:6443")


def test_an_inventory_of_a_site_that_is_not_invented_passes_through():
    other = copy.deepcopy(FIXTURE)
    for own in other["_meta"]["hostvars"].values():
        own["rfl_inventory"] = "elsewhere"
    assert gate.inventory_refusals(other, INVENTED) == []


def test_kubeconfig_servers_must_be_forwards_on_loopback():
    ok = {"clusters": [{"name": "kubernetes", "cluster": {"server": "https://127.0.0.1:22340"}}]}
    assert gate.kubeconfig_refusals(ok) == []
    bad = {"clusters": [{"name": "kubernetes", "cluster": {"server": "https://10.140.0.10:6443"}}]}
    assert gate.kubeconfig_refusals(bad) == ["cluster kubernetes: server https://10.140.0.10:6443 is not https://127.0.0.1:<forward>"]
    assert gate.kubeconfig_refusals({}) == ["the kubeconfig names no cluster"]
    assert gate.kubeconfig_refusals({"clusters": [{"name": "k", "cluster": {"server": "https://127.0.0.1.example:1"}}]})


@pytest.mark.parametrize("target", ["addons", "fleet-addons"])
@pytest.mark.parametrize("confirm", ["", "lab", "cel1"])
def test_cel1_make_targets_refuse_without_confirmation_and_connection(tmp_path, target, confirm):
    config = tmp_path / "kubeconfig"
    config.write_text("clusters: []\n")
    done = subprocess.run(["make", "-o", "tools", target, "ENV=cel1", f"CONFIRM={confirm}", "FLEET_CONNECT=",
                           f"KUBECONFIG_FILE={config}", f"CEL1_KUBECONFIG={config}", "ADDONS=echo HELM_CALLED"],
                          cwd=addons.REPO_ROOT, text=True, capture_output=True)
    assert done.returncode == 2 and "HELM_CALLED" not in done.stdout
    assert ("FLEET_CONNECT" if confirm == "cel1" else "CONFIRM=cel1") in done.stderr


@pytest.mark.parametrize("case", [
    "direct", "no-confirm", "no-connect", "missing-file", "remote-host", "remote-api", "other-forward",
    "malformed", "empty", "ok", "lab",
])
def test_apply_guards_cel1_before_any_helm_command(tmp_path, monkeypatch, case):
    connect, config = tmp_path / "inventory.yml", tmp_path / "config"
    if case != "missing-file":
        connect.write_text("all: {}\n")
    server = {"remote-api": "https://10.140.0.10:6443", "other-forward": "https://127.0.0.1:22643"}.get(
        case, "https://127.0.0.1:22340")
    config.write_text(json.dumps({"clusters": [{"name": "cluster", "cluster": {"server": server}}]}))
    if case == "malformed":
        config.write_text("clusters: [bad]\n")
    listing = {} if case == "empty" else simulated()
    if case == "remote-host":
        listing["_meta"]["hostvars"]["cel1-dgx-04"]["ansible_host"] = "10.140.0.24"
    helm = []

    def command(argv, **kwargs):
        if Path(argv[0]).name == "ansible-inventory":
            assert str(connect) in argv
            return subprocess.CompletedProcess(argv, 0, json.dumps(listing), "")
        helm.append(argv)
        return subprocess.CompletedProcess(argv, 0, "null", "")

    monkeypatch.setattr(subprocess, "run", command)
    args = ["apply", "--env", "lab" if case == "lab" else "cel1", "--kubeconfig", str(config), "--release", "cilium"]
    if case not in ("lab", "direct", "no-confirm"):
        args += ["--confirm", "cel1"]
    if case not in ("lab", "direct", "no-connect"):
        args += ["--connect", str(connect)]
    if case in ("ok", "lab"):
        assert addons.main(args) == 0
        assert any("upgrade" in argv for argv in helm)
    else:
        assert addons.main(args) == 2
        assert not helm
