"""Build the web bundle's third-party notices from its locked production tree."""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
WEB = ROOT / "web"
LOCK_FILE = WEB / "package-lock.json"
NOTICES_FILE = WEB / "public" / "THIRD_PARTY_NOTICES.txt"
INVENTORY_FILE = (
    ROOT / "target" / "release-packaging" / "npm-production-license-inventory.json"
)
LICENSE_NAME = re.compile(r"^(license|licence|copying|notice)(?:[._-].*)?$", re.I)


def license_value(value: Any) -> str:
    if isinstance(value, str):
        return value
    if isinstance(value, dict):
        return str(value.get("type", ""))
    return ""


def main() -> None:
    lock = json.loads(LOCK_FILE.read_text(encoding="utf-8"))
    production = [
        (key, entry)
        for key, entry in lock["packages"].items()
        if key.startswith("node_modules/") and not entry.get("dev", False)
    ]

    package_rows: list[tuple[str, str, str, str]] = []
    inventory_rows: list[dict[str, Any]] = []
    texts: dict[str, tuple[bytes, list[str]]] = {}
    missing: list[str] = []

    for lock_path, lock_entry in production:
        package_dir = WEB / lock_path
        package_json = json.loads(
            (package_dir / "package.json").read_text(encoding="utf-8")
        )
        name = str(package_json.get("name", ""))
        version = str(package_json.get("version", ""))
        if not name or version != lock_entry.get("version"):
            raise SystemExit(
                f"Installed package does not match lockfile: {lock_path} "
                f"({name or 'unnamed'} {version or 'no version'}; "
                f"locked {lock_entry.get('version')})"
            )

        expression = license_value(package_json.get("license"))
        if not expression or expression != license_value(lock_entry.get("license")):
            raise SystemExit(
                f"Missing or mismatched license metadata: {name}@{version}"
            )

        package_license_files = [
            path
            for path in package_dir.rglob("*")
            if path.is_file()
            and LICENSE_NAME.match(path.name)
            and "node_modules" not in path.relative_to(package_dir).parts
        ]
        if not package_license_files:
            missing.append(f"{name}@{version} ({expression})")

        package_rows.append((name, version, expression, lock_path))
        file_rows: list[dict[str, str]] = []
        for license_file in sorted(package_license_files):
            data = license_file.read_bytes()
            if not data:
                missing.append(f"{name}@{version}: empty {license_file.name}")
                continue
            digest = hashlib.sha256(data).hexdigest()
            file_rows.append(
                {
                    "path": license_file.relative_to(WEB).as_posix(),
                    "sha256": digest,
                }
            )
            group = texts.setdefault(digest, (data, []))
            group[1].append(
                f"{name}@{version} — {license_file.relative_to(WEB).as_posix()}"
            )
        inventory_rows.append(
            {
                "name": name,
                "version": version,
                "license": expression,
                "lock_path": lock_path,
                "license_files": file_rows,
            }
        )

    if missing:
        raise SystemExit(
            "Could not find exact license text for:\n- " + "\n- ".join(missing)
        )

    assert len(package_rows) == len(production) > 0
    lines = [
        "Agentrix Control Plane — Third-Party Notices",
        "",
        "Generated from web/package-lock.json and installed production package files.",
        "The package license fields below are reported as supplied by each package.",
        "License texts are copied verbatim from those package files. This file makes",
        "no legal determination about license compatibility or distribution duties.",
        "",
        "Production dependency inventory",
        "===============================",
    ]
    for name, version, expression, _lock_path in sorted(package_rows):
        lines.append(f"{name}@{version} — {expression}")

    lines.extend(["", "License texts", "============="])
    for digest, (data, attributions) in sorted(texts.items()):
        lines.extend(
            [
                "",
                "Packages and source files:",
                *[f"  {item}" for item in sorted(attributions)],
                f"SHA-256: {digest}",
                "",
                data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n").rstrip(),
            ]
        )

    NOTICES_FILE.parent.mkdir(parents=True, exist_ok=True)
    NOTICES_FILE.write_text("\n".join(lines) + "\n", encoding="utf-8", newline="\n")
    INVENTORY_FILE.parent.mkdir(parents=True, exist_ok=True)
    INVENTORY_FILE.write_text(
        json.dumps(
            {
                "source": "web/package-lock.json and installed web/node_modules",
                "production_package_count": len(inventory_rows),
                "license_text_count": len(texts),
                "packages": sorted(inventory_rows, key=lambda row: row["name"]),
            },
            indent=2,
        )
        + "\n",
        encoding="utf-8",
        newline="\n",
    )
    print(
        f"Wrote {NOTICES_FILE.relative_to(ROOT)} with {len(package_rows)} "
        f"production packages and {len(texts)} distinct license texts; "
        f"inventory: {INVENTORY_FILE.relative_to(ROOT)}."
    )


if __name__ == "__main__":
    main()
