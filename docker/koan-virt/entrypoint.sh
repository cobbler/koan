#!/bin/bash
# Starts an isolated libvirtd inside the container, then idles so `docker exec` can drive
# koan. Without /dev/kvm, libvirtd is skipped and the container is client-only (XML-RPC
# against a remote Cobbler, no virt-install).
set -e

if [ ! -e /dev/kvm ]; then
    echo "/dev/kvm not present - skipping libvirtd startup (client-only mode)"
    exec tail -f /dev/null
fi

mkdir -p /var/run/libvirt

# No cgroup delegation inside the container for libvirt's machine.slice, so disable
# cgroup resource management for QEMU domains instead of fighting cgroup v2.
echo 'cgroup_controllers = [ ]' >> /etc/libvirt/qemu.conf

virtlogd -d
libvirtd -d

for i in $(seq 1 30); do
    if virsh -c qemu:///system list >/dev/null 2>&1; then
        echo "libvirtd is up"
        break
    fi
    sleep 1
done

if ! virsh -c qemu:///system net-info default >/dev/null 2>&1; then
    virsh -c qemu:///system net-define /usr/share/libvirt/networks/default.xml || true
fi
virsh -c qemu:///system net-start default 2>/dev/null || true
virsh -c qemu:///system net-autostart default 2>/dev/null || true

exec tail -f /dev/null
