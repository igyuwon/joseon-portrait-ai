#!/usr/bin/env python3
"""wheels/ 에서 같은 패키지의 휠이 여러 버전 있으면 requirements-install.txt 에 고정된 버전만 남긴다.
고정되지 않은 패키지(의존성)는 가장 높은 버전 하나만 남긴다."""
import re, sys
from pathlib import Path
w = Path(sys.argv[1])
pins = {}
for line in (w / "requirements-install.txt").read_text().splitlines():
    line = line.split("#")[0].strip()
    m = re.match(r"([A-Za-z0-9_.\-]+)(\[[^\]]*\])?==([^\s]+)", line)
    if m:
        pins[m.group(1).lower().replace("-", "_")] = m.group(3).split("+")[0]
groups = {}
for f in w.glob("*.whl"):
    name, ver = f.name.split("-")[0].lower(), f.name.split("-")[1]
    groups.setdefault(name, []).append((ver, f))
for name, items in groups.items():
    if len(items) < 2:
        continue
    keep = [f for v, f in items if v.split("+")[0] == pins.get(name)] or [max(items)[1]]
    for v, f in items:
        if f not in keep:
            print("지움:", f.name); f.unlink()
