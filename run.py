#!/usr/bin/env python3

import argparse
import json
import sys
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data" / "relationships.json"

VALID_TYPES = {
    "supplier",
    "customer",
    "partner",
    "investor_or_investee",
    "peer",
}


def print_json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def fail(message):
    print_json(
        {
            "error": {
                "code": "invalid_parameter",
                "message": message,
            }
        }
    )
    raise SystemExit(2)


def load_data():
    try:
        return json.loads(DATA_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        fail("找不到 data/relationships.json")
    except json.JSONDecodeError as error:
        fail(f"relationships.json 不是有效 JSON：{error.msg}")


def parse_date(value, parameter_name):
    try:
        return date.fromisoformat(value)
    except ValueError:
        fail(f"{parameter_name} 必须使用 YYYY-MM-DD，例如 2026-08-24")


def parse_types(value):
    if not value:
        return None

    relationship_types = {item.strip() for item in value.split(",") if item.strip()}
    invalid_types = relationship_types - VALID_TYPES

    if invalid_types:
        fail(f"不支持的关系类型：{', '.join(sorted(invalid_types))}")

    return relationship_types


def company_matches(record, company):
    if not company:
        return True

    query = company.strip().casefold()
    counterparty = record["counterparty"]

    candidates = {
        "nvidia",
        "nvda",
        "nvidia corporation",
        counterparty["id"].casefold(),
        counterparty["legal_name"].casefold(),
    }

    for security in counterparty["security_identifiers"]:
        candidates.add(security.casefold())
        candidates.add(security.split(":")[-1].strip().casefold())

    return query in candidates


def filter_relationships(records, args):
    selected_types = parse_types(args.type)
    as_of = parse_date(args.as_of, "--as-of") if args.as_of else None

    if not 0 <= args.min_confidence <= 100:
        fail("--min-confidence 必须在 0 到 100 之间")

    if not 0 <= args.min_relevance <= 100:
        fail("--min-relevance 必须在 0 到 100 之间")

    result = []

    for record in records:
        if not company_matches(record, args.company):
            continue

        if selected_types and record["relationship_type"] not in selected_types:
            continue

        if record["confidence_score"] < args.min_confidence:
            continue

        if record["relevance_score"] < args.min_relevance:
            continue

        if as_of:
            relationship_date = parse_date(
                record["relationship_as_of"],
                "relationship_as_of",
            )
            if relationship_date > as_of:
                continue

        result.append(record)

    return result


def run_validate(data):
    required_top_level = {"research", "scoring_method", "relationships"}

    missing = required_top_level - set(data)
    if missing:
        fail(f"数据缺少字段：{', '.join(sorted(missing))}")

    records = data["relationships"]

    if len(records) != 5:
        fail("当前快照应包含 5 条关系记录")

    found_types = {record["relationship_type"] for record in records}
    missing_types = VALID_TYPES - found_types

    if missing_types:
        fail(f"缺少关系类型：{', '.join(sorted(missing_types))}")

    for record in records:
        required_fields = {
            "id",
            "counterparty",
            "relationship_type",
            "direction",
            "status",
            "relationship_as_of",
            "confidence_score",
            "relevance_score",
            "sources",
            "confirmed_facts",
            "inferences",
            "unknowns",
        }

        missing_fields = required_fields - set(record)
        if missing_fields:
            fail(
                f"{record.get('id', '未知记录')} 缺少字段："
                f"{', '.join(sorted(missing_fields))}"
            )

        if not record["sources"]:
            fail(f"{record['id']} 至少需要一条来源")

    print_json(
        {
            "ok": True,
            "relationship_count": len(records),
            "relationship_types": sorted(found_types),
        }
    )


def run_relations(data, args):
    records = filter_relationships(data["relationships"], args)

    if args.page < 1:
        fail("--page 必须大于或等于 1")

    if not 1 <= args.page_size <= 100:
        fail("--page-size 必须在 1 到 100 之间")

    start = (args.page - 1) * args.page_size
    end = start + args.page_size

    print_json(
        {
            "total": len(records),
            "page": args.page,
            "page_size": args.page_size,
            "items": records[start:end],
        }
    )


def run_graph(data, args):
    records = filter_relationships(data["relationships"], args)

    nodes = [
        {
            "id": "nvidia",
            "legal_name": data["research"]["target"]["legal_name"],
            "security_identifier": data["research"]["target"]["security_identifier"],
        }
    ]

    seen_ids = {"nvidia"}

    for record in records:
        company = record["counterparty"]
        if company["id"] not in seen_ids:
            nodes.append(company)
            seen_ids.add(company["id"])

    edges = [
        {
            "id": record["id"],
            "from": record["subject_id"],
            "to": record["object_id"],
            "direction": record["direction"],
            "relationship_type": record["relationship_type"],
            "confidence_score": record["confidence_score"],
            "relevance_score": record["relevance_score"],
        }
        for record in records
    ]

    print_json({"nodes": nodes, "edges": edges})


def run_evidence(data, relationship_id):
    for record in data["relationships"]:
        if record["id"] == relationship_id:
            print_json(
                {
                    "relationship_id": relationship_id,
                    "sources": record["sources"],
                }
            )
            return

    fail(f"找不到关系：{relationship_id}")


def add_filter_arguments(parser):
    parser.add_argument("--company", help="公司名称、简称或证券代码")
    parser.add_argument("--type", help="关系类型，可用逗号分隔多个类型")
    parser.add_argument("--min-confidence", type=int, default=0)
    parser.add_argument("--min-relevance", type=int, default=0)
    parser.add_argument("--as-of", help="只保留不晚于该日期的关系")


def main():
    parser = argparse.ArgumentParser(
        description="查询 NVIDIA 公开资料关系快照"
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("validate", help="检查数据是否完整")

    relations_parser = subparsers.add_parser(
        "relations",
        help="查询关系",
    )
    add_filter_arguments(relations_parser)
    relations_parser.add_argument("--page", type=int, default=1)
    relations_parser.add_argument("--page-size", type=int, default=20)

    graph_parser = subparsers.add_parser(
        "graph",
        help="输出关系图数据",
    )
    add_filter_arguments(graph_parser)

    evidence_parser = subparsers.add_parser(
        "evidence",
        help="查询某条关系的来源",
    )
    evidence_parser.add_argument("--relationship", required=True)

    args = parser.parse_args()
    data = load_data()

    if args.command == "validate":
        run_validate(data)
    elif args.command == "relations":
        run_relations(data, args)
    elif args.command == "graph":
        run_graph(data, args)
    elif args.command == "evidence":
        run_evidence(data, args.relationship)


if __name__ == "__main__":
    main()