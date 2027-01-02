"""离线检查自备题目、运行回执和逐轮 Trace。只有显式选择本地题库才加载冻结材料。"""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT / "eval"), str(ROOT / "src")]

from verifier import Verifier
from verifier.graders.state import compare
from verifier.schema import CaseBank, digest, parse_json, require, validate_comparison
from verifier.trace import summarize


def read(path):
    return parse_json(path.read_bytes())


def evaluation_version(definition):
    """判分版本和运行版本分别记录，缺少完整应用时只计算本次可用文件。"""
    scripts = [Path(__file__), *sorted((ROOT / "eval/verifier").rglob("*.py"))]
    for path in ("src/finance_agent/agent/state.py", "src/finance_agent/replies.py"):
        if (ROOT / path).is_file():
            scripts.append(ROOT / path)
    files = {p.relative_to(ROOT).as_posix(): sha256(p.read_bytes()).hexdigest() for p in scripts}
    return {"definition_sha256": sha256(definition.read_bytes()).hexdigest() if definition else None,
            "verifier_sha256": digest(files)}


def verify_suite(root, definition):
    """旧断言只复核所列字段。未附最终响应时，交付证据不足不能当作零卡。"""
    results = []
    cases = read(definition)
    require(isinstance(cases, list) and cases and len({c["id"] for c in cases}) == len(cases), "套件为空或题号重复")
    for case in cases:
        require(case["turns"], "缺少待复核轮次")
        for number, step in enumerate(case["turns"], 1):
            require(isinstance(step.get("expect"), dict), "每轮都需要实际断言")
            validate_comparison(step["expect"], f"{case['id']}.turns.{number}.expect")
    for case in cases:
        reports, mismatches = [], []
        for step in case["turns"]:
            report = summarize(root, step["session"], step.get("response"))
            reports.append(report)
            for field, expected in step["expect"].items():
                require(field in report, f"未知的检查字段 {field}")
                actual = report[field]
                mark = "unknown" if actual is None else compare(actual, expected, field)
                if mark != "pass":
                    mismatches.append({"session": step["session"], "field": field,
                                       "expected": expected, "actual": actual, "status": mark})
        results.append({"id": case["id"], "description": case["description"], "passed": not mismatches,
                        "mismatches": mismatches, "manual_check": case["manual_check"], "turns": reports})
    return {"passed": all(case["passed"] for case in results), "cases": results,
            "evaluation_version": evaluation_version(definition)}


def _dataset(args):
    document = read(args.dataset)
    bank = CaseBank([document])
    cases = document["cases"]
    require(set(args.case) <= bank.cases.keys() and len(args.case) == len(set(args.case)), "重复或未知题号")
    ids = [c["id"] for c in cases if (not args.case or c["id"] in args.case)
           and (not args.ability or args.ability in c["metadata"].get("abilities", []))
           and (not args.scene or c["metadata"].get("scene") == args.scene)]
    require(ids, "当前筛选没有命中任何题目")
    if not args.records:
        require(not args.reviews and not args.check, "按项评测或提交评语需要运行记录")
        return {"dataset": document["name"], "cases": [
            dict(id=c["id"], sha256=digest(c), checks=[item["id"] for item in c["evaluation"]["checks"]])
            for c in cases if c["id"] in ids]}, 0
    rows = read(args.records)
    reviews = read(args.reviews) if args.reviews else {}
    records = rows if isinstance(rows, list) else [rows]
    report = Verifier().verify_groups(bank, records, ids=ids, reviews=reviews, checks=args.check)[document["name"]]
    report["evaluation_version"] = evaluation_version(args.dataset)
    return report, int(report["counts"]["pass"] != report["total"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    choice = parser.add_mutually_exclusive_group()
    choice.add_argument("--session")
    choice.add_argument("--suite", type=Path)
    choice.add_argument("--dataset", type=Path, help="V2 题库，默认只做契约检查")
    parser.add_argument("--case", action="append", default=[], help="单题或多个题号")
    parser.add_argument("--ability", help="按能力标签筛选 V2 题目")
    parser.add_argument("--scene", help="按场景筛选 V2 题目")
    parser.add_argument("--records", type=Path, help="V2 单份或多份运行记录")
    parser.add_argument("--reviews", type=Path, help="按题号提供已绑定的逐项评语")
    parser.add_argument("--check", action="append", default=[], help="单题检查项 ID，可重复，始终保留硬约束")
    parser.add_argument("--response", type=Path, help="本轮或确认后自动续办的原始服务响应")
    parser.add_argument("--baseline")
    parser.add_argument("--root", type=Path, default=ROOT, help="含 runs 目录的工作区")
    args = parser.parse_args()
    code = 0
    try:
        require(args.dataset or not (args.records or args.reviews or args.check or args.ability or args.scene),
                "V2 选项需要 --dataset")
        require(args.session or not (args.baseline or args.response), "单轮选项需要 --session")
        if args.dataset:
            output, code = _dataset(args)
        elif args.suite:
            require(not args.case, "旧断言套件请直接指定文件")
            output = verify_suite(args.root, args.suite)
            code = int(not output["passed"])
        else:
            selected = None
            if args.case or not args.session:
                require((ROOT / "eval/legacy_data.py").is_file(), "请通过 --dataset 提供题库，或用 --session 查看 Trace")
                from legacy_data import CASES, multiturn_cases, verify_files
                verify_files()
                cases = read(CASES) + multiturn_cases()
                require(len(args.case) <= 1, "旧题面入口只接受单题")
                selected = next((c for c in cases if c["id"] in args.case), None)
                require(not args.case or selected, "未知题号")
                output = [selected] if selected else cases
            if args.session:
                response = read(args.response) if args.response else None
                output = {"current": summarize(args.root, args.session, response),
                          "evaluation_version": evaluation_version(None)}
                if selected:
                    output["manual_check"] = selected
                    output["evaluation_version"]["case_sha256"] = digest(selected)
                if args.baseline:
                    output["baseline"] = summarize(args.root, args.baseline)
    except (OSError, ValueError, KeyError, TypeError) as error:
        parser.error(str(error))
    print(json.dumps(output, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
