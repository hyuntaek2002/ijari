"""MCP 서버를 HTTP로 직접 호출해 보는 점검용 스크립트.

python call.py                                   # 도구 목록
python call.py check_home '{"address": "..."}'   # 도구 호출
URL 환경변수로 대상 변경 (기본 http://127.0.0.1:8000/mcp)
"""
import asyncio
import json
import os
import sys

from mcp import Client


async def main():
    async with Client(os.environ.get("URL", "http://127.0.0.1:8000/mcp")) as c:
        if len(sys.argv) < 2:
            for t in (await c.list_tools()).tools:
                print(t.name, json.dumps(t.input_schema, ensure_ascii=False))
            return
        r = await c.call_tool(sys.argv[1], json.loads(sys.argv[2]))
        for part in r.content:
            print(part.text)


asyncio.run(main())
