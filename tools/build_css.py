"""Build the stylesheet with Tailwind's standalone CLI, downloaded once."""

import hashlib
import platform
import subprocess
import sys
import urllib.request
from pathlib import Path

VERSION = "v4.3.5"
BUILDS = {
    ("darwin", "arm64"): (
        "macos-arm64",
        "f3f4f5d1727e2b693b8f1c9a1492b5dd87008c86ea286bee1589cb458e6235fc",
    ),
    ("darwin", "x86_64"): (
        "macos-x64",
        "a63702686a3ed048b3135d84a73be49ea9d47f880c9b20e54b3ef60934ad8cdf",
    ),
    ("linux", "x86_64"): (
        "linux-x64",
        "e47695cee3f0d90623a91f3939b08bdee610eb5ad99340adff9d4145b284d6cc",
    ),
    ("linux-musl", "x86_64"): (
        "linux-x64-musl",
        "bb050edd13f15006d872a9bb1772b908618a8df6806d30bf095cba26a09e640b",
    ),
    ("linux-musl", "aarch64"): (
        "linux-arm64-musl",
        "564dad3028c029b0c69042c66a7a79873ed7289b73fcb7b37973fbf79cb9a32f",
    ),
    ("linux", "aarch64"): (
        "linux-arm64",
        "ffcd0d21dbd7c605dc12743ff0c0b47debc963c86b399674084c1c8f2c96ecad",
    ),
}
ROOT = Path(__file__).parent.parent
PACKAGE = ROOT / "src/band_portal"


def tailwind() -> Path:
    """Return the CLI, downloading and checking it if it isn't there yet."""
    system = sys.platform
    if system == "linux" and platform.libc_ver()[0] != "glibc":
        system = "linux-musl"  # Alpine
    build, expected = BUILDS[system, platform.machine()]
    program = ROOT / ".cache" / f"tailwindcss-{VERSION}-{build}"
    if not program.exists():
        url = (
            "https://github.com/tailwindlabs/tailwindcss/releases/download/"
            f"{VERSION}/tailwindcss-{build}"
        )
        # A fixed address, checked below.
        # nosemgrep: python.lang.security.audit.dynamic-urllib-use-detected.dynamic-urllib-use-detected  # noqa: ERA001, E501
        with urllib.request.urlopen(url) as response:
            content = response.read()
        if hashlib.sha256(content).hexdigest() != expected:
            sys.exit(f"{url} doesn't match its expected checksum")
        program.parent.mkdir(exist_ok=True)
        partial = program.with_suffix(".partial")
        partial.write_bytes(content)
        partial.chmod(0o755)
        partial.rename(program)
    return program


command = [tailwind(), "-i", PACKAGE / "app.css", "-o", PACKAGE / "static/app.css"]
subprocess.run([*command, "--minify", *sys.argv[1:]], check=True)
