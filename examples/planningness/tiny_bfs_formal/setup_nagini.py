"""Install the demo's Nagini runtime locally; leaves the project venv unchanged.

Requires uv and network access. Java is reused from JAVA_HOME when supplied;
otherwise an Adoptium Java 17 JRE is downloaded into .runtime. The Java download
selects the latest Java 17 update; compare.py records the actual runtime version.
"""

import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tarfile
import urllib.request


HERE = Path(__file__).resolve().parent


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--python", default="3.12.16", help="Python interpreter or uv version selector (Nagini needs Python 3.12)")
    args = parser.parse_args()
    uv = shutil.which("uv")
    if not uv:
        parser.error("Install uv first: https://docs.astral.sh/uv/getting-started/installation/")
    runtime = HERE / ".runtime"
    runtime.mkdir(exist_ok=True)
    env = dict(os.environ, UV_CACHE_DIR=str(runtime / "uv-cache"),
               UV_PYTHON_INSTALL_DIR=str(runtime / "python"))
    venv = runtime / "venv"
    if not (venv / "bin/python").exists():
        subprocess.run([uv, "venv", "--python", args.python, str(venv)], env=env, check=True)
    subprocess.run([uv, "pip", "install", "--python", str(venv / "bin/python"),
                    "-r", str(HERE / "requirements-nagini.txt")], env=env, check=True)
    existing = list(runtime.glob("jdk-*-jre/Contents/Home")) or list(runtime.glob("jdk-*-jre"))
    if not os.environ.get("JAVA_HOME") and not existing:
        system = {"Darwin": "mac", "Linux": "linux"}.get(platform.system())
        arch = {"arm64": "aarch64", "aarch64": "aarch64", "x86_64": "x64"}.get(platform.machine())
        if not system or not arch:
            parser.error("Set JAVA_HOME to a supported Java installation on this platform")
        url = f"https://api.adoptium.net/v3/binary/latest/17/ga/{system}/{arch}/jre/hotspot/normal/eclipse"
        archive = runtime / "jre.tar.gz"
        print("Downloading a local Java 17 runtime ...", flush=True)
        with urllib.request.urlopen(url, timeout=180) as response, archive.open("wb") as stream:
            shutil.copyfileobj(response, stream)
        with tarfile.open(archive) as bundle:
            bundle.extractall(runtime, filter="data")
        (runtime / "java-download.json").write_text(json.dumps({
            "url": url, "archive_sha256": hashlib.sha256(archive.read_bytes()).hexdigest()
        }, indent=2) + "\n")
    print(f"Runtime ready in {runtime}. Run compare.py --backend both --mutation.")


if __name__ == "__main__":
    main()
