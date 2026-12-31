"""python -m microtrait --help"""
import argparse
import json
import sys
from pathlib import Path

from .catalog import import_catalog
from .documents import extract, prepare
from .records import check


def parser():
    p = argparse.ArgumentParser(description="微生物性状文献转录与复核。只有 extract 命令调用外部模型。")
    p.add_argument("--data", type=Path, default=Path("data"), help="本地数据目录，默认 data")
    subs = p.add_subparsers(dest="action", required=True)
    init = subs.add_parser("init", help="只读导入物种清单和历史单元格")
    init.add_argument("workbook", type=Path)
    for command, help_text in [
        ("prepare", "本地准备每篇文献的模型输入，不联网"),
        ("extract", "将指定论文内容发送至所配模型并检查结果"),
        ("check", "本地核对运行目录中的 response.json 并导出"),
    ]:
        sub = subs.add_parser(command, help=help_text)
        sub.add_argument("folders", type=Path, nargs="+", help="运行目录" if command == "check" else "每篇论文一个目录")
        if command == "extract":
            sub.add_argument("--model", required=True, help="兼容 OpenAI Chat Completions 的模型名")
            sub.add_argument("--images", action="store_true", help="另附全部 PDF 页面图像，需要视觉模型")
        if command in ("extract", "check"):
            sub.add_argument("--operator", default="未登记", help="记录提取人")
            sub.add_argument("--access", choices=["OA", "订阅", "仅摘要", "未知"], default="未知")
    return p


def main(argv=None):
    args = parser().parse_args(argv)
    if args.action == "init":
        try:
            summary = import_catalog(args.workbook, args.data)
            print(json.dumps(summary, indent=2, ensure_ascii=False))
            print(args.data / "catalogs" / summary["source_sha256"])
            return 0
        except Exception as e:
            print(f"导入失败：{e}", file=sys.stderr)
            return 1
    failed = False
    for folder in args.folders:
        try:
            run = folder if args.action == "check" else prepare(folder, args.data)
            print(f"运行目录 {run}")
            if args.action != "check":
                manifest = json.loads((run / "manifest.json").read_text(encoding="utf-8"))
                for warning in manifest["warnings"]:
                    print(f"提示 {warning}")
            if args.action == "prepare":
                continue
            if args.action == "extract":
                extract(folder, run, args.model, args.images)
            result = check(run, args.data, args.operator, args.access)
            print(f"共 {len(result['records'])} 条候选，{result['counts']}。详见 {run / 'checked'}")
            if result["notes"] or not result["records"]:
                print("请检查 audit.json 的 notes 和原始资料，本篇可能存在漏项。")
        except Exception as e:
            failed = True
            print(f"{folder} 处理失败：{e}", file=sys.stderr)
    return int(failed)


if __name__ == "__main__":
    sys.exit(main())
