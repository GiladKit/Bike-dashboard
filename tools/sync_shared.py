"""Keep the files that the Windows NUC and the Raspberry Pi versions share identical.

windows-nuc/ and raspberry-pi-sd/bike-dashboard/ run the same server.py, mediamtx.yml, requirements.txt
and static/ (the GUI). Edit them in one of the two folders, then copy them to the other:

    python tools/sync_shared.py              # list the shared files that differ (exit code 1 if any)
    python tools/sync_shared.py nuc-to-pi    # copy windows-nuc/ -> raspberry-pi-sd/bike-dashboard/
    python tools/sync_shared.py pi-to-nuc    # copy raspberry-pi-sd/bike-dashboard/ -> windows-nuc/

Only the shared files are touched: settings.example.json, the READMEs and the install/setup scripts are
different on purpose.
"""
import filecmp
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
NUC = ROOT / "windows-nuc"
PI = ROOT / "raspberry-pi-sd" / "bike-dashboard"
FILES = ["server.py", "mediamtx.yml", "requirements.txt"]
DIRS = ["static"]


def shared_files():
    for f in FILES:
        yield Path(f)
    for d in DIRS:
        names = set()
        for base in (NUC, PI):
            names |= {p.relative_to(base) for p in (base / d).rglob("*") if p.is_file()}
        yield from sorted(names)


def main() -> int:
    mode = sys.argv[1] if len(sys.argv) > 1 else "check"
    if mode not in ("check", "nuc-to-pi", "pi-to-nuc"):
        print(__doc__)
        return 2
    differ = [rel for rel in shared_files()
              if not ((NUC / rel).exists() and (PI / rel).exists() and filecmp.cmp(NUC / rel, PI / rel, shallow=False))]
    if mode == "check":
        for rel in differ:
            where = (" (only in windows-nuc)" if not (PI / rel).exists()
                     else " (only in raspberry-pi-sd)" if not (NUC / rel).exists() else "")
            print(f"differs: {rel.as_posix()}{where}")
        print("All shared files are the same." if not differ
              else f"{len(differ)} shared file(s) differ: run 'nuc-to-pi' or 'pi-to-nuc'.")
        return 1 if differ else 0
    src, dst = (NUC, PI) if mode == "nuc-to-pi" else (PI, NUC)
    for rel in differ:
        s, d = src / rel, dst / rel
        if s.exists():
            d.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(s, d)
            print(f"copied {rel.as_posix()}")
        else:
            print(f"left as is (only in {dst.relative_to(ROOT).as_posix()}): {rel.as_posix()}")
    if not differ:
        print("Nothing to copy: the shared files are already the same.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
