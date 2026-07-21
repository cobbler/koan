"""
Virtualization installation functions.
"""

# SPDX-License-Identifier: GPL-2.0-or-later
# SPDX-FileCopyrightText: Copyright 2007-2008 Red Hat, Inc and Others.
# SPDX-FileCopyrightText: Michael DeHaan <michael.dehaan AT gmail>

import math
import os

from koan.cexceptions import InfoException, VirtCreateException

IMAGE_DIR = "/var/lib/vmware/images"
VMX_DIR = "/var/lib/vmware/vmx"

# FIXME: what to put for guestOS
# FIXME: are other settings ok?
TEMPLATE = """
#!/usr/bin/vmware
config.version = "8"
virtualHW.version = "4"
numvcpus = "2"
scsi0.present = "TRUE"
scsi0.virtualDev = "lsilogic"
scsi0:0.present = "TRUE"
scsi0:0.writeThrough = "TRUE"
ide1:0.present = "TRUE"
ide1:0.deviceType = "cdrom-image"
Ethernet0.present = "TRUE"
Ethernet0.AddressType = "static"
Ethernet0.Address = "%(MAC_ADDRESS)s"
Ethernet0.virtualDev = "e1000"
guestOS = "linux"
priority.grabbed = "normal"
priority.ungrabbed = "normal"
powerType.powerOff = "hard"
powerType.powerOn = "hard"
powerType.suspend = "hard"
powerType.reset = "hard"
floppy0.present = "FALSE"
scsi0:0.filename = "%(VMDK_IMAGE)s"
displayName = "%(IMAGE_NAME)s"
memsize = "%(MEMORY)s"
"""
# ide1:0.filename = "%(PATH_TO_ISO)s"


def make_disk(disksize, image):
    size = float(disksize)
    if size.is_integer():
        size_arg = "%dGb" % size
    else:
        # vmware-vdiskmanager only takes whole numbers; express fractional GB in MB.
        size_arg = "%dMb" % math.ceil(size * 1024)
    cmd = "vmware-vdiskmanager -c -a lsilogic -s %s -t 0 %s" % (size_arg, image)
    print("- %s" % cmd)
    rc = os.system(cmd)
    if rc != 0:
        raise VirtCreateException("command failed")


def make_vmx(path, vmdk_image, image_name, mac_address, memory):
    template_params = {
        "VMDK_IMAGE": vmdk_image,
        "IMAGE_NAME": image_name,
        "MAC_ADDRESS": mac_address.lower(),
        "MEMORY": memory,
    }
    templated = TEMPLATE % template_params
    fd = open(path, "w+")
    fd.write(templated)
    fd.close()


def register_vmx(vmx_file):
    cmd = "vmware-cmd -s register %s" % vmx_file
    print("- %s" % cmd)
    rc = os.system(cmd)
    if rc != 0:
        raise VirtCreateException("vmware registration failed")


def start_vm(vmx_file):
    os.chmod(vmx_file, 0o755)
    cmd = "vmware-cmd %s start" % vmx_file
    print("- %s" % cmd)
    rc = os.system(cmd)
    if rc != 0:
        raise VirtCreateException("vm start failed")


def start_install(
    name=None,
    ram=None,
    disks=None,
    mac=None,
    uuid=None,
    extra=None,
    vcpus=None,
    profile_data=None,
    arch=None,
    gfx_type=None,
    fullvirt=True,
    bridge=None,
    virt_type=None,
    virt_auto_boot=False,
    qemu_driver_type=None,
    qemu_net_type=None,
):

    if "file" in profile_data:
        raise InfoException("vmware does not work with --image yet")

    mac = None
    if "interfaces" not in profile_data:
        print("- vmware installation requires a system, not a profile")
        return 1
    for iname in profile_data["interfaces"]:
        intf = profile_data["interfaces"][iname]
        mac = intf["mac_address"]
    if mac is None:
        print("- no MAC information available in this record, cannot install")
        return 1

    print("DEBUG: name=%s" % name)
    print("DEBUG: ram=%s" % ram)
    print("DEBUG: mac=%s" % mac)
    print("DEBUG: disks=%s" % disks)
    # starts vmware using PXE.  disk/mem info come from Cobbler
    # rest of the data comes from PXE which is also intended
    # to be managed by Cobbler.

    if not os.path.exists(IMAGE_DIR):
        os.makedirs(IMAGE_DIR)
    if not os.path.exists(VMX_DIR):
        os.makedirs(VMX_DIR)

    if len(disks) != 1:
        raise VirtCreateException("vmware support is limited to 1 virtual disk")

    disksize = disks[0][1]

    image = "%s/%s" % (IMAGE_DIR, name)
    print("- saving virt disk image as %s" % image)
    make_disk(disksize, image)
    vmx = "%s/%s" % (VMX_DIR, name)
    print("- saving vmx file as %s" % vmx)
    make_vmx(vmx, image, name, mac, ram)
    register_vmx(vmx)
    start_vm(vmx)
