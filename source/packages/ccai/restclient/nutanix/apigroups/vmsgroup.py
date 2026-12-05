"""
    .. module:: vmsgroup
        :platform: Darwin, Linux, Unix, Windows
        :synopsis: Module that contains the :class:`VmsGroup` api group for
                   the Prism Central virtual-machine lifecycle.

    .. moduleauthor:: Myron Walker <myron.walker@gmail.com>
"""

__author__ = "Myron Walker"
__copyright__ = "Copyright 2026, Code Craft AI LLC"
__credits__ = []


import copy

from typing import Any, Dict, List, Optional

from ccai.errors.exceptions import SemanticError

from ccai.restclient.base.restapigroup import RestApiGroup

from ccai.restclient.nutanix.aspectsnutanix import (
    AspectsNutanix, DEFAULT_NUTANIX_ASPECTS
)
from ccai.restclient.nutanix.apigroups.groupsupport import iter_list_entities
from ccai.restclient.nutanix.model.nutanixvm import NutanixVm
from ccai.restclient.nutanix.model.nutanixtaskhandle import NutanixTaskHandle
from ccai.restclient.nutanix.specs.nutanixspecs import (
    VmSpec, flag_categories_mapping
)


def is_subset_of(*, subset: Any, container: Any) -> bool:
    """
        Report whether ``subset`` is contained in ``container``.

        Dicts match when every key of ``subset`` is present in ``container``
        with a recursively matching value; any other value must be equal.
        Prism enriches the entries it stores (``uuid``, ``mac_address``,
        ``device_properties`` ...), so a caller descriptor is compared as a
        subset of the stored entry rather than for equality.

        :param subset: The caller-supplied descriptor (or sub-value).
        :param container: The stored entry (or sub-value).

        :returns: ``True`` when ``subset`` is contained in ``container``.
    """
    rtnval = False
    if isinstance(subset, dict):
        if isinstance(container, dict):
            rtnval = True
            for key, value in subset.items():
                if key not in container:
                    rtnval = False
                    break
                if not is_subset_of(subset=value, container=container[key]):
                    rtnval = False
                    break
    else:
        rtnval = subset == container
    return rtnval


def nic_already_attached(*, existing: Dict[str, Any],
                         wanted: Dict[str, Any]) -> bool:
    """
        Report whether the NIC descriptor ``wanted`` is already attached as
        the stored NIC entry ``existing``.

        A NIC is already attached when every key/value of ``wanted`` is
        contained in the stored entry (subset match, see
        :func:`is_subset_of`).  To attach a second NIC on the same subnet,
        give the new NIC a distinguishing field such as ``mac_address``.

        :param existing: A NIC entry read back from Prism.
        :param wanted: The caller's NIC descriptor.

        :returns: ``True`` when the NIC is already attached.
    """
    rtnval = is_subset_of(subset=wanted, container=existing)
    return rtnval


def disk_already_attached(*, existing: Dict[str, Any],
                          wanted: Dict[str, Any]) -> bool:
    """
        Report whether the disk descriptor ``wanted`` is already attached as
        the stored disk entry ``existing``.

        Disks are matched by identity, because two disks with the same size
        and type are legitimately distinct.  ``wanted`` identifies a disk
        through its ``uuid`` or through
        ``device_properties.disk_address`` with a ``device_index`` (and
        ``adapter_type`` when given).  A descriptor equal to the stored entry
        also counts as attached.  A descriptor with no identity key is never
        considered attached, so each attach adds a disk.

        :param existing: A disk entry read back from Prism.
        :param wanted: The caller's disk descriptor.

        :returns: ``True`` when the disk is already attached.
    """
    rtnval = False
    wanted_uuid = wanted.get("uuid", None)
    wanted_properties = wanted.get("device_properties", None)
    wanted_address = None
    if isinstance(wanted_properties, dict):
        wanted_address = wanted_properties.get("disk_address", None)

    if wanted == existing:
        rtnval = True
    elif wanted_uuid is not None:
        rtnval = existing.get("uuid", None) == wanted_uuid
    elif isinstance(wanted_address, dict) and "device_index" in wanted_address:
        existing_properties = existing.get("device_properties", None)
        existing_address = None
        if isinstance(existing_properties, dict):
            existing_address = existing_properties.get("disk_address", None)
        rtnval = is_subset_of(subset=wanted_address,
                              container=existing_address)
    return rtnval


class VmsGroup(RestApiGroup):
    """
        :class:`VmsGroup` exposes the Prism Central VM lifecycle endpoints —
        create, clone, get, list (paged), update, power on/off, restart,
        delete — plus the disk/NIC attach-detach helpers.

        Every write operation returns a :class:`NutanixTaskHandle`; the
        created/cloned VM uuid is recoverable from the handle's terminal
        task result.
    """

    def list(self, *,
             aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
             ) -> List[NutanixVm]:
        """
            Enumerate every VM known to Prism Central.

            :param aspects: Behaviour control for the call.

            :returns: A list of :class:`NutanixVm` records.
        """
        client = self.client

        def _fetch_page(offset: int, length: int) -> Dict[str, Any]:
            page = client.post_list(entity="vms", offset=offset,
                                    length=length, action="list vms",
                                    aspects=aspects)
            return page

        entities = iter_list_entities(fetch_page=_fetch_page, aspects=aspects)
        rtnval: List[NutanixVm] = []
        for entity in entities:
            rtnval.append(NutanixVm.from_dict(entity))
        return rtnval

    def get(self, *, vm_uuid: str,
            aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS) -> NutanixVm:
        """
            Retrieve a single VM by uuid.

            :param vm_uuid: The VM uuid.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixVm` record.

            :raises: :class:`SemanticError` on a non-2xx response.
        """
        payload = self.client.get_entity(entity="vms", entity_uuid=vm_uuid,
                                         action="get vm", aspects=aspects)
        rtnval = NutanixVm.from_dict(payload)
        return rtnval

    def find_by_name(self, *, name: str,
                     aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
                     ) -> Optional[NutanixVm]:
        """
            Return the VM with the given name, or ``None``.

            :param name: The VM name to match.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixVm` or ``None``.
        """
        for vm in self.list(aspects=aspects):
            if vm.name == name:
                rtnval: Optional[NutanixVm] = vm
                return rtnval
        rtnval = None
        return rtnval

    def create(self, *, spec: VmSpec,
               aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
               ) -> NutanixTaskHandle:
        """
            Create a VM from an intent spec.

            :param spec: The :class:`VmSpec` intent spec.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixTaskHandle`.
        """
        payload = spec.to_payload()
        rtnval = self.client.post_intent(entity="vms", payload=payload,
                                         action="create vm", aspects=aspects)
        return rtnval

    def clone(self, *, source_vm_uuid: str, spec: VmSpec,
              aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
              ) -> NutanixTaskHandle:
        """
            Clone an existing VM, overriding name and hardware via ``spec``.

            Sends the Prism Central v3 clone body built by
            :meth:`VmSpec.to_clone_payload`.

            :param source_vm_uuid: The uuid of the VM to clone.
            :param spec: The :class:`VmSpec` carrying the clone overrides.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixTaskHandle`.
        """
        if source_vm_uuid is None or len(source_vm_uuid) == 0:
            raise SemanticError("clone requires a non-empty source_vm_uuid.")

        # Prism Central v3 clone input: {"metadata", "override_spec"}.
        clone_payload = spec.to_clone_payload()

        rtnval = self.client.post_action(entity="vms",
                                         entity_uuid=source_vm_uuid,
                                         action_leaf="clone",
                                         payload=clone_payload,
                                         action="clone vm", aspects=aspects)
        return rtnval

    def update(self, *, vm_uuid: str, spec: VmSpec,
               aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
               ) -> NutanixTaskHandle:
        """
            Replace a VM's intent spec with a fresh ``VmSpec`` payload.

            :param vm_uuid: The VM uuid.
            :param spec: The :class:`VmSpec` replacement.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixTaskHandle`.
        """
        current = self.client.get_entity(entity="vms", entity_uuid=vm_uuid,
                                         action="get vm for update",
                                         aspects=aspects)
        payload = spec.to_payload()
        metadata = copy.deepcopy(current.get("metadata", {}))
        metadata.update(payload.get("metadata", {}))
        payload["metadata"] = flag_categories_mapping(metadata=metadata)
        rtnval = self.client.put_intent(entity="vms", entity_uuid=vm_uuid,
                                        payload=payload, action="update vm",
                                        aspects=aspects)
        return rtnval

    def delete(self, *, vm_uuid: str,
               aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
               ) -> None:
        """
            Delete a VM by uuid; an unknown uuid is a no-op.

            :param vm_uuid: The VM uuid.
            :param aspects: Behaviour control for the call.

            :returns: ``None``.
        """
        self.client.delete_intent(entity="vms", entity_uuid=vm_uuid,
                                  action="delete vm", aspects=aspects)
        return

    def power_on(self, *, vm_uuid: str,
                 aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
                 ) -> NutanixTaskHandle:
        """
            Power a VM on (idempotent when already ``ON``).

            :param vm_uuid: The VM uuid.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixTaskHandle`.
        """
        rtnval = self._set_power_state(vm_uuid=vm_uuid, power_state="ON",
                                       aspects=aspects)
        return rtnval

    def power_off(self, *, vm_uuid: str,
                  aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
                  ) -> NutanixTaskHandle:
        """
            Power a VM off (idempotent when already ``OFF``).

            :param vm_uuid: The VM uuid.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixTaskHandle`.
        """
        rtnval = self._set_power_state(vm_uuid=vm_uuid, power_state="OFF",
                                       aspects=aspects)
        return rtnval

    def restart(self, *, vm_uuid: str,
                aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
                ) -> NutanixTaskHandle:
        """
            Restart a VM by powering it off and then on again.

            Prism Central v3 is declarative: PUTting an ``ON`` intent onto a
            VM that is already ``ON`` requests no change.  The restart is
            therefore two intent transitions: ``OFF`` (waited on with the
            completion interval/timeout of ``aspects``) followed by ``ON``.
            The ``OFF`` transition is a hard power-off.  A VM that is
            already ``OFF`` is only powered on.

            :param vm_uuid: The VM uuid.
            :param aspects: Behaviour control for the calls and for the
                wait on the power-off task.

            :returns: The :class:`NutanixTaskHandle` of the power-on.
        """
        off_handle = self._set_power_state(vm_uuid=vm_uuid,
                                           power_state="OFF",
                                           aspects=aspects)
        off_handle.wait(aspects=aspects)

        rtnval = self._set_power_state(vm_uuid=vm_uuid, power_state="ON",
                                       aspects=aspects)
        return rtnval

    def attach_disk(self, *, vm_uuid: str, disk: Dict[str, Any],
                    aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
                    ) -> NutanixTaskHandle:
        """
            Attach a disk to a VM by appending it to the disk list.

            Idempotent by identity: when ``disk`` names a disk that is
            already attached (by ``uuid``, by
            ``device_properties.disk_address`` with a ``device_index``, or as
            an identical descriptor) the call is a no-op that returns an
            already-completed handle.  A descriptor without an identity key
            always adds a disk, so two disks of the same size can be
            attached.  See :func:`disk_already_attached`.

            :param vm_uuid: The VM uuid.
            :param disk: The Prism disk descriptor to append.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixTaskHandle`.
        """
        rtnval = self._mutate_resource_list(vm_uuid=vm_uuid,
                                            list_field="disk_list",
                                            add_item=disk,
                                            add_match=disk_already_attached,
                                            remove_predicate=None,
                                            action="attach disk",
                                            aspects=aspects)
        return rtnval

    def detach_disk(self, *, vm_uuid: str, disk_uuid: str,
                    aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
                    ) -> NutanixTaskHandle:
        """
            Detach a disk from a VM by uuid.

            :param vm_uuid: The VM uuid.
            :param disk_uuid: The uuid of the disk to remove.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixTaskHandle`.
        """
        def _predicate(item: Dict[str, Any]) -> bool:
            return item.get("uuid", None) == disk_uuid

        rtnval = self._mutate_resource_list(vm_uuid=vm_uuid,
                                            list_field="disk_list",
                                            add_item=None,
                                            remove_predicate=_predicate,
                                            action="detach disk",
                                            aspects=aspects)
        return rtnval

    def attach_nic(self, *, vm_uuid: str, nic: Dict[str, Any],
                   aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
                   ) -> NutanixTaskHandle:
        """
            Attach a NIC to a VM by appending it to the NIC list.

            Idempotent: when every key/value of ``nic`` is already present
            in an attached NIC (which Prism enriches with ``uuid``,
            ``mac_address`` ...) the call is a no-op that returns an
            already-completed handle.  To add a second NIC on the same
            subnet, give it a distinguishing field such as ``mac_address``.
            See :func:`nic_already_attached`.

            :param vm_uuid: The VM uuid.
            :param nic: The Prism NIC descriptor to append.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixTaskHandle`.
        """
        rtnval = self._mutate_resource_list(vm_uuid=vm_uuid,
                                            list_field="nic_list",
                                            add_item=nic,
                                            add_match=nic_already_attached,
                                            remove_predicate=None,
                                            action="attach nic",
                                            aspects=aspects)
        return rtnval

    def detach_nic(self, *, vm_uuid: str, nic_uuid: str,
                   aspects: AspectsNutanix = DEFAULT_NUTANIX_ASPECTS
                   ) -> NutanixTaskHandle:
        """
            Detach a NIC from a VM by uuid.

            :param vm_uuid: The VM uuid.
            :param nic_uuid: The uuid of the NIC to remove.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixTaskHandle`.
        """
        def _predicate(item: Dict[str, Any]) -> bool:
            return item.get("uuid", None) == nic_uuid

        rtnval = self._mutate_resource_list(vm_uuid=vm_uuid,
                                            list_field="nic_list",
                                            add_item=None,
                                            remove_predicate=_predicate,
                                            action="detach nic",
                                            aspects=aspects)
        return rtnval

    # -- internals ----------------------------------------------------

    def _set_power_state(self, *, vm_uuid: str, power_state: str,
                         aspects: AspectsNutanix,
                         force: bool = False) -> NutanixTaskHandle:
        """
            PUT a VM's intent spec with the requested power state.

            :param vm_uuid: The VM uuid.
            :param power_state: ``ON`` or ``OFF``.
            :param aspects: Behaviour control for the call.
            :param force: When ``True`` the PUT is issued even when the VM
                already reports the requested state (used by ``restart``).

            :returns: A :class:`NutanixTaskHandle`.
        """
        client = self.client
        current = client.get_entity(entity="vms", entity_uuid=vm_uuid,
                                    action="get vm for power",
                                    aspects=aspects)
        resources = current.get("spec", {}).get("resources", {})
        existing_state = resources.get("power_state", None)

        if force is False and existing_state == power_state:
            rtnval = client.completed_handle_for_entity(entity_uuid=vm_uuid)
            return rtnval

        payload = self._build_put_payload(current=current)
        payload["spec"]["resources"]["power_state"] = power_state
        rtnval = client.put_intent(entity="vms", entity_uuid=vm_uuid,
                                   payload=payload, action="set power state",
                                   aspects=aspects)
        return rtnval

    def _mutate_resource_list(self, *, vm_uuid: str, list_field: str,
                              add_item: Optional[Dict[str, Any]],
                              remove_predicate: Optional[Any],
                              action: str,
                              aspects: AspectsNutanix,
                              add_match: Optional[Any] = None
                              ) -> NutanixTaskHandle:
        """
            Add to or remove from a VM ``resources`` list field, then PUT.

            :param vm_uuid: The VM uuid.
            :param list_field: ``disk_list`` or ``nic_list``.
            :param add_item: A descriptor to append, or ``None``.
            :param add_match: A callable ``(existing=, wanted=) -> bool``
                deciding whether ``add_item`` is already present; ``None``
                means dict equality.
            :param remove_predicate: A callable selecting items to remove,
                or ``None``.
            :param action: A short description for error messages.
            :param aspects: Behaviour control for the call.

            :returns: A :class:`NutanixTaskHandle`.
        """
        client = self.client
        current = client.get_entity(entity="vms", entity_uuid=vm_uuid,
                                     action="get vm for {}".format(action),
                                     aspects=aspects)
        payload = self._build_put_payload(current=current)
        items: List[Dict[str, Any]] = payload["spec"]["resources"].get(
            list_field, []
        )

        if add_item is not None:
            already_present = False
            for item in items:
                if add_match is None:
                    if item == add_item:
                        already_present = True
                elif add_match(existing=item, wanted=add_item) is True:
                    already_present = True
            if already_present is True:
                rtnval = client.completed_handle_for_entity(
                    entity_uuid=vm_uuid
                )
                return rtnval
            items.append(copy.deepcopy(add_item))

        if remove_predicate is not None:
            kept: List[Dict[str, Any]] = []
            removed_any = False
            for item in items:
                if remove_predicate(item) is True:
                    removed_any = True
                else:
                    kept.append(item)
            if removed_any is False:
                rtnval = client.completed_handle_for_entity(
                    entity_uuid=vm_uuid
                )
                return rtnval
            items = kept

        payload["spec"]["resources"][list_field] = items
        rtnval = client.put_intent(entity="vms", entity_uuid=vm_uuid,
                                   payload=payload, action=action,
                                   aspects=aspects)
        return rtnval

    @staticmethod
    def _build_put_payload(*, current: Dict[str, Any]) -> Dict[str, Any]:
        """
            Build a PUT-ready intent payload from a fetched VM entity.

            Prism PUT requires the ``spec`` plus a ``metadata`` carrying the
            current ``spec_version``; the ``status`` block is dropped.  A
            ``categories_mapping`` in the metadata is sent with
            ``use_categories_mapping: True``.

            :param current: The fetched VM entity dict.

            :returns: A PUT-ready intent dict.
        """
        spec = copy.deepcopy(current.get("spec", {}))
        if "resources" not in spec:
            spec["resources"] = {}

        metadata = copy.deepcopy(current.get("metadata", {}))
        flag_categories_mapping(metadata=metadata)

        rtnval: Dict[str, Any] = {
            "spec": spec,
            "metadata": metadata,
            "api_version": current.get("api_version", "3.1.0"),
        }
        return rtnval
