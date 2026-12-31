"""Build a portable Python zip application using only the standard library."""
import argparse
from pathlib import Path
import shutil
import tempfile
import zipapp

ROOT = Path(__file__).resolve().parents[1]


def build(target):
    with tempfile.TemporaryDirectory() as temp:
        tree = Path(temp) / "rowwitness"
        shutil.copytree(ROOT / "rowwitness", tree, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copyfile(ROOT / "LICENSE", Path(temp) / "LICENSE")
        (Path(temp) / "__main__.py").write_text(
            "import sys\n"
            "if sys.version_info < (3, 11):\n"
            "    sys.exit('RowWitness requires Python 3.11 or later')\n"
            "from rowwitness.__main__ import main\n"
            "sys.exit(main())\n", encoding="utf-8")
        with target.open("xb") as f:
            zipapp.create_archive(temp, target=f, compressed=True)


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("target", type=Path)
    build(p.parse_args().target)
