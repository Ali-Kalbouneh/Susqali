import zipfile
from pathlib import Path

import pytest

from scripts.wheel_smoke import verify_wheel_sources


@pytest.mark.parametrize("mutation", ["stale", "missing", "extra", "typed", "valid"])
def test_wheel_must_contain_exact_current_package_sources(tmp_path: Path, mutation: str) -> None:
    source = tmp_path / "src" / "susqali"
    source.mkdir(parents=True)
    (source / "app.py").write_text("CURRENT = True\n")
    (source / "py.typed").write_bytes(b"")
    files = {"susqali/app.py": b"CURRENT = True\n", "susqali/py.typed": b""}
    if mutation == "stale":
        files["susqali/app.py"] = b"CURRENT = False\n"
    elif mutation == "missing":
        del files["susqali/app.py"]
    elif mutation == "extra":
        files["susqali/old.py"] = b"old implementation"
    elif mutation == "typed":
        del files["susqali/py.typed"]
    wheel = tmp_path / "release.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        for name, body in files.items():
            archive.writestr(name, body)
        archive.writestr("susqali-0.1.0.dist-info/METADATA", "metadata")
    if mutation == "valid":
        verify_wheel_sources(tmp_path, wheel)
    else:
        with pytest.raises(SystemExit, match="does not match package sources"):
            verify_wheel_sources(tmp_path, wheel)
