#!/usr/bin/env python3
import email.utils
import hashlib
import os
import re
import shutil
import subprocess
import tarfile
import urllib.request
from pathlib import Path

# --- Configuration ---
PPA_OWNER = "necrose99"
PPA_NAME = "qt-fsarchiver-arm"
PACKAGE_NAME = "qt-fsarchiver"
GPG_KEY_ID = "FDA4A18335711E1B6A86CD63BF5310BBAC922DC9"
MAINTAINER = "Michael R. Lawrence <mike@michaellawrenceit.com>"
ARCH_TARGET = "any"  # Change to "arm64 armhf" if you want to skip amd64
WORK_DIR = Path("./ppa_rebuild_work").resolve()
AUTO_DPUT = False    # Set True to automatically run dput after signing
DPUT_TARGET = f"ppa:{PPA_OWNER}/{PPA_NAME}"

SOURCES_URL = (
    f"https://launchpadcontent.net{PPA_OWNER}/{PPA_NAME}/ubuntu/dists"
)
POOL_BASE = (
    f"https://launchpadcontent.net{PPA_OWNER}/{PPA_NAME}/ubuntu"
)

# Series currently present in your PPA
SERIES_LIST = ["stonking", "resolute", "questing", "noble", "plucky"]


def hashes(path: Path):
    data = path.read_bytes()
    return (
        len(data),
        hashlib.md5(data).hexdigest(),
        hashlib.sha1(data).hexdigest(),
        hashlib.sha256(data).hexdigest(),
    )


def gpg_clearsign(file_path: Path):
    signed_tmp = file_path.with_suffix(file_path.suffix + ".asc")
    if signed_tmp.exists():
        signed_tmp.unlink()
    cmd = [
        "gpg", "--batch", "--yes", "--clearsign",
        "--default-key", GPG_KEY_ID,
        "--output", str(signed_tmp),
        str(file_path),
    ]
    subprocess.run(cmd, check=True)
    signed_tmp.replace(file_path)


def fetch_series_sources(series: str) -> dict:
    url = f"{SOURCES_URL}/{series}/main/source/Sources.gz"
    try:
        req = urllib.request.urlopen(url)
    except Exception:
        return {}
    import gzip
    raw = gzip.decompress(req.read()).decode("utf-8", errors="replace")
    entries = {}
    for stanza in raw.strip().split("\n\n"):
        pkg_m = re.search(r"^Package:\s*(\S+)", stanza, re.M)
        ver_m = re.search(r"^Version:\s*(\S+)", stanza, re.M)
        dir_m = re.search(r"^Directory:\s*(\S+)", stanza, re.M)
        files_m = re.findall(r"^\s+[0-9a-f]{32}\s+\d+\s+(\S+)", stanza, re.M)
        if pkg_m and ver_m and dir_m and pkg_m.group(1) == PACKAGE_NAME:
            entries[ver_m.group(1)] = (dir_m.group(1), files_m)
    return entries


def rebuild_package(series: str, version: str, pool_dir: str, files: list):
    new_version = f"{version}r1"
    pkg_work = WORK_DIR / f"{series}_{new_version}"
    if pkg_work.exists():
        shutil.rmtree(pkg_work)
    pkg_work.mkdir(parents=True)

    # 1. Download original .dsc and tarball(s)
    tar_name = None
    for fname in files:
        dest = pkg_work / fname
        urllib.request.urlretrieve(f"{POOL_BASE}/{pool_dir}/{fname}", dest)
        if fname.endswith((".tar.xz", ".tar.gz", ".tar.bz2")):
            tar_name = fname

    if not tar_name:
        print(f"[!] Skipping {version}: no tarball found")
        return

    # 2. Extract source tarball
    extract_dir = pkg_work / "src"
    extract_dir.mkdir()
    with tarfile.open(pkg_work / tar_name, "r:*") as tf:
        tf.extractall(extract_dir)

    top_dirs = [p for p in extract_dir.iterdir() if p.is_dir()]
    src_root = top_dirs[0]

    # 3. Patch debian/control Architecture
    control_file = src_root / "debian" / "control"
    control_txt = control_file.read_text(encoding="utf-8")
    control_txt = re.sub(
        r"^Architecture:.*$",
        f"Architecture: {ARCH_TARGET}",
        control_txt,
        flags=re.M,
    )
    control_file.write_text(control_txt, encoding="utf-8")

    # 4. Prepend r1 entry to debian/changelog
    changelog_file = src_root / "debian" / "changelog"
    old_changelog = changelog_file.read_text(encoding="utf-8")
    now_rfc = email.utils.formatdate(localtime=True)
    new_entry = (
        f"{PACKAGE_NAME} ({new_version}) {series}; urgency=medium\n\n"
        f"  * Rebuild with Architecture: {ARCH_TARGET} for ARM/multi-arch PPA.\n\n"
        f" -- {MAINTAINER}  {now_rfc}\n\n"
    )
    changelog_file.write_text(new_entry + old_changelog, encoding="utf-8")

    # 5. Repack native .tar.xz
    new_tar_name = f"{PACKAGE_NAME}_{new_version}.tar.xz"
    new_tar_path = pkg_work / new_tar_name
    with tarfile.open(new_tar_path, "w:xz") as tf:
        tf.add(src_root, arcname=src_root.name)

    # 6. Build fresh .dsc from original .dsc metadata + new hashes
    orig_dsc = next(pkg_work.glob("*.dsc")).read_text(encoding="utf-8")
    # Strip existing PGP wrapper if present
    dsc_body = re.sub(r"^-----BEGIN PGP SIGNED MESSAGE-----\nHash:.*\n\n", "", orig_dsc)
    dsc_body = re.sub(r"\n-----BEGIN PGP SIGNATURE-----.*", "", dsc_body, flags=re.S)

    t_size, t_md5, t_sha1, t_sha256 = hashes(new_tar_path)

    dsc_body = re.sub(r"^Architecture:.*$", f"Architecture: {ARCH_TARGET}", dsc_body, flags=re.M)
    dsc_body = re.sub(r"^Version:.*$", f"Version: {new_version}", dsc_body, flags=re.M)
    dsc_body = re.sub(r"arch=\S+", f"arch={ARCH_TARGET.replace(' ', ',')}", dsc_body)
    dsc_body = re.sub(
        r"Checksums-Sha1:\n(?:\s+.*\n)+",
        f"Checksums-Sha1:\n {t_sha1} {t_size} {new_tar_name}\n",
        dsc_body,
    )
    dsc_body = re.sub(
        r"Checksums-Sha256:\n(?:\s+.*\n)+",
        f"Checksums-Sha256:\n {t_sha256} {t_size} {new_tar_name}\n",
        dsc_body,
    )
    dsc_body = re.sub(
        r"Files:\n(?:\s+.*\n)+",
        f"Files:\n {t_md5} {t_size} {new_tar_name}\n",
        dsc_body,
    )

    new_dsc_name = f"{PACKAGE_NAME}_{new_version}.dsc"
    new_dsc_path = pkg_work / new_dsc_name
    new_dsc_path.write_text(dsc_body.strip() + "\n", encoding="utf-8")
    gpg_clearsign(new_dsc_path)

    # 7. Generate and sign _source.changes
    d_size, d_md5, d_sha1, d_sha256 = hashes(new_dsc_path)
    changes_txt = f"""Format: 1.8
Date: {now_rfc}
Source: {PACKAGE_NAME}
Binary: {PACKAGE_NAME}
Architecture: source
Version: {new_version}
Distribution: {series}
Urgency: medium
Maintainer: {MAINTAINER}
Changed-By: {MAINTAINER}
Description:
 {PACKAGE_NAME} - Qt GUI for fsarchiver (multi-arch rebuild)
Changes:
 {PACKAGE_NAME} ({new_version}) {series}; urgency=medium
 .
   * Rebuild with Architecture: {ARCH_TARGET} for ARM/multi-arch PPA.
Checksums-Sha1:
 {d_sha1} {d_size} {new_dsc_name}
 {t_sha1} {t_size} {new_tar_name}
Checksums-Sha256:
 {d_sha256} {d_size} {new_dsc_name}
 {t_sha256} {t_size} {new_tar_name}
Files:
 {d_md5} {d_size} {new_dsc_name}
 {t_md5} {t_size} {new_tar_name}
"""
    changes_path = pkg_work / f"{PACKAGE_NAME}_{new_version}_source.changes"
    changes_path.write_text(changes_txt, encoding="utf-8")
    gpg_clearsign(changes_path)

    print(f"[+] Built & signed: {changes_path}")
    if AUTO_DPUT:
        subprocess.run(["dput", DPUT_TARGET, str(changes_path)], check=True)


def main():
    WORK_DIR.mkdir(parents=True, exist_ok=True)
    for series in SERIES_LIST:
        versions = fetch_series_sources(series)
        if not versions:
            continue
        # Find base versions that do not yet have an 'r1' counterpart
        for ver, (pool_dir, files) in sorted(versions.items()):
            if ver.endswith("r1") or f"{ver}r1" in versions:
                print(f"[=] {series}: {ver} already has r1, skipping.")
                continue
            print(f"[*] {series}: bumping {ver} -> {ver}r1 ...")
            rebuild_package(series, ver, pool_dir, files)


if __name__ == "__main__":
    main()
