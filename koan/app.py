"""
koan = kickstart over a network

a tool for network provisioning of virtualization (xen,kvm/qemu,vmware)
and network re-provisioning of existing Linux systems.
used with 'cobbler'. see manpage for usage.
"""

# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright 2006-2008 Red Hat, Inc and Others.
# SPDX-FileCopyrightText: Michael DeHaan <michael.dehaan AT gmail>

import errno
import importlib
import math
import os
import random
import re
import shlex
import shutil
import subprocess
import sys
import time
import traceback
from optparse import OptionParser
from typing import Any, Callable, Dict, List, NoReturn, Optional, Tuple, Union, cast

from koan import utils
from koan.cexceptions import InfoException
from koan.utils import CobblerXMLRPCInterface

"""
koan --virt [--profile=webserver|--system=name] --server=hostname
koan --replace-self --profile=foo --server=hostname [--kexec]
"""

DISPLAY_PARAMS = [
    "name",
    "distro",
    "distro_name",
    "profile",
    "profile_name",
    "autoinst",
    "autoinstall_meta",
    "install_tree",
    "kernel",
    "initrd",
    "netboot_enabled",
    "kernel_options",
    "repos",
    "virt.ram",
    "virt.disk_driver",
    "virt.type",
    "virt.path",
    "virt.auto_boot",
    "virt.pxe_boot",
]

_VIRT_OPTION_FIELDS = (
    "auto_boot",
    "cpus",
    "disk_driver",
    "file_size",
    "path",
    "pxe_boot",
    "ram",
    "type",
    "uefi",
)

_VIRT_OPTION_FIELD_TYPES: Dict[str, Tuple[type, ...]] = {
    "auto_boot": (bool,),
    "cpus": (int, float),
    "disk_driver": (str,),
    "file_size": (int, float),
    "path": (str,),
    "pxe_boot": (bool,),
    "ram": (int, float),
    "type": (str,),
    "uefi": (bool,),
}


def _has_expected_virt_option_type(field: str, value: Any) -> bool:
    expected = _VIRT_OPTION_FIELD_TYPES[field]
    if expected == (int, float) and isinstance(value, bool):
        # bool is a subclass of int in Python; a server sending True/False for a
        # numeric field (cpus/file_size/ram) is still malformed.
        return False
    return isinstance(value, expected)


_INCOMPATIBLE_SUFFIX = "; koan may be incompatible with this Cobbler server version."


def _option_incompatibility(strict: bool, message: str) -> None:
    """
    Report a rendered Options object that doesn't have the shape koan expects: raise in
    strict mode (the running operation needs these values), otherwise only warn.
    """
    message += _INCOMPATIBLE_SUFFIX
    if strict:
        raise InfoException(message)
    print("warning: %s Ignoring the affected value(s)." % message)


def _validate_virt_options(data: Dict[str, Any], strict: bool = True) -> None:
    """
    Check Cobbler >= 4.0's nested "virt" Options object (data["virt"]["ram"], ...).
    Distro data has no "virt" key, which is fine.

    An unexpected shape raises with ``strict`` (``--virt``, which consumes these values);
    otherwise it only produces a warning.
    """
    virt = data.get("virt")
    if virt is None:
        return
    if not isinstance(virt, dict):
        _option_incompatibility(
            strict,
            "Unexpected type for rendered 'virt' property from Cobbler (expected dict, "
            "got %s)" % type(virt).__name__,
        )
        return
    virt = cast(Dict[str, Any], virt)
    missing = [field for field in _VIRT_OPTION_FIELDS if field not in virt]
    if missing:
        _option_incompatibility(
            strict,
            "Cobbler server's rendered 'virt' options are missing expected field(s): %s"
            % ", ".join(missing),
        )
    wrong_type = [
        field
        for field in _VIRT_OPTION_FIELDS
        if field in virt and not _has_expected_virt_option_type(field, virt[field])
    ]
    if wrong_type:
        details = ", ".join(
            "%s (got %s)" % (field, type(virt[field]).__name__) for field in wrong_type
        )
        _option_incompatibility(
            strict,
            "Cobbler server's rendered 'virt' options have unexpected value type(s) "
            "for field(s): %s" % details,
        )


_DNS_OPTION_FIELDS = ("name_servers", "name_servers_search")


def _validate_dns_options(data: Dict[str, Any], strict: bool = True) -> None:
    """
    Check Cobbler >= 4.0's nested "dns" Options object (data["dns"]["name_servers"], ...).
    Distro data has no "dns" key, which is fine.

    An unexpected shape raises with ``strict`` (``--static-interface``, which consumes the
    name servers); otherwise it only produces a warning.
    """
    dns = data.get("dns")
    if dns is None:
        return
    if not isinstance(dns, dict):
        _option_incompatibility(
            strict,
            "Unexpected type for rendered 'dns' property from Cobbler (expected dict, "
            "got %s)" % type(dns).__name__,
        )
        return
    dns = cast(Dict[str, Any], dns)
    missing = [field for field in _DNS_OPTION_FIELDS if field not in dns]
    if missing:
        _option_incompatibility(
            strict,
            "Cobbler server's rendered 'dns' options are missing expected field(s): %s"
            % ", ".join(missing),
        )


class Koan:
    xmlrpc_server: CobblerXMLRPCInterface

    def __init__(self) -> None:
        """
        Constructor.  Arguments will be filled in by optparse...
        """
        self.server: Optional[str] = None
        self.system: Optional[str] = None
        self.profile: Optional[str] = None
        self.image: Optional[str] = None
        self.live_cd: Optional[bool] = None
        self.list_items: Optional[str] = None
        self.is_virt: Optional[bool] = None
        self.is_update_files: Optional[bool] = None
        self.is_replace: Optional[bool] = None
        self.is_display: Optional[bool] = None
        self.port: Optional[Union[str, int]] = None
        self.static_interface: Optional[str] = None
        self.virt_name: Optional[str] = None
        self.virt_type: Optional[str] = None
        self.virt_path: Optional[str] = None
        self.virt_bridge: Optional[str] = None
        self.force_path: Optional[bool] = None
        self.qemu_disk_type: Optional[str] = None
        self.qemu_net_type: Optional[str] = None
        self.qemu_machine_type: Optional[str] = None
        self.virt_auto_boot: Optional[bool] = None
        self.virt_pxe_boot: Optional[bool] = None
        self.virtinstall_wait: Optional[int] = None
        self.virtinstall_noreboot: Optional[bool] = None
        self.virtinstall_osimport: Optional[bool] = None
        self.gfx_type: Optional[str] = None
        self.add_reinstall_entry: Optional[bool] = None
        self.kopts_override: Optional[str] = None
        self.use_kexec: Optional[bool] = None
        self.should_poll: Optional[bool] = None
        self.embed_autoinst: Optional[bool] = None

        # This option adds the --copy-default argument to /sbin/grubby
        # which uses the default boot entry in the grub.conf
        # as template for the new entry being added to that file.
        # look at /sbin/grubby --help for more info
        self.no_copy_default: Optional[bool] = None

    def run(self) -> Optional[int]:
        """
        koan's main function...
        """
        # we can get the info we need from either the cobbler server
        #  or a autoinst file
        if self.server is None:
            raise InfoException("no server specified")

        # check to see that exclusive arguments weren't used together
        found = 0
        for x in (
            self.is_virt,
            self.is_replace,
            self.is_update_files,
            self.is_display,
            self.list_items,
        ):
            if x:
                found = found + 1
        if found != 1:
            raise InfoException(
                "choose: --virt, --replace-self, --update-files, --list=what, or --display"
            )

        # This set of options are only valid with --server
        if not self.server or self.server == "":
            if self.list_items or self.profile or self.system or self.port:
                raise InfoException("--server is required")

        self.xmlrpc_server = utils.connect_to_server(server=self.server, port=self.port)

        if self.list_items:
            self.list(self.list_items)
            return

        if not os.getuid() == 0:
            if self.is_virt:
                print("warning: running as non root")
            elif not self.is_display:
                print("this operation requires root access")
                return 3

        # if both --profile and --system were ommitted, autodiscover
        if self.is_virt:
            if self.profile is None and self.system is None and self.image is None:
                raise InfoException("must specify --profile, --system, or --image")
        else:
            if self.profile is None and self.system is None and self.image is None:
                self.system = self.autodetect_system(allow_interactive=self.live_cd)
                if self.system is None:
                    while self.profile is None:
                        self.profile = self.ask_profile()

        # if --virt-type was specified and invalid, then fail
        if self.virt_type is not None:
            self.virt_type = self.virt_type.lower()
            if self.virt_type not in [
                "qemu",
                "xenpv",
                "xenfv",
                "xen",
                "vmware",
                "auto",
                "kvm",
            ]:
                if self.virt_type == "xen":
                    self.virt_type = "xenpv"
                raise InfoException(
                    "--virt-type should be qemu, xenpv, xenfv, vmware, kvm, or auto"
                )

        # if --qemu-disk-type was called without --virt-type=qemu, then fail
        if self.qemu_disk_type is not None:
            self.qemu_disk_type = self.qemu_disk_type.lower()
            if self.virt_type not in ["qemu", "auto", "kvm"]:
                raise InfoException("--qemu-disk-type must use with --virt-type=qemu")

        # if --qemu-net-type was called without --virt-type=qemu, then fail
        if self.qemu_net_type is not None:
            self.qemu_net_type = self.qemu_net_type.lower()
            if self.virt_type not in ["qemu", "auto", "kvm"]:
                raise InfoException("--qemu-net-type must use with --virt-type=qemu")

        # if --qemu-machine-type was called without --virt-type=qemu, then fail
        if self.qemu_machine_type is not None:
            self.qemu_machine_type = self.qemu_machine_type.lower()
            if self.virt_type not in ["qemu", "auto", "kvm"]:
                raise InfoException(
                    "--qemu-machine-type must use with --virt-type=qemu"
                )

        # if --static-interface and --profile was called together, then fail
        if self.static_interface is not None and self.profile is not None:
            raise InfoException(
                "--static-interface option is incompatible with --profile option use --system instead"
            )

        # perform one of three key operations
        if self.is_virt:
            self.virt()
        elif self.is_replace:
            if self.use_kexec:
                self.kexec_replace()
            else:
                self.replace()
        elif self.is_update_files:
            self.update_files()
        else:
            self.display()

    def ask_profile(self) -> Optional[str]:
        """
        Used by the live CD mode, if the system can not be auto-discovered, show a list of available
        profiles and ask the user what they want to install.
        """
        # FIXME: use a TUI library to make this more presentable.
        try:
            available_profiles = self.xmlrpc_server.get_profiles()
        except Exception:
            traceback.print_exc()
            self.connect_fail()

        print("\n- which profile to install?\n")

        for x in available_profiles:
            print("%s" % x["name"])

        sys.stdout.write("\n?>")

        data = sys.stdin.readline().strip()

        for x in available_profiles:
            print("comp (%s,%s)" % (x["name"], data))
            if x["name"] == data:
                return data
        return None

    def autodetect_system(
        self, allow_interactive: Optional[bool] = False
    ) -> Optional[str]:
        """
        Determine the name of the cobbler system record that
        matches this MAC address.
        """
        my_netinfo = utils.get_network_info()
        mac_criteria: List[str] = []
        ip_criteria: List[str] = []
        for my_interface in my_netinfo.values():
            mac_criteria.append(my_interface["mac_address"].upper())
            ip_criteria.append(my_interface["ip_address"])

        # Cobbler >= 4.0 keeps network interfaces as separate items that point back
        # at their system by uid; get_systems() no longer carries an "interfaces" key.
        system_names = {
            system["uid"]: system["name"] for system in self.get_data("systems")
        }
        detected_systems: List[str] = []
        for obj_interface in self.get_data("network_interfaces"):
            obj_name = system_names.get(obj_interface.get("system_uid"))
            if obj_name is None:
                continue
            mac = (utils.nested_get(obj_interface, "mac_address") or "").upper()
            ip = utils.nested_get(obj_interface, "ipv4", "address")
            if mac and mac in mac_criteria:
                detected_systems.append(obj_name)
            if ip and ip in ip_criteria:
                detected_systems.append(obj_name)

        detected_systems = utils.uniqify(detected_systems)

        if len(detected_systems) > 1:
            raise InfoException("Error: Multiple systems matched")
        elif len(detected_systems) == 0:
            if not allow_interactive:
                mac_criteria = utils.uniqify(mac_criteria, purge="?")
                ip_criteria = utils.uniqify(ip_criteria, purge="?")
                raise InfoException(
                    "Error: Could not find a matching system with MACs: %s or IPs: %s"
                    % (",".join(mac_criteria), ",".join(ip_criteria))
                )
            else:
                return None
        elif len(detected_systems) == 1:
            print("- Auto detected: %s" % detected_systems[0])
            return detected_systems[0]

    def safe_load(
        self,
        hashv: Dict[str, Any],
        primary_key: str,
        alternate_key: Optional[Union[str, int]] = None,
        default: Any = None,
    ) -> Any:
        if primary_key in hashv:
            return hashv[primary_key]
        elif alternate_key is not None and alternate_key in hashv:
            return hashv[alternate_key]
        else:
            return default

    def net_install(
        self, after_download: Callable[["Koan", Dict[str, Any]], Any]
    ) -> Any:
        """
        Actually kicks off downloads and auto-ks or virt installs
        """

        # initialise the profile, from the server if any
        profile_data: Dict[str, Any]
        if self.profile:
            profile_data = self.get_data("profile", self.profile)
        elif self.system:
            profile_data = self.get_data("system", self.system)
        elif self.image:
            profile_data = self.get_data("image", self.image)
        else:
            # shouldn't end up here, right?
            profile_data = {}

        if profile_data.get("autoinst", "") == "":
            # Fall back to kickstart from cobbler < 3.X
            if profile_data.get("kickstart", "") != "":
                profile_data["autoinst"] = profile_data["kickstart"]

        image_autoinst = profile_data.get("autoinst") if self.image else None
        if image_autoinst and (
            isinstance(image_autoinst, dict)
            or image_autoinst[0] == "/"
            or os.path.dirname(image_autoinst) == ""
        ):
            # Cobbler's /cblr/svc autoinstall endpoint only renders profiles and systems;
            # absolute URLs on an image are still passed through.
            print(
                "- warning: Cobbler cannot render autoinstall templates for images, "
                "ignoring this image's autoinstall template"
            )
            del profile_data["autoinst"]

        if "autoinst" in profile_data:
            # Cobbler >= 4.0 renders "autoinst" as a Template item dict, which doesn't say
            # where to fetch the rendered content, so build the /cblr/svc URL for it.
            is_template_object = isinstance(profile_data["autoinst"], dict)

            # fix URLs
            if (
                is_template_object
                or profile_data["autoinst"][0] == "/"
                or os.path.dirname(profile_data["autoinst"]) == ""
            ):
                if not self.system:
                    profile_data["autoinst"] = (
                        "http://%s/cblr/svc/op/autoinstall/profile/%s"
                        % (
                            profile_data["http_server"],
                            profile_data["name"],
                        )
                    )
                else:
                    profile_data["autoinst"] = (
                        "http://%s/cblr/svc/op/autoinstall/system/%s"
                        % (
                            profile_data["http_server"],
                            profile_data["name"],
                        )
                    )

            # If breed is ubuntu/debian we need to source the install tree differently
            # as preseeds are used instead of kickstarts.
            if profile_data["breed"] in ["ubuntu", "debian", "suse"]:
                self.get_install_tree_from_profile_data(profile_data)
            else:
                # find_autoinst source tree in the autoinst file
                self.get_install_tree_from_autoinst(profile_data)

            # if we found an install_tree, and we don't have a kernel or initrd
            # use the ones in the install_tree
            if self.safe_load(profile_data, "install_tree"):
                if not self.safe_load(profile_data, "kernel"):
                    profile_data["kernel"] = (
                        profile_data["install_tree"] + "/images/pxeboot/vmlinuz"
                    )

                if not self.safe_load(profile_data, "initrd"):
                    profile_data["initrd"] = (
                        profile_data["install_tree"] + "/images/pxeboot/initrd.img"
                    )

        # find the correct file download location
        download: Optional[str]
        if not self.is_virt:
            download = "/boot"

        else:
            # ensure we have a good virt type choice and know where
            # to download the kernel/initrd
            if self.virt_type is None:
                self.virt_type = utils.nested_get(profile_data, "virt", "type")
            if self.virt_type is None or self.virt_type == "":
                self.virt_type = "auto"

            # if virt type is auto, reset it to a value we can actually use
            if self.virt_type == "auto":

                if profile_data.get("xml_file", "") != "":
                    raise InfoException("xmlfile based installations are not supported")

                elif "file" in profile_data:
                    print(
                        "- ISO or Image based installation, always uses "
                        "--virt-type=qemu"
                    )
                    self.virt_type = "qemu"

                else:
                    # FIXME: auto never selects vmware, maybe it should if we
                    # find it?

                    cmd = subprocess.Popen(
                        "/bin/uname -r", stdout=subprocess.PIPE, shell=True
                    )
                    uname_str = cmd.communicate()[0].decode()
                    if uname_str.find("xen") != -1:
                        self.virt_type = "xenpv"
                    elif os.path.exists("/usr/bin/qemu-img"):
                        self.virt_type = "qemu"
                    else:
                        # assume Xen, we'll check to see if virt-type is
                        # really usable later.
                        raise InfoException(
                            "Not running a Xen kernel and qemu is not installed"
                        )

                print("- no virt-type specified, auto-selecting %s" % self.virt_type)

            # now that we've figured out our virt-type, let's see if it is really usable
            # rather than showing obscure error messages from Xen to the user
            # :)

            if self.virt_type in ["xenpv", "xenfv"]:
                cmd = subprocess.Popen("uname -r", stdout=subprocess.PIPE, shell=True)
                uname_str = cmd.communicate()[0].decode()
                # correct kernel on dom0?
                if uname_str < "2.6.37" and uname_str.find("xen") == -1:
                    raise InfoException(
                        "kernel >= 2.6.37 or kernel-xen needs to be in use"
                    )
                # xend installed?
                if not os.path.exists("/usr/sbin/xend"):
                    raise InfoException("xen package needs to be installed")
                # xend running?
                rc = subprocess.call(
                    "/usr/sbin/xend status", stderr=None, stdout=None, shell=True
                )
                if rc != 0:
                    raise InfoException("xend needs to be started")

            # for qemu
            if self.virt_type in ["qemu", "kvm"]:
                # qemu package installed?
                if not os.path.exists("/usr/bin/qemu-img"):
                    raise InfoException("qemu package needs to be installed")

            # for vmware
            if self.virt_type == "vmware":
                # FIXME: if any vmware specific checks are required (for deps) do them here.
                pass

            if self.virt_type == "virt-image":
                if not os.path.exists("/usr/bin/virt-image"):
                    raise InfoException(
                        "virt-image not present, downlevel virt-install package?"
                    )

            # for both virt types
            if os.path.exists("/etc/rc.d/init.d/libvirtd"):
                rc = subprocess.call(
                    "/sbin/service libvirtd status", stdout=None, shell=True
                )
                if rc != 0:
                    # libvirt running?
                    raise InfoException("libvirtd needs to be running")

            if self.virt_type in ["xenpv"]:
                # we need to fetch the kernel/initrd to do this
                download = "/var/lib/xen"
            elif self.virt_type in ["xenfv", "vmware"]:
                # we are downloading sufficient metadata to initiate PXE, no
                # D/L needed
                download = None
            else:  # qemu
                # fullvirt, can use set_location in virtinst library, no D/L
                # needed yet
                download = None

        # download required files
        if not self.is_display and download is not None:
            self.get_distro_files(profile_data, download)

        # perform specified action
        after_download(self, profile_data)

    def get_install_tree_from_autoinst(self, profile_data: Dict[str, Any]) -> None:
        """
        Scan the autoinst configuration for either a "url" or "nfs" command
           take the install_tree url from that

        """
        try:
            if profile_data["autoinst"][:4] == "http":
                if not self.system:
                    url_fmt = "http://%s/cblr/svc/op/autoinstall/profile/%s"
                else:
                    url_fmt = "http://%s/cblr/svc/op/autoinstall/system/%s"
                url = url_fmt % (profile_data["http_server"], profile_data["name"])
            else:
                url = profile_data["autoinst"]

            lines = cast(bytes, utils.urlread(url)).decode().splitlines()

            method_re = re.compile(r"(?P<urlcmd>\s*url\s.*)|(?P<nfscmd>\s*nfs\s.*)")

            url_parser = OptionParser()
            url_parser.add_option("--url", dest="url")
            url_parser.add_option("--proxy", dest="proxy")

            nfs_parser = OptionParser()
            nfs_parser.add_option("--dir", dest="dir")
            nfs_parser.add_option("--server", dest="server")

            for line in lines:
                match = method_re.match(line)
                if match:
                    cmd = match.group("urlcmd")
                    if cmd:
                        options, _args = url_parser.parse_args(shlex.split(cmd)[1:])
                        profile_data["install_tree"] = options.url
                        break
                    cmd = match.group("nfscmd")
                    if cmd:
                        options, _args = nfs_parser.parse_args(shlex.split(cmd)[1:])
                        profile_data["install_tree"] = "nfs://%s:%s" % (
                            options.server,
                            options.dir,
                        )
                        break

            if self.safe_load(profile_data, "install_tree"):
                print("install_tree:", profile_data["install_tree"])
            else:
                print("warning: autoinst found but no install_tree found")

        except:
            # unstable to download the autoinst, however this might not
            # be an error.  For instance, xen FV installations of non
            # autoinst OS's...
            pass

    def get_install_tree_from_profile_data(self, profile_data: Dict[str, Any]) -> None:
        """
        Get the tree path from autoinstall_meta. Generate the install_tree
           using the http_server and the tree.

        Breed-agnostic: Cobbler's ``cobbler import`` sets ``autoinstall_meta["tree"]`` for
        any breed, so this also covers AutoYaST and Agama profiles.

        For the "suse" breed, a missing install tree (neither ``autoinstall_meta["tree"]``
        nor a ``kernel_options`` ``install=`` override) raises :class:`InfoException` on
        ``--virt`` and only warns otherwise. Other breeds silently fall through.
        """

        try:
            raw_autoinstall_meta = profile_data["autoinstall_meta"]
            meta: Dict[str, Any]
            if isinstance(raw_autoinstall_meta, dict):
                meta = cast(Dict[str, Any], raw_autoinstall_meta)
            else:
                # Rendered data flattens autoinstall_meta into a "key=value ..." string,
                # already merged over distro -> profile -> system.
                meta = utils.input_string_or_dict(raw_autoinstall_meta)
            if "tree" not in meta:
                # Nothing set anywhere in the chain that got rendered (e.g. a
                # subprofile, whose rendered "distro" is ""): ask the distro itself.
                meta = self._lookup_distro(profile_data).get("autoinstall_meta") or {}
            tree = meta["tree"]
            tree_re = re.compile("(https?|ftp|nfs):")
            # Next check for installation tree on remote server
            if tree_re.match(tree):
                tree = tree.replace("@@http_server@@", profile_data["http_server"])
                profile_data["install_tree"] = tree
            else:
                # Now take the first parameter as the local path
                profile_data["install_tree"] = (
                    "http://" + profile_data["http_server"] + tree
                )

            if self.safe_load(profile_data, "install_tree"):
                print("install_tree:", profile_data["install_tree"])
            else:
                print("warning: autoinst found but no install_tree found")
        except (KeyError, TypeError):
            if profile_data["breed"] == "suse":
                options = self.safe_load(
                    profile_data, "kernel_options", default=""
                ).split(" ")
                for opt in options:
                    if opt.startswith("install="):
                        profile_data["install_tree"] = opt.replace("install=", "")
                        break
            else:
                pass

        if profile_data.get("breed") == "suse" and not self.safe_load(
            profile_data, "install_tree"
        ):
            message = (
                "No install tree found for this profile (breed=suse). For AutoYaST/Agama "
                "(openSUSE) profiles, this usually means the distro was never imported via "
                "a real 'cobbler import' (which sets autoinstall_meta['tree'] automatically "
                "for any breed), or kernel_options needs an explicit 'install=<url>' "
                "override."
            )
            # Only --virt needs the tree (virt-install's --location); --display,
            # --replace-self and --kexec take kernel/initrd straight from the distro.
            if self.is_virt:
                raise InfoException(message)
            print("warning: " + message)

    def list(self, what: str) -> bool:
        if what not in ["images", "profiles", "systems", "distros", "repos"]:
            raise InfoException("koan does not know how to list that")
        data = self.get_data(what)
        for x in data:
            if "name" in x:
                print(x["name"])
        return True

    def display(self) -> Any:
        def after_download(self: "Koan", profile_data: Dict[str, Any]) -> None:
            for x in DISPLAY_PARAMS:
                # Dotted names address nested Options objects, e.g. "virt.ram".
                value: Any = profile_data
                for key in x.split("."):
                    if not isinstance(value, dict) or key not in value:
                        break
                    value = cast(Dict[str, Any], value)[key]
                else:
                    if x == "kernel_options":
                        value = self.calc_kernel_args(profile_data)
                    print("%20s  : %s" % (x, value))

        return self.net_install(after_download)

    def virt(self) -> Any:
        """
        Handle virt provisioning.
        """

        def after_download(self: "Koan", profile_data: Dict[str, Any]) -> None:
            self.virt_net_install(profile_data)

        return self.net_install(after_download)

    def update_files(self) -> bool:
        """
        Contact the cobbler server and get any config-management
        files in cobbler that we are providing to nodes.  Basically
        this turns cobbler into a lighweight configuration management
        system for folks who are not needing a more complex CMS.

        Read more at:
        https://github.com/cobbler/cobbler/wiki/Built-in-configuration-management
        """

        # FIXME: make this a utils.py function
        profile_data: Dict[str, Any]
        if self.profile:
            profile_data = self.get_data("profile", self.profile)
        elif self.system:
            profile_data = self.get_data("system", self.system)
        elif self.image:
            profile_data = self.get_data("image", self.image)
        else:
            # shouldn't end up here, right?
            profile_data = {}

        # BOOKMARK
        template_files = profile_data["template_files"]
        template_files = utils.input_string_or_dict(template_files)
        template_keys = template_files.keys()

        print("- template map: %s" % template_files)

        print("- processing for files to download...")
        for src in template_keys:
            dest = template_files[src]
            save_as = dest
            dest = dest.replace("_", "__")
            dest = dest.replace("/", "_")
            if not save_as.startswith("/"):
                # this is a file in the template system that is not to be
                # downloaded
                continue
            print("- file: %s" % save_as)

            pattern = "http://%s/cblr/svc/op/template/%s/%s/path/%s"
            if "interfaces" in profile_data:
                url = pattern % (
                    profile_data["http_server"],
                    "system",
                    profile_data["name"],
                    dest,
                )
            else:
                url = pattern % (
                    profile_data["http_server"],
                    "profile",
                    profile_data["name"],
                    dest,
                )
            if not os.path.exists(os.path.dirname(save_as)):
                os.makedirs(os.path.dirname(save_as))
            cmd = ["/usr/bin/curl", url, "--output", save_as]
            utils.subprocess_call(cmd)

        return True

    def kexec_replace(self) -> Any:
        """
        Prepare to morph existing system by downloading new kernel and initrd
        and preparing kexec to execute them. Allow caller to do final 'kexec
        -e' invocation; this allows modules such as network drivers to be
        unloaded (for cases where an immediate kexec would leave the driver in
        an invalid state.
        """

        def after_download(self: "Koan", profile_data: Dict[str, Any]) -> None:
            k_args = self.calc_kernel_args(profile_data)
            autoinst = self.safe_load(profile_data, "autoinst")
            arch = self.safe_load(profile_data, "arch")

            make, version = utils.os_release()

            if (
                (make == "centos" and version < 7)
                or (make == "redhat" and version < 7)
                or (make == "fedora" and version < 10)
                or (make == "suse")
            ):

                # embed the initrd in the autoinst file because of libdhcp and/or pump
                # needing the help due to some DHCP timeout potential in some certain
                # network configs.

                if self.embed_autoinst:
                    self.build_initrd(
                        self.safe_load(profile_data, "initrd_local"),
                        autoinst,
                        profile_data,
                    )

            # Validate kernel argument length (limit depends on architecture --
            # see asm-*/setup.h).  For example:
            # asm-i386/setup.h:#define COMMAND_LINE_SIZE 256
            # asm-powerpc/setup.h:#define COMMAND_LINE_SIZE   512
            # asm-x86_64/setup.h:#define COMMAND_LINE_SIZE    256
            # arch/x86/include/asm/setup.h:#define COMMAND_LINE_SIZE 2048
            if arch.startswith("ppc"):
                if len(k_args) > 511:
                    raise InfoException(
                        "Kernel options are too long, 512 chars exceeded: %s" % k_args
                    )
            elif len(k_args) > 2048:
                raise InfoException(
                    "Kernel options are too long, 2048 chars exceeded: %s" % k_args
                )

            utils.subprocess_call(
                [
                    "kexec",
                    "--load",
                    "--initrd=%s" % (self.safe_load(profile_data, "initrd_local"),),
                    "--command-line=%s" % (k_args,),
                    self.safe_load(profile_data, "kernel_local"),
                ]
            )
            print("Kernel loaded; run 'kexec -e' to execute")

        return self.net_install(after_download)

    def get_boot_loader_info(self) -> Tuple[Optional[int], str]:
        cmd = ["/sbin/grubby", "--bootloader-probe"]
        probe_process = subprocess.Popen(cmd, stdout=subprocess.PIPE)
        which_loader = probe_process.communicate()[0].decode()
        return probe_process.returncode, which_loader

    def replace(self) -> Any:
        """
        Handle morphing an existing system through downloading new kernel, new initrd, and installing a autoinst in the
        initrd, then manipulating grub.
        """
        try:
            shutil.rmtree("/var/spool/koan")
        except OSError as xxx_todo_changeme:
            err, _msg = xxx_todo_changeme.args
            if err != errno.ENOENT:
                raise
        try:
            os.makedirs("/var/spool/koan")
        except OSError as xxx_todo_changeme1:
            err, _msg = xxx_todo_changeme1.args
            if err != errno.EEXIST:
                raise

        def after_download(self: "Koan", profile_data: Dict[str, Any]) -> None:
            use_grubby = False
            use_grub2 = False
            make, version = utils.os_release()
            if make in ["ubuntu", "debian"]:
                if not os.path.exists("/usr/sbin/update-grub"):
                    raise InfoException("grub2 is not installed")
                use_grub2 = True
            elif make == "suse":
                if not os.path.exists("/usr/sbin/grub2-install"):
                    raise InfoException("grub2 is not installed")
                use_grub2 = True
            else:
                if not os.path.exists("/sbin/grubby"):
                    raise InfoException("grubby is not installed")
                use_grubby = True

            k_args = self.calc_kernel_args(profile_data, replace_self=1)

            autoinst = self.safe_load(profile_data, "autoinst")

            if (
                (make == "centos" and version < 7)
                or (make == "redhat" and version < 7)
                or (make == "fedora" and version < 10)
                or (make == "suse")
            ):

                # embed the initrd in the autoinst file because of libdhcp and/or pump
                # needing the help due to some DHCP timeout potential in some certain
                # network configs.

                if self.embed_autoinst:
                    self.build_initrd(
                        self.safe_load(profile_data, "initrd_local"),
                        autoinst,
                        profile_data,
                    )

            arch_cmd = subprocess.Popen(
                "/bin/uname -m", stdout=subprocess.PIPE, shell=True
            )
            arch = arch_cmd.communicate()[0].decode()

            # Validate kernel argument length (limit depends on architecture --
            # see asm-*/setup.h).  For example:
            # asm-i386/setup.h:#define COMMAND_LINE_SIZE 256
            # asm-powerpc/setup.h:#define COMMAND_LINE_SIZE   512
            # asm-x86_64/setup.h:#define COMMAND_LINE_SIZE    256
            # arch/x86/include/asm/setup.h:#define COMMAND_LINE_SIZE 2048
            if arch.startswith("ppc"):
                if len(k_args) > 511:
                    raise InfoException(
                        "Kernel options are too long, 512 chars exceeded: %s" % k_args
                    )
            elif len(k_args) > 2048:
                raise InfoException(
                    "Kernel options are too long, 2048 chars exceeded: %s" % k_args
                )

            if use_grubby:
                cmd = [
                    "/sbin/grubby",
                    "--add-kernel",
                    self.safe_load(profile_data, "kernel_local"),
                    "--initrd",
                    self.safe_load(profile_data, "initrd_local"),
                    "--args",
                    "%s" % k_args,
                ]

                if not self.no_copy_default:
                    cmd.append("--copy-default")

                boot_probe_ret_code, probe_output = self.get_boot_loader_info()
                if boot_probe_ret_code == 0 and probe_output.find("lilo") >= 0:
                    cmd.append("--lilo")

                if self.add_reinstall_entry:
                    cmd.append("--title=Reinstall")
                else:
                    cmd.append("--make-default")
                    cmd.append("--title=kick%s" % int(time.time()))

                if self.live_cd:
                    cmd.append("--bad-image-okay")
                    cmd.append("--boot-filesystem=/")
                    cmd.append("--config-file=/tmp/boot/boot/grub/grub.conf")

                # Are we running on ppc?
                if arch.startswith("ppc"):
                    if "grub2" in probe_output:
                        cmd.append("--grub2")
                    else:
                        cmd.append("--yaboot")

                utils.subprocess_call(cmd)

                # Need to remove the root= argument to prevent booting the current OS
                cmd = [
                    "/sbin/grubby",
                    "--update-kernel",
                    self.safe_load(profile_data, "kernel_local"),
                    "--remove-args=root",
                ]

                utils.subprocess_call(cmd)

                # Any post-grubby processing required (e.g. ybin, zipl, lilo)?
                if arch.startswith("ppc") and "grub2" not in probe_output:
                    # FIXME - CHRP hardware uses a 'PPC PReP Boot' partition
                    # and doesn't require running ybin
                    print("- applying ybin changes")
                    cmd = ["/sbin/ybin"]
                    utils.subprocess_call(cmd)
                else:
                    # if grubby --bootloader-probe returns lilo,
                    #    apply lilo changes
                    if boot_probe_ret_code == 0 and probe_output.find("lilo") != -1:
                        print("- applying lilo changes")
                        cmd = ["/sbin/lilo"]
                        utils.subprocess_call(cmd)

            elif use_grub2:
                # Use grub2 for --replace-self
                kernel_local = utils.get_grub_real_path(
                    self.safe_load(profile_data, "kernel_local")
                )
                initrd_local = utils.get_grub_real_path(
                    self.safe_load(profile_data, "initrd_local")
                )

                # Set name for grub2 menuentry
                if self.add_reinstall_entry:
                    name = "Reinstall: %s" % profile_data["name"]
                else:
                    name = "%s" % profile_data["name"]

                # Set paths for Ubuntu/Debian
                # TODO: Add support for other distros when they ship grub2
                grub_file = "/etc/grub.d/42_koan"
                grub_default_file = "/etc/default/grub"
                cmd: List[str] = []
                default_cmd: List[str] = []
                if make in ["ubuntu", "debian", "suse"]:
                    if make in ["suse"]:
                        cmd = ["/sbin/update-bootloader", "--refresh"]
                    else:
                        cmd = ["update-grub"]
                    default_cmd = [
                        "sed",
                        "-i",
                        's/^GRUB_DEFAULT\\=.*$/GRUB_DEFAULT="%s"/g' % name,
                        grub_default_file,
                    ]

                # Create grub2 menuentry
                linux_cmd = "linux"
                initrd_cmd = "initrd"
                if utils.is_uefi_system():
                    linux_cmd = "linuxefi"
                    initrd_cmd = "initrdefi"
                grub_entry = """
cat <<EOF
menuentry "{name}" {{
    {linux_cmd} {kernel} {args}
    {initrd_cmd} {initrd}
}}
EOF
""".format(
                    name=name,
                    kernel=kernel_local,
                    args=k_args,
                    initrd=initrd_local,
                    linux_cmd=linux_cmd,
                    initrd_cmd=initrd_cmd,
                )

                # Save grub2 menuentry
                with open(grub_file, "w") as grub_config_file:
                    grub_config_file.write(grub_entry)
                os.chmod(grub_file, 0o755)

                # Set default grub entry for reboot
                if not self.add_reinstall_entry:
                    print("- setting grub2 default entry")
                    subprocess.call(default_cmd)

                # Run update-grub
                utils.subprocess_call(cmd)

            if not self.add_reinstall_entry:
                print("- reboot to apply changes")
            else:
                print("- reinstallation entry added")

        return self.net_install(after_download)

    def get_insert_script(self, initrd: str) -> str:
        """
        Create bash script for inserting autoinst into initrd.
        Code heavily borrowed from internal auto-ks scripts.
        """
        return r"""
        cd /var/spool/koan
        mkdir initrd
        gzip -dc %s > initrd.tmp || xz -dc %s > initrd.tmp
        if mount -o loop -t ext2 initrd.tmp initrd >&/dev/null ; then
            cp ks.cfg initrd/
            ln initrd/ks.cfg initrd/tmp/ks.cfg
            umount initrd
            gzip -c initrd.tmp > initrd_final
        else
            echo "mount failed; treating initrd as a cpio archive..."
            cd initrd
            cpio -id <../initrd.tmp
            cp /var/spool/koan/ks.cfg .
            ln ks.cfg tmp/ks.cfg
            find . | cpio -o -H newc | gzip -9 > ../initrd_final
            echo "...done"
        fi
        """ % (
            initrd,
            initrd,
        )

    def build_initrd(self, initrd: str, autoinst: str, data: Dict[str, Any]) -> None:
        """
        Crack open an initrd and install the autoinst file.
        """

        # save autoinst to file
        # urlread() returns bytes for HTTP(S) and str for NFS/file URLs.
        ksdata = utils.urlread(autoinst)
        if isinstance(ksdata, str):
            ksdata = ksdata.encode()
        with open("/var/spool/koan/ks.cfg", "wb") as ks_file:
            ks_file.write(ksdata)

        # handle insertion of autoinst based on type of initrd
        fd = open("/var/spool/koan/insert.sh", "w+")
        fd.write(self.get_insert_script(initrd))
        fd.close()
        utils.subprocess_call(["/bin/bash", "/var/spool/koan/insert.sh"])
        shutil.copyfile("/var/spool/koan/initrd_final", initrd)

    def connect_fail(self) -> NoReturn:
        raise InfoException(
            "Could not communicate with %s:%s" % (self.server, self.port)
        )

    def _resolve_uid(self, items: List[Dict[str, Any]], name: Optional[str]) -> str:
        """
        Resolve an item name to its uid: Cobbler >= 4.0's get_*_as_rendered() look items up
        by uid only and silently return {} for a name.
        """
        for item in items:
            if item.get("name") == name:
                return cast(str, item.get("uid", name))
        return cast(str, name)

    def _lookup_distro(self, profile_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        Fetch the resolved distro a rendered profile/system belongs to, or ``{}``.

        Cobbler >= 4.0 references the distro by uid. For a subprofile (or a system on one)
        ``distro`` and ``distro_name`` render as ``""``, so walk up the profile parents.
        """
        distro_uid = profile_data.get("distro")
        if not distro_uid:
            if profile_data.get("obj_type") == "system":
                profile_uid = profile_data.get("profile")
            else:
                profile_uid = profile_data.get("uid")
            for _ in range(10):
                if not profile_uid:
                    break
                profile = self.xmlrpc_server.get_profile(profile_uid, False, False)
                if not isinstance(profile, dict):
                    break
                if profile.get("distro"):
                    distro_uid = profile["distro"]
                    break
                profile_uid = profile.get("parent")
        if not distro_uid:
            return {}
        distro = self.xmlrpc_server.get_distro(distro_uid, False, True)
        if not isinstance(distro, dict):
            return {}
        return distro

    def _distro_name(self, profile_data: Dict[str, Any]) -> str:
        """
        The name Cobbler publishes the distro's kernel/initrd under (images/<name>/).
        """
        name = profile_data.get("distro_name") or self._lookup_distro(profile_data).get(
            "name"
        )
        if not name:
            raise InfoException(
                "Could not determine the distro for this profile/system; cannot build "
                "kernel/initrd download URLs"
            )
        return cast(str, name)

    def get_data(self, what: str, name: Optional[str] = None) -> Any:
        if what not in (
            "distros",
            "profiles",
            "systems",
            "network_interfaces",
            "repos",
            "images",
            "profile",
            "system",
            "image",
        ):
            raise InfoException("Unknown data type: %s" % what)
        server = self.xmlrpc_server
        try:
            if what == "distros":
                data: Any = server.get_distros()
            elif what == "profiles":
                data = server.get_profiles()
            elif what == "systems":
                data = server.get_systems()
            elif what == "network_interfaces":
                data = server.get_network_interfaces()
            elif what == "repos":
                data = server.get_repos()
            elif what == "images":
                data = server.get_images()
            elif what == "profile":
                profile_uid = self._resolve_uid(server.get_profiles(), name)
                data = cast(Dict[str, Any], server.get_profile_as_rendered(profile_uid))
            elif what == "system":
                system_uid = self._resolve_uid(server.get_systems(), name)
                data = cast(Dict[str, Any], server.get_system_as_rendered(system_uid))
            else:
                image_uid = self._resolve_uid(server.get_images(), name)
                data = cast(Dict[str, Any], server.get_image_as_rendered(image_uid))
        except Exception:
            traceback.print_exc()
            self.connect_fail()
        if data == {}:
            raise InfoException("No entry/entries found")
        if what in ("profile", "system", "image"):
            # Validate strictly only what the running operation actually consumes.
            _validate_virt_options(data, strict=bool(self.is_virt))
            _validate_dns_options(data, strict=self.static_interface is not None)
        return data

    def get_ips(self, strdata: str) -> List[str]:
        """
        Return a list of IP address strings found in argument.
        warning: not IPv6 friendly
        """
        return re.findall(r"\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3}", strdata)

    def get_macs(self, strdata: str) -> List[str]:
        """
        Return a list of MAC address strings found in argument.
        """
        return re.findall(
            r"[A-F0-9]{2}:[A-F0-9]{2}:[A-F0-9]{2}:[A-F0-9]{2}:[A-F:0-9]{2}:[A-F:0-9]{2}",
            strdata.upper(),
        )

    def is_ip(self, strdata: str) -> bool:
        """
        Is strdata an IP?
        warning: not IPv6 friendly
        """
        return bool(self.get_ips(strdata))

    def is_mac(self, strdata: str) -> bool:
        """
        Return whether the argument is a mac address.
        """
        return bool(self.get_macs(strdata))

    def get_distro_files(
        self, profile_data: Dict[str, Any], download_root: str
    ) -> None:
        """
        Using distro data (fetched from bootconf tree), determine
        what kernel and initrd to download, and save them locally.
        """
        os.chdir(download_root)
        kernel = self.safe_load(profile_data, "kernel")
        initrd = self.safe_load(profile_data, "initrd")
        kernel_short = os.path.basename(kernel)
        initrd_short = os.path.basename(initrd)
        kernel_save = "%s/%s_koan" % (download_root, kernel_short)
        initrd_save = "%s/%s_koan" % (download_root, initrd_short)

        if self.server and (kernel[0] == "/" or initrd[0] == "/"):
            distro = self._distro_name(profile_data)
            if kernel[0] == "/":
                kernel = "http://%s/cobbler/images/%s/%s" % (
                    profile_data["http_server"],
                    distro,
                    kernel_short,
                )
            if initrd[0] == "/":
                initrd = "http://%s/cobbler/images/%s/%s" % (
                    profile_data["http_server"],
                    distro,
                    initrd_short,
                )

        try:
            print("downloading initrd %s to %s" % (initrd_short, initrd_save))
            print("url=%s" % initrd)
            utils.urlgrab(initrd, initrd_save)

            print("downloading kernel %s to %s" % (kernel_short, kernel_save))
            print("url=%s" % kernel)
            utils.urlgrab(kernel, kernel_save)
        except:
            traceback.print_exc()
            raise InfoException("error downloading files")
        profile_data["kernel_local"] = kernel_save
        profile_data["initrd_local"] = initrd_save

    def calc_kernel_args(self, pd: Dict[str, Any], replace_self: int = 0) -> Any:
        autoinst = self.safe_load(pd, "autoinst")
        options = self.safe_load(pd, "kernel_options", default="")
        breed = self.safe_load(pd, "breed")
        os_version = self.safe_load(pd, "os_version")

        kextra = ""
        if autoinst is not None and autoinst != "":
            if breed is not None and breed == "suse":
                # Agama (openSUSE Leap 16 / SLES 16) shares breed="suse" with AutoYaST but
                # reads inst.auto= instead of autoyast=; its template is tagged "agama".
                autoinstall_template = self.safe_load(
                    pd, "autoinstall"
                ) or self.safe_load(pd, "kickstart")
                is_agama = isinstance(autoinstall_template, dict) and "agama" in cast(
                    Dict[str, Any], autoinstall_template
                ).get("tags", [])
                if is_agama:
                    kextra = "inst.auto=" + autoinst
                    install_tree = self.safe_load(pd, "install_tree")
                    if install_tree:
                        kextra += (
                            " root=live:"
                            + install_tree.rstrip("/")
                            + "/LiveOS/squashfs.img"
                        )
                else:
                    kextra = "autoyast=" + autoinst
            elif breed is not None and breed == "debian" or breed == "ubuntu":
                kextra = "auto-install/enable=true priority=critical url=" + autoinst
            else:
                if (os_version[0:4] == "rhel" and int(os_version[4:]) <= 6) or (
                    os_version[0:6] == "fedora" and int(os_version[6:]) <= 16
                ):
                    kextra = "ks=" + autoinst
                else:
                    kextra = "inst.ks=" + autoinst

        if options != "":
            kextra = kextra + " " + options
        # parser issues?  lang needs a trailing = and somehow doesn't have it.

        # convert the from-cobbler options back to a hash
        # so that we can override it in a way that works as intended

        hashv = utils.input_string_or_dict(kextra)

        if self.static_interface is not None and (
            breed == "redhat"
            or breed == "suse"
            or breed == "debian"
            or breed == "ubuntu"
        ):
            interface_name = self.static_interface
            interfaces = self.safe_load(pd, "interfaces")
            if interface_name.startswith("eth"):
                alt_interface_name = interface_name.replace("eth", "intf")
                interface_data = self.safe_load(
                    interfaces, interface_name, alt_interface_name
                )
            else:
                interface_data = self.safe_load(interfaces, interface_name)
            if not isinstance(interface_data, dict):
                raise InfoException(
                    "Interface %s not found on this Cobbler system" % interface_name
                )

            # Cobbler >= 4.0 nests a rendered interface's addresses under its "ipv4"
            # and "dns" options; the system-level gateway is only a fallback.
            ip = utils.nested_get(interface_data, "ipv4", "address")
            netmask = utils.nested_get(interface_data, "ipv4", "netmask")
            gateway = utils.nested_get(
                interface_data, "ipv4", "default_gateway"
            ) or utils.nested_get(pd, "gateway")
            dns = utils.nested_get(pd, "dns", "name_servers")
            hostname = utils.nested_get(interface_data, "dns", "name")

            if breed == "debian" or breed == "ubuntu":
                hostname = self.safe_load(pd, "hostname")
                name = self.safe_load(pd, "name")

                if hostname != "" or name != "":
                    my_domain = ""
                    if hostname != "":
                        # if this is a FQDN, grab the first bit
                        my_hostname = hostname.split(".")[0]
                        _domain = hostname.split(".")[1:]
                        if _domain:
                            my_domain = ".".join(_domain)
                    else:
                        my_hostname = name.split(".")[0]
                        _domain = name.split(".")[1:]
                        if _domain:
                            my_domain = ".".join(_domain)
                    hashv["hostname"] = my_hostname
                    hashv["domain"] = my_domain

            if breed == "suse":
                hashv["netdevice"] = self.static_interface
            else:
                if (os_version[0:4] == "rhel" and int(os_version[4:]) <= 6) or (
                    os_version[0:6] == "fedora" and int(os_version[6:]) <= 16
                ):
                    hashv["ksdevice"] = self.static_interface
                else:
                    hashv["inst.ksdevice"] = self.static_interface
            newdracut = False
            if breed == "redhat" and (
                (os_version[0:4] == "rhel" and int(os_version[4:]) >= 7)
                or (os_version[0:6] == "fedora" and int(os_version[6:]) >= 17)
            ):
                newdracut = True
            if ip is not None:
                if breed == "suse":
                    hashv["hostip"] = ip
                elif breed == "debian" or breed == "ubuntu":
                    hashv["netcfg/get_ipaddress"] = ip
                elif newdracut:

                    def get_cidr(netmask: str) -> str:
                        binary_str = ""
                        for octet in netmask.split("."):
                            binary_str += bin(int(octet))[2:].zfill(8)
                        return str(len(binary_str.rstrip("0")))

                    if netmask is None:
                        raise InfoException(
                            "Interface %s has an IPv4 address but no netmask"
                            % interface_name
                        )
                    # dracut's ip= takes empty fields for an unset gateway/hostname.
                    hashv["ip"] = "%s::%s:%s:%s:%s:none" % (
                        ip,
                        gateway or "",
                        get_cidr(netmask),
                        hostname or "",
                        interface_name,
                    )
                else:
                    hashv["ip"] = ip
            if netmask is not None:
                if breed == "debian" or breed == "ubuntu":
                    hashv["netcfg/get_netmask"] = netmask
                elif newdracut:
                    pass
                else:
                    hashv["netmask"] = netmask
            if gateway is not None:
                if breed == "debian" or breed == "ubuntu":
                    hashv["netcfg/get_gateway"] = gateway
                elif newdracut:
                    pass
                else:
                    hashv["gateway"] = gateway
            if dns:
                if newdracut:
                    if os_version[0:4] == "rhel" and int(os_version[4]) == 7:
                        hashv["nameserver"] = dns[0]
                    elif "ip" in hashv:
                        hashv["ip"] += ":" + ":".join(dns[0:2])
                    else:
                        hashv["nameserver"] = dns[0]
                elif breed == "suse":
                    hashv["nameserver"] = dns[0]
                elif breed == "debian" or breed == "ubuntu":
                    hashv["netcfg/get_nameservers"] = " ".join(dns)
                else:
                    hashv["dns"] = ",".join(dns)

        if replace_self and self.embed_autoinst:
            if (os_version[0:4] == "rhel" and int(os_version[4:]) <= 6) or (
                os_version[0:6] == "fedora" and int(os_version[6:]) <= 16
            ):
                hashv["ks"] = "file:ks.cfg"
            else:
                hashv["inst.ks"] = "file:ks.cfg"

        if self.kopts_override is not None:
            hash2 = utils.input_string_or_dict(self.kopts_override)
            hashv.update(hash2)
        options = utils.dict_to_string(hashv)
        options = options.replace("lang ", "lang= ")
        # if using ksdevice=bootif that only works for PXE so replace
        # it with something that will work
        options = options.replace("ksdevice=bootif", "ksdevice=link")
        return options

    def virt_net_install(self, profile_data: Dict[str, Any]) -> Any:
        """
        Invoke virt guest-install (or tweaked copy thereof)
        """
        pd = profile_data
        self.load_virt_modules()

        arch = self.safe_load(pd, "arch", "x86")
        kextra = self.calc_kernel_args(pd)
        uuid, create_func, fullvirt, can_poll = self.virt_choose(pd)

        virtname = self.calc_virt_name(pd)

        ram = self.calc_virt_ram(pd)

        vcpus = self.calc_virt_cpus(pd)
        # Disk paths/sizes/drivers are only computed for installs that actually build
        # disks: calc_virt_path() has side effects (creating the default image dir,
        # lvcreate for an LVM volume group, aborting on an existing file).
        disks: Optional[List[List[Any]]]
        if self.virt_type == "openvz":
            disks = None
        elif self.image is not None and pd.get("image_type") == "virt-clone":
            # A virt-clone image boots from the existing image file (the first --disk in
            # build_commandline's "import" mode). Cobbler's virt_file_size always has a
            # value, so the default path would attach a second, unwanted disk.
            disks = []
        else:
            disks = self.merge_disk_data(
                self.calc_virt_path(pd, virtname),
                self.calc_virt_filesize(pd),
                self.calc_virt_drivers(pd),
            )
        virt_auto_boot = self.calc_virt_autoboot(pd, self.virt_auto_boot)
        virt_pxe_boot = self.calc_virt_pxeboot(pd, self.virt_pxe_boot)

        results = create_func(
            name=virtname,
            ram=ram,
            disks=disks,
            uuid=uuid,
            extra=kextra,
            vcpus=vcpus,
            profile_data=profile_data,
            arch=arch,
            gfx_type=self.gfx_type,
            fullvirt=fullvirt,
            bridge=self.virt_bridge,
            virt_type=self.virt_type,
            virt_auto_boot=virt_auto_boot,
            virt_pxe_boot=virt_pxe_boot,
            qemu_driver_type=self.qemu_disk_type,
            qemu_net_type=self.qemu_net_type,
            qemu_machine_type=self.qemu_machine_type,
            wait=self.virtinstall_wait,
            noreboot=self.virtinstall_noreboot,
            osimport=self.virtinstall_osimport,
            uefi=bool(utils.nested_get(pd, "virt", "uefi")),
        )

        # print results

        if can_poll is not None and self.should_poll:
            import libvirt  # pyright: ignore[reportMissingTypeStubs]

            print("- polling for virt completion")
            conn: Any = None
            if can_poll == "xen":
                conn = libvirt.open(None)  # pyright: ignore[reportArgumentType]
            elif can_poll == "qemu":
                conn = libvirt.open("qemu:///system")
            else:
                raise InfoException("Don't know how to poll this virt-type")
            ct = 0
            while True:
                time.sleep(3)
                state = utils.get_vm_state(conn, virtname)
                if state == "running":
                    print(
                        "- install is still running, sleeping for 1 minute " "(%s)" % ct
                    )
                    ct = ct + 1
                    time.sleep(60)
                elif state == "crashed":
                    print("- the install seems to have crashed.")
                    return "failed"
                elif state == "shutdown":
                    print("- shutdown VM detected, is the install done? " "Restarting!")
                    utils.find_vm(conn, virtname).create()
                    return results
                else:
                    raise InfoException("internal error, bad virt state")

        if virt_auto_boot:
            if self.virt_type in ["xenpv", "xenfv"]:
                if not utils.create_xendomains_symlink(virtname):
                    print(
                        "- warning: failed to setup autoboot for %s, "
                        "it will have to be configured manually" % virtname
                    )
            elif self.virt_type in ["qemu", "kvm"]:
                utils.libvirt_enable_autostart(virtname)
            elif self.virt_type in ["openvz"]:
                pass
            else:
                print("- warning: don't know how to autoboot this virt type yet")
            # else...
        return results

    def load_virt_modules(self) -> None:
        try:
            importlib.import_module("koan.virt.xen")
            importlib.import_module("koan.virt.qemu")
            importlib.import_module("koan.virt.image")
        except Exception:
            traceback.print_exc()
            raise InfoException("no virtualization support available,\
                install python-virtinst or virt-install?")

    def virt_choose(
        self, pd: Dict[str, Any]
    ) -> Tuple[Any, Callable[..., Any], bool, Optional[str]]:
        fullvirt = False
        can_poll: Optional[str] = None
        if (self.image is not None) and (pd["image_type"] == "virt-clone"):
            fullvirt = True
            uuid = None
            from koan.virt import image

            creator = image.start_install
        elif self.virt_type in ["xenpv", "xenfv"]:
            uuid = self.get_uuid(self.calc_virt_uuid(pd))
            from koan.virt import xen

            creator = xen.start_install
            if self.virt_type == "xenfv":
                fullvirt = True
            can_poll = "xen"
        elif self.virt_type in ["qemu", "kvm"]:
            fullvirt = True
            uuid = None
            from koan.virt import qemu

            creator = qemu.start_install
            can_poll = "qemu"
        elif self.virt_type == "vmware":
            from koan.virt import vmw

            uuid = None
            creator = vmw.start_install
        elif self.virt_type == "openvz":
            from koan.virt import openvz

            uuid = None
            creator = openvz.start_install
        else:
            raise InfoException("Unspecified virt type: %s" % self.virt_type)
        return (uuid, creator, fullvirt, can_poll)

    def merge_disk_data(
        self, paths: List[str], sizes: List[float], drivers: List[str]
    ) -> List[List[Any]]:
        counter = 0
        disks: List[List[Any]] = []
        for _p in paths:
            path = paths[counter]
            if counter >= len(sizes):
                size = sizes[-1]
            else:
                size = sizes[counter]
            if counter >= len(drivers):
                driver = drivers[-1]
            else:
                driver = drivers[counter]
            disks.append([path, size, driver])
            counter = counter + 1
        if len(disks) == 0:
            print("paths:   ", paths)
            print("sizes:   ", sizes)
            print("drivers: ", drivers)
            raise InfoException("Disk configuration not resolvable!")
        return disks

    def calc_virt_name(self, profile_data: Dict[str, Any]) -> str:
        if self.virt_name is not None:
            # explicit override
            name = self.virt_name
        elif "interfaces" in profile_data:
            # this is a system object, just use the name
            name = profile_data["name"]
        else:
            # just use the time, we used to use the MAC
            # but that's not really reliable when there are more
            # than one.
            name = time.ctime(time.time())
        # keep libvirt happy with the names
        return name.replace(":", "_").replace(" ", "_")

    def calc_virt_autoboot(
        self, data: Dict[str, Any], override_autoboot: Optional[bool] = False
    ) -> bool:
        if override_autoboot:
            return True

        autoboot = utils.nested_get(data, "virt", "auto_boot") or 0
        autoboot = str(autoboot).lower()

        if autoboot in ["1", "true", "y", "yes"]:
            return True

        return False

    def calc_virt_pxeboot(
        self, data: Dict[str, Any], override_pxeboot: Optional[bool] = False
    ) -> bool:
        if override_pxeboot:
            return True

        pxeboot = utils.nested_get(data, "virt", "pxe_boot") or 0
        pxeboot = str(pxeboot).lower()

        if pxeboot in ["1", "true", "y", "yes"]:
            return True

        return False

    def calc_virt_filesize(
        self, data: Dict[str, Any], default_filesize: int = 0
    ) -> List[float]:

        # MAJOR FIXME: are there overrides?
        size = utils.nested_get(data, "virt", "file_size")
        if size is None:
            size = 0

        tokens = str(size).split(",")
        accum: List[float] = []
        for t in tokens:
            accum.append(self.calc_virt_filesize2(data, size=t))
        return accum

    def calc_virt_filesize2(
        self, data: Dict[str, Any], default_filesize: int = 1, size: Any = 0
    ) -> float:
        """
        Assign a virt filesize if none is given in the profile.
        """

        # Cobbler renders file_size as a float (GB), e.g. "12.0". Keep fractional sizes,
        # but return whole numbers as int so command lines show "12", not "12.0".
        try:
            value = float(size)
        except (TypeError, ValueError):
            value = math.nan
        if not math.isfinite(value):
            print("invalid file size specified, using defaults")
            return default_filesize
        if value.is_integer():
            return int(value)
        return value

    def calc_virt_drivers(self, data: Dict[str, Any]) -> List[str]:
        driver = utils.nested_get(data, "virt", "disk_driver") or "raw"

        tokens = driver.split(",")
        accum: List[str] = []
        for t in tokens:
            # FIXME: this list should be pulled out of
            #        the virtinst VirtualDisk class, but
            #        not all versions of virtinst have a
            #        nice list to use
            if t in ("raw", "qcow", "qcow2", "aio", "vmdk", "qed"):
                accum.append(t)
            else:
                print("invalid disk driver specified, defaulting to 'raw'")
                accum.append("raw")
        return accum

    def calc_virt_ram(self, data: Dict[str, Any], default_ram: int = 64) -> int:
        """
        Assign a virt ram size if none is given in the profile.
        """
        size = utils.nested_get(data, "virt", "ram")
        if size is None:
            size = 0
        err = False
        try:
            int(size)
        except Exception:
            err = True
        if size is None or size == "" or int(size) < default_ram:
            err = True
        if err:
            print("invalid RAM size specified, using defaults.")
            return default_ram
        return int(size)  # pyright: ignore[reportArgumentType]

    def calc_virt_cpus(self, data: Dict[str, Any], default_cpus: int = 1) -> int:
        """
        Assign virtual CPUs if none is given in the profile.
        """
        size = utils.nested_get(data, "virt", "cpus")
        if size is None:
            size = default_cpus
        try:
            isize = int(size)
        except Exception:
            traceback.print_exc()
            return default_cpus
        return isize

    def calc_virt_mac(self, data: Dict[str, Any]) -> Optional[str]:
        if not self.is_virt:
            return None  # irrelevant
        if self.is_mac(cast(str, self.system)):
            return cast(str, self.system).upper()
        return utils.random_mac()

    def calc_virt_uuid(self, data: Dict[str, Any]) -> Optional[str]:
        # TODO: eventually we may want to allow some koan CLI
        # option (or cobbler system option) for passing in the UUID.
        # Until then, it's random.
        return None
        """
        Assign a UUID if none/invalid is given in the profile.
        """
        my_id = self.safe_load(data, "virt_uuid", "xen_uuid", 0)
        uuid_re = re.compile(
            "[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
        )
        err = False
        try:
            str(my_id)
        except:
            err = True
        if my_id is None or my_id == "" or not uuid_re.match(id):
            err = True
        if err and my_id is not None:
            print("invalid UUID specified.  randomizing...")
            return None
        return my_id

    def calc_virt_path(self, pd: Dict[str, Any], name: str) -> List[str]:

        # input is either a single item or a string list
        # it's not in the arguments to this function .. it's from one of many
        # potential sources

        location = self.virt_path

        if location is None:
            # no explicit CLI override, what did the cobbler server say?
            location = utils.nested_get(pd, "virt", "path")

        if location is None or location == "":
            # not set in cobbler either? then assume reasonable defaults
            if self.virt_type in ["xenpv", "xenfv"]:
                prefix = "/var/lib/xen/images/"
            elif self.virt_type in ["qemu", "kvm"]:
                prefix = "/var/lib/libvirt/images/"
            else:
                prefix = "/var/lib/vmware/images/"
            if not os.path.exists(prefix):
                print("- creating: %s" % prefix)
                os.makedirs(prefix)
            return ["%s/%s-disk0" % (prefix, name)]

        # ok, so now we have a user that either through cobbler or some other
        # source *did* specify a location.   It might be a list.

        virt_sizes = self.calc_virt_filesize(pd)

        path_splitted = location.split(",")
        paths: List[str] = []
        count = -1
        for x in path_splitted:
            count = count + 1
            path = self.calc_virt_path2(
                pd, name, offset=count, location=x, sizes=virt_sizes
            )
            paths.append(cast(str, path))
        return paths

    def calc_virt_path2(
        self,
        pd: Dict[str, Any],
        name: str,
        offset: int = 0,
        location: Optional[str] = None,
        sizes: List[float] = [],
    ) -> Union[str, float]:

        # Parse the command line to determine if this is a
        # path, a partition, or a volume group parameter
        #   file Ex:         /foo
        #   partition Ex:    /dev/foo
        #   volume-group Ex: vg-name(:lv-name)
        #
        # chosing the disk image name (if applicable) is somewhat
        # complicated ...

        # use default location for the virt type
        location = cast(str, location)

        if not location.startswith("/dev/") and location.startswith("/"):
            # filesystem path
            if os.path.isdir(location):
                return "%s/%s-disk%s" % (location, name, offset)
            elif not os.path.exists(location) and os.path.isdir(
                os.path.dirname(location)
            ):
                return location
            else:
                if self.force_path:
                    return location
                else:
                    raise InfoException(
                        "The location %s is an existing file. Consider '--force-path' to overwrite it."
                        % location
                    )
        elif location.startswith("/dev/"):
            # partition
            if os.path.exists(location):
                return location
            else:
                raise InfoException("virt path is not a valid block device")
        else:
            # it's a volume group, verify that it exists
            if location.find(":") == -1:
                vgname = location
                lvname = "%s-disk%s" % (name, offset)
            else:
                vgname, lvname = location.split(":")[:2]

            args = "vgs -o vg_name"
            print("%s" % args)
            vgnames = (
                subprocess.Popen(args, shell=True, stdout=subprocess.PIPE)
                .communicate()[0]
                .decode()
            )
            print(vgnames)

            if vgnames.find(vgname) == -1:
                raise InfoException("The volume group [%s] does not exist." % vgname)

            # check free space
            args = "LANG=C vgs --noheadings -o vg_free --units g %s" % vgname
            print(args)
            cmd = subprocess.Popen(args, stdout=subprocess.PIPE, shell=True)
            freespace_str = cmd.communicate()[0].decode()
            freespace_str = freespace_str.split("\n")[0].strip()
            freespace_str = (
                freespace_str.lower().replace("g", "").replace(",", ".")
            )  # remove gigabytes
            print("(%s)" % freespace_str)
            freespace = int(float(freespace_str))

            virt_size_list = self.calc_virt_filesize(pd)

            if len(virt_size_list) > offset:
                virt_size = sizes[offset]
            else:
                return sizes[-1]

            if freespace >= int(virt_size):

                # look for LVM partition named foo, create if doesn't exist
                args = "lvs --noheadings -o lv_name %s" % vgname
                print("%s" % args)
                lvs_str = (
                    subprocess.Popen(args, stdout=subprocess.PIPE, shell=True)
                    .communicate()[0]
                    .decode()
                )
                print(lvs_str)

                # have to create it?
                found_lvs = False
                for lvs in lvs_str.split("\n"):
                    if lvs.strip() == lvname:
                        found_lvs = True
                        break

                if not found_lvs:
                    args = "lvcreate -L %sG -n %s %s" % (virt_size, lvname, vgname)
                    print("%s" % args)
                    lv_create = subprocess.call(args, shell=True)
                    if lv_create != 0:
                        raise InfoException("LVM creation failed")

                # partition location
                partition_location = "/dev/mapper/%s-%s" % (
                    vgname.replace("-", "--"),
                    lvname.replace("-", "--"),
                )

                # check whether we have SELinux enabled system
                args = "/usr/sbin/selinuxenabled"
                if os.path.exists(args) and subprocess.call(args) == 0:
                    # required context type
                    context_type = "virt_image_t"

                    # change security context type to required one
                    args = "/usr/bin/chcon -t %s %s" % (
                        context_type,
                        partition_location,
                    )
                    print("%s" % args)
                    change_context = subprocess.call(args, close_fds=True, shell=True)

                    # modify SELinux policy in order to preserve security context
                    # between reboots
                    args = "/usr/sbin/semanage fcontext -a -t %s %s" % (
                        context_type,
                        partition_location,
                    )
                    print("%s" % args)
                    change_context |= subprocess.call(args, close_fds=True, shell=True)

                    if change_context != 0:
                        raise InfoException(
                            "SELinux security context setting to LVM partition failed"
                        )

                # return partition location
                return partition_location

            else:
                raise InfoException("volume group needs %s GB free space." % virt_size)

    def randomUUID(self) -> List[int]:
        """
        Generate a random UUID.  Copied from xend/uuid.py
        """
        rc: List[int] = []
        for _x in range(0, 16):
            rc.append(random.randint(0, 255))
        return rc

    def uuidToString(self, u: List[int]) -> str:
        """
        return uuid as a string
        """
        return "-".join(
            ["%02x" * 4, "%02x" * 2, "%02x" * 2, "%02x" * 2, "%02x" * 6]
        ) % tuple(u)

    def get_uuid(self, uuid: Optional[str]) -> str:
        """
        return the passed-in uuid, or a random one if it's not set.
        """
        if uuid:
            return uuid
        return self.uuidToString(self.randomUUID())
