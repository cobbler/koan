# These tests call koan.virt.openvz's private helpers directly, and pytest-mock's
# stub for MockerFixture.mock_open() resolves to a partially-Unknown type.
# pyright: reportPrivateUsage=false
# pyright: reportUnknownMemberType=false

import os
from pathlib import Path
from typing import Any, Dict

import pytest
from pytest_mock import MockerFixture

from koan.cexceptions import OVZCreateException
from koan.virt import openvz

VZCFGVALIDATE = "/usr/sbin/vzcfgvalidate"
VZCTL = "/usr/sbin/vzctl"


def _base_kwargs(
    autoinstall_meta: Any = None,
    virt_auto_boot: Any = "1",
    name_servers: Any = None,
    interfaces: Any = None,
) -> Dict[str, Any]:
    # Cobbler 4 rendered system data: autoinstall_meta is flattened to a "k=v" string
    # and interface addresses are nested under each interface's "ipv4" option.
    if autoinstall_meta is None:
        autoinstall_meta = "vz_ctid=101"
    if name_servers is None:
        name_servers = ["8.8.8.8", "8.8.4.4"]
    if interfaces is None:
        interfaces = {"eth0": {"ipv4": {"address": "192.168.1.10"}}}
    return {
        "name": "testvm",
        "profile_data": {
            "autoinst": "http://server.example.com/autoinst.ks",
            "breed": "redhat",
            "hostname": "test-host",
            "interfaces": interfaces,
            "dns": {"name_servers": name_servers, "name_servers_search": []},
            "virt": {
                "file_size": 10.0,
                "ram": 512,
                "cpus": 2,
                "auto_boot": virt_auto_boot,
            },
            "autoinstall_meta": autoinstall_meta,
        },
    }


def _written_config(mocker: MockerFixture, **kwargs: Any) -> list[str]:
    mocker.patch("koan.virt.openvz.os.path.exists", return_value=True)
    mock_open = mocker.patch("builtins.open", mocker.mock_open())
    mocker.patch("koan.virt.openvz.subprocess.call", side_effect=[0, 0])
    mocker.patch("koan.virt.openvz._install_container_tree")

    openvz.start_install(**_base_kwargs(**kwargs))

    return [call.args[0] for call in mock_open().write.call_args_list]


def test_config_contains_eth0_ipv4_address(mocker: MockerFixture) -> None:
    written = _written_config(mocker)

    assert 'IP_ADDRESS="192.168.1.10"\n' in written
    assert 'NAMESERVER="8.8.8.8"\n' in written


def test_empty_name_servers_writes_empty_nameserver(mocker: MockerFixture) -> None:
    # Cobbler 4 always renders name_servers, usually as [].
    written = _written_config(mocker, name_servers=[])

    assert 'NAMESERVER=""\n' in written


def test_missing_eth0_ipv4_raises(mocker: MockerFixture) -> None:
    mocker.patch("koan.virt.openvz.os.path.exists", return_value=True)

    with pytest.raises(OVZCreateException, match="eth0"):
        openvz.start_install(
            **_base_kwargs(interfaces={"eth0": {"ipv4": {"address": ""}}})
        )


def _neither_tool_present(path: str) -> bool:
    return False


def _only_vzcfgvalidate_present(path: str) -> bool:
    return path == VZCFGVALIDATE


def _only_vzctl_present(path: str) -> bool:
    return path == VZCTL


@pytest.mark.parametrize(
    "exists_side_effect",
    [
        _neither_tool_present,
        _only_vzcfgvalidate_present,
        _only_vzctl_present,
    ],
)
def test_missing_tools_raises(exists_side_effect: Any, mocker: MockerFixture) -> None:
    mocker.patch("koan.virt.openvz.os.path.exists", side_effect=exists_side_effect)

    with pytest.raises(
        OVZCreateException,
        match=r"Cannot find /usr/sbin/vzcfgvalidate and/or /usr/sbin/vzctl! "
        r"Are OpenVZ tools installed\?",
    ):
        openvz.start_install(**_base_kwargs())


def test_missing_vz_ctid_raises(mocker: MockerFixture) -> None:
    mocker.patch("koan.virt.openvz.os.path.exists", return_value=True)

    with pytest.raises(
        OVZCreateException,
        match=r'Mandatory "vz_ctid" parameter not found in autoinstall_meta!',
    ):
        openvz.start_install(**_base_kwargs(autoinstall_meta=""))


def test_invalid_ctid_returns_1_and_prints_message(
    mocker: MockerFixture, capsys: pytest.CaptureFixture[str]
) -> None:
    mocker.patch("koan.virt.openvz.os.path.exists", return_value=True)

    result = openvz.start_install(
        **_base_kwargs(autoinstall_meta="vz_ctid=not-a-number")
    )

    assert result == 1
    captured = capsys.readouterr()
    assert "Invalid CTID in autoinstall_meta. Exiting..." in captured.out


def test_happy_path_calls_os_system_twice_and_installs_container_tree(
    mocker: MockerFixture,
) -> None:
    mocker.patch("koan.virt.openvz.os.path.exists", return_value=True)
    mock_open = mocker.patch("builtins.open", mocker.mock_open())
    mock_call = mocker.patch("koan.virt.openvz.subprocess.call", side_effect=[0, 0])
    mock_install = mocker.patch("koan.virt.openvz._install_container_tree")

    result = openvz.start_install(**_base_kwargs())

    assert result is None
    assert mock_call.call_count == 2

    commands = [call.args[0] for call in mock_call.call_args_list]
    assert commands[0] == ["/usr/sbin/vzcfgvalidate", "/etc/vz/conf/101.conf"]
    assert commands[1] == ["/usr/sbin/vzctl", "start", "101"]

    mock_install.assert_called_once_with(
        "testvm", "http://server.example.com/autoinst.ks", "/vz/private/101"
    )

    mock_open.assert_called_once_with("/etc/vz/conf/101.conf", "w+")
    handle = mock_open()
    handle.close.assert_called_once()


@pytest.mark.parametrize("virt_auto_boot", ["1", 1, True, "0", 0, False, ""])
def test_onboot_not_written_to_config_by_default(
    virt_auto_boot: Any, mocker: MockerFixture
) -> None:
    # ONBOOT is not part of the minimal config and virt_auto_boot is never
    # merged into it unless explicitly provided via autoinstall_meta's
    # "vz_onboot" key, so it should never show up in the written config
    # regardless of virt_auto_boot's value.
    mocker.patch("koan.virt.openvz.os.path.exists", return_value=True)
    mock_open = mocker.patch("builtins.open", mocker.mock_open())
    mocker.patch("koan.virt.openvz.subprocess.call", side_effect=[0, 0])
    mocker.patch("koan.virt.openvz._install_container_tree")

    openvz.start_install(**_base_kwargs(virt_auto_boot=virt_auto_boot))

    handle = mock_open()
    written_keys = [
        call.args[0].split("=", 1)[0] for call in handle.write.call_args_list
    ]
    assert "ONBOOT" not in written_keys


def test_onboot_override_from_autoinstall_meta(mocker: MockerFixture) -> None:
    # When "vz_onboot" is provided via autoinstall_meta, its raw value is
    # written verbatim into the config -- it is not affected by the
    # virt_auto_boot-derived yes/no mapping.
    mocker.patch("koan.virt.openvz.os.path.exists", return_value=True)
    mock_open = mocker.patch("builtins.open", mocker.mock_open())
    mocker.patch("koan.virt.openvz.subprocess.call", side_effect=[0, 0])
    mocker.patch("koan.virt.openvz._install_container_tree")

    openvz.start_install(
        **_base_kwargs(
            autoinstall_meta="vz_ctid=101 vz_onboot=no",
            virt_auto_boot="1",
        )
    )

    handle = mock_open()
    written = [call.args[0] for call in handle.write.call_args_list]
    assert 'ONBOOT="no"\n' in written


def test_validate_config_failure_raises(mocker: MockerFixture) -> None:
    mocker.patch("koan.virt.openvz.os.path.exists", return_value=True)
    mocker.patch("builtins.open", mocker.mock_open())
    mock_call = mocker.patch("koan.virt.openvz.subprocess.call", side_effect=[1])

    with pytest.raises(
        OVZCreateException, match=r"Container 101 config file is not valid"
    ):
        openvz.start_install(**_base_kwargs())

    assert mock_call.call_count == 1


def test_container_creation_failure_raises(mocker: MockerFixture) -> None:
    mocker.patch("koan.virt.openvz.os.path.exists", return_value=True)
    mocker.patch("builtins.open", mocker.mock_open())
    mock_call = mocker.patch("koan.virt.openvz.subprocess.call", side_effect=[0])
    mocker.patch(
        "koan.virt.openvz._install_container_tree",
        side_effect=RuntimeError("boom"),
    )

    with pytest.raises(OVZCreateException, match=r"Container creation 101 failed"):
        openvz.start_install(**_base_kwargs())

    assert mock_call.call_count == 1


def test_start_container_failure_raises(mocker: MockerFixture) -> None:
    mocker.patch("koan.virt.openvz.os.path.exists", return_value=True)
    mocker.patch("builtins.open", mocker.mock_open())
    mock_call = mocker.patch("koan.virt.openvz.subprocess.call", side_effect=[0, 1])
    mocker.patch("koan.virt.openvz._install_container_tree")

    with pytest.raises(OVZCreateException, match=r"Start container 101 failed"):
        openvz.start_install(**_base_kwargs())

    assert mock_call.call_count == 2


def test_extract_rootpw_returns_last_field_of_rootpw_line() -> None:
    kickstart = "lang en_US\nrootpw --iscrypted $6$abcdef$somehash\nreboot\n"

    assert openvz._extract_rootpw(kickstart) == "$6$abcdef$somehash"


def test_extract_rootpw_returns_none_when_absent() -> None:
    kickstart = "lang en_US\nreboot\n"

    assert openvz._extract_rootpw(kickstart) is None


@pytest.mark.parametrize(
    "kickstart,expected",
    [
        ("%post --interpreter /usr/bin/python3\necho hi\n", "/usr/bin/python3"),
        ("%post\necho hi\n", "/bin/sh"),
        ("lang en_US\n", "/bin/sh"),
    ],
)
def test_extract_post_install_interpreter(kickstart: Any, expected: Any) -> None:
    assert openvz._extract_post_install_interpreter(kickstart) == expected


def test_extract_post_install_script_returns_text_after_post_line() -> None:
    kickstart = "lang en_US\n%post\necho hi\necho done\n"

    assert openvz._extract_post_install_script(kickstart) == "echo hi\necho done"


def test_extract_post_install_script_returns_empty_when_no_post_section() -> None:
    kickstart = "lang en_US\nreboot\n"

    assert openvz._extract_post_install_script(kickstart) == ""


def test_extract_services_returns_enabled_and_disabled_lists() -> None:
    kickstart = "services --disabled=sendmail,cups --enabled=sshd,network\n"

    enabled, disabled = openvz._extract_services(kickstart)

    assert enabled == ["sshd", "network"]
    assert disabled == ["sendmail", "cups"]


def test_extract_services_returns_empty_lists_when_absent() -> None:
    kickstart = "lang en_US\n"

    enabled, disabled = openvz._extract_services(kickstart)

    assert enabled == []
    assert disabled == []


def test_extract_base_repo_url_returns_url_value() -> None:
    kickstart = "url --url=http://mirror.example.com/os/x86_64\n"

    assert (
        openvz._extract_base_repo_url(kickstart)
        == "http://mirror.example.com/os/x86_64"
    )


def test_extract_base_repo_url_returns_none_when_absent() -> None:
    kickstart = "lang en_US\n"

    assert openvz._extract_base_repo_url(kickstart) is None


@pytest.mark.parametrize(
    "kickstart,expected",
    [
        ("url --url=http://x --ignoremissing\n", True),
        ("url --url=http://x\n", False),
    ],
)
def test_extract_ignoremissing(kickstart: Any, expected: Any) -> None:
    assert openvz._extract_ignoremissing(kickstart) == expected


@pytest.mark.parametrize(
    "kickstart,expected",
    [
        ("%packages --nobase\n@core\n%post\n", True),
        ("%packages\n@core\n%post\n", False),
    ],
)
def test_extract_nobase(kickstart: Any, expected: Any) -> None:
    assert openvz._extract_nobase(kickstart) == expected


def test_extract_repos_parses_name_and_baseurl() -> None:
    kickstart = (
        "repo --name=epel --baseurl=http://example.com/epel\n"
        "repo --name=extras --baseurl=http://example.com/extras\n"
    )

    repos = openvz._extract_repos(kickstart)

    assert repos == [
        ("epel", "name=epel", "baseurl=http://example.com/epel"),
        ("extras", "name=extras", "baseurl=http://example.com/extras"),
    ]


def test_extract_repos_returns_empty_list_when_absent() -> None:
    assert openvz._extract_repos("lang en_US\n") == []


def test_extract_repos_ignores_lines_not_starting_with_repo_token() -> None:
    # "repository" starts with the substring "repo" but is not the "repo" directive
    kickstart = "repository-note this is not a repo line\n"

    assert openvz._extract_repos(kickstart) == []


def test_extract_repos_ignores_bare_repo_line_without_directives() -> None:
    assert openvz._extract_repos("repo\n") == []


def test_extract_packages_parses_install_remove_and_group_entries() -> None:
    kickstart = (
        "%packages --nobase\n"
        "@core\n"
        "vim-enhanced\n"
        "-sendmail\n"
        "-@auto-fedora\n"
        "%post\n"
        "echo hi\n"
    )

    packages = openvz._extract_packages(kickstart)

    assert packages == [
        ("install", True, "core"),
        ("install", False, "vim-enhanced"),
        ("remove", False, "sendmail"),
        ("remove", True, "auto-fedora"),
    ]


def test_extract_packages_skips_blank_and_comment_lines() -> None:
    kickstart = "%packages\n\n# a comment\nvim-enhanced\n%post\n"

    assert openvz._extract_packages(kickstart) == [("install", False, "vim-enhanced")]


def test_extract_packages_returns_empty_list_when_no_packages_section() -> None:
    assert openvz._extract_packages("lang en_US\n") == []


def test_extract_packages_reads_to_end_of_file_when_no_post_section() -> None:
    kickstart = "%packages\nvim-enhanced\n"

    assert openvz._extract_packages(kickstart) == [("install", False, "vim-enhanced")]


def test_build_yum_config_includes_base_repo_and_main_section() -> None:
    config = openvz._build_yum_config(
        base_repo_url="http://mirror.example.com/os", ignore_missing=False, repos=[]
    )

    assert "[main]" in config
    assert "[base-os]" in config
    assert "baseurl=http://mirror.example.com/os" in config
    assert "skip_broken=1" not in config


def test_build_yum_config_sets_skip_broken_when_ignore_missing() -> None:
    config = openvz._build_yum_config(
        base_repo_url="http://mirror.example.com/os", ignore_missing=True, repos=[]
    )

    assert "skip_broken=1" in config


def test_build_yum_config_includes_additional_repo_sections() -> None:
    config = openvz._build_yum_config(
        base_repo_url="http://mirror.example.com/os",
        ignore_missing=False,
        repos=[("epel", "name=epel", "baseurl=http://example.com/epel")],
    )

    assert "[epel]" in config
    assert "name=epel" in config
    assert "baseurl=http://example.com/epel" in config


def test_build_yum_script_includes_extra_packages_and_exclusions() -> None:
    script = openvz._build_yum_script(packages=[], nobase=False)

    assert "config assumeyes True" in script
    assert "config gpgcheck False" in script
    assert "install vim-minimal ssh-clients openssh-server logrotate" in script
    assert 'config exclude "selinux-policy-targeted kernel* *firmware* b43*"' in script
    assert script.strip().endswith("run")
    assert "groupremove base" not in script


def test_build_yum_script_translates_package_actions() -> None:
    packages = [
        ("install", True, "core"),
        ("install", False, "vim-enhanced"),
        ("remove", False, "sendmail"),
        ("remove", True, "auto-fedora"),
    ]

    script = openvz._build_yum_script(packages=packages, nobase=False)

    assert 'groupinstall "core"' in script
    assert 'install "vim-enhanced"' in script
    assert 'remove "sendmail"' in script
    assert 'groupremove "auto-fedora"' in script


def test_build_yum_script_adds_groupremove_base_when_nobase() -> None:
    script = openvz._build_yum_script(packages=[], nobase=True)

    lines = script.splitlines()
    assert lines.index("groupremove base") < lines.index("run")


def test_run_yum_install_installs_then_removes_kernel_packages(
    mocker: MockerFixture,
) -> None:
    mock_call = mocker.patch("koan.virt.openvz.utils.subprocess_call")

    openvz._run_yum_install("/vz/private/101", "/tmp/x-yum.cfg", "/tmp/x-yum.yum")

    assert mock_call.call_count == 2
    install_cmd = mock_call.call_args_list[0].args[0]
    assert "yum" in install_cmd
    assert "shell" in install_cmd
    assert "--config=/tmp/x-yum.cfg" in install_cmd
    assert "--installroot=/vz/private/101" in install_cmd
    assert "/tmp/x-yum.yum" in install_cmd

    remove_cmd = mock_call.call_args_list[1].args[0]
    assert "remove" in remove_cmd
    assert "kernel" in remove_cmd
    assert "--installroot=/vz/private/101" in remove_cmd


def test_apply_services_script_writes_disabled_then_enabled_and_chroots(
    mocker: MockerFixture,
) -> None:
    mock_open = mocker.patch("builtins.open", mocker.mock_open())
    mock_move = mocker.patch("koan.virt.openvz.shutil.move")
    mock_call = mocker.patch("koan.virt.openvz.utils.subprocess_call")

    openvz._apply_services_script(
        "/vz/private/101", "testvm", enabled=["sshd"], disabled=["sendmail"]
    )

    mock_open.assert_called_once_with("/tmp/testvm-services.sh", "w")
    written = "".join(call.args[0] for call in mock_open().write.call_args_list)
    disabled_index = written.index("chkconfig --level 345 sendmail off")
    enabled_index = written.index("chkconfig --level 345 sshd on")
    assert disabled_index < enabled_index

    mock_move.assert_called_once_with(
        "/tmp/testvm-services.sh", "/vz/private/101/tmp/testvm-services.sh"
    )
    mock_call.assert_called_once_with(
        ["chroot", "/vz/private/101", "/bin/bash", "/tmp/testvm-services.sh"],
        ignore_rc=True,
    )


def test_apply_post_install_script_writes_body_and_chroots(
    mocker: MockerFixture,
) -> None:
    mock_open = mocker.patch("builtins.open", mocker.mock_open())
    mock_move = mocker.patch("koan.virt.openvz.shutil.move")
    mock_call = mocker.patch("koan.virt.openvz.utils.subprocess_call")

    openvz._apply_post_install_script(
        "/vz/private/101", "testvm", "/usr/bin/python3", "echo hi"
    )

    mock_open.assert_called_once_with("/tmp/testvm-post-install", "w")
    mock_open().write.assert_called_once_with("echo hi")

    mock_move.assert_called_once_with(
        "/tmp/testvm-post-install", "/vz/private/101/tmp/testvm-post-install"
    )
    mock_call.assert_called_once_with(
        ["chroot", "/vz/private/101", "/usr/bin/python3", "/tmp/testvm-post-install"],
        ignore_rc=True,
    )


def test_tune_container_tree_applies_expected_filesystem_changes(
    mocker: MockerFixture, tmp_path: Path
) -> None:
    rootdir = tmp_path / "rootdir"
    for relative_dir in (
        "etc/init",
        "etc/ssh",
        "dev",
        "etc/udev/devices",
        "tmp",
        "var/tmp",
    ):
        (rootdir / relative_dir).mkdir(parents=True)

    (rootdir / "etc/init/rc.conf").write_text("console output here\nother line\n")
    (rootdir / "etc/init/control-alt-delete.conf").write_text("stop\n")
    (rootdir / "etc/ssh/sshd_config").write_text("GSSAPIAuthentication yes\n")
    (rootdir / "etc/shadow").write_text("root:x:19000:0:99999:7:::\n")
    (rootdir / "dev/null").write_text("")

    mock_call = mocker.patch("koan.virt.openvz.utils.subprocess_call")

    openvz._tune_container_tree(str(rootdir), "$6$hashedpw$")

    assert (rootdir / "etc/init/rc.conf").read_text().startswith("#console")
    assert not (rootdir / "etc/init/control-alt-delete.conf").exists()
    assert "GSSAPIAuthentication no" in (rootdir / "etc/ssh/sshd_config").read_text()
    assert (rootdir / "etc/selinux/config").read_text() == "SELINUX=disabled\n"
    assert "root:$6$hashedpw$:" in (rootdir / "etc/shadow").read_text()
    assert os.path.islink(rootdir / "etc/mtab")
    assert os.readlink(rootdir / "etc/mtab") == "/proc/mounts"
    assert not (rootdir / "dev/null").exists()
    assert os.path.islink(rootdir / "dev/fd")
    assert os.path.islink(rootdir / "etc/udev/devices/fd")
    assert oct(os.stat(rootdir / "tmp").st_mode)[-4:] == "1777"
    assert oct(os.stat(rootdir / "var/tmp").st_mode)[-4:] == "1777"

    makedev_dirs = [call.args[0][2] for call in mock_call.call_args_list]
    assert str(rootdir / "dev") in makedev_dirs
    assert str(rootdir / "etc/udev/devices") in makedev_dirs


_SAMPLE_KICKSTART = (
    "rootpw --iscrypted $6$hash\n"
    "url --url=http://mirror.example.com/os\n"
    "services --enabled=sshd --disabled=sendmail\n"
    "%packages\n"
    "@core\n"
    "%post --interpreter /bin/sh\n"
    "echo hi\n"
)


def test_install_container_tree_orchestrates_steps_in_order(
    mocker: MockerFixture,
) -> None:
    mocker.patch("koan.virt.openvz.utils.urlread", return_value=_SAMPLE_KICKSTART)
    mock_open = mocker.patch("builtins.open", mocker.mock_open())
    mocker.patch(
        "koan.virt.openvz.glob.glob",
        return_value=["/vz/private/101/etc/yum.repos.d/base.repo"],
    )
    mock_remove = mocker.patch("koan.virt.openvz.os.remove")
    mock_run_yum = mocker.patch("koan.virt.openvz._run_yum_install")
    mock_services = mocker.patch("koan.virt.openvz._apply_services_script")
    mock_post = mocker.patch("koan.virt.openvz._apply_post_install_script")
    mock_tune = mocker.patch("koan.virt.openvz._tune_container_tree")

    openvz._install_container_tree(
        "testvm", "http://server.example.com/ks.cfg", "/vz/private/101"
    )

    mock_open.assert_any_call("/tmp/testvm-yum.cfg", "w")
    mock_open.assert_any_call("/tmp/testvm-yum.yum", "w")
    mock_run_yum.assert_called_once_with(
        "/vz/private/101", "/tmp/testvm-yum.cfg", "/tmp/testvm-yum.yum"
    )
    mock_remove.assert_called_once_with("/vz/private/101/etc/yum.repos.d/base.repo")
    mock_services.assert_called_once_with(
        "/vz/private/101", "testvm", ["sshd"], ["sendmail"]
    )
    mock_post.assert_called_once_with("/vz/private/101", "testvm", "/bin/sh", "echo hi")
    mock_tune.assert_called_once_with("/vz/private/101", "$6$hash")


def test_disable_gssapi_authentication_noop_when_file_missing(tmp_path: Path) -> None:
    missing_path = str(tmp_path / "does-not-exist")

    openvz._disable_gssapi_authentication(missing_path)

    assert not os.path.exists(missing_path)


def test_set_root_password_hash_noop_when_file_missing(tmp_path: Path) -> None:
    missing_path = str(tmp_path / "does-not-exist")

    openvz._set_root_password_hash(missing_path, "$6$hash")

    assert not os.path.exists(missing_path)


def test_set_root_password_hash_noop_when_rootpw_falsy(tmp_path: Path) -> None:
    shadow_path = tmp_path / "shadow"
    shadow_path.write_text("root:x:19000:0:99999:7:::\n")

    openvz._set_root_password_hash(str(shadow_path), None)

    assert shadow_path.read_text() == "root:x:19000:0:99999:7:::\n"


def test_replace_symlink_removes_pre_existing_link(tmp_path: Path) -> None:
    link_path = tmp_path / "mtab"
    link_path.symlink_to("/some/stale/target")

    openvz._replace_symlink(str(link_path), "/proc/mounts")

    assert os.readlink(link_path) == "/proc/mounts"


def test_install_container_tree_decodes_bytes_kickstart(mocker: MockerFixture) -> None:
    mocker.patch(
        "koan.virt.openvz.utils.urlread",
        return_value=_SAMPLE_KICKSTART.encode(),
    )
    mocker.patch("builtins.open", mocker.mock_open())
    mocker.patch("koan.virt.openvz.glob.glob", return_value=[])
    mocker.patch("koan.virt.openvz._run_yum_install")
    mocker.patch("koan.virt.openvz._apply_services_script")
    mocker.patch("koan.virt.openvz._apply_post_install_script")
    mock_tune = mocker.patch("koan.virt.openvz._tune_container_tree")

    openvz._install_container_tree(
        "testvm", "http://server.example.com/ks.cfg", "/vz/private/101"
    )

    mock_tune.assert_called_once_with("/vz/private/101", "$6$hash")


def test_start_install_reads_nested_virt_options(mocker: MockerFixture) -> None:
    written = _written_config(mocker)

    assert 'PHYSPAGES="0:512M"\n' in written
    assert 'CPUS="2"\n' in written
