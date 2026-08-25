#!/usr/bin/env python3

import argparse
import json
import re
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse


ROOT = Path(__file__).resolve().parent
DATA_FILE = ROOT / "data" / "relationships.json"

VALID_TYPES = {
    "supplier",
    "customer",
    "partner",
    "investor_or_investee",
    "peer",
}


class QueryError(Exception):
    pass


def load_data():
    return json.loads(DATA_FILE.read_text(encoding="utf-8"))


def get_query_value(query, name, default=None):
    values = query.get(name)
    return values[0] if values else default


def parse_integer(query, name, default, minimum, maximum):
    raw_value = get_query_value(query, name, str(default))

    try:
        value = int(raw_value)
    except ValueError:
        raise QueryError(f"{name} 必须是整数")

    if not minimum <= value <= maximum:
        raise QueryError(f"{name} 必须在 {minimum} 到 {maximum} 之间")

    return value


def parse_as_of(query):
    raw_value = get_query_value(query, "as_of")

    if not raw_value:
        return None

    try:
        return date.fromisoformat(raw_value)
    except ValueError:
        raise QueryError("as_of 必须使用 YYYY-MM-DD，例如 2026-08-24")


def parse_types(query):
    raw_value = get_query_value(query, "type")

    if not raw_value:
        return None

    selected_types = {
        item.strip()
        for item in raw_value.split(",")
        if item.strip()
    }

    invalid_types = selected_types - VALID_TYPES

    if invalid_types:
        raise QueryError(
            f"不支持的关系类型：{', '.join(sorted(invalid_types))}"
        )

    return selected_types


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


def filter_relationships(data, query):
    company = get_query_value(query, "company")
    selected_types = parse_types(query)
    min_confidence = parse_integer(
        query,
        "min_confidence",
        default=0,
        minimum=0,
        maximum=100,
    )
    min_relevance = parse_integer(
        query,
        "min_relevance",
        default=0,
        minimum=0,
        maximum=100,
    )
    as_of = parse_as_of(query)

    result = []

    for record in data["relationships"]:
        if not company_matches(record, company):
            continue

        if selected_types and record["relationship_type"] not in selected_types:
            continue

        if record["confidence_score"] < min_confidence:
            continue

        if record["relevance_score"] < min_relevance:
            continue

        if as_of:
            relationship_date = date.fromisoformat(
                record["relationship_as_of"]
            )
            if relationship_date > as_of:
                continue

        result.append(record)

    return result


def relationships_payload(data, query):
    records = filter_relationships(data, query)

    page = parse_integer(query, "page", default=1, minimum=1, maximum=10000)
    page_size = parse_integer(
        query,
        "page_size",
        default=20,
        minimum=1,
        maximum=100,
    )

    start = (page - 1) * page_size
    end = start + page_size

    return {
        "total": len(records),
        "page": page,
        "page_size": page_size,
        "items": records[start:end],
    }


def graph_payload(data, query):
    records = filter_relationships(data, query)

    nodes = {
        "nvidia": {
            "id": "nvidia",
            "legal_name": data["research"]["target"]["legal_name"],
            "security_identifier": (
                data["research"]["target"]["security_identifier"]
            ),
        }
    }

    edges = []

    for record in records:
        company = record["counterparty"]
        nodes[company["id"]] = company

        edges.append(
            {
                "id": record["id"],
                "from": record["subject_id"],
                "to": record["object_id"],
                "direction": record["direction"],
                "relationship_type": record["relationship_type"],
                "confidence_score": record["confidence_score"],
                "relevance_score": record["relevance_score"],
            }
        )

    return {
        "nodes": list(nodes.values()),
        "edges": edges,
    }


class APIHandler(BaseHTTPRequestHandler):
    def send_json(self, status_code, payload):
        body = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")

        self.send_response(status_code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, status_code, message):
        self.send_json(
            status_code,
            {
                "error": {
                    "code": (
                        "invalid_parameter"
                        if status_code == 400
                        else "not_found"
                    ),
                    "message": message,
                }
            },
        )

    def do_GET(self):
        parsed = urlparse(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        try:
            if path == "/health":
                data = load_data()
                self.send_json(
                    200,
                    {
                        "status": "ok",
                        "research_cutoff": data["research"]["research_cutoff"],
                        "relationship_count": len(data["relationships"]),
                    },
                )
                return

            data = load_data()

            if path == "/v1/relationships":
                self.send_json(200, relationships_payload(data, query))
                return

            company_match = re.fullmatch(
                r"/v1/companies/([^/]+)/relationships",
                path,
            )

            if company_match:
                query["company"] = [unquote(company_match.group(1))]
                self.send_json(200, relationships_payload(data, query))
                return

            if path == "/v1/graph":
                self.send_json(200, graph_payload(data, query))
                return

            evidence_match = re.fullmatch(
                r"/v1/evidence/([^/]+)",
                path,
            )

            if evidence_match:
                relationship_id = unquote(evidence_match.group(1))

                for record in data["relationships"]:
                    if record["id"] == relationship_id:
                        self.send_json(
                            200,
                            {
                                "relationship_id": relationship_id,
                                "sources": record["sources"],
                            },
                        )
                        return

                self.send_error_json(
                    404,
                    f"找不到关系：{relationship_id}",
                )
                return

            self.send_error_json(404, "找不到这个接口。")

        except QueryError as error:
            self.send_error_json(400, str(error))

    def log_message(self, format_string, *args):
        return


def main():
    parser = argparse.ArgumentParser(
        description="启动 NVIDIA 关系研究 HTTP JSON API"
    )
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()

    if not 1 <= args.port <= 65535:
        raise SystemExit("--port 必须在 1 到 65535 之间")

    server = ThreadingHTTPServer((args.host, args.port), APIHandler)

    print(
        f"API 已启动：http://{args.host}:{args.port}\n"
        "按 Ctrl+C 停止服务。"
    )

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nAPI 已停止。")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()