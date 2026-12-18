#!/usr/bin/env python3
"""Update antigravity-latest PKGBUILD and .SRCINFO from Google's official release feed."""

from __future__ import annotations

import hashlib
import os
import re
import sys
import tarfile
import tempfile
import time
import urllib.parse
import urllib.request
from pathlib import Path
from typing import BinaryIO

MANIFEST_URL = (
    "https://antigravity-hub-auto-updater-974169037036.us-central1.run.app"
    "/manifest/latest-x64-linux.yml"
)
DOWNLOAD_PAGE_URL = "https://antigravity.google/download"
ALLOWED_TARBALL_PREFIX = (
    "https://storage.googleapis.com/antigravity-public/antigravity-hub/"
)
LINUX_X64_TARBALL_RE = re.compile(
    r"/antigravity-hub/([0-9]+(?:\.[0-9]+)+)-([0-9]+)/linux-x64/Antigravity\.tar\.gz"
)
RELEASE_RE = re.compile(r"/antigravity-hub/([0-9]+(?:\.[0-9]+)+)-([0-9]+)/")
USER_AGENT = "antigravity-pkgbuild-updater/1.0"

ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = ROOT / "antigravity-latest"
PKGBUILD_PATH = PKG_DIR / "PKGBUILD"
SRCINFO_PATH = PKG_DIR / ".SRCINFO"
LOCAL_SOURCES = ("antigravity.desktop", "antigravity.sh", "antigravity.png")


def fetch_text(url: str, extra_headers: dict[str, str] | None = None) -> str:
    headers = {"User-Agent": USER_AGENT}
    if extra_headers:
        headers.update(extra_headers)
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.read().decode("utf-8", errors="replace")


def version_key(pkgver: str) -> tuple[int, ...]:
    return tuple(int(part) for part in pkgver.split("."))


def match_release(text: str) -> tuple[str, str] | None:
    if m := LINUX_X64_TARBALL_RE.search(text):
        return validate_release(m.group(1), m.group(2))
    if m := RELEASE_RE.search(text):
        return validate_release(m.group(1), m.group(2))
    return None


def fetch_from_download_page() -> tuple[str, str] | None:
    html = fetch_text(DOWNLOAD_PAGE_URL, extra_headers={"Cache-Control": "no-cache"})
    if found := match_release(html):
        return found

    page_host = urllib.parse.urlparse(DOWNLOAD_PAGE_URL).netloc
    for script_src in re.findall(r'<script[^>]+src="([^"]+\.js)"', html):
        js_url = urllib.parse.urljoin(DOWNLOAD_PAGE_URL, script_src)
        if urllib.parse.urlparse(js_url).netloc != page_host:
            continue
        js_body = fetch_text(js_url)
        if found := match_release(js_body):
            return found

    return None


def fetch_from_manifest() -> tuple[str, str] | None:
    manifest = fetch_text(
        f"{MANIFEST_URL}?noCache={int(time.time())}",
        extra_headers={"x-app-version": "0.0.0"},
    )
    return match_release(manifest)


def fetch_latest_release() -> tuple[str, str]:
    candidates: list[tuple[str, tuple[str, str]]] = []

    # Check both sources: the download page often publishes new releases before
    # the auto-updater manifest finishes staged rollout.
    for label, fetcher in (
        ("download page", fetch_from_download_page),
        ("manifest", fetch_from_manifest),
    ):
        try:
            if found := fetcher():
                print(f"Source ({label}): {found[0]} (build {found[1]})")
                candidates.append((label, found))
        except Exception as exc:
            print(f"Source ({label}) failed: {exc}", file=sys.stderr)

    if not candidates:
        raise RuntimeError("Could not detect latest Antigravity release from upstream.")

    # Pick the highest version; on ties, prefer the download page (listed first)
    # because it links directly to linux-x64/Antigravity.tar.gz.
    chosen_label, chosen = max(candidates, key=lambda item: version_key(item[1][0]))
    print(f"Selected ({chosen_label}): {chosen[0]} (build {chosen[1]})")
    return chosen


def validate_release(pkgver: str, build_id: str) -> tuple[str, str]:
    if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)+", pkgver):
        raise ValueError(f"Unexpected pkgver format: {pkgver!r}")
    if not re.fullmatch(r"[0-9]+", build_id):
        raise ValueError(f"Unexpected build ID format: {build_id!r}")
    return pkgver, build_id


def b2sum_file(path: Path) -> str:
    if not path.is_file():
        raise FileNotFoundError(
            f"Missing required file: {path.relative_to(ROOT)}. "
            "Make sure antigravity.png is committed to antigravity-latest/."
        )
    return hashlib.blake2b(path.read_bytes()).hexdigest()


def check_launcher_target(archive: BinaryIO) -> None:
    launcher = (PKG_DIR / "antigravity.sh").read_text(encoding="utf-8")
    match = re.search(r"^exec /opt/Antigravity/([\w.-]+)\s", launcher, re.MULTILINE)
    if not match:
        raise RuntimeError("Cannot determine the executable from antigravity.sh.")

    # package() installs the contents of Antigravity-*/ under /opt/Antigravity.
    target = match.group(1)
    with tarfile.open(fileobj=archive, mode="r|gz") as tar:
        for member in tar:
            parts = Path(member.name).parts
            if len(parts) == 2 and parts[0].startswith("Antigravity-") and parts[1] == target:
                if member.isfile() and member.mode & 0o111:
                    return
    raise RuntimeError(f"Tarball lacks executable Antigravity-*/{target}. Check antigravity.sh.")


def b2sum_url(url: str) -> str:
    if not url.startswith(ALLOWED_TARBALL_PREFIX):
        raise ValueError(f"Refusing to download from unexpected URL: {url}")

    print(f"Downloading tarball for checksum and launcher validation: {url}")
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    hasher = hashlib.blake2b()
    with tempfile.TemporaryFile() as archive:
        with urllib.request.urlopen(req, timeout=180) as resp:
            while chunk := resp.read(1024 * 1024):
                hasher.update(chunk)
                archive.write(chunk)

        total_bytes = archive.tell()
        if total_bytes < 10 * 1024 * 1024:
            raise RuntimeError(f"Tarball unexpectedly small ({total_bytes} bytes); aborting.")
        archive.seek(0)
        check_launcher_target(archive)

    print(f"Verified {total_bytes / (1024 * 1024):.1f} MiB -> b2sum computed.")
    return hasher.hexdigest()


def replace_once(pattern: str, replacement: str, text: str) -> str:
    updated, count = re.subn(pattern, lambda _: replacement, text, count=1, flags=re.MULTILINE)
    if count != 1:
        raise RuntimeError(f"Expected 1 match for pattern {pattern!r}, got {count}.")
    return updated


def write_github_output(**values: str) -> None:
    out_path = os.environ.get("GITHUB_OUTPUT")
    if not out_path:
        return
    with open(out_path, "a", encoding="utf-8") as fh:
        for key, val in values.items():
            fh.write(f"{key}={val}\n")


def main() -> None:
    pkgbuild = PKGBUILD_PATH.read_text(encoding="utf-8")

    cur_ver = re.search(r"^pkgver=(.+)$", pkgbuild, re.MULTILINE).group(1).strip()
    cur_rel = int(re.search(r"^pkgrel=([0-9]+)$", pkgbuild, re.MULTILINE).group(1))
    cur_build = re.search(r"^_build=(.+)$", pkgbuild, re.MULTILINE).group(1).strip()

    tar_sum_match = re.search(r"^b2sums_x86_64=\(\s*'([^']+)'\s*\)", pkgbuild, re.MULTILINE)
    cur_tar_sum = tar_sum_match.group(1) if tar_sum_match else "SKIP"

    local_block = re.search(r"^b2sums=\(([\s\S]*?)^\)", pkgbuild, re.MULTILINE)
    cur_local_sums = re.findall(r"'([^']+)'", local_block.group(1)) if local_block else []

    local_b2sums = [b2sum_file(PKG_DIR / name) for name in LOCAL_SOURCES]
    new_ver, new_build = fetch_latest_release()
    force = os.environ.get("FORCE_REHASH", "").lower() == "true"

    print(f"Current:  {cur_ver}-{cur_rel} (build {cur_build})")
    print(f"Upstream: {new_ver} (build {new_build})")

    need_tarball_hash = True
    if new_ver != cur_ver:
        next_ver, next_rel, next_build = new_ver, 1, new_build
    elif new_build != cur_build:
        next_ver, next_rel, next_build = cur_ver, cur_rel + 1, new_build
    elif force or cur_tar_sum == "SKIP":
        next_ver, next_rel, next_build = cur_ver, cur_rel, cur_build
    elif local_b2sums != cur_local_sums or not SRCINFO_PATH.exists():
        next_ver, next_rel, next_build = cur_ver, cur_rel + 1, cur_build
        need_tarball_hash = False
    else:
        print("Already up to date.")
        write_github_output(
            updated="false",
            version=f"{cur_ver}-{cur_rel}",
            build=cur_build,
            tarball_url="",
        )
        return

    tarball_url = f"{ALLOWED_TARBALL_PREFIX}{next_ver}-{next_build}/linux-x64/Antigravity.tar.gz"
    tarball_b2sum = b2sum_url(tarball_url) if need_tarball_hash else cur_tar_sum

    local_sums_formatted = "b2sums=(\n" + "\n".join(f"  '{s}'" for s in local_b2sums) + "\n)"
    tar_sum_formatted = f"b2sums_x86_64=(\n  '{tarball_b2sum}'\n)"

    updated = pkgbuild
    updated = replace_once(r"^pkgver=.*$", f"pkgver={next_ver}", updated)
    updated = replace_once(r"^pkgrel=.*$", f"pkgrel={next_rel}", updated)
    updated = replace_once(r"^_build=.*$", f"_build={next_build}", updated)
    updated = replace_once(r"^b2sums=\([\s\S]*?^\)$", local_sums_formatted, updated)
    updated = replace_once(r"^b2sums_x86_64=\([\s\S]*?^\)$", tar_sum_formatted, updated)
    PKGBUILD_PATH.write_text(updated, encoding="utf-8")

    depends_match = re.search(r"^depends=\(([\s\S]*?)^\)", updated, re.MULTILINE)
    if not depends_match:
        raise RuntimeError("Could not parse depends array from PKGBUILD.")
    depends = depends_match.group(1).split()

    srcinfo = "\n".join([
        "pkgbase = antigravity-latest",
        "\tpkgdesc = Google Antigravity 2.0 multi-agent orchestration platform",
        f"\tpkgver = {next_ver}",
        f"\tpkgrel = {next_rel}",
        "\turl = https://antigravity.google/product/antigravity-2",
        "\tarch = x86_64",
        "\tlicense = LicenseRef-Google-Antigravity",
        *[f"\tdepends = {dep}" for dep in depends],
        f"\tprovides = antigravity={next_ver}",
        "\tconflicts = antigravity",
        "\toptions = !strip",
        "\toptions = !debug",
        *[f"\tsource = {name}" for name in LOCAL_SOURCES],
        *[f"\tb2sums = {digest}" for digest in local_b2sums],
        f"\tsource_x86_64 = Antigravity-{next_ver}-{next_build}-x86_64.tar.gz::{tarball_url}",
        f"\tb2sums_x86_64 = {tarball_b2sum}",
        "",
        "pkgname = antigravity-latest",
        "",
    ])
    SRCINFO_PATH.write_text(srcinfo, encoding="utf-8")

    print(f"Updated PKGBUILD and .SRCINFO -> {next_ver}-{next_rel} (build {next_build})")
    write_github_output(
        updated="true",
        version=f"{next_ver}-{next_rel}",
        build=next_build,
        tarball_url=tarball_url,
    )


if __name__ == "__main__":
    main()
