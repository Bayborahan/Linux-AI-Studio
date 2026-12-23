#!/usr/bin/env python3
"""
Linux AI Studio — Dinamik Git Etiket Sürüm Yardımcısı
Depoda sabit VERSION dosyası tutulmaz; sürüm doğrudan Git etiketlerinden (vX.Y.Z)
ve GitHub Releases akışından dinamik olarak belirlenir.

Kullanım:
    python3 packaging/bump_version.py 1.1.5
    python3 packaging/bump_version.py --auto-patch
"""
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
SEMVER_RE = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-[0-9A-Za-z.-]+)?$")


def get_latest_git_tag() -> str:
    r = subprocess.run(
        ["git", "-C", str(PROJECT_ROOT), "describe", "--tags", "--abbrev=0", "--match", "v*"],
        capture_output=True, text=True,
    )
    if r.returncode == 0 and r.stdout.strip():
        return r.stdout.strip().lstrip("vV")
    return "1.0.0"


def next_patch_version(base_ver: str) -> str:
    m = SEMVER_RE.match((base_ver or "").strip().lstrip("vV"))
    if not m:
        return "1.0.1"
    major, minor, patch = int(m.group(1)), int(m.group(2)), int(m.group(3))
    return f"{major}.{minor}.{patch + 1}"


def bump_version(new_ver: str, create_tag: bool = True) -> str:
    clean = (new_ver or "").strip().lstrip("vV")
    if not SEMVER_RE.match(clean):
        raise ValueError(f"Geçersiz sürüm biçimi: '{new_ver}' (beklenen: X.Y.Z, örn. 1.1.5)")
    tag = f"v{clean}"
    if create_tag:
        subprocess.run(["git", "-C", str(PROJECT_ROOT), "tag", tag], check=True)
        print(f"[✓] Git etiketi oluşturuldu: {tag} (yayınlamak için: git push && git push origin {tag})")
    else:
        print(f"[i] Hedef sürüm doğrulandı: {tag}")
    return clean


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        sys.exit(0)
    dry_run = "--dry-run" in args
    if "--auto-patch" in args:
        ver_arg = next_patch_version(get_latest_git_tag())
    else:
        ver_arg = next((a for a in args if not a.startswith("-")), "")
    try:
        bump_version(ver_arg, create_tag=(not dry_run))
    except Exception as e:
        print(f"[!] Hata: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
