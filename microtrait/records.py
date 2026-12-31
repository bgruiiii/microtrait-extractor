"""每条观测独立保留。表头顺序就是 0/1/2/3/4/5/8 七块。"""
import json
import re
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

from .catalog import norm
from .files import digest, read_json, write_csv, write_json

BLOCKS = {
    0: "记录ID DOI/PMID 年份+期刊 数据位置 获取方式 提取日期+提取人 全文可得性".split(),
    1: "物种原名 标准化名 菌株号 收藏库编号 基因组序列号 革兰氏染色 分离来源+形态尺寸".split(),
    2: "培养基 培养温度 生长阶段/收菌时机 收获洗涤方法 样品形态 制样至测量间隔".split(),
    3: "水接触角及类型 接触角测法 其他液体接触角 γLW γ+ γ− γAB γtotal 菌苔制备/干燥法 接触角n及SD/SE".split(),
    4: "ζ值 测量pH 测量介质及离子强度和盐种 测量温度 仪器与方法 电泳迁移率 ζ的n及SD ζ–pH系列及IEP".split(),
    5: "方法名 烃种类 结果值及单位 操作参数 CSH的n及SD 作者分类及阈值原文".split(),
    8: "记录等级 冲突标志 存疑点 study_ID 复核标记".split(),
}
COLUMNS = sum(BLOCKS.values(), [])
COMMON = ["DOI/PMID", "年份+期刊"] + [k for k in BLOCKS[1] if k != "标准化名"] + BLOCKS[2]
GROUPS = {"contact": BLOCKS[3], "zeta": BLOCKS[4], "csh": BLOCKS[5]}
OUTCOMES = {"contact": [BLOCKS[3][i] for i in (0, 2, 3, 4, 5, 6, 7)],
            "zeta": ["ζ值", "电泳迁移率", "ζ–pH系列及IEP"],
            "csh": ["结果值及单位", "作者分类及阈值原文"]}
MEDIUM = BLOCKS[4][2]
REVIEW = ["记录ID", "目标ID", "物种原名", "类型", "身份状态", "处理", "记录等级", "存疑点", "复核标记"]
MISSING = {"", "无", "未报告", "缺失", "未知", "不详", "未给出", "未说明", "n/a", "na",
           "nr", "n.r.", "none", "unknown", "null", "not reported", "不适用", "-", "—"}


def canonical(text):
    # Do not normalize signs, case, decimals or superscript units in evidence.
    return " ".join(text.split())


def check_evidence(fields, typ, pages):
    values, issues, locations = {}, [], []
    if not isinstance(fields, dict):
        return {}, ["缺少字段对象"], []
    for key, item in fields.items():
        if key not in COMMON + GROUPS.get(typ, []):
            issues.append(f"未知字段或跨类别字段 {key}")
            continue
        if not isinstance(item, dict):
            issues.append(f"{key} 格式错误")
            continue
        value, source, quote = [item.get(k) for k in ("value", "source", "quote")]
        if not isinstance(value, str) or norm(value) in MISSING:
            issues.append(f"{key} 缺有效原值")
            continue
        values[key] = value
        if not isinstance(source, str) or source not in pages:
            issues.append(f"{key} 来源编号错误")
            continue
        locations.append(source)
        if item.get("visual"):
            issues.append(f"{key} 读图需复核")
        if not isinstance(quote, str) or not quote.strip() or canonical(quote) not in canonical(pages[source]):
            issues.append(f"{key} 引文未定位")
        else:
            # '5' must not match '15', and '20' must not match '−20' or '20.5'.
            raw = canonical(value)
            before = r"(?<![\d.+−-])" if raw[0].isdigit() else ""
            after = r"(?!\d|\.\d)" if raw[-1].isdigit() else ""
            if not re.search(before + re.escape(raw) + after, canonical(quote)):
                issues.append(f"{key} 数值或原文不符")
    return values, issues, list(dict.fromkeys(locations))


def record_id(meta, row, index):
    raw = json.dumps([meta["study_id"], meta["files"], row], sort_keys=True, ensure_ascii=False)
    return "R-" + digest(raw.encode())[:18] + f"-{index}"


def review_decision(decision, by_id):
    if not isinstance(decision, dict):
        raise ValueError("复核决定必须为对象")
    if not decision:
        return
    allowed = {"reviewer", "reference", "target_id", "exclude", "genome", "conditions_complete"}
    if set(decision) - allowed:
        raise ValueError("复核决定有未知字段")
    for k in ["reviewer", "reference", "target_id", "genome"]:
        if k in decision or k in ("reviewer", "reference"):
            if not isinstance(decision.get(k), str) or norm(decision[k]) in MISSING:
                raise ValueError(f"复核决定需要 {k}")
    for k in ["exclude", "conditions_complete"]:
        if k in decision and type(decision[k]) is not bool:
            raise ValueError(f"{k} 必须为布尔值")
    if "target_id" in decision and decision["target_id"] not in by_id:
        raise ValueError("审核指向清单外目标")


def check(run, data, operator, access="未知"):
    run = Path(run)
    if not (run / "manifest.json").is_file():
        raise ValueError("请指定 prepare 输出的运行目录")
    out = run / "checked"
    # An interrupted or failed recheck must not silently validate a previous export.
    write_json(out / "status.json", {"complete": False})
    meta = read_json(run / "manifest.json")
    pages = read_json(run / "blocks.json")
    if digest(json.dumps(pages, sort_keys=True).encode()) != meta["blocks_sha256"]:
        raise ValueError("证据文本已改变，请核对原件")
    if digest(json.dumps(meta, sort_keys=True).encode())[:16] != run.name:
        raise ValueError("运行目录与清单不匹配")
    version = meta["catalog"]
    if not re.fullmatch("[0-9a-f]{64}", version):
        raise ValueError("清单版本不合法")
    targets = read_json(Path(data) / "catalogs" / version / "targets.json")
    by_id = {r["target_id"]: r for r in targets}
    by_name = {norm(t["name"]): t for t in targets}
    payload = read_json(run / "response.json")
    if not isinstance(payload, dict) or not isinstance(payload.get("records"), list):
        raise ValueError("response.json 需要 records 数组")
    decisions = read_json(run / "decisions.json") if (run / "decisions.json").exists() else {}
    if not isinstance(decisions, dict):
        raise ValueError("decisions.json 需要按记录ID组织")
    records = []
    seen = Counter()
    groups = defaultdict(list)
    stamp = datetime.now(timezone.utc).date().isoformat() + " / " + operator
    for raw in payload["records"]:
        key = json.dumps(raw, sort_keys=True)
        seen[key] += 1
        rid = record_id(meta, raw, seen[key])
        decision = decisions.get(rid, {})
        review_decision(decision, by_id)
        item = raw if isinstance(raw, dict) else {}
        typ, fields = item.get("type"), item.get("fields")
        typ = typ if isinstance(typ, str) else ""
        v, issues, loc = check_evidence(fields, typ, pages)
        name = v.get("物种原名", "")
        target = by_name.get(norm(name))
        if decision.get("target_id"):
            target = by_id[decision["target_id"]]
            identity = "人工归属"
        elif target and target["name_type"] == "种名形式":
            identity = "名称命中"
        elif target:
            identity = target["name_type"]
            issues.append("属级或占位名称需人工核实")
        else:
            identity = "未命中"
            issues.append("清单未命中，可能为别名或清单外")
        tid = target["target_id"] if target else ""
        if not name:
            issues.append("缺原文物种名")
        if typ not in GROUPS or not any(k in v for k in OUTCOMES.get(typ, [])):
            issues.append("缺可识别测量结果")
        invalid = typ == "zeta" and ("测量pH" not in v or MEDIUM not in v)
        if invalid:
            issues.append("ζ 缺测量pH或介质，当前无效")
        if typ == "csh" and "结果值及单位" in v:
            if "方法名" not in v:
                issues.append("CSH 缺方法")
            elif re.search(r"\b[MB]ATH\b", v["方法名"], re.I) and "烃种类" not in v:
                issues.append("缺烃种类")
        if decision.get("genome"):
            if v.get("基因组序列号") and v["基因组序列号"] != decision["genome"]:
                issues.append("外部编号与原文不一致，保留双方")
            else:
                v["基因组序列号"] = decision["genome"]
        strain = v.get("菌株号") or v.get("收藏库编号")
        # No automatically inferred accession, class A or training-set inclusion.
        qualitative = typ == "csh" and "结果值及单位" not in v
        condition_keys = BLOCKS[2] + {
            "contact": ["接触角测法", "菌苔制备/干燥法"],
            "zeta": ["测量pH", MEDIUM],
            "csh": ["方法名", "操作参数"],
        }.get(typ, [])
        has_context = any(k in v for k in condition_keys)
        grade = "C" if (not strain or not has_context or qualitative or access == "仅摘要") else "B"
        if not issues and grade == "B" and decision.get("conditions_complete") and decision.get("genome"):
            grade = "A"
        state = "排除" if decision.get("exclude") else "无效" if invalid else "待核" if issues else "清单内"
        if not decision and int(digest(rid.encode())[:8], 16) % 10 == 0:
            review = "抽查"
        else:
            review = "已人工标记" if decision else "未抽中"
        if issues and state != "排除":
            review = "待复核"
        visual = isinstance(fields, dict) and any(isinstance(f, dict) and f.get("visual")
                                                  for f in fields.values())
        row = {k: v.get(k, "") for k in COLUMNS}
        row.update({"记录ID": rid, "数据位置": " | ".join(loc), "获取方式": "图像待核" if visual else "文档转录",
                    "提取日期+提取人": stamp, "全文可得性": access, "记录等级": grade,
                    "冲突标志": "未判定", "存疑点": " | ".join(issues), "study_ID": meta["study_id"],
                    "复核标记": review})
        detail = dict(target_id=tid, identity=identity, type=typ, status=state, row=row,
                      original=raw, decision=decision)
        records.append(detail)
        if tid and strain and state != "排除":
            groups[(tid, norm(strain), typ)].append(detail)
    unused = set(decisions) - {d["row"]["记录ID"] for d in records}
    if unused:
        raise ValueError(f"复核决定无法对应当前回复，请核对 {sorted(unused)}")
    for group in groups.values():
        for detail in group:
            detail["row"]["冲突标志"] = "同株多条，条件待比对" if len(group) > 1 else "未发现同组多条"

    # New evidence only. Historical observations are intentionally never read here.
    results = {"paper": meta, "notes": payload.get("notes", []), "counts": dict(Counter(
        d["status"] for d in records)), "records": records}
    write_csv(out / "literature.csv", COLUMNS,
              ([d["row"][k] for k in COLUMNS] for d in records if d["status"] == "清单内"))
    write_csv(out / "review.csv", REVIEW,
              ([d["row"]["记录ID"], d["target_id"], d["row"]["物种原名"], d["type"],
                d["identity"], d["status"], d["row"]["记录等级"], d["row"]["存疑点"],
                d["row"]["复核标记"]] for d in records))
    write_json(out / "audit.json", results)
    write_json(out / "status.json", {"complete": True, "counts": results["counts"],
                                     "response_sha256": digest((run / "response.json").read_bytes())})
    return results
