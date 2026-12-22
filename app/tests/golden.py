"""Print or refresh golden-test hashes. Run from app/.

    python tests/golden.py             # list golden tests and whether each still matches
    python tests/golden.py <name> ...  # re-hash these after a DELIBERATE change

Re-hashing is the explicit act test_golden_tests_have_not_changed exists to
force: say why in the commit message.
"""

import ast
import hashlib
import json
import pathlib
import sys

HERE = pathlib.Path(__file__).parent
MANIFEST = HERE / "golden.json"


def _hashes() -> dict:
    src = (HERE / "test_core.py").read_text(encoding="utf-8")
    return {
        n.name: hashlib.sha256(ast.get_source_segment(src, n).encode()).hexdigest()[:16]
        for n in ast.parse(src).body
        if isinstance(n, ast.FunctionDef)
    }


def main(names: list[str]) -> None:
    golden = json.loads(MANIFEST.read_text(encoding="utf-8"))
    current = _hashes()
    if not names:
        for name, entry in golden.items():
            state = "ok" if current.get(name) == entry["sha256"] else "CHANGED"
            print(f"{state:8} {name} -- {entry['rule']}")
        return
    for name in names:
        if name not in golden:
            sys.exit(f"{name} is not a golden test; add it to golden.json with a rule first")
        golden[name]["sha256"] = current[name]
    MANIFEST.write_text(json.dumps(golden, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1:])
