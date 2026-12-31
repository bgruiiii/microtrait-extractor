"""只读导入物种性状总表。只保留名单和原始历史单元格，不做性状推断。"""
import io
import posixpath
import re
import tempfile
import unicodedata
import zipfile
from pathlib import Path
from xml.etree import ElementTree as ET

from .files import digest, read_json, write_csv, write_json

SHEET = "物种性状总表"
SOURCE = ("物种名", "表面疏水性", "表面电荷")


def norm(value):
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def kind(name):
    parts = name.split()
    if len(parts) == 1:
        return "属级待核"
    if re.match(r"^sp\d", parts[-1], re.I):
        return "占位名"
    return "种名形式" if len(parts) == 2 else "其他待核"


def string_text(item):
    return "".join(t.text or "" for t in item.findall("{*}t") + item.findall("{*}r/{*}t"))


def read_rows(content, sheet=SHEET):
    """Read actual cell coordinates (including sparse rows) by header, never by column order."""
    with zipfile.ZipFile(io.BytesIO(content)) as z:
        book = ET.fromstring(z.read("xl/workbook.xml"))
        node = next((x for x in book.findall(".//{*}sheet") if x.get("name") == sheet), None)
        if node is None:
            raise ValueError(f"找不到工作表 {sheet}")
        rid = next(v for k, v in node.attrib.items() if k.endswith("}id"))
        rels = ET.fromstring(z.read("xl/_rels/workbook.xml.rels"))
        target = next(e.get("Target") for e in rels if e.get("Id") == rid)
        path = posixpath.normpath(posixpath.join("xl", target)).lstrip("/")
        shared = []
        if "xl/sharedStrings.xml" in z.namelist():
            shared = [string_text(s) for s in ET.fromstring(z.read("xl/sharedStrings.xml"))]

        def value(cell):
            if cell.find("{*}f") is not None:
                raise ValueError(f"{cell.get('r')} 是公式，请先确认原值")
            t = cell.get("t")
            if t == "inlineStr":
                return string_text(cell.find("{*}is"))
            raw = cell.findtext("{*}v") or ""
            if t == "e":
                raise ValueError(f"{cell.get('r')} 含 Excel 错误")
            return shared[int(raw)] if t == "s" else raw

        root = ET.fromstring(z.read(path))
        columns = {}
        for row in root.findall("{*}sheetData/{*}row"):
            i = int(row.get("r"))
            cells = {re.sub(r"\d+$", "", c.get("r")): c for c in row.findall("{*}c")}
            if i == 1:
                labels = {c: value(cell).strip() for c, cell in cells.items()}
                for label in SOURCE:
                    match = [c for c, v in labels.items() if v == label]
                    if len(match) != 1:
                        raise ValueError(f"表头 {label} 应当恰好出现一次")
                    columns[label] = match[0]
            elif columns:
                fields = {k: value(cells[c]) if c in cells else "" for k, c in columns.items()}
                if any(s.strip() for s in fields.values()):
                    yield i, fields, columns


def build_catalog(content):
    targets, history, seen = [], [], {}
    for i, row, cols in read_rows(content):
        name = row[SOURCE[0]]
        key = norm(name)
        if not key or key in seen:
            raise ValueError(f"第 {i} 行名称为空或与第 {seen.get(key)} 行重复，请先核对清单")
        seen[key] = i
        tid = "T-" + digest(key.encode())[:20]
        targets.append(dict(target_id=tid, name=name, name_type=kind(name), row=i))
        for field in SOURCE[1:]:
            raw = row[field]
            if raw.strip():
                history.append(dict(target_id=tid, name=name, field=field, raw=raw,
                                    source="历史数据", sheet=SHEET, cell=f"{cols[field]}{i}"))
    if not targets:
        raise ValueError("未找到可用清单行")
    return {"targets": targets, "history": history}


def import_catalog(path, data):
    content = Path(path).read_bytes()
    sha = digest(content)
    base = Path(data) / "catalogs"
    base.mkdir(parents=True, exist_ok=True)
    dest = base / sha
    result = build_catalog(content)
    targets, history = result["targets"], result["history"]
    summary = dict(source_sha256=sha, sheet=SHEET, targets=len(targets), history=len(history),
                   by_type={t: sum(r["name_type"] == t for r in targets)
                            for t in sorted({r["name_type"] for r in targets})})
    if not dest.exists():
        with tempfile.TemporaryDirectory(dir=base) as temp:
            folder = Path(temp) / "snapshot"
            write_json(folder / "targets.json", targets)
            write_json(folder / "history.json", history)
            write_json(folder / "manifest.json", summary)
            write_csv(folder / "targets.csv", ["目标ID", "名称原文", "名称形式", "总表行"],
                      ([r[k] for k in ("target_id", "name", "name_type", "row")] for r in targets))
            write_csv(folder / "history.csv", ["目标ID", "名称原文", "性状", "原始单元格内容", "来源", "工作表", "单元格"],
                      ([r[k] for k in ("target_id", "name", "field", "raw", "source", "sheet", "cell")]
                       for r in history))
            folder.rename(dest)
    for key, expected in {**result, "manifest": summary}.items():
        if read_json(dest / (key + ".json")) != expected:
            raise ValueError(f"已有快照 {key} 被改动，停止切换")
    write_json(base / "active.json", {"sha256": sha})
    return summary


def active_targets(data):
    base = Path(data) / "catalogs"
    version = read_json(base / "active.json")["sha256"]
    if not re.fullmatch("[0-9a-f]{64}", version):
        raise ValueError("清单版本号无效")
    return version, read_json(base / version / "targets.json")
