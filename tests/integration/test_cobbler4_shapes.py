"""
Live-server characterization of the Cobbler 4.0 data shapes koan depends on: where
network interfaces live, how their addresses are nested, and how (sub)profiles
reference their distro. tests/test_app.py mocks these shapes; these tests check that a
real server produces them.
"""

# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright 2026 Team Cobbler

from typing import Any, Callable, Dict, List, Tuple

import pytest

from tests.integration.conftest import AttrArgs

SEEDED_IP = "192.168.122.42"
SEEDED_NETMASK = "255.255.255.0"
SEEDED_DNS_NAME = "shape-test.example.org"


@pytest.fixture(name="system_with_static_nic")
def fixture_system_with_static_nic(
    create_system: Callable[[AttrArgs], str],
    create_network_interface: Callable[[str, AttrArgs], str],
    seed_profile_with_virt: Tuple[str, str],
    unique_name: Callable[[str], str],
    unique_mac: Callable[[], str],
) -> Tuple[str, str]:
    """
    Returns (system_uid, mac_address) for a System with one "eth0" interface carrying a
    static IPv4 address and DNS name.
    """
    profile_uid, _ = seed_profile_with_virt
    sid = create_system(
        [(["name"], unique_name("system-shapes")), (["profile"], profile_uid)]
    )
    mac = unique_mac()
    create_network_interface(
        sid,
        [
            (["name"], "eth0"),
            (["mac_address"], mac),
            (["ipv4", "address"], SEEDED_IP),
            (["ipv4", "netmask"], SEEDED_NETMASK),
            (["dns", "name"], SEEDED_DNS_NAME),
        ],
    )
    return sid, mac


@pytest.mark.integration
def test_get_systems_has_no_interfaces_key(
    remote: Any, system_with_static_nic: Tuple[str, str]
) -> None:
    sid, _ = system_with_static_nic

    systems: List[Dict[str, Any]] = remote.get_systems()

    entry = next(system for system in systems if system["uid"] == sid)
    assert "interfaces" not in entry


@pytest.mark.integration
def test_get_network_interfaces_shape(
    remote: Any, system_with_static_nic: Tuple[str, str]
) -> None:
    sid, mac = system_with_static_nic

    interfaces: List[Dict[str, Any]] = remote.get_network_interfaces()

    entry = next(iface for iface in interfaces if iface["system_uid"] == sid)
    assert entry["name"] == "eth0"
    assert entry["mac_address"].lower() == mac.lower()
    assert entry["ipv4"]["address"] == SEEDED_IP


@pytest.mark.integration
def test_rendered_system_interface_nested_ipv4_dns(
    remote: Any, system_with_static_nic: Tuple[str, str]
) -> None:
    sid, _ = system_with_static_nic

    rendered = remote.get_system_as_rendered(sid)

    eth0 = rendered["interfaces"]["eth0"]
    assert eth0["ipv4"]["address"] == SEEDED_IP
    assert eth0["ipv4"]["netmask"] == SEEDED_NETMASK
    assert eth0["dns"]["name"] == SEEDED_DNS_NAME
    assert rendered["obj_type"] == "system"


@pytest.mark.integration
def test_rendered_profile_has_distro_name(
    remote: Any, seeded_distro: str, seed_profile_with_virt: Tuple[str, str]
) -> None:
    pid, _ = seed_profile_with_virt
    distro_name = remote.get_distro(seeded_distro, False, True)["name"]

    rendered = remote.get_profile_as_rendered(pid)

    assert rendered["distro"] == seeded_distro
    assert rendered["distro_name"] == distro_name


@pytest.mark.integration
def test_rendered_subprofile_distro_is_empty(
    remote: Any,
    create_profile: Callable[[AttrArgs], str],
    seed_profile_with_virt: Tuple[str, str],
    unique_name: Callable[[str], str],
) -> None:
    parent_uid, _ = seed_profile_with_virt
    sub_uid = create_profile(
        [(["name"], unique_name("subprofile")), (["parent"], parent_uid)]
    )

    rendered = remote.get_profile_as_rendered(sub_uid)
    raw = remote.get_profile(sub_uid, False, False)

    assert rendered["distro"] == ""
    assert rendered["distro_name"] == ""
    assert raw["parent"] == parent_uid
