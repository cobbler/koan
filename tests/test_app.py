# This file unit-tests koan.app's private (`_`-prefixed) helpers directly, by design.
# pyright: reportPrivateUsage=false

from typing import Any, Dict, List
from unittest.mock import MagicMock, call

import pytest
from pytest_mock import MockerFixture

from koan.app import (
    DISPLAY_PARAMS,
    Koan,
    _validate_dns_options,
    _validate_virt_options,
)
from koan.cexceptions import InfoException


def test_net_install_handles_template_object_autoinst(
    mocker: MockerFixture,
) -> None:
    # Arrange
    # Cobbler >= 4.0 renders "autoinst"/"kickstart" as a Template item dict, not a
    # path/URL string, so net_install() must not string-index it.
    k = Koan()
    k.profile = "myprofile"
    k.system = None
    k.is_virt = False
    k.is_display = True
    profile_data = {
        "name": "myprofile",
        "http_server": "cobbler.example.com",
        "breed": "generic",
        "kickstart": {
            "uid": "template-uid",
            "template_type": "cheetah",
            "uri": {"schema": "importlib", "path": "/some/template"},
        },
    }
    mocker.patch.object(k, "get_data", return_value=profile_data)
    mocker.patch.object(k, "get_install_tree_from_autoinst")
    after_download = MagicMock()

    # Act
    k.net_install(after_download)

    # Assert
    assert (
        profile_data["autoinst"]
        == "http://cobbler.example.com/cblr/svc/op/autoinstall/profile/myprofile"
    )
    after_download.assert_called_once_with(k, profile_data)


def _image_net_install(mocker: MockerFixture, autoinst: Any) -> Dict[str, Any]:
    k = Koan()
    k.image = "win"
    k.profile = None
    k.system = None
    k.is_virt = False
    k.is_display = True
    profile_data: Dict[str, Any] = {
        "name": "win",
        "http_server": "cobbler.example.com",
        "breed": "windows",
        "autoinst": autoinst,
    }
    mocker.patch.object(k, "get_data", return_value=profile_data)
    mocker.patch.object(k, "get_install_tree_from_autoinst")
    k.net_install(MagicMock())
    return profile_data


@pytest.mark.parametrize(
    "autoinst",
    [
        {"uid": "template-uid", "uri": {"schema": "file", "path": "/x/unattend.xml"}},
        "/var/lib/cobbler/templates/unattend.xml",
        "unattend.xml",
    ],
)
def test_net_install_image_drops_unrenderable_autoinst(
    mocker: MockerFixture, capsys: pytest.CaptureFixture[str], autoinst: Any
) -> None:
    # Arrange / Act
    # Cobbler's autoinstall endpoint only renders profiles and systems; an image URL
    # would put Cobbler's error page on the answer-file floppy.
    profile_data = _image_net_install(mocker, autoinst)

    # Assert
    assert "autoinst" not in profile_data
    assert "cannot render autoinstall templates for images" in capsys.readouterr().out


def test_net_install_image_keeps_absolute_url_autoinst(mocker: MockerFixture) -> None:
    # Arrange / Act
    profile_data = _image_net_install(mocker, "http://files.example.com/unattend.xml")

    # Assert
    assert profile_data["autoinst"] == "http://files.example.com/unattend.xml"


def test_get_install_tree_from_autoinst_uses_http_server_port(
    mocker: MockerFixture,
) -> None:
    # Arrange
    # Cobbler bakes a non-default http_port into "http_server" (e.g. "host:10080"),
    # while "server" is just the plain hostname/IP koan was invoked with.
    k = Koan()
    k.server = "192.168.10.112"
    k.system = None
    profile_data = {
        "name": "centos7.4-x86_64",
        "autoinst": "http://192.168.10.112:10080/cblr/svc/op/autoinstall/profile/centos7.4-x86_64",
        "http_server": "192.168.10.112:10080",
    }
    mock_urlread = mocker.patch("koan.utils.urlread", return_value=b"")

    # Act
    k.get_install_tree_from_autoinst(profile_data)

    # Assert
    requested_url = mock_urlread.call_args[0][0]
    assert (
        requested_url
        == "http://192.168.10.112:10080/cblr/svc/op/autoinstall/profile/centos7.4-x86_64"
    )


def test_net_install_takes_virt_type_from_nested_virt(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.profile = "p1"
    k.is_virt = True
    k.is_display = True
    k.virt_type = None
    mocker.patch.object(
        k,
        "get_data",
        return_value={"name": "p1", "virt": _nested_virt_options(type="openvz")},
    )
    mocker.patch("koan.app.os.path.exists", return_value=False)

    # Act
    k.net_install(MagicMock())

    # Assert
    assert k.virt_type == "openvz"


def test_get_install_tree_prefers_merged_tree_from_flattened_meta() -> None:
    # Arrange
    # The rendered autoinstall_meta string already holds the tree merged over
    # distro -> profile -> system, so a profile/system override wins without an RPC.
    k = Koan()
    k.xmlrpc_server = MagicMock()
    profile_data: Dict[str, Any] = {
        "breed": "suse",
        "distro": "distro-uid-123",
        "http_server": "srv",
        "autoinstall_meta": "tree=http://@@http_server@@/cblr/links/override foo=bar ",
    }

    # Act
    k.get_install_tree_from_profile_data(profile_data)

    # Assert
    assert profile_data["install_tree"] == "http://srv/cblr/links/override"
    k.xmlrpc_server.get_distro.assert_not_called()


def test_get_install_tree_falls_back_to_distro_when_tree_missing_from_string() -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_distro.return_value = {
        "name": "leap161",
        "autoinstall_meta": {"tree": "http://@@http_server@@/cblr/links/leap161"},
    }
    profile_data: Dict[str, Any] = {
        "breed": "suse",
        "distro": "distro-uid-123",
        "http_server": "srv",
        "autoinstall_meta": "foo=bar ",
    }

    # Act
    k.get_install_tree_from_profile_data(profile_data)

    # Assert
    k.xmlrpc_server.get_distro.assert_called_once_with("distro-uid-123", False, True)
    assert profile_data["install_tree"] == "http://srv/cblr/links/leap161"


def test_get_install_tree_subprofile_walks_parent_for_tree() -> None:
    # Arrange
    # Subprofiles render distro == "" - the tree must come from the parent's distro.
    k = Koan()
    k.xmlrpc_server = _parent_chain_server(
        {"sub": {"distro": "", "parent": "par"}, "par": {"distro": "d1"}},
        {"name": "leap161", "autoinstall_meta": {"tree": "/cblr/links/leap161"}},
    )
    profile_data: Dict[str, Any] = {
        "obj_type": "profile",
        "uid": "sub",
        "breed": "suse",
        "distro": "",
        "http_server": "srv",
        "autoinstall_meta": "",
    }

    # Act
    k.get_install_tree_from_profile_data(profile_data)

    # Assert
    assert profile_data["install_tree"] == "http://srv/cblr/links/leap161"


# ---------------------------------------------------------------------------
# GROUP 1 - pure "calculator" methods
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "hashv,primary_key,alternate_key,default,expected",
    [
        ({"a": 1}, "a", None, None, 1),
        ({"b": 2}, "a", "b", None, 2),
        ({}, "a", "b", "fallback", "fallback"),
        ({}, "a", None, None, None),
        ({"a": 1, "b": 2}, "a", "b", None, 1),
    ],
)
def test_safe_load(
    hashv: Any, primary_key: Any, alternate_key: Any, default: Any, expected: Any
) -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.safe_load(hashv, primary_key, alternate_key, default)

    # Assert
    assert result == expected


@pytest.mark.parametrize(
    "strdata,expected",
    [
        ("server 1.2.3.4 port 80", ["1.2.3.4"]),
        ("no ip in here", []),
        ("1.2.3.4 and 5.6.7.8 both", ["1.2.3.4", "5.6.7.8"]),
    ],
)
def test_get_ips(strdata: Any, expected: Any) -> None:
    # Arrange
    k = Koan()

    # Act / Assert
    assert k.get_ips(strdata) == expected


@pytest.mark.parametrize(
    "strdata,expected",
    [
        ("1.2.3.4", True),
        ("no ip here", False),
    ],
)
def test_is_ip(strdata: Any, expected: Any) -> None:
    # Arrange
    k = Koan()

    # Act / Assert
    assert k.is_ip(strdata) is expected


@pytest.mark.parametrize(
    "strdata,expected",
    [
        ("aa:bb:cc:dd:ee:ff", ["AA:BB:CC:DD:EE:FF"]),
        ("no mac address here", []),
    ],
)
def test_get_macs(strdata: Any, expected: Any) -> None:
    # Arrange
    k = Koan()

    # Act / Assert
    assert k.get_macs(strdata) == expected


@pytest.mark.parametrize(
    "strdata,expected",
    [
        ("AA:BB:CC:DD:EE:FF", True),
        ("not a mac", False),
    ],
)
def test_is_mac(strdata: Any, expected: Any) -> None:
    # Arrange
    k = Koan()

    # Act / Assert
    assert k.is_mac(strdata) is expected


def test_uuid_to_string() -> None:
    # Arrange
    k = Koan()
    u = [0] * 16

    # Act
    result = k.uuidToString(u)

    # Assert
    assert result == "00000000-0000-0000-0000-000000000000"


def test_random_uuid() -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.randomUUID()

    # Assert
    assert len(result) == 16
    assert all(0 <= x <= 255 for x in result)


def test_get_uuid_returns_existing_value() -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.get_uuid("existing-uuid")

    # Assert
    assert result == "existing-uuid"


def test_get_uuid_generates_random_when_falsy(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    mocker.patch.object(k, "randomUUID", return_value=[0] * 16)

    # Act
    result = k.get_uuid(None)

    # Assert
    assert result == "00000000-0000-0000-0000-000000000000"


def test_merge_disk_data_reuses_last_size_and_driver() -> None:
    # Arrange
    k = Koan()
    paths = ["/a", "/b", "/c"]
    sizes: List[float] = [10]
    drivers = ["raw", "qcow2"]

    # Act
    result = k.merge_disk_data(paths, sizes, drivers)

    # Assert
    assert result == [
        ["/a", 10, "raw"],
        ["/b", 10, "qcow2"],
        ["/c", 10, "qcow2"],
    ]


def test_merge_disk_data_no_paths_raises() -> None:
    # Arrange
    k = Koan()

    # Act / Assert
    with pytest.raises(InfoException, match="Disk configuration not resolvable"):
        k.merge_disk_data([], [], [])


def test_load_virt_modules_succeeds_when_virt_submodules_import_cleanly() -> None:
    k = Koan()

    k.load_virt_modules()  # must not raise


def test_load_virt_modules_raises_info_exception_on_import_failure(
    mocker: MockerFixture,
) -> None:
    mocker.patch("koan.app.importlib.import_module", side_effect=ImportError("boom"))
    k = Koan()

    with pytest.raises(InfoException, match="no virtualization support available"):
        k.load_virt_modules()


def test_calc_virt_name_explicit_override() -> None:
    # Arrange
    k = Koan()
    k.virt_name = "my:vm name"

    # Act
    result = k.calc_virt_name({})

    # Assert
    assert result == "my_vm_name"


def test_calc_virt_name_uses_system_name_for_system_object() -> None:
    # Arrange
    k = Koan()
    k.virt_name = None
    profile_data: Dict[str, Any] = {"interfaces": {}, "name": "sys1"}

    # Act
    result = k.calc_virt_name(profile_data)

    # Assert
    assert result == "sys1"


def test_calc_virt_name_falls_back_to_time(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.virt_name = None
    mocker.patch("koan.app.time.ctime", return_value="aa:bb cc")

    # Act
    result = k.calc_virt_name({})

    # Assert
    assert result == "aa_bb_cc"


def _nested_virt_options(**overrides: Any) -> Dict[str, Any]:
    """Build a Cobbler >= 4.0-shaped rendered "virt" Options dict with all fields
    present, overriding specific fields for the test at hand."""
    virt = {
        "auto_boot": False,
        "cpus": 1,
        "disk_driver": "raw",
        "file_size": 0,
        "path": "",
        "pxe_boot": False,
        "ram": 64,
        "type": "auto",
        "uefi": False,
    }
    virt.update(overrides)
    return virt


def test_validate_virt_options_accepts_complete_options_without_flattening() -> None:
    # Arrange
    data: Dict[str, Any] = {
        "virt": _nested_virt_options(
            ram=2048,
            cpus=4,
            disk_driver="qcow2",
            file_size=10,
            path="/var/lib/libvirt/images",
            pxe_boot=True,
            auto_boot=True,
            type="qemu",
            uefi=True,
        )
    }

    expected = {"virt": dict(data["virt"])}

    # Act
    _validate_virt_options(data)

    # Assert
    assert data == expected


def test_validate_virt_options_missing_field_raises() -> None:
    # Arrange
    data: Dict[str, Any] = {"virt": {"cpus": 4}}

    # Act / Assert
    with pytest.raises(InfoException, match="missing expected field.*auto_boot"):
        _validate_virt_options(data)


def test_validate_virt_options_wrong_type_raises() -> None:
    # Arrange
    data: Dict[str, Any] = {"virt": "not-a-dict"}

    # Act / Assert
    with pytest.raises(InfoException, match="Unexpected type"):
        _validate_virt_options(data)


def test_validate_virt_options_noop_when_virt_absent() -> None:
    # Arrange
    # Distro data has no "virt" key at all.
    data: Dict[str, Any] = {"name": "d1"}

    # Act
    _validate_virt_options(data)

    # Assert
    assert data == {"name": "d1"}


def test_validate_virt_options_wrong_value_type_raises() -> None:
    # Arrange
    data: Dict[str, Any] = {
        "virt": _nested_virt_options(path=["/var/lib/libvirt/images"])
    }

    # Act / Assert
    with pytest.raises(InfoException, match="unexpected value type.*path"):
        _validate_virt_options(data)


def test_validate_virt_options_bool_rejected_for_numeric_field() -> None:
    # Arrange
    # bool is a subclass of int, so a plain isinstance() check would accept ram=True.
    data: Dict[str, Any] = {"virt": _nested_virt_options(ram=True)}

    # Act / Assert
    with pytest.raises(InfoException, match="unexpected value type.*ram"):
        _validate_virt_options(data)


def test_validate_virt_options_lenient_warns_on_missing_field(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Arrange
    virt = _nested_virt_options(ram=512)
    del virt["pxe_boot"]
    data: Dict[str, Any] = {"virt": virt}

    # Act
    _validate_virt_options(data, strict=False)

    # Assert
    assert data == {"virt": virt}
    out = capsys.readouterr().out
    assert "warning:" in out
    assert "pxe_boot" in out


def test_validate_virt_options_lenient_warns_on_wrong_type(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Arrange
    data: Dict[str, Any] = {"virt": _nested_virt_options(ram="lots", cpus=2)}

    # Act
    _validate_virt_options(data, strict=False)

    # Assert
    assert "ram (got str)" in capsys.readouterr().out


def test_validate_virt_options_lenient_non_dict_warns(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Arrange
    data: Dict[str, Any] = {"virt": "ram=512"}

    # Act
    _validate_virt_options(data, strict=False)

    # Assert
    assert "warning:" in capsys.readouterr().out


def test_validate_dns_options_lenient_warns_on_missing_field(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Arrange
    data: Dict[str, Any] = {"dns": {"name_servers_search": []}}

    # Act
    _validate_dns_options(data, strict=False)

    # Assert
    assert data == {"dns": {"name_servers_search": []}}
    assert "warning:" in capsys.readouterr().out


def test_validate_dns_options_accepts_complete_options_without_flattening() -> None:
    # Arrange
    data: Dict[str, Any] = {
        "dns": {
            "name_servers": ["8.8.8.8", "8.8.4.4"],
            "name_servers_search": ["example.com"],
        }
    }
    expected = {"dns": dict(data["dns"])}

    # Act
    _validate_dns_options(data)

    # Assert
    assert data == expected


def test_validate_dns_options_missing_field_raises() -> None:
    # Arrange
    data: Dict[str, Any] = {"dns": {"name_servers_search": []}}

    # Act / Assert
    with pytest.raises(InfoException, match="missing expected field.*name_servers"):
        _validate_dns_options(data)


def test_validate_dns_options_wrong_type_raises() -> None:
    # Arrange
    data: Dict[str, Any] = {"dns": "not-a-dict"}

    # Act / Assert
    with pytest.raises(InfoException, match="Unexpected type"):
        _validate_dns_options(data)


def test_validate_dns_options_noop_when_dns_absent() -> None:
    # Arrange
    # Distro data has no "dns" key at all.
    data: Dict[str, Any] = {"name": "d1"}

    # Act
    _validate_dns_options(data)

    # Assert
    assert data == {"name": "d1"}


@pytest.mark.parametrize(
    "override,data,expected",
    [
        (True, {}, True),
        (False, {"virt": {"auto_boot": "1"}}, True),
        (False, {"virt": {"auto_boot": "true"}}, True),
        (False, {"virt": {"auto_boot": "Y"}}, True),
        (False, {"virt": {"auto_boot": "yes"}}, True),
        (False, {"virt": {"auto_boot": "0"}}, False),
        (False, {}, False),
    ],
)
def test_calc_virt_autoboot(override: Any, data: Any, expected: Any) -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.calc_virt_autoboot(data, override)

    # Assert
    assert result is expected


@pytest.mark.parametrize(
    "override,data,expected",
    [
        (True, {}, True),
        (False, {"virt": {"pxe_boot": "1"}}, True),
        (False, {"virt": {"pxe_boot": "yes"}}, True),
        (False, {}, False),
        (False, {"virt": {"pxe_boot": "0"}}, False),
    ],
)
def test_calc_virt_pxeboot(override: Any, data: Any, expected: Any) -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.calc_virt_pxeboot(data, override)

    # Assert
    assert result is expected


def test_calc_virt_filesize_multiple_values() -> None:
    # Arrange
    k = Koan()
    data = {"virt": {"file_size": "5,10"}}

    # Act
    result = k.calc_virt_filesize(data)

    # Assert
    assert result == [5, 10]


def test_calc_virt_filesize_default_when_missing() -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.calc_virt_filesize({})

    # Assert
    assert result == [0]


@pytest.mark.parametrize(
    "size,default_filesize,expected",
    [
        ("10", 1, 10),
        ("bogus", 5, 5),
        (None, 5, 5),
        ("", 5, 5),
        # Cobbler's VirtOption.file_size is a float, so whole numbers arrive as "12.0".
        ("12.0", 1, 12),
        (12.0, 1, 12),
        # Fractional sizes are kept; truncating 0.5 to 0 would mean "no disk".
        ("0.5", 1, 0.5),
        (10.5, 1, 10.5),
        # Non-finite values fall back to the default.
        ("nan", 5, 5),
        ("inf", 5, 5),
    ],
)
def test_calc_virt_filesize2(size: Any, default_filesize: Any, expected: Any) -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.calc_virt_filesize2({}, default_filesize=default_filesize, size=size)

    # Assert
    assert result == expected


def test_calc_virt_filesize2_whole_numbers_stay_int() -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.calc_virt_filesize2({}, size="12.0")

    # Assert
    # Command lines must show "12", not "12.0".
    assert result == 12
    assert type(result) is int


def test_calc_virt_filesize_uses_nested_float_value_not_default() -> None:
    # Arrange
    k = Koan()
    data: Dict[str, Any] = {"virt": _nested_virt_options(file_size=12.0)}

    # Act
    result = k.calc_virt_filesize(data)

    # Assert
    assert result == [12]


def test_calc_virt_drivers_valid_and_invalid_mixed() -> None:
    # Arrange
    k = Koan()
    data = {"virt": {"disk_driver": "qcow2,bogus"}}

    # Act
    result = k.calc_virt_drivers(data)

    # Assert
    assert result == ["qcow2", "raw"]


def test_calc_virt_drivers_default() -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.calc_virt_drivers({})

    # Assert
    assert result == ["raw"]


@pytest.mark.parametrize(
    "data,expected",
    [
        ({"virt": {"ram": "128"}}, 128),
        ({"virt": {"ram": "32"}}, 64),
        ({}, 64),
    ],
)
def test_calc_virt_ram(data: Any, expected: Any) -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.calc_virt_ram(data)

    # Assert
    assert result == expected


def test_calc_virt_ram_non_numeric_string_raises() -> None:
    # Arrange
    # Note: this documents existing (arguably buggy) behavior - the method
    # catches a failed int() conversion but then re-runs int(size) in the
    # following `if`, which raises uncaught for non-numeric strings.
    k = Koan()

    # Act / Assert
    with pytest.raises(ValueError):
        k.calc_virt_ram({"virt": {"ram": "bogus"}})


@pytest.mark.parametrize(
    "data,expected",
    [
        ({"virt": {"cpus": "4"}}, 4),
        ({"virt": {"cpus": "bogus"}}, 1),
        ({}, 1),
    ],
)
def test_calc_virt_cpus(data: Any, expected: Any) -> None:
    # Arrange
    k = Koan()

    # Act
    result = k.calc_virt_cpus(data)

    # Assert
    assert result == expected


def test_calc_virt_methods_use_nested_virt_data_not_defaults() -> None:
    # Arrange
    # Cobbler >= 4.0 sends only the nested "virt" dict, no flat virt_* keys.
    k = Koan()
    data: Dict[str, Any] = {
        "virt": _nested_virt_options(
            ram=2048,
            cpus=4,
            disk_driver="qcow2",
            auto_boot=True,
            pxe_boot=True,
            type="qemu",
        )
    }

    # Act / Assert
    assert k.calc_virt_ram(data) == 2048
    assert k.calc_virt_cpus(data) == 4
    assert k.calc_virt_drivers(data) == ["qcow2"]
    assert k.calc_virt_autoboot(data, False) is True
    assert k.calc_virt_pxeboot(data, False) is True


def test_calc_virt_path_uses_nested_virt_path_not_default() -> None:
    # Arrange
    k = Koan()
    k.virt_path = None
    k.virt_type = "qemu"
    k.force_path = True
    data: Dict[str, Any] = {"virt": _nested_virt_options(path="/custom/images")}

    # Act
    result = k.calc_virt_path(data, "myguest")

    # Assert
    # "/custom/images" doesn't exist, so force_path returns it verbatim; the hardcoded
    # default would start with "/var/lib/libvirt/images/".
    assert result == ["/custom/images"]


def test_virt_net_install_passes_nested_virt_to_create_func(
    mocker: MockerFixture,
) -> None:
    # Arrange
    # koan/virt/openvz.py reads profile_data["virt"] directly.
    k = Koan()
    k.virt_type = "openvz"
    k.virt_bridge = None
    k.virt_auto_boot = False
    k.virt_pxe_boot = False
    k.qemu_disk_type = None
    k.qemu_net_type = None
    k.qemu_machine_type = None
    k.virtinstall_wait = True
    k.virtinstall_noreboot = False
    k.virtinstall_osimport = False
    k.gfx_type = None
    k.should_poll = False

    profile_data: Dict[str, Any] = {
        "name": "myguest",
        "virt": _nested_virt_options(ram=1024, cpus=2, auto_boot=True),
    }

    mocker.patch.object(k, "load_virt_modules")
    create_func = MagicMock(return_value="ok")
    mocker.patch.object(k, "virt_choose", return_value=(None, create_func, False, None))

    # Act
    k.virt_net_install(profile_data)

    # Assert
    kwargs = create_func.call_args.kwargs
    passed_profile_data = kwargs["profile_data"]
    assert passed_profile_data["virt"] == _nested_virt_options(
        ram=1024, cpus=2, auto_boot=True
    )
    assert not any(key.startswith("virt_") for key in passed_profile_data)


def test_virt_net_install_virt_clone_image_skips_disk_creation(
    mocker: MockerFixture,
) -> None:
    # virt-clone boots the existing "file" as its disk. virt_file_size always has a value
    # (5.0 by default), so it must not lead to an extra disk.
    k = Koan()
    k.image = "my-image"
    k.virt_type = "kvm"
    k.virt_bridge = None
    k.virt_auto_boot = False
    k.virt_pxe_boot = False
    k.qemu_disk_type = None
    k.qemu_net_type = None
    k.qemu_machine_type = None
    k.virtinstall_wait = True
    k.virtinstall_noreboot = False
    k.virtinstall_osimport = False
    k.gfx_type = None
    k.should_poll = False

    profile_data: Dict[str, Any] = {
        "name": "myguest",
        "image_type": "virt-clone",
        "file": "/var/lib/libvirt/images/appliance.qcow2",
        "virt": _nested_virt_options(uefi=True),
    }

    mocker.patch.object(k, "load_virt_modules")
    create_func = MagicMock(return_value="ok")
    mocker.patch.object(k, "virt_choose", return_value=(None, create_func, True, None))

    # Act
    k.virt_net_install(profile_data)

    # Assert
    kwargs = create_func.call_args.kwargs
    assert kwargs["disks"] == []
    assert kwargs["uefi"] is True


def _disk_calc_koan(mocker: MockerFixture, virt_type: str) -> Koan:
    k = Koan()
    k.virt_type = virt_type
    k.virt_bridge = None
    k.virt_auto_boot = False
    k.virt_pxe_boot = False
    k.qemu_disk_type = None
    k.qemu_net_type = None
    k.qemu_machine_type = None
    k.virtinstall_wait = True
    k.virtinstall_noreboot = False
    k.virtinstall_osimport = False
    k.gfx_type = None
    k.should_poll = False
    mocker.patch.object(k, "load_virt_modules")
    mocker.patch.object(
        k, "virt_choose", return_value=(None, MagicMock(return_value="ok"), True, None)
    )
    return k


@pytest.mark.parametrize(
    "virt_type,image,image_type",
    [
        # virt-clone boots the existing image; openvz builds a container, no disks.
        ("kvm", "my-image", "virt-clone"),
        ("openvz", None, None),
    ],
)
def test_virt_net_install_skips_disk_calculations_when_no_disks_are_built(
    mocker: MockerFixture, virt_type: str, image: Any, image_type: Any
) -> None:
    # Arrange
    # calc_virt_path() has side effects (makedirs, lvcreate, aborting on an existing
    # file) that must not run when the disk list is thrown away.
    k = _disk_calc_koan(mocker, virt_type)
    k.image = image
    calc_path = mocker.patch.object(k, "calc_virt_path")
    calc_size = mocker.patch.object(k, "calc_virt_filesize")
    calc_drivers = mocker.patch.object(k, "calc_virt_drivers")
    profile_data: Dict[str, Any] = {
        "name": "myguest",
        "image_type": image_type,
        "virt": _nested_virt_options(path="vg0"),
    }

    # Act
    k.virt_net_install(profile_data)

    # Assert
    calc_path.assert_not_called()
    calc_size.assert_not_called()
    calc_drivers.assert_not_called()


def test_calc_virt_mac_not_virt_returns_none() -> None:
    # Arrange
    k = Koan()
    k.is_virt = False
    k.system = "AA:BB:CC:DD:EE:FF"

    # Act
    result = k.calc_virt_mac({})

    # Assert
    assert result is None


def test_calc_virt_mac_system_is_mac() -> None:
    # Arrange
    k = Koan()
    k.is_virt = True
    k.system = "aa:bb:cc:dd:ee:ff"

    # Act
    result = k.calc_virt_mac({})

    # Assert
    assert result == "AA:BB:CC:DD:EE:FF"


def test_calc_virt_mac_generates_random(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.is_virt = True
    k.system = "somesystem"
    mocker.patch("koan.app.utils.random_mac", return_value="00:50:56:11:22:33")

    # Act
    result = k.calc_virt_mac({})

    # Assert
    assert result == "00:50:56:11:22:33"


def test_calc_virt_uuid_always_none() -> None:
    # Arrange
    k = Koan()

    # Act / Assert
    # calc_virt_uuid has an unconditional `return None` before its body.
    assert k.calc_virt_uuid({"virt_uuid": "not-used"}) is None


def test_connect_fail_raises_with_server_and_port() -> None:
    # Arrange
    k = Koan()
    k.server = "myserver"
    k.port = 25151

    # Act / Assert
    with pytest.raises(
        InfoException, match="Could not communicate with myserver:25151"
    ):
        k.connect_fail()


def test_get_data_plural_calls_get_x() -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_systems.return_value = [{"name": "a"}]

    # Act
    result = k.get_data("systems")

    # Assert
    assert result == [{"name": "a"}]
    k.xmlrpc_server.get_systems.assert_called_once_with()


def test_get_data_network_interfaces_calls_get_network_interfaces() -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_network_interfaces.return_value = [{"name": "eth0"}]

    # Act
    result = k.get_data("network_interfaces")

    # Assert
    assert result == [{"name": "eth0"}]
    k.xmlrpc_server.get_network_interfaces.assert_called_once_with()


def test_get_data_singular_calls_get_x_as_rendered() -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_profiles.return_value = []
    k.xmlrpc_server.get_profile_as_rendered.return_value = {"name": "p1"}

    # Act
    result = k.get_data("profile", "p1")

    # Assert
    assert result == {"name": "p1"}
    k.xmlrpc_server.get_profile_as_rendered.assert_called_once_with("p1")


def test_get_data_singular_resolves_name_to_uid_before_as_rendered() -> None:
    # Arrange
    # Cobbler >= 4.0's get_*_as_rendered() look items up by uid and return {} for a name.
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_profiles.return_value = [
        {"name": "other", "uid": "other-uid"},
        {"name": "p1", "uid": "p1-uid"},
    ]
    k.xmlrpc_server.get_profile_as_rendered.return_value = {"name": "p1"}

    # Act
    result = k.get_data("profile", "p1")

    # Assert
    assert result == {"name": "p1"}
    k.xmlrpc_server.get_profile_as_rendered.assert_called_once_with("p1-uid")


@pytest.mark.parametrize(
    "what,server_method",
    [
        ("profile", "get_profile_as_rendered"),
        ("system", "get_system_as_rendered"),
        ("image", "get_image_as_rendered"),
    ],
)
def test_get_data_singular_keeps_virt_nested(what: str, server_method: str) -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = MagicMock()
    getattr(k.xmlrpc_server, server_method).return_value = {
        "name": "x1",
        "virt": _nested_virt_options(ram=512),
    }

    # Act
    result = k.get_data(what, "x1")

    # Assert
    assert result["virt"]["ram"] == 512
    assert "virt_ram" not in result


def _virt_without_pxe_boot() -> Dict[str, Any]:
    virt = _nested_virt_options(ram=512)
    del virt["pxe_boot"]
    return virt


def test_get_data_singular_lenient_virt_when_not_virt() -> None:
    # Arrange
    # --display/--replace-self/--kexec/--update-files never use virt settings, so a
    # renamed or missing virt field on a newer Cobbler must not abort them.
    k = Koan()
    k.is_virt = False
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_profile_as_rendered.return_value = {
        "name": "p1",
        "virt": _virt_without_pxe_boot(),
    }

    # Act
    result = k.get_data("profile", "p1")

    # Assert
    assert result["virt"]["ram"] == 512


def test_get_data_singular_strict_virt_when_virt() -> None:
    # Arrange
    k = Koan()
    k.is_virt = True
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_profile_as_rendered.return_value = {
        "name": "p1",
        "virt": _virt_without_pxe_boot(),
    }

    # Act / Assert
    with pytest.raises(InfoException, match="missing expected field"):
        k.get_data("profile", "p1")


def test_get_data_singular_strict_dns_with_static_interface() -> None:
    # Arrange
    k = Koan()
    k.static_interface = "eth0"
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_system_as_rendered.return_value = {
        "name": "s1",
        "dns": {"name_servers_search": []},
    }

    # Act / Assert
    with pytest.raises(InfoException, match="'dns' options are missing"):
        k.get_data("system", "s1")


def test_get_data_singular_lenient_dns_without_static_interface() -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_system_as_rendered.return_value = {
        "name": "s1",
        "dns": {"name_servers_search": []},
    }

    # Act
    result = k.get_data("system", "s1")

    # Assert
    assert "name_servers" not in result


def test_get_data_plural_untouched_by_virt_normalization() -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_systems.return_value = [
        {"name": "s1"},
        {"name": "s2", "virt": _nested_virt_options()},
    ]

    # Act
    result = k.get_data("systems")

    # Assert
    # Plural results are a list and must skip the dict-only validation.
    assert result == [
        {"name": "s1"},
        {"name": "s2", "virt": _nested_virt_options()},
    ]


def test_get_data_empty_result_raises() -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_systems.return_value = {}

    # Act / Assert
    with pytest.raises(InfoException, match="No entry/entries found"):
        k.get_data("systems")


def test_get_data_exception_calls_connect_fail() -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.port = 1234
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_systems.side_effect = Exception("boom")

    # Act / Assert
    with pytest.raises(InfoException, match="Could not communicate with host:1234"):
        k.get_data("systems")


def test_list_invalid_what_raises() -> None:
    # Arrange
    k = Koan()

    # Act / Assert
    with pytest.raises(InfoException, match="koan does not know how to list that"):
        k.list("bogus")


def test_list_valid_prints_names(
    mocker: MockerFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    k = Koan()
    mock_get_data = mocker.patch.object(
        k, "get_data", return_value=[{"name": "p1"}, {"other": "x"}]
    )

    # Act
    result = k.list("profiles")

    # Assert
    assert result is True
    captured = capsys.readouterr()
    assert "p1" in captured.out
    mock_get_data.assert_called_once_with("profiles")


def test_display_prints_selected_params(
    mocker: MockerFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    k = Koan()
    profile_data = {"name": "sys1", "distro": "d1", "kernel_options": "foo=bar"}

    def fake_net_install(after_download: Any) -> None:
        after_download(k, profile_data)

    mocker.patch.object(k, "net_install", side_effect=fake_net_install)
    mock_calc_kernel_args = mocker.patch.object(
        k, "calc_kernel_args", return_value="foo=bar "
    )

    # Act
    k.display()

    # Assert
    captured = capsys.readouterr()
    assert "sys1" in captured.out
    assert "foo=bar" in captured.out
    mock_calc_kernel_args.assert_called_once_with(profile_data)


def test_get_distro_files_server_set_builds_http_urls(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "myhost"
    mocker.patch("koan.app.os.chdir")
    mock_urlgrab = mocker.patch("koan.app.utils.urlgrab")
    profile_data = {
        "distro": "a1b2c3uid",
        "distro_name": "distro1",
        "kernel": "/var/lib/tftpboot/vmlinuz",
        "initrd": "/var/lib/tftpboot/initrd.img",
        "http_server": "myhost",
    }

    # Act
    k.get_distro_files(profile_data, "/boot")

    # Assert
    expected_initrd_url = "http://myhost/cobbler/images/distro1/initrd.img"
    expected_kernel_url = "http://myhost/cobbler/images/distro1/vmlinuz"
    assert mock_urlgrab.call_args_list == [
        call(expected_initrd_url, "/boot/initrd.img_koan"),
        call(expected_kernel_url, "/boot/vmlinuz_koan"),
    ]
    assert profile_data["kernel_local"] == "/boot/vmlinuz_koan"
    assert profile_data["initrd_local"] == "/boot/initrd.img_koan"


def test_get_distro_files_no_server_keeps_local_paths(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = None
    mocker.patch("koan.app.os.chdir")
    mock_urlgrab = mocker.patch("koan.app.utils.urlgrab")
    profile_data = {
        "distro": "distro1",
        "kernel": "/local/vmlinuz",
        "initrd": "/local/initrd.img",
    }

    # Act
    k.get_distro_files(profile_data, "/boot")

    # Assert
    assert mock_urlgrab.call_args_list == [
        call("/local/initrd.img", "/boot/initrd.img_koan"),
        call("/local/vmlinuz", "/boot/vmlinuz_koan"),
    ]


def test_get_distro_files_download_error_wrapped(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = None
    mocker.patch("koan.app.os.chdir")
    mocker.patch("koan.app.utils.urlgrab", side_effect=Exception("network error"))
    profile_data = {
        "distro": "distro1",
        "kernel": "/local/vmlinuz",
        "initrd": "/local/initrd.img",
    }

    # Act / Assert
    with pytest.raises(InfoException, match="error downloading files"):
        k.get_distro_files(profile_data, "/boot")


def test_get_distro_files_uses_distro_name_not_uid(mocker: MockerFixture) -> None:
    # Arrange
    # Cobbler >= 4.0 renders "distro" as the distro's uid, but publishes kernel/initrd
    # under images/<distro name>/ - the rendered "distro_name" key carries that name.
    k = Koan()
    k.server = "myhost"
    mocker.patch("koan.app.os.chdir")
    mock_urlgrab = mocker.patch("koan.app.utils.urlgrab")
    profile_data = {
        "distro": "0f3c9a1e2b4d4c6f8a0b1c2d3e4f5a6b",
        "distro_name": "rhel9",
        "kernel": "/var/lib/tftpboot/vmlinuz",
        "initrd": "/var/lib/tftpboot/initrd.img",
        "http_server": "myhost",
    }

    # Act
    k.get_distro_files(profile_data, "/boot")

    # Assert
    assert mock_urlgrab.call_args_list == [
        call("http://myhost/cobbler/images/rhel9/initrd.img", "/boot/initrd.img_koan"),
        call("http://myhost/cobbler/images/rhel9/vmlinuz", "/boot/vmlinuz_koan"),
    ]


def _parent_chain_server(
    profiles: Dict[str, Dict[str, Any]], distro: Dict[str, Any]
) -> MagicMock:
    def get_profile(uid: str, *_args: Any) -> Dict[str, Any]:
        return profiles.get(uid, {})

    server = MagicMock()
    server.get_profile.side_effect = get_profile
    server.get_distro.return_value = distro
    return server


def test_get_distro_files_subprofile_resolves_distro_name_via_parent(
    mocker: MockerFixture,
) -> None:
    # Arrange
    # A subprofile's empty "distro" overwrites its parent's uid while Cobbler renders
    # it, so both "distro" and "distro_name" come back "" - walk up the parent chain.
    k = Koan()
    k.server = "myhost"
    k.xmlrpc_server = _parent_chain_server(
        {
            "sub": {"distro": "", "parent": "par"},
            "par": {"distro": "d1", "parent": ""},
        },
        {"name": "rhel9"},
    )
    mocker.patch("koan.app.os.chdir")
    mock_urlgrab = mocker.patch("koan.app.utils.urlgrab")
    profile_data = {
        "obj_type": "profile",
        "uid": "sub",
        "distro": "",
        "distro_name": "",
        "kernel": "/var/lib/tftpboot/vmlinuz",
        "initrd": "/var/lib/tftpboot/initrd.img",
        "http_server": "myhost",
    }

    # Act
    k.get_distro_files(profile_data, "/boot")

    # Assert
    assert mock_urlgrab.call_args_list == [
        call("http://myhost/cobbler/images/rhel9/initrd.img", "/boot/initrd.img_koan"),
        call("http://myhost/cobbler/images/rhel9/vmlinuz", "/boot/vmlinuz_koan"),
    ]
    k.xmlrpc_server.get_distro.assert_called_once_with("d1", False, True)


def test_lookup_distro_system_starts_at_its_profile() -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = _parent_chain_server(
        {"sub": {"distro": "", "parent": "par"}, "par": {"distro": "d1"}},
        {"name": "rhel9"},
    )

    # Act
    result = k._lookup_distro(
        {"obj_type": "system", "uid": "sys-uid", "profile": "sub", "distro": ""}
    )

    # Assert
    assert result == {"name": "rhel9"}


def test_lookup_distro_stops_on_parent_loop() -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = _parent_chain_server(
        {"sub": {"distro": "", "parent": "sub"}}, {"name": "never"}
    )

    # Act
    result = k._lookup_distro({"obj_type": "profile", "uid": "sub", "distro": ""})

    # Assert
    assert result == {}
    assert k.xmlrpc_server.get_profile.call_count <= 10
    k.xmlrpc_server.get_distro.assert_not_called()


def test_get_distro_files_unresolvable_distro_raises(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "myhost"
    k.xmlrpc_server = _parent_chain_server({}, {})
    mocker.patch("koan.app.os.chdir")
    mocker.patch("koan.app.utils.urlgrab")
    profile_data = {
        "obj_type": "profile",
        "uid": "orphan",
        "distro": "",
        "distro_name": "",
        "kernel": "/var/lib/tftpboot/vmlinuz",
        "initrd": "/var/lib/tftpboot/initrd.img",
        "http_server": "myhost",
    }

    # Act / Assert
    with pytest.raises(InfoException, match="Could not determine the distro"):
        k.get_distro_files(profile_data, "/boot")


def test_display_prints_nested_virt_fields_as_dotted_names(
    mocker: MockerFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    # Arrange
    k = Koan()
    profile_data = {
        "name": "p1",
        "virt": _nested_virt_options(ram=2048, type="qemu", path=""),
    }

    def fake_net_install(after_download: Any) -> None:
        after_download(k, profile_data)

    mocker.patch.object(k, "net_install", side_effect=fake_net_install)

    # Act
    k.display()

    # Assert
    out = capsys.readouterr().out
    assert "virt.ram  : 2048" in out
    assert "virt.type  : qemu" in out
    assert "virt.path  : \n" in out
    assert "virt_ram" not in out


def test_display_params_include_distro_and_profile_names() -> None:
    assert "distro_name" in DISPLAY_PARAMS
    assert "profile_name" in DISPLAY_PARAMS


# ---------------------------------------------------------------------------
# GROUP 2 - calc_kernel_args
# ---------------------------------------------------------------------------


def test_calc_kernel_args_suse_breed() -> None:
    # Arrange
    k = Koan()
    pd = {
        "autoinst": "http://x/ks.cfg",
        "breed": "suse",
        "kernel_options": "",
        "os_version": "suse15",
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == "autoyast=http://x/ks.cfg "


def test_calc_kernel_args_suse_breed_agama_uses_inst_auto() -> None:
    # Arrange
    # Agama and AutoYaST both use breed="suse"; the "agama" template tag is the only
    # reliable way to tell them apart (os_version isn't).
    k = Koan()
    pd = {
        "autoinst": "http://x/cblr/svc/op/autoinstall/profile/leap161-x86_64",
        "breed": "suse",
        "kernel_options": "",
        "os_version": "opensuse16.1",
        "autoinstall": {"name": "built-in-autoinst.json", "tags": ["agama", "default"]},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert (
        result == "inst.auto=http://x/cblr/svc/op/autoinstall/profile/leap161-x86_64 "
    )


def test_calc_kernel_args_suse_breed_agama_adds_live_root_from_install_tree() -> None:
    # Arrange
    # The kernel is booted without the ISO's GRUB, so its baked-in root=live:LABEL=...
    # would make dracut wait forever for a local device; fetch squashfs.img over HTTP.
    k = Koan()
    pd = {
        "autoinst": "http://x/cblr/svc/op/autoinstall/profile/leap161-x86_64",
        "breed": "suse",
        "kernel_options": "",
        "os_version": "opensuse16.1",
        "autoinstall": {"name": "built-in-autoinst.json", "tags": ["agama", "default"]},
        "install_tree": "http://x/cblr/links/leap161-x86_64/",
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == (
        "inst.auto=http://x/cblr/svc/op/autoinstall/profile/leap161-x86_64 "
        "root=live:http://x/cblr/links/leap161-x86_64/LiveOS/squashfs.img "
    )


def test_calc_kernel_args_debian_breed() -> None:
    # Arrange
    k = Koan()
    pd = {
        "autoinst": "http://x/preseed.cfg",
        "breed": "debian",
        "kernel_options": "",
        "os_version": "debian10",
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == (
        "auto-install/enable=true priority=critical url=http://x/preseed.cfg "
    )


@pytest.mark.parametrize(
    "os_version,expected_prefix",
    [
        ("rhel6", "ks=http://x/ks.cfg "),
        ("rhel7", "inst.ks=http://x/ks.cfg "),
        ("fedora16", "ks=http://x/ks.cfg "),
        ("fedora17", "inst.ks=http://x/ks.cfg "),
    ],
)
def test_calc_kernel_args_redhat_family_ks_prefix(
    os_version: Any, expected_prefix: Any
) -> None:
    # Arrange
    k = Koan()
    pd = {
        "autoinst": "http://x/ks.cfg",
        "breed": "redhat",
        "kernel_options": "",
        "os_version": os_version,
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == expected_prefix


def test_calc_kernel_args_appends_kernel_options() -> None:
    # Arrange
    k = Koan()
    pd = {
        "autoinst": None,
        "breed": None,
        "kernel_options": "foo=bar baz",
        "os_version": "rhel7",
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == "foo=bar baz "


def _iface(
    address: str, netmask: str, dns_name: str, default_gateway: str = ""
) -> Dict[str, Any]:
    """A rendered Cobbler 4 interface: addresses nested under "ipv4"/"dns"."""
    return {
        "ipv4": {
            "address": address,
            "netmask": netmask,
            "default_gateway": default_gateway,
        },
        "dns": {"name": dns_name},
    }


def test_calc_kernel_args_static_interface_redhat_non_newdracut() -> None:
    # Arrange
    k = Koan()
    k.static_interface = "eth0"
    pd = {
        "autoinst": None,
        "breed": "redhat",
        "kernel_options": "",
        "os_version": "rhel6",
        "interfaces": {"eth0": _iface("1.2.3.4", "255.255.255.0", "host1")},
        "gateway": "1.2.3.1",
        "dns": {"name_servers": ["8.8.8.8", "8.8.4.4"]},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == (
        "ksdevice=eth0 ip=1.2.3.4 netmask=255.255.255.0 gateway=1.2.3.1 "
        "dns=8.8.8.8,8.8.4.4 "
    )


def test_calc_kernel_args_static_interface_redhat_newdracut_rhel7() -> None:
    # Arrange
    k = Koan()
    k.static_interface = "eth0"
    pd = {
        "autoinst": None,
        "breed": "redhat",
        "kernel_options": "",
        "os_version": "rhel7",
        "interfaces": {"eth0": _iface("1.2.3.4", "255.255.255.0", "host1")},
        "gateway": "1.2.3.1",
        "dns": {"name_servers": ["8.8.8.8", "8.8.4.4"]},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == (
        "inst.ksdevice=eth0 ip=1.2.3.4::1.2.3.1:24:host1:eth0:none "
        "nameserver=8.8.8.8 "
    )


def test_calc_kernel_args_static_interface_redhat_newdracut_fedora() -> None:
    # Arrange
    k = Koan()
    k.static_interface = "eth0"
    pd = {
        "autoinst": None,
        "breed": "redhat",
        "kernel_options": "",
        "os_version": "fedora18",
        "interfaces": {"eth0": _iface("1.2.3.4", "255.255.255.0", "host1")},
        "gateway": "1.2.3.1",
        "dns": {"name_servers": ["8.8.8.8", "8.8.4.4"]},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == (
        "inst.ksdevice=eth0 " "ip=1.2.3.4::1.2.3.1:24:host1:eth0:none:8.8.8.8:8.8.4.4 "
    )


def test_calc_kernel_args_static_interface_debian() -> None:
    # Arrange
    k = Koan()
    k.static_interface = "eth0"
    pd = {
        "autoinst": None,
        "breed": "debian",
        "kernel_options": "",
        "os_version": "debian10",
        "interfaces": {"eth0": _iface("1.2.3.4", "255.255.255.0", "host1")},
        "gateway": "1.2.3.1",
        "dns": {"name_servers": ["8.8.8.8", "8.8.4.4"]},
        "hostname": "host1.example.com",
        "name": "somename",
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == (
        "hostname=host1 domain=example.com inst.ksdevice=eth0 "
        "netcfg/get_ipaddress=1.2.3.4 netcfg/get_netmask=255.255.255.0 "
        "netcfg/get_gateway=1.2.3.1 netcfg/get_nameservers=8.8.8.8 8.8.4.4 "
    )


def test_calc_kernel_args_static_interface_suse() -> None:
    # Arrange
    k = Koan()
    k.static_interface = "eth0"
    pd = {
        "autoinst": None,
        "breed": "suse",
        "kernel_options": "",
        "os_version": "suse15",
        "interfaces": {"eth0": _iface("1.2.3.4", "255.255.255.0", "host1")},
        "gateway": "1.2.3.1",
        "dns": {"name_servers": ["8.8.8.8", "8.8.4.4"]},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == (
        "netdevice=eth0 hostip=1.2.3.4 netmask=255.255.255.0 "
        "gateway=1.2.3.1 nameserver=8.8.8.8 "
    )


def test_calc_kernel_args_static_interface_eth_alternate_name_lookup() -> None:
    # Arrange
    # cobbler system interfaces are sometimes keyed by "intfX" instead of "ethX"
    k = Koan()
    k.static_interface = "eth0"
    pd = {
        "autoinst": None,
        "breed": "redhat",
        "kernel_options": "",
        "os_version": "rhel6",
        "interfaces": {"intf0": _iface("9.9.9.9", "255.255.255.0", "h")},
        "gateway": None,
        "dns": {"name_servers": None},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert "ip=9.9.9.9" in result
    assert "ksdevice=eth0" in result


def test_calc_kernel_args_static_interface_non_eth_direct_lookup() -> None:
    # Arrange
    k = Koan()
    k.static_interface = "bond0"
    pd = {
        "autoinst": None,
        "breed": "redhat",
        "kernel_options": "",
        "os_version": "rhel6",
        "interfaces": {"bond0": _iface("9.9.9.9", "255.255.255.0", "h")},
        "gateway": None,
        "dns": {"name_servers": None},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert "ip=9.9.9.9" in result
    assert "ksdevice=bond0" in result


def test_calc_kernel_args_static_interface_rhel9_without_ip_keeps_nameservers() -> None:
    # Arrange
    k = Koan()
    k.static_interface = "eth0"
    pd = {
        "autoinst": None,
        "breed": "redhat",
        "kernel_options": "",
        "os_version": "rhel9",
        "interfaces": {"eth0": _iface("", "", "")},
        "gateway": "",
        "dns": {"name_servers": ["10.0.0.1"]},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert "nameserver=10.0.0.1" in result
    assert "ip=" not in result


def test_calc_kernel_args_static_interface_newdracut_empty_hostname_and_gateway() -> (
    None
):
    # Arrange
    # An unset dns.name / gateway must leave the dracut ip= field empty, not "None".
    k = Koan()
    k.static_interface = "eth0"
    pd = {
        "autoinst": None,
        "breed": "redhat",
        "kernel_options": "",
        "os_version": "rhel9",
        "interfaces": {"eth0": _iface("10.0.0.5", "255.255.255.0", "")},
        "gateway": "",
        "dns": {"name_servers": ["10.0.0.1"]},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert "ip=10.0.0.5:::24::eth0:none:10.0.0.1" in result
    assert "None" not in result


def test_calc_kernel_args_static_interface_newdracut_ip_without_netmask_raises() -> (
    None
):
    # Arrange
    k = Koan()
    k.static_interface = "eth0"
    pd: Dict[str, Any] = {
        "autoinst": None,
        "breed": "redhat",
        "kernel_options": "",
        "os_version": "rhel9",
        "interfaces": {"eth0": _iface("10.0.0.5", "", "host1")},
        "gateway": "10.0.0.1",
        "dns": {"name_servers": []},
    }

    # Act / Assert
    with pytest.raises(InfoException, match="netmask"):
        k.calc_kernel_args(pd)


def test_calc_kernel_args_static_interface_suse_empty_name_servers() -> None:
    # Arrange
    # Cobbler renders unset name servers as an empty list.
    k = Koan()
    k.static_interface = "eth0"
    pd: Dict[str, Any] = {
        "autoinst": None,
        "breed": "suse",
        "kernel_options": "",
        "os_version": "sles15",
        "interfaces": {"eth0": _iface("1.2.3.4", "255.255.255.0", "host1")},
        "gateway": "",
        "dns": {"name_servers": []},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert "hostip=1.2.3.4" in result
    assert "nameserver" not in result


def test_calc_kernel_args_static_interface_prefers_interface_default_gateway() -> None:
    # Arrange
    k = Koan()
    k.static_interface = "eth0"
    pd: Dict[str, Any] = {
        "autoinst": None,
        "breed": "redhat",
        "kernel_options": "",
        "os_version": "rhel6",
        "interfaces": {
            "eth0": _iface("1.2.3.4", "255.255.255.0", "host1", "1.2.3.254")
        },
        "gateway": "1.2.3.1",
        "dns": {"name_servers": []},
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert "gateway=1.2.3.254" in result


def test_calc_kernel_args_static_interface_unknown_interface_raises() -> None:
    # Arrange
    k = Koan()
    k.static_interface = "eth7"
    pd: Dict[str, Any] = {
        "autoinst": None,
        "breed": "redhat",
        "kernel_options": "",
        "os_version": "rhel9",
        "interfaces": {"eth0": _iface("1.2.3.4", "255.255.255.0", "host1")},
        "gateway": "",
        "dns": {"name_servers": []},
    }

    # Act / Assert
    with pytest.raises(InfoException, match="eth7"):
        k.calc_kernel_args(pd)


def test_calc_kernel_args_kopts_override_adds_options() -> None:
    # Arrange
    k = Koan()
    k.kopts_override = "foo=bar baz=qux"
    pd = {"autoinst": None, "breed": None, "kernel_options": "", "os_version": "rhel7"}

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == "foo=bar baz=qux "


def test_calc_kernel_args_kopts_override_overrides_existing_key() -> None:
    # Arrange
    k = Koan()
    k.kopts_override = "foo=new"
    pd = {
        "autoinst": None,
        "breed": None,
        "kernel_options": "foo=old",
        "os_version": "rhel7",
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == "foo=new "


@pytest.mark.parametrize(
    "os_version,expected",
    [
        ("rhel6", "ks=file:ks.cfg "),
        ("rhel7", "inst.ks=file:ks.cfg "),
    ],
)
def test_calc_kernel_args_replace_self_embed_autoinst(
    os_version: Any, expected: Any
) -> None:
    # Arrange
    k = Koan()
    k.embed_autoinst = True
    pd = {
        "autoinst": None,
        "breed": None,
        "kernel_options": "",
        "os_version": os_version,
    }

    # Act
    result = k.calc_kernel_args(pd, replace_self=1)

    # Assert
    assert result == expected


def test_calc_kernel_args_replace_self_without_embed_autoinst_noop() -> None:
    # Arrange
    k = Koan()
    k.embed_autoinst = None
    pd = {
        "autoinst": None,
        "breed": None,
        "kernel_options": "",
        "os_version": "rhel7",
    }

    # Act
    result = k.calc_kernel_args(pd, replace_self=1)

    # Assert
    assert result == ""


def test_calc_kernel_args_lang_fixup() -> None:
    # Arrange
    k = Koan()
    pd = {
        "autoinst": None,
        "breed": None,
        "kernel_options": "lang",
        "os_version": "rhel7",
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == "lang= "


def test_calc_kernel_args_ksdevice_bootif_fixup() -> None:
    # Arrange
    k = Koan()
    pd = {
        "autoinst": None,
        "breed": None,
        "kernel_options": "ksdevice=bootif",
        "os_version": "rhel7",
    }

    # Act
    result = k.calc_kernel_args(pd)

    # Assert
    assert result == "ksdevice=link "


# ---------------------------------------------------------------------------
# GROUP 3 - run() validation / dispatch
# ---------------------------------------------------------------------------


def test_run_no_server_raises() -> None:
    # Arrange
    k = Koan()
    k.server = None

    # Act / Assert
    with pytest.raises(InfoException, match="no server specified"):
        k.run()


def test_run_no_action_selected_raises() -> None:
    # Arrange
    k = Koan()
    k.server = "host"

    # Act / Assert
    with pytest.raises(InfoException, match="choose: --virt"):
        k.run()


def test_run_multiple_actions_selected_raises() -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_virt = True
    k.is_display = True

    # Act / Assert
    with pytest.raises(InfoException, match="choose: --virt"):
        k.run()


def test_run_empty_server_with_profile_requires_server() -> None:
    # Arrange
    k = Koan()
    k.server = ""
    k.is_display = True
    k.profile = "p1"

    # Act / Assert
    with pytest.raises(InfoException, match="--server is required"):
        k.run()


def test_run_list_items_dispatches_to_list_and_returns(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.list_items = "profiles"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mock_list = mocker.patch.object(k, "list")

    # Act
    result = k.run()

    # Assert
    mock_list.assert_called_once_with("profiles")
    assert result is None


def test_run_non_root_non_display_returns_3(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_update_files = True
    k.profile = "p1"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=1000)
    mock_update_files = mocker.patch.object(k, "update_files")

    # Act
    result = k.run()

    # Assert
    assert result == 3
    mock_update_files.assert_not_called()


def test_run_non_root_is_virt_warns_but_continues(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_virt = True
    k.profile = "p1"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=1000)
    mock_virt = mocker.patch.object(k, "virt")

    # Act
    k.run()

    # Assert
    mock_virt.assert_called_once()


def test_run_non_root_is_display_continues(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_display = True
    k.profile = "p1"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=1000)
    mock_display = mocker.patch.object(k, "display")

    # Act
    k.run()

    # Assert
    mock_display.assert_called_once()


def test_run_is_virt_without_profile_system_image_raises(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_virt = True
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)

    # Act / Assert
    with pytest.raises(
        InfoException, match="must specify --profile, --system, or --image"
    ):
        k.run()


def test_run_autodetects_system_when_not_virt(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_display = True
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)
    mocker.patch.object(k, "autodetect_system", return_value="sys1")
    mock_ask_profile = mocker.patch.object(k, "ask_profile")
    mock_display = mocker.patch.object(k, "display")

    # Act
    k.run()

    # Assert
    assert k.system == "sys1"
    mock_ask_profile.assert_not_called()
    mock_display.assert_called_once()


def test_run_asks_profile_when_autodetect_fails(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_display = True
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)
    mocker.patch.object(k, "autodetect_system", return_value=None)
    mocker.patch.object(k, "ask_profile", return_value="prof1")
    mock_display = mocker.patch.object(k, "display")

    # Act
    k.run()

    # Assert
    assert k.profile == "prof1"
    mock_display.assert_called_once()


def test_run_invalid_virt_type_raises(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_display = True
    k.profile = "p1"
    k.virt_type = "bogus"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)

    # Act / Assert
    with pytest.raises(InfoException, match="--virt-type should be"):
        k.run()


def test_run_qemu_disk_type_without_qemu_virt_type_raises(
    mocker: MockerFixture,
) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_display = True
    k.profile = "p1"
    k.qemu_disk_type = "raw"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)

    # Act / Assert
    with pytest.raises(
        InfoException, match="--qemu-disk-type must use with --virt-type=qemu"
    ):
        k.run()


def test_run_qemu_net_type_without_qemu_virt_type_raises(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_display = True
    k.profile = "p1"
    k.qemu_net_type = "bridge"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)

    # Act / Assert
    with pytest.raises(
        InfoException, match="--qemu-net-type must use with --virt-type=qemu"
    ):
        k.run()


def test_run_qemu_machine_type_without_qemu_virt_type_raises(
    mocker: MockerFixture,
) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_display = True
    k.profile = "p1"
    k.qemu_machine_type = "q35"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)

    # Act / Assert
    with pytest.raises(
        InfoException, match="--qemu-machine-type must use with --virt-type=qemu"
    ):
        k.run()


def test_run_static_interface_with_profile_raises(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_display = True
    k.profile = "p1"
    k.static_interface = "eth0"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)

    # Act / Assert
    with pytest.raises(
        InfoException,
        match="--static-interface option is incompatible with --profile option",
    ):
        k.run()


def test_run_dispatches_to_virt(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_virt = True
    k.profile = "p1"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)
    mock_virt = mocker.patch.object(k, "virt")

    # Act
    k.run()

    # Assert
    mock_virt.assert_called_once()


def test_run_dispatches_to_kexec_replace_when_use_kexec(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_replace = True
    k.use_kexec = True
    k.system = "sys1"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)
    mock_kexec_replace = mocker.patch.object(k, "kexec_replace")
    mock_replace = mocker.patch.object(k, "replace")

    # Act
    k.run()

    # Assert
    mock_kexec_replace.assert_called_once()
    mock_replace.assert_not_called()


def test_run_dispatches_to_replace_when_no_kexec(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_replace = True
    k.use_kexec = False
    k.system = "sys1"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)
    mock_kexec_replace = mocker.patch.object(k, "kexec_replace")
    mock_replace = mocker.patch.object(k, "replace")

    # Act
    k.run()

    # Assert
    mock_replace.assert_called_once()
    mock_kexec_replace.assert_not_called()


def test_run_dispatches_to_update_files(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_update_files = True
    k.system = "sys1"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)
    mock_update_files = mocker.patch.object(k, "update_files")

    # Act
    k.run()

    # Assert
    mock_update_files.assert_called_once()


def test_run_dispatches_to_display_by_default(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.is_display = True
    k.system = "sys1"
    mocker.patch("koan.app.utils.connect_to_server", return_value=MagicMock())
    mocker.patch("koan.app.os.getuid", return_value=0)
    mock_display = mocker.patch.object(k, "display")

    # Act
    k.run()

    # Assert
    mock_display.assert_called_once()


# ---------------------------------------------------------------------------
# GROUP 4 - moderate mocking
# ---------------------------------------------------------------------------


def test_ask_profile_returns_matching_choice(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_profiles.return_value = [{"name": "p1"}, {"name": "p2"}]
    mocker.patch("sys.stdin.readline", return_value="p2\n")

    # Act
    result = k.ask_profile()

    # Assert
    assert result == "p2"


def test_ask_profile_returns_none_when_no_match(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_profiles.return_value = [{"name": "p1"}, {"name": "p2"}]
    mocker.patch("sys.stdin.readline", return_value="unknown\n")

    # Act
    result = k.ask_profile()

    # Assert
    assert result is None


def test_ask_profile_connect_failure_raises(mocker: MockerFixture) -> None:
    # Arrange
    k = Koan()
    k.server = "host"
    k.port = None
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_profiles.side_effect = Exception("boom")

    # Act / Assert
    with pytest.raises(InfoException):
        k.ask_profile()


def test_virt_choose_virt_clone_image() -> None:
    # Arrange
    from koan.virt import image

    k = Koan()
    k.image = "myimage"
    pd = {"image_type": "virt-clone"}

    # Act
    uuid, creator, fullvirt, can_poll = k.virt_choose(pd)

    # Assert
    assert creator is image.start_install
    assert fullvirt is True
    assert uuid is None
    assert can_poll is None


def test_virt_choose_xenpv() -> None:
    # Arrange
    from koan.virt import xen

    k = Koan()
    k.image = None
    k.virt_type = "xenpv"

    # Act
    uuid, creator, fullvirt, can_poll = k.virt_choose({})

    # Assert
    assert creator is xen.start_install
    assert fullvirt is False
    assert can_poll == "xen"
    assert uuid is not None


def test_virt_choose_xenfv() -> None:
    # Arrange
    from koan.virt import xen

    k = Koan()
    k.image = None
    k.virt_type = "xenfv"

    # Act
    _uuid, creator, fullvirt, can_poll = k.virt_choose({})

    # Assert
    assert creator is xen.start_install
    assert fullvirt is True
    assert can_poll == "xen"


def test_virt_choose_qemu() -> None:
    # Arrange
    from koan.virt import qemu

    k = Koan()
    k.image = None
    k.virt_type = "qemu"

    # Act
    uuid, creator, fullvirt, can_poll = k.virt_choose({})

    # Assert
    assert creator is qemu.start_install
    assert fullvirt is True
    assert uuid is None
    assert can_poll == "qemu"


def test_virt_choose_kvm() -> None:
    # Arrange
    from koan.virt import qemu

    k = Koan()
    k.image = None
    k.virt_type = "kvm"

    # Act
    _uuid, creator, fullvirt, can_poll = k.virt_choose({})

    # Assert
    assert creator is qemu.start_install
    assert fullvirt is True
    assert can_poll == "qemu"


def test_virt_choose_vmware() -> None:
    # Arrange
    from koan.virt import vmw

    k = Koan()
    k.image = None
    k.virt_type = "vmware"

    # Act
    uuid, creator, fullvirt, can_poll = k.virt_choose({})

    # Assert
    assert creator is vmw.start_install
    assert uuid is None
    assert fullvirt is False
    assert can_poll is None


def test_virt_choose_openvz() -> None:
    # Arrange
    from koan.virt import openvz

    k = Koan()
    k.image = None
    k.virt_type = "openvz"

    # Act
    uuid, creator, _fullvirt, _can_poll = k.virt_choose({})

    # Assert
    assert creator is openvz.start_install
    assert uuid is None


def test_virt_choose_invalid_type_raises() -> None:
    # Arrange
    k = Koan()
    k.image = None
    k.virt_type = "bogus"

    # Act / Assert
    with pytest.raises(InfoException, match="Unspecified virt type: bogus"):
        k.virt_choose({})


def test_get_install_tree_from_profile_data_remote_url(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Arrange
    k = Koan()
    profile_data = {
        "autoinstall_meta": {"tree": "http://otherhost/tree"},
        "http_server": "myhost",
    }

    # Act
    k.get_install_tree_from_profile_data(profile_data)

    # Assert
    assert profile_data["install_tree"] == "http://otherhost/tree"


def test_get_install_tree_from_profile_data_local_path() -> None:
    # Arrange
    k = Koan()
    profile_data = {
        "autoinstall_meta": {"tree": "/path/to/tree"},
        "http_server": "myhost",
    }

    # Act
    k.get_install_tree_from_profile_data(profile_data)

    # Assert
    assert profile_data["install_tree"] == "http://myhost/path/to/tree"


def test_get_install_tree_from_profile_data_suse_fallback_to_kernel_options() -> None:
    # Arrange
    k = Koan()
    profile_data = {
        "breed": "suse",
        "kernel_options": "foo=bar install=http://x/tree bar=baz",
    }

    # Act
    k.get_install_tree_from_profile_data(profile_data)

    # Assert
    assert profile_data["install_tree"] == "http://x/tree"


def test_get_install_tree_from_profile_data_non_suse_exception_is_swallowed() -> None:
    # Arrange
    k = Koan()
    profile_data = {"breed": "redhat"}

    # Act
    k.get_install_tree_from_profile_data(profile_data)

    # Assert
    assert "install_tree" not in profile_data


def test_get_install_tree_suse_without_tree_raises_for_virt() -> None:
    # Arrange
    # A distro never run through 'cobbler import' has no autoinstall_meta["tree"] and no
    # install= override. Only --virt needs the tree (virt-install's --location).
    k = Koan()
    k.is_virt = True
    profile_data = {
        "name": "leap161-x86_64",
        "breed": "suse",
        "kernel_options": "",
    }

    # Act / Assert
    with pytest.raises(InfoException, match="No install tree found for this profile"):
        k.get_install_tree_from_profile_data(profile_data)


def test_get_install_tree_suse_without_tree_warns_when_not_virt(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Arrange
    # --display/--replace-self/--kexec take kernel/initrd from the distro and never use
    # install_tree, so a hand-added distro without a tree must not abort them.
    k = Koan()
    k.is_virt = False
    profile_data = {
        "name": "sles15",
        "breed": "suse",
        "kernel_options": "",
    }

    # Act
    k.get_install_tree_from_profile_data(profile_data)

    # Assert
    assert "warning: No install tree found for this profile" in capsys.readouterr().out
    assert "install_tree" not in profile_data


def test_get_install_tree_from_profile_data_suse_with_tree_does_not_raise() -> None:
    # Arrange
    # The lookup never reads the autoinstall file, so this covers AutoYaST and Agama alike.
    k = Koan()
    profile_data = {
        "name": "leap161-x86_64",
        "breed": "suse",
        "autoinstall_meta": {
            "tree": "http://cobbler.example.com/cblr/links/leap161-x86_64"
        },
        "http_server": "cobbler.example.com",
    }

    # Act
    k.get_install_tree_from_profile_data(profile_data)

    # Assert
    assert (
        profile_data["install_tree"]
        == "http://cobbler.example.com/cblr/links/leap161-x86_64"
    )


def test_get_install_tree_from_profile_data_suse_rpc_failure_propagates_not_mislabeled() -> (
    None
):
    # Arrange
    # A failing get_distro() RPC is not a missing tree and must not become the suse
    # "No install tree found" error.
    k = Koan()
    k.xmlrpc_server = MagicMock()
    k.xmlrpc_server.get_distro.side_effect = ConnectionError("connection refused")
    profile_data: Dict[str, Any] = {
        "breed": "suse",
        "distro": "distro-uid-123",
        "http_server": "cobbler.example.com",
        # No tree in the rendered string, so the distro must be fetched over RPC.
        "autoinstall_meta": "foo=bar ",
    }

    # Act / Assert
    with pytest.raises(ConnectionError, match="connection refused"):
        k.get_install_tree_from_profile_data(profile_data)


# ---------------------------------------------------------------------------
# autodetect_system - Cobbler 4 keeps interfaces as separate network_interface items
# ---------------------------------------------------------------------------


def _autodetect_koan(
    mocker: MockerFixture,
    interfaces: List[Dict[str, Any]],
    local_netinfo: Dict[str, Dict[str, str]],
) -> Koan:
    k = Koan()
    # get_systems() items carry no "interfaces" key in Cobbler 4.
    systems = [{"name": "web1", "uid": "s1"}, {"name": "db1", "uid": "s2"}]
    data = {"systems": systems, "network_interfaces": interfaces}

    def get_data(what: str) -> Any:
        return data[what]

    mocker.patch.object(k, "get_data", side_effect=get_data)
    mocker.patch("koan.app.utils.get_network_info", return_value=local_netinfo)
    return k


def test_autodetect_system_matches_by_mac_via_network_interfaces(
    mocker: MockerFixture,
) -> None:
    # Arrange
    k = _autodetect_koan(
        mocker,
        [
            {
                "name": "eth0",
                "system_uid": "s1",
                "mac_address": "aa:bb:cc:dd:ee:ff",
                "ipv4": {"address": ""},
            }
        ],
        {"eth0": {"mac_address": "AA:BB:CC:DD:EE:FF", "ip_address": "?"}},
    )

    # Act / Assert
    assert k.autodetect_system() == "web1"


def test_autodetect_system_matches_by_ipv4_address(mocker: MockerFixture) -> None:
    # Arrange
    k = _autodetect_koan(
        mocker,
        [
            {
                "name": "eth0",
                "system_uid": "s2",
                "mac_address": "",
                "ipv4": {"address": "10.0.0.7"},
            }
        ],
        {"eth0": {"mac_address": "11:22:33:44:55:66", "ip_address": "10.0.0.7"}},
    )

    # Act / Assert
    assert k.autodetect_system() == "db1"


def test_autodetect_system_empty_values_never_match(mocker: MockerFixture) -> None:
    # Arrange
    # An interface with no MAC/IP must not match a local NIC that has none either.
    k = _autodetect_koan(
        mocker,
        [
            {
                "name": "eth0",
                "system_uid": "s1",
                "mac_address": "",
                "ipv4": {"address": ""},
            }
        ],
        {
            "lo": {"mac_address": "", "ip_address": ""},
            "eth1": {"mac_address": "?", "ip_address": "?"},
        },
    )

    # Act / Assert
    with pytest.raises(InfoException, match="Could not find a matching system"):
        k.autodetect_system()


def test_autodetect_system_multiple_matches_raises(mocker: MockerFixture) -> None:
    # Arrange
    k = _autodetect_koan(
        mocker,
        [
            {
                "name": "eth0",
                "system_uid": "s1",
                "mac_address": "aa:bb:cc:dd:ee:ff",
                "ipv4": {"address": ""},
            },
            {
                "name": "eth0",
                "system_uid": "s2",
                "mac_address": "",
                "ipv4": {"address": "10.0.0.7"},
            },
        ],
        {"eth0": {"mac_address": "AA:BB:CC:DD:EE:FF", "ip_address": "10.0.0.7"}},
    )

    # Act / Assert
    with pytest.raises(InfoException, match="Multiple systems matched"):
        k.autodetect_system()


def test_autodetect_system_no_match_raises(mocker: MockerFixture) -> None:
    # Arrange
    k = _autodetect_koan(
        mocker,
        [
            {
                "name": "eth0",
                "system_uid": "s1",
                "mac_address": "00:00:00:00:00:00",
                "ipv4": {"address": "9.9.9.9"},
            }
        ],
        {"eth0": {"mac_address": "aa:bb:cc:dd:ee:ff", "ip_address": "1.2.3.4"}},
    )

    # Act / Assert
    with pytest.raises(InfoException, match="Could not find a matching system"):
        k.autodetect_system()


def test_autodetect_system_no_match_interactive_returns_none(
    mocker: MockerFixture,
) -> None:
    # Arrange
    k = _autodetect_koan(
        mocker,
        [
            {
                "name": "eth0",
                "system_uid": "s1",
                "mac_address": "00:00:00:00:00:00",
                "ipv4": {"address": "9.9.9.9"},
            }
        ],
        {"eth0": {"mac_address": "aa:bb:cc:dd:ee:ff", "ip_address": "1.2.3.4"}},
    )

    # Act / Assert
    assert k.autodetect_system(allow_interactive=True) is None


@pytest.mark.parametrize("downloaded", [b"ks", "ks"])
def test_build_initrd_writes_autoinst_bytes(
    mocker: MockerFixture, downloaded: Any
) -> None:
    # Arrange
    # utils.urlread() returns bytes for HTTP, so the file must be opened in binary mode.
    k = Koan()
    mocker.patch("koan.app.utils.urlread", return_value=downloaded)
    mocker.patch("koan.app.utils.subprocess_call")
    mocker.patch("koan.app.shutil.copyfile")
    mocked_open = mocker.patch(
        "builtins.open",
        mocker.mock_open(),  # pyright: ignore[reportUnknownMemberType]
    )

    # Act
    k.build_initrd("/boot/initrd.img_koan", "http://srv/ks.cfg", {})

    # Assert
    assert mocked_open.call_args_list[0] == call("/var/spool/koan/ks.cfg", "wb")
    mocked_open().write.assert_any_call(b"ks")
