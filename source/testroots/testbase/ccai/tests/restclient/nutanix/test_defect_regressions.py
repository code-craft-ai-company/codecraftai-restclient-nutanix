"""
    .. module:: test_defect_regressions
        :platform: Darwin, Linux, Unix, Windows
        :synopsis: Regression tests for the Mythos 2026-12 findings fixed in
                   the Nutanix Prism Central client (MYT-174, MYT-235,
                   MYT-607, MYT-608, MYT-657).  HTTP is intercepted with
                   requests_mock; no Prism Central is contacted.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


import copy
import inspect

from typing import Any, Dict, List, Optional

import requests_mock

from ccai.restclient.base.taskhandle import TaskState

from ccai.restclient.nutanix.nutanixclient import NutanixClient
from ccai.restclient.nutanix.specs.nutanixspecs import VmSpec

from .testsupport import (
    PRISM_BASE, fast_aspects, make_client, make_credential, task_payload,
    write_response
)


def _vm_entity(*, uuid: str, power_state: str,
               disk_list: Optional[List[Dict[str, Any]]] = None,
               nic_list: Optional[List[Dict[str, Any]]] = None
               ) -> Dict[str, Any]:
    """
        Build a Prism Central VM entity as returned by ``GET /vms/{uuid}``.

        :param uuid: The VM uuid.
        :param power_state: The VM power state.
        :param disk_list: Optional stored disk entries.
        :param nic_list: Optional stored NIC entries.

        :returns: The VM entity dict.
    """
    rtnval = {
        "metadata": {"uuid": uuid, "kind": "vm", "spec_version": 3},
        "spec": {"name": "vm-a", "resources": {
            "power_state": power_state,
            "disk_list": disk_list if disk_list is not None else [],
            "nic_list": nic_list if nic_list is not None else [],
        }},
        "status": {"name": "vm-a", "resources": {"power_state": power_state}},
    }
    return rtnval


def _stored_disk() -> Dict[str, Any]:
    """
        Build a disk entry as Prism stores it (enriched with uuid, bytes and
        the disk address).

        :returns: The stored disk dict.
    """
    rtnval = {
        "disk_size_mib": 10240, "disk_size_bytes": 10737418240,
        "uuid": "disk-uuid-3",
        "device_properties": {
            "device_type": "DISK",
            "disk_address": {"adapter_type": "SCSI", "device_index": 1},
        },
    }
    return rtnval


# ----------------------------------------------------------------------
# MYT-174: pre-completed handles must not poll the entity uuid as a task
# ----------------------------------------------------------------------

def test_myt174_completed_handle_wait_makes_no_task_call() -> None:
    """
        A pre-completed handle's ``wait`` succeeds without any HTTP call.

        :returns: ``None``.
    """
    client = make_client()
    handle = client.completed_handle_for_entity(entity_uuid="vm-uuid-1234")
    with requests_mock.Mocker() as mock:
        mock.get("{}/tasks/vm-uuid-1234".format(PRISM_BASE), status_code=404,
                 json={"message_list": [{"reason": "ENTITY_NOT_FOUND"}]})
        result = handle.wait(aspects=fast_aspects())
        call_count = mock.call_count

    assert call_count == 0, "wait() polled /tasks/<entity uuid>"
    assert result.state == TaskState.SUCCEEDED
    assert handle.is_done() is True
    return


def test_myt174_completed_handle_returns_wrapped_entity_uuid() -> None:
    """
        A pre-completed handle's ``result_entity_uuid`` is the wrapped uuid.

        :returns: ``None``.
    """
    client = make_client()
    handle = client.completed_handle_for_entity(entity_uuid="vpc-uuid-1")
    with requests_mock.Mocker() as mock:
        mock.get("{}/tasks/vpc-uuid-1".format(PRISM_BASE), status_code=404,
                 json={"message_list": [{"reason": "ENTITY_NOT_FOUND"}]})
        result = handle.result_entity_uuid(aspects=fast_aspects())
        call_count = mock.call_count

    assert result == "vpc-uuid-1", "got {!r}".format(result)
    assert call_count == 0
    return


def test_myt174_power_off_already_off_then_wait_succeeds() -> None:
    """
        ``power_off`` on an already-OFF VM returns a handle whose ``wait``
        succeeds without polling a task that never existed.

        :returns: ``None``.
    """
    client = make_client()
    with requests_mock.Mocker() as mock:
        mock.get("{}/vms/vm-1".format(PRISM_BASE),
                 json=_vm_entity(uuid="vm-1", power_state="OFF"))
        mock.get("{}/tasks/vm-1".format(PRISM_BASE), status_code=404,
                 json={"message_list": [{"reason": "ENTITY_NOT_FOUND"}]})
        handle = client.vms.power_off(vm_uuid="vm-1", aspects=fast_aspects())
        result = handle.wait(aspects=fast_aspects())

    assert result.state == TaskState.SUCCEEDED
    return


# ----------------------------------------------------------------------
# MYT-235: TLS verification default and constructor opt-out (decision D2)
# ----------------------------------------------------------------------

def test_myt235_verify_certificate_defaults_true() -> None:
    """
        The client verifies TLS certificates by default.

        :returns: ``None``.
    """
    client = NutanixClient(credential=make_credential())
    assert client._verify_certificate is True, "default must verify TLS"
    return


def test_myt235_constructor_accepts_verify_certificate_opt_out() -> None:
    """
        ``verify_certificate=False`` is an explicit opt-out.

        :returns: ``None``.
    """
    params = inspect.signature(NutanixClient.__init__).parameters
    assert "verify_certificate" in params
    client = NutanixClient(credential=make_credential(),
                           verify_certificate=False)
    assert client._verify_certificate is False
    return


# ----------------------------------------------------------------------
# MYT-607: restart must request a power transition
# ----------------------------------------------------------------------

def test_myt607_restart_powers_off_then_on() -> None:
    """
        ``restart`` on a running VM PUTs ``OFF``, waits for that task and
        then PUTs ``ON``; it never re-submits the unchanged ``ON`` intent.

        :returns: ``None``.
    """
    client = make_client()
    vm_on = _vm_entity(uuid="vm-1", power_state="ON")
    vm_off = _vm_entity(uuid="vm-1", power_state="OFF")
    vm_off["metadata"]["spec_version"] = 4
    with requests_mock.Mocker() as mock:
        mock.get("{}/vms/vm-1".format(PRISM_BASE),
                 [{"json": vm_on}, {"json": vm_off}])
        mock.put("{}/vms/vm-1".format(PRISM_BASE),
                 [{"json": write_response(task_uuid="t-off")},
                  {"json": write_response(task_uuid="t-on")}])
        mock.get("{}/tasks/t-off".format(PRISM_BASE),
                 json=task_payload(uuid="t-off", status="SUCCEEDED"))
        handle = client.vms.restart(vm_uuid="vm-1", aspects=fast_aspects())
        history = list(mock.request_history)

    calls = ["{} {}".format(req.method, req.path) for req in history]
    assert calls == [
        "GET /api/nutanix/v3/vms/vm-1",
        "PUT /api/nutanix/v3/vms/vm-1",
        "GET /api/nutanix/v3/tasks/t-off",
        "GET /api/nutanix/v3/vms/vm-1",
        "PUT /api/nutanix/v3/vms/vm-1",
    ], calls
    puts = [req for req in history if req.method == "PUT"]
    states = [req.json()["spec"]["resources"]["power_state"] for req in puts]
    assert states == ["OFF", "ON"], states
    assert puts[1].json()["metadata"]["spec_version"] == 4
    assert handle.task_id() == "t-on"
    return


# ----------------------------------------------------------------------
# MYT-608: attach idempotency vs server-enriched entries (decision D23)
# ----------------------------------------------------------------------

def test_myt608_reattach_same_nic_is_noop_against_enriched_entry() -> None:
    """
        A NIC descriptor contained in a stored (enriched) NIC entry is
        already attached: no PUT is sent.

        :returns: ``None``.
    """
    client = make_client()
    nic = {"subnet_reference": {"kind": "subnet", "uuid": "subnet-1"}}
    enriched = copy.deepcopy(nic)
    enriched.update({"uuid": "nic-uuid-9", "mac_address": "50:6b:8d:00:00:01",
                     "nic_type": "NORMAL_NIC", "is_connected": True})
    current = _vm_entity(uuid="vm-1", power_state="ON", nic_list=[enriched])
    with requests_mock.Mocker() as mock:
        mock.get("{}/vms/vm-1".format(PRISM_BASE), json=current)
        mock.put("{}/vms/vm-1".format(PRISM_BASE),
                 json=write_response(task_uuid="t-2"))
        handle = client.vms.attach_nic(vm_uuid="vm-1", nic=nic,
                                       aspects=fast_aspects())
        puts = [req for req in mock.request_history if req.method == "PUT"]

    assert len(puts) == 0, "duplicate NIC appended"
    assert handle.is_done() is True
    return


def test_myt608_attach_nic_on_other_subnet_appends() -> None:
    """
        A NIC whose subnet differs from every stored NIC is appended.

        :returns: ``None``.
    """
    client = make_client()
    stored = {"subnet_reference": {"kind": "subnet", "uuid": "subnet-1"},
              "uuid": "nic-uuid-9", "mac_address": "50:6b:8d:00:00:01"}
    nic = {"subnet_reference": {"kind": "subnet", "uuid": "subnet-2"}}
    current = _vm_entity(uuid="vm-1", power_state="ON", nic_list=[stored])
    with requests_mock.Mocker() as mock:
        mock.get("{}/vms/vm-1".format(PRISM_BASE), json=current)
        mock.put("{}/vms/vm-1".format(PRISM_BASE),
                 json=write_response(task_uuid="t-2"))
        client.vms.attach_nic(vm_uuid="vm-1", nic=nic, aspects=fast_aspects())
        puts = [req for req in mock.request_history if req.method == "PUT"]

    assert len(puts) == 1
    nic_list = puts[0].json()["spec"]["resources"]["nic_list"]
    assert nic_list == [stored, nic], nic_list
    return


def test_myt608_reattach_disk_by_address_is_noop() -> None:
    """
        A disk descriptor naming the disk address of a stored disk is
        already attached: no PUT is sent.

        :returns: ``None``.
    """
    client = make_client()
    disk = {"disk_size_mib": 10240,
            "device_properties": {
                "device_type": "DISK",
                "disk_address": {"adapter_type": "SCSI", "device_index": 1},
            }}
    current = _vm_entity(uuid="vm-1", power_state="ON",
                         disk_list=[_stored_disk()])
    with requests_mock.Mocker() as mock:
        mock.get("{}/vms/vm-1".format(PRISM_BASE), json=current)
        mock.put("{}/vms/vm-1".format(PRISM_BASE),
                 json=write_response(task_uuid="t-3"))
        client.vms.attach_disk(vm_uuid="vm-1", disk=disk,
                               aspects=fast_aspects())
        puts = [req for req in mock.request_history if req.method == "PUT"]

    assert len(puts) == 0, "duplicate disk appended"
    return


def test_myt608_reattach_disk_by_uuid_is_noop() -> None:
    """
        A disk descriptor naming the uuid of a stored disk is already
        attached: no PUT is sent.

        :returns: ``None``.
    """
    client = make_client()
    disk = {"uuid": "disk-uuid-3"}
    current = _vm_entity(uuid="vm-1", power_state="ON",
                         disk_list=[_stored_disk()])
    with requests_mock.Mocker() as mock:
        mock.get("{}/vms/vm-1".format(PRISM_BASE), json=current)
        client.vms.attach_disk(vm_uuid="vm-1", disk=disk,
                               aspects=fast_aspects())
        methods = [req.method for req in mock.request_history]

    assert methods == ["GET"], methods
    return


def test_myt608_disk_without_identity_key_is_appended() -> None:
    """
        A disk descriptor with no identity key always adds a disk, so a
        second disk of the same size can be attached (decision D23).

        :returns: ``None``.
    """
    client = make_client()
    disk = {"disk_size_mib": 10240}
    current = _vm_entity(uuid="vm-1", power_state="ON",
                         disk_list=[_stored_disk()])
    with requests_mock.Mocker() as mock:
        mock.get("{}/vms/vm-1".format(PRISM_BASE), json=current)
        mock.put("{}/vms/vm-1".format(PRISM_BASE),
                 json=write_response(task_uuid="t-3"))
        handle = client.vms.attach_disk(vm_uuid="vm-1", disk=disk,
                                        aspects=fast_aspects())
        puts = [req for req in mock.request_history if req.method == "PUT"]

    assert len(puts) == 1
    disk_list = puts[0].json()["spec"]["resources"]["disk_list"]
    assert disk_list == [_stored_disk(), disk], disk_list
    assert handle.task_id() == "t-3"
    return


def test_myt608_disk_at_other_address_is_appended() -> None:
    """
        A disk descriptor naming a free disk address is appended.

        :returns: ``None``.
    """
    client = make_client()
    disk = {"disk_size_mib": 10240,
            "device_properties": {
                "device_type": "DISK",
                "disk_address": {"adapter_type": "SCSI", "device_index": 2},
            }}
    current = _vm_entity(uuid="vm-1", power_state="ON",
                         disk_list=[_stored_disk()])
    with requests_mock.Mocker() as mock:
        mock.get("{}/vms/vm-1".format(PRISM_BASE), json=current)
        mock.put("{}/vms/vm-1".format(PRISM_BASE),
                 json=write_response(task_uuid="t-3"))
        client.vms.attach_disk(vm_uuid="vm-1", disk=disk,
                               aspects=fast_aspects())
        puts = [req for req in mock.request_history if req.method == "PUT"]

    assert len(puts) == 1
    return


# ----------------------------------------------------------------------
# MYT-657: Prism Central v3 clone body and use_categories_mapping (D35)
#
# No published Prism Central v3 OpenAPI document is available in this repo
# or its venv, so these contract tests pin the documented v3 clone input
# shape: {"metadata": <vm_metadata>, "override_spec": <vm clone spec>}, with
# metadata.use_categories_mapping=True whenever categories_mapping is sent.
# Replace them with a test generated from the published spec, or a recorded
# Prism Central exchange, once one is available.
# ----------------------------------------------------------------------

def test_myt657_clone_sends_v3_override_spec_body() -> None:
    """
        ``vms.clone`` POSTs the v3 ``{metadata, override_spec}`` body.

        :returns: ``None``.
    """
    client = make_client()
    spec = VmSpec(name="clone-a", cluster_uuid="c-1", num_vcpus=2,
                  num_cores_per_vcpu=4, memory_mib=8192,
                  subnet_uuids=["sn-1"], cloud_init_user_data="dXNlcg==",
                  categories={"env": "prod"})
    with requests_mock.Mocker() as mock:
        mock.post("{}/vms/vm-src/clone".format(PRISM_BASE),
                  json=write_response(task_uuid="task-clone"))
        client.vms.clone(source_vm_uuid="vm-src", spec=spec,
                         aspects=fast_aspects())
        body = mock.request_history[0].json()

    expected = {
        "metadata": {
            "kind": "vm",
            "categories_mapping": {"env": ["prod"]},
            "use_categories_mapping": True,
        },
        "override_spec": {
            "name": "clone-a",
            "num_sockets": 2,
            "num_vcpus_per_socket": 4,
            "memory_size_mib": 8192,
            "nic_list": [
                {"subnet_reference": {"kind": "subnet", "uuid": "sn-1"}},
            ],
            "guest_customization": {"cloud_init": {"user_data": "dXNlcg=="}},
        },
    }
    assert body == expected, body
    return


def test_myt657_clone_without_subnets_keeps_source_nics() -> None:
    """
        A clone without ``subnet_uuids`` sends no ``nic_list`` override and
        no categories.

        :returns: ``None``.
    """
    client = make_client()
    spec = VmSpec(name="clone-b", cluster_uuid="c-1")
    with requests_mock.Mocker() as mock:
        mock.post("{}/vms/vm-src/clone".format(PRISM_BASE),
                  json=write_response(task_uuid="task-clone"))
        client.vms.clone(source_vm_uuid="vm-src", spec=spec,
                         aspects=fast_aspects())
        body = mock.request_history[0].json()

    assert "spec_list" not in body
    assert "nic_list" not in body["override_spec"]
    assert body["metadata"] == {"kind": "vm"}
    return


def test_myt657_create_flags_categories_mapping() -> None:
    """
        ``VmSpec.to_payload`` sends ``use_categories_mapping: True`` with a
        ``categories_mapping``.

        :returns: ``None``.
    """
    spec = VmSpec(name="vm-c", cluster_uuid="c-1",
                  categories={"env": "prod"})
    metadata = spec.to_payload()["metadata"]
    assert metadata["categories_mapping"] == {"env": ["prod"]}
    assert metadata["use_categories_mapping"] is True
    return


def test_myt657_apply_categories_flags_categories_mapping() -> None:
    """
        ``categories.apply_categories`` PUTs the mapping with
        ``use_categories_mapping: True``.

        :returns: ``None``.
    """
    client = make_client()
    vm_entity = _vm_entity(uuid="vm-1", power_state="ON")
    with requests_mock.Mocker() as mock:
        mock.put("{}/categories/env".format(PRISM_BASE), json={})
        mock.put("{}/categories/env/prod".format(PRISM_BASE), json={})
        mock.get("{}/vms/vm-1".format(PRISM_BASE), json=vm_entity)
        mock.put("{}/vms/vm-1".format(PRISM_BASE),
                 json=write_response(task_uuid="task-cat"))
        mock.get("{}/tasks/task-cat".format(PRISM_BASE),
                 json=task_payload(uuid="task-cat", status="SUCCEEDED"))
        client.categories.apply_categories(entity_type="vms",
                                           entity_uuid="vm-1",
                                           categories=[{"env": "prod"}],
                                           aspects=fast_aspects())
        puts = [req for req in mock.request_history
                if req.method == "PUT" and req.path.endswith("/vms/vm-1")]

    metadata = puts[0].json()["metadata"]
    assert metadata["categories_mapping"] == {"env": ["prod"]}
    assert metadata["use_categories_mapping"] is True
    return


def test_myt657_update_flags_categories_mapping() -> None:
    """
        ``vms.update`` with categories sends ``use_categories_mapping: True``
        so the new mapping wins over the stored legacy ``categories``.

        :returns: ``None``.
    """
    client = make_client()
    vm_entity = _vm_entity(uuid="vm-1", power_state="ON")
    vm_entity["metadata"]["categories"] = {"env": "dev"}
    spec = VmSpec(name="vm-a", cluster_uuid="c-1", categories={"env": "prod"})
    with requests_mock.Mocker() as mock:
        mock.get("{}/vms/vm-1".format(PRISM_BASE), json=vm_entity)
        mock.put("{}/vms/vm-1".format(PRISM_BASE),
                 json=write_response(task_uuid="task-up"))
        client.vms.update(vm_uuid="vm-1", spec=spec, aspects=fast_aspects())
        body = [req for req in mock.request_history
                if req.method == "PUT"][0].json()

    assert body["metadata"]["categories_mapping"] == {"env": ["prod"]}
    assert body["metadata"]["use_categories_mapping"] is True
    assert body["metadata"]["spec_version"] == 3
    return
