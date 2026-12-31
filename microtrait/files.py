import csv
import hashlib
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile


def digest(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def atomic(path, writer, encoding="utf-8"):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile("w", dir=path.parent, delete=False, newline="", encoding=encoding) as f:
        temp = Path(f.name)
        try:
            writer(f)
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    try:
        os.replace(temp, path)
    finally:
        temp.unlink(missing_ok=True)


def write_json(path, obj):
    atomic(path, lambda f: json.dump(obj, f, ensure_ascii=False, indent=2, allow_nan=False))


def write_csv(path, fields, rows):
    def cell(value):
        # JSON remains authoritative. Prevent untrusted text becoming an Excel formula.
        if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
            try:
                float(value)
            except ValueError:
                return "'" + value
        return value

    def save(f):
        w = csv.writer(f)
        w.writerow(fields)
        for row in rows:
            w.writerow([cell(v) for v in row])

    atomic(path, save, encoding="utf-8-sig")
