"""Direct-file entry point for the CLI shared by local runs and GitHub Actions."""

import sys
from pathlib import Path


def main() -> int:
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    try:
        from dc_importer.__main__ import main as cli_main
    except ModuleNotFoundError as error:
        print(
            f"Missing dependency: {error.name}. This Python ({sys.executable}) is not the "
            "project's virtual environment. Run:\n"
            "  .\\.venv\\Scripts\\python.exe import_mtgtop8.py " + " ".join(sys.argv[1:]),
            file=sys.stderr,
        )
        return 1
    return cli_main()


if __name__ == "__main__":
    raise SystemExit(main())
