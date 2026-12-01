"""Verify built sdist and wheel artifacts and smoke-test clean wheel installation."""

from __future__ import annotations

import glob
import os
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path


def main() -> int:
    wheels = sorted(glob.glob("dist/*.whl"))
    sdists = sorted(glob.glob("dist/*.tar.gz"))
    if not wheels:
        raise SystemExit("ERROR: No wheel (.whl) found in dist/")
    if not sdists:
        raise SystemExit("ERROR: No sdist (.tar.gz) found in dist/")

    wheel_path = Path(wheels[0]).resolve()
    with zipfile.ZipFile(wheel_path) as zf:
        names = set(zf.namelist())

    required_exact = [
        "zerogravity/data/system_deps.json",
        "zerogravity/py.typed",
    ]
    for req in required_exact:
        if req not in names:
            raise SystemExit(f"ERROR: Missing required file in wheel {wheel_path.name}: {req}")

    if not any(n.endswith("licenses/LICENSE") for n in names):
        raise SystemExit(f"ERROR: Missing licenses/LICENSE in wheel {wheel_path.name}")

    print(f"Wheel contents verified: {wheel_path.name}")

    dist_files = [*sdists, *wheels]
    subprocess.run([sys.executable, "-m", "twine", "check", *dist_files], check=True)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_path = Path(tmp)
        venv_dir = tmp_path / "venv"
        subprocess.run([sys.executable, "-m", "venv", str(venv_dir)], check=True)

        bin_dir = venv_dir / ("Scripts" if os.name == "nt" else "bin")
        pip_exe = bin_dir / ("pip.exe" if os.name == "nt" else "pip")
        zg_exe = bin_dir / ("zg.exe" if os.name == "nt" else "zg")

        subprocess.run([str(pip_exe), "install", "--quiet", str(wheel_path)], check=True)

        env = os.environ.copy()
        fresh_home = tmp_path / "home"
        fresh_zg_home = tmp_path / "zg_home"
        fresh_home.mkdir()
        fresh_zg_home.mkdir()
        env["HOME"] = str(fresh_home)
        env["USERPROFILE"] = str(fresh_home)
        env["ZEROGRAVITY_HOME"] = str(fresh_zg_home)

        subprocess.run([str(zg_exe), "--version"], env=env, check=True)
        subprocess.run(
            [str(zg_exe), "scan", "tests/test_fixtures/node_project", "--offline"],
            env=env,
            check=True,
        )

    print("Package verification and smoke test PASSED.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
