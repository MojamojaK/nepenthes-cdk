import re
import tomllib
from pathlib import Path

LAMBDA_DIR = Path(__file__).parent.parent


def test_requirements_match_the_lock_file():
    """The build installs requirements.txt; the tests run on uv.lock. If this fails, run in lambda/:

    uv export --frozen --no-dev --no-emit-project --no-annotate -o requirements.txt
    """
    lock = tomllib.loads((LAMBDA_DIR / "uv.lock").read_text())
    packages = {p["name"]: p for p in lock["package"]}
    needed, queue = set(), ["requests"]
    while queue:
        name = queue.pop()
        if name not in needed:
            needed.add(name)
            queue += [d["name"] for d in packages[name].get("dependencies", [])]

    text = (LAMBDA_DIR / "requirements.txt").read_text()
    pinned = dict(re.findall(r"^([\w.-]+)==([^\s;]+)", text, re.MULTILINE))
    assert pinned == {name: packages[name]["version"] for name in needed}
    hashes = set(re.findall(r"--hash=(sha256:\w+)", text))
    assert hashes == {f["hash"] for name in needed for f in [packages[name]["sdist"], *packages[name]["wheels"]]}
