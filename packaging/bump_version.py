#!/usr/bin/env python3
"""
Linux AI Studio — Sürüm Güncelleme & Git Etiket Yardımcısı
Kullanım:
    python3 packaging/bump_version.py 1.1.3
    python3 packaging/bump_version.py 1.1.3 --tag
"""
import re
import subprocess
import sys
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parent.parent
VERSION_FILE = PROJECT_ROOT / "VERSION"
SEMVER_RE = re.compile(r"^\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?$")


def bump_version(new_ver: str, create_tag: bool = False) -> str:
    clean = (new_ver or "").strip().lstrip("vV")
    if not SEMVER_RE.match(clean):
        raise ValueError(f"Geçersiz sürüm biçimi: '{new_ver}' (beklenen: X.Y.Z, örn. 1.1.3)")
    VERSION_FILE.write_text(f"{clean}\n", encoding="utf-8")
    print(f"[✓] VERSION güncellendi -> {clean}")
    if create_tag:
        tag = f"v{clean}"
        subprocess.run(["git", "-C", str(PROJECT_ROOT), "add", "VERSION"], check=True)
        subprocess.run(["git", "-C", str(PROJECT_ROOT), "commit", "-m", f"Release {tag}"], check=True)
        subprocess.run(["git", "-C", str(PROJECT_ROOT), "tag", tag], check=True)
        print(f"[✓] Git etiketi oluşturuldu: {tag} (yayınlamak için: git push && git push origin {tag})")
    return clean


def main():
    args = sys.argv[1:]
    if not args or args[0] in ("-h", "--help"):
        print(__doc__.strip())
        sys.exit(0)
    create_tag = "--tag" in args
    ver_arg = next((a for a in args if not a.startswith("-")), "")
    try:
        bump_version(ver_arg, create_tag=create_tag)
    except Exception as e:
        print(f"[!] Hata: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
