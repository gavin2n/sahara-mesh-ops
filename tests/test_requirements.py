"""requirements.txt pins exact versions that match the tested environment."""
from importlib import metadata
from pathlib import Path

from packaging.requirements import Requirement
from packaging.version import Version

REQUIREMENTS = Path(__file__).resolve().parent.parent / "requirements.txt"


def test_pins_are_exact_and_installed():
    lines = [ln.strip() for ln in REQUIREMENTS.read_text(encoding="utf-8").splitlines()]
    requirements = [Requirement(ln) for ln in lines if ln and not ln.startswith("#")]
    assert requirements
    for req in requirements:
        specs = list(req.specifier)
        assert len(specs) == 1 and specs[0].operator == "==" and "*" not in specs[0].version, str(req)
        if req.marker is None or req.marker.evaluate():
            assert Version(metadata.version(req.name)) == Version(specs[0].version), str(req)
