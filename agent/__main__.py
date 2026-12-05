import argparse
import asyncio
import json

from .yk_mcp import YooKassaMCPError, yk


def main():
    parser = argparse.ArgumentParser(description="Проверка подключения к MCP ЮKassa")
    parser.add_argument("command", choices=["list-tools"])
    parser.parse_args()
    try:
        schemas = asyncio.run(yk.tool_schemas())
    except YooKassaMCPError as exc:
        parser.exit(1, f"{exc}\n")
    print(json.dumps(schemas, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
