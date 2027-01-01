"""Print the disk for the data volume, or stop and say why. This only reads.

    find-data-disk.py SIZE

1. A file system with the label `data`, from an earlier run, is the data volume.
2. Otherwise it is the one empty disk. With SIZE 0 the disk must be an EBS volume. With any
   other SIZE it must have exactly that many bytes.

A disk is empty if nothing uses it, blkid finds nothing on it, and the parts read here are all
zeros. That is the first and last 64 MiB and 1 MiB at 128 places between them.
"""

import json
import os
import subprocess
import sys


MIB = 1024 * 1024
EBS = "Amazon Elastic Block Store"


def signature(device):
    """What blkid finds on a device: {} if it finds nothing."""
    found = subprocess.run(["blkid", "-p", "-o", "export", device], capture_output=True, text=True)
    if found.returncode == 2:
        return {}
    values = dict(line.split("=", 1) for line in found.stdout.splitlines() if "=" in line)
    return values or {"TYPE": "something that blkid cannot name"}


def in_use(device):
    """The kernel refuses O_EXCL for a disk that is mounted, or is part of LVM, RAID or swap."""
    try:
        os.close(os.open(device, os.O_RDONLY | os.O_EXCL))
    except OSError:
        return True
    return False


def only_zeros(device):
    with open(device, "rb", buffering=0) as disk:
        size = disk.seek(0, os.SEEK_END)
        places = list(range(0, min(size, 64 * MIB), MIB))
        places += range(max(0, size - 64 * MIB), size, MIB)
        places += [size // 129 * number for number in range(1, 129)]
        for place in places:
            disk.seek(place)
            if any(disk.read(MIB)):
                return False
    return True


def not_empty(disk, size):
    """Why this disk cannot be used, or None."""
    if size and int(disk["size"]) != size:
        return f"is not {size} bytes"
    if not size and (disk.get("model") or "").strip() != EBS:
        return "is not an EBS volume"
    if disk.get("ro") in (True, "1"):
        return "is read-only"
    if disk.get("children"):
        return "has partitions"
    if in_use(disk["name"]):
        return "is in use"
    found = signature(disk["name"])
    if found:
        return f"has {found.get('TYPE') or found.get('PTTYPE', 'unknown') + ' partitions'}"
    if not only_zeros(disk["name"]):
        return "has data on it"
    return None


def devices(tree):
    for device in tree:
        yield device
        yield from devices(device.get("children", []))


def find(size):
    listed = subprocess.run(
        ["lsblk", "--json", "--bytes", "--paths", "--output", "NAME,SIZE,TYPE,MODEL,RO"],
        check=True, capture_output=True, text=True,
    )
    tree = json.loads(listed.stdout)["blockdevices"]
    disks = [device for device in tree if device["type"] == "disk"]

    labelled = [device for device in devices(tree) if signature(device["name"]).get("LABEL") == "data"]
    if len(labelled) > 1:
        names = ", ".join(device["name"] for device in labelled)
        sys.exit(f"More than one file system has the label data: {names}. Detach one.")
    if labelled:
        [found] = labelled
        if found not in disks or signature(found["name"]).get("TYPE") != "ext4":
            sys.exit(f"{found['name']} has the label data, but it is not a whole disk with ext4. Nothing was changed.")
        if size and int(found["size"]) != size:
            sys.exit(f"{found['name']} is the data volume, but it has {found['size']} bytes and not {size}.")
        return found["name"]

    reasons = {disk["name"]: not_empty(disk, size) for disk in disks}
    empty = [name for name, reason in reasons.items() if reason is None]
    if len(empty) > 1:
        sys.exit(f"More than one empty disk: {', '.join(empty)}. Set data_volume_bytes, or detach one.")
    if not empty:
        seen = "; ".join(f"{name} {reason}" for name, reason in reasons.items())
        sys.exit(f"No empty disk for the data volume. {seen}.")
    return empty[0]


if __name__ == "__main__":
    print(find(int(sys.argv[1])))
