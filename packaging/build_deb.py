#!/usr/bin/env python3
"""Build a reproducible Architecture: all Debian package without dpkg-deb."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import tarfile
from dataclasses import dataclass
from pathlib import Path


PACKAGE = "aqara-a100-wb-bridge"
VERSION = "0.1.3"


@dataclass(frozen=True)
class PackageFile:
    archive_path: str
    content: bytes
    mode: int = 0o644


def source_bytes(root: Path, relative: str) -> bytes:
    return (root / relative).read_bytes()


def gzip_data(content: bytes, epoch: int) -> bytes:
    target = io.BytesIO()
    with gzip.GzipFile(fileobj=target, mode="wb", compresslevel=9, mtime=epoch) as stream:
        stream.write(content)
    return target.getvalue()


def tar_gz(files: list[PackageFile], epoch: int) -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as archive:
        directories: set[str] = set()
        for package_file in files:
            path = Path(package_file.archive_path)
            for parent in path.parents:
                name = parent.as_posix()
                if name != ".":
                    directories.add(name)

        for directory in sorted(directories, key=lambda value: (value.count("/"), value)):
            info = tarfile.TarInfo("./" + directory)
            info.type = tarfile.DIRTYPE
            info.size = 0
            info.mode = 0o755
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            info.mtime = epoch
            archive.addfile(info)

        for package_file in sorted(files, key=lambda item: item.archive_path):
            info = tarfile.TarInfo("./" + package_file.archive_path.lstrip("/"))
            info.size = len(package_file.content)
            info.mode = package_file.mode
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            info.mtime = epoch
            archive.addfile(info, io.BytesIO(package_file.content))
    return gzip_data(raw.getvalue(), epoch)


def ar_member(name: str, content: bytes, epoch: int) -> bytes:
    if len(name) > 15:
        raise ValueError(f"ar member name is too long: {name}")
    header = (
        f"{name + '/':<16}"
        f"{epoch:<12}"
        f"{0:<6}"
        f"{0:<6}"
        f"{0o100644:<8o}"
        f"{len(content):<10}"
        "`\n"
    ).encode("ascii")
    if len(header) != 60:
        raise AssertionError(f"invalid ar header length: {len(header)}")
    return header + content + (b"\n" if len(content) % 2 else b"")


def write_deb(path: Path, control: bytes, data: bytes, epoch: int) -> None:
    payload = bytearray(b"!<arch>\n")
    payload += ar_member("debian-binary", b"2.0\n", epoch)
    payload += ar_member("control.tar.gz", control, epoch)
    payload += ar_member("data.tar.gz", data, epoch)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(payload)


def read_ar(content: bytes) -> dict[str, bytes]:
    if not content.startswith(b"!<arch>\n"):
        raise ValueError("missing ar magic")
    members: dict[str, bytes] = {}
    offset = 8
    while offset < len(content):
        header = content[offset : offset + 60]
        if len(header) != 60 or header[58:60] != b"`\n":
            raise ValueError("invalid ar member header")
        name = header[:16].decode("ascii").strip().rstrip("/")
        size = int(header[48:58].decode("ascii").strip())
        offset += 60
        members[name] = content[offset : offset + size]
        offset += size + (size % 2)
    return members


def tar_members(content: bytes) -> dict[str, tarfile.TarInfo]:
    with tarfile.open(fileobj=io.BytesIO(content), mode="r:gz") as archive:
        return {item.name.removeprefix("./"): item for item in archive.getmembers()}


def verify(path: Path) -> None:
    members = read_ar(path.read_bytes())
    expected_ar = ["debian-binary", "control.tar.gz", "data.tar.gz"]
    if list(members) != expected_ar:
        raise ValueError(f"unexpected ar members: {list(members)}")
    if members["debian-binary"] != b"2.0\n":
        raise ValueError("unsupported debian-binary value")

    control = tar_members(members["control.tar.gz"])
    data = tar_members(members["data.tar.gz"])
    required_control = {"control", "conffiles", "md5sums", "postinst", "prerm", "postrm"}
    required_data = {
        "etc/aqara-a100-bridge.json",
        "lib/systemd/system/aqara-a100-bridge.service",
        "usr/lib/aqara-a100-wb-bridge/aqara_a100_bridge.py",
        "usr/lib/aqara-a100-wb-bridge/aqara_protocol.py",
        "usr/share/doc/aqara-a100-wb-bridge/README.md",
        "usr/share/doc/aqara-a100-wb-bridge/PROTOCOL.md",
    }
    missing_control = required_control - set(control)
    missing_data = required_data - set(data)
    if missing_control or missing_data:
        raise ValueError(f"missing members: control={missing_control}, data={missing_data}")

    for item in list(control.values()) + list(data.values()):
        if item.uid != 0 or item.gid != 0:
            raise ValueError(f"non-root ownership in archive: {item.name}")

    required_directories = {
        "etc",
        "lib/systemd/system",
        "usr/lib/aqara-a100-wb-bridge",
        "usr/share/doc/aqara-a100-wb-bridge",
    }
    for directory in required_directories:
        item = data.get(directory)
        if item is None or not item.isdir() or item.mode != 0o755:
            raise ValueError(f"missing or invalid directory entry: {directory}")

    with tarfile.open(fileobj=io.BytesIO(members["data.tar.gz"]), mode="r:gz") as archive:
        existing = {"."}
        for item in archive.getmembers():
            name = item.name.removeprefix("./").rstrip("/")
            parent = str(Path(name).parent)
            if parent not in existing:
                raise ValueError(f"parent directory appears after child: {parent} -> {name}")
            if item.isdir():
                existing.add(name)


def build(root: Path, output: Path, epoch: int) -> None:
    config = json.loads(source_bytes(root, "config.example.json"))
    if config["source"]["host"] != "REPLACE_WITH_M2_IP":
        raise ValueError("config.example.json must remain anonymized")

    data_files = [
        PackageFile("etc/aqara-a100-bridge.json", source_bytes(root, "config.example.json")),
        PackageFile("lib/systemd/system/aqara-a100-bridge.service", source_bytes(root, "packaging/aqara-a100-bridge.service")),
        PackageFile("usr/lib/aqara-a100-wb-bridge/aqara_a100_bridge.py", source_bytes(root, "aqara_a100_bridge.py"), 0o755),
        PackageFile("usr/lib/aqara-a100-wb-bridge/aqara_protocol.py", source_bytes(root, "aqara_protocol.py")),
        PackageFile("usr/share/doc/aqara-a100-wb-bridge/README.md", source_bytes(root, "README.md")),
        PackageFile("usr/share/doc/aqara-a100-wb-bridge/PROTOCOL.md", source_bytes(root, "PROTOCOL.md")),
        PackageFile("usr/share/doc/aqara-a100-wb-bridge/copyright", source_bytes(root, "packaging/copyright")),
        PackageFile(
            "usr/share/doc/aqara-a100-wb-bridge/changelog.Debian.gz",
            gzip_data(source_bytes(root, "packaging/changelog.Debian"), epoch),
        ),
    ]

    installed_size = (sum(len(item.content) for item in data_files) + 1023) // 1024
    control_text = f"""Package: {PACKAGE}
Version: {VERSION}
Section: misc
Priority: optional
Architecture: all
Maintainer: Local Integration Builder <noreply@localhost>
Depends: python3, python3-paho-mqtt (>= 1.5.1)
Installed-Size: {installed_size}
Description: Aqara A100 to Wiren Board MQTT bridge
 Decodes local Aqara Hub M2 MQTT reports from an Aqara A100 lock and
 publishes retained devices and controls following Wiren Board MQTT
 Conventions. This release is read-only and does not remotely unlock the door.
""".encode("utf-8")

    md5sums = "".join(
        f"{hashlib.md5(item.content).hexdigest()}  {item.archive_path}\n" for item in sorted(data_files, key=lambda value: value.archive_path)
    ).encode("ascii")
    control_files = [
        PackageFile("control", control_text),
        PackageFile("conffiles", b"/etc/aqara-a100-bridge.json\n"),
        PackageFile("md5sums", md5sums),
        PackageFile("postinst", source_bytes(root, "packaging/postinst"), 0o755),
        PackageFile("prerm", source_bytes(root, "packaging/prerm"), 0o755),
        PackageFile("postrm", source_bytes(root, "packaging/postrm"), 0o755),
    ]

    write_deb(output, tar_gz(control_files, epoch), tar_gz(data_files, epoch), epoch)
    verify(output)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path)
    parser.add_argument("--verify", type=Path)
    args = parser.parse_args()
    if args.verify:
        verify(args.verify)
        print(f"OK: {args.verify}")
        return

    root = Path(__file__).resolve().parent.parent
    output = args.output or root / "dist" / f"{PACKAGE}_{VERSION}_all.deb"
    epoch = int(os.environ.get("SOURCE_DATE_EPOCH", "0"))
    build(root, output, epoch)
    print(output)


if __name__ == "__main__":
    main()
