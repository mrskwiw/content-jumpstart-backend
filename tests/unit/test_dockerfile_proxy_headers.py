"""BUGS #284: behind Render's TLS proxy, redirects pointed at http:// because uvicorn
trusted forwarded headers only from 127.0.0.1. Guard the start command."""

import json
import re
from pathlib import Path


def test_uvicorn_trusts_the_platform_proxy():
    dockerfile = (Path(__file__).resolve().parents[2] / "Dockerfile").read_text(encoding="utf-8")
    cmd = json.loads(re.search(r"^CMD (\[.*\])$", dockerfile, re.M).group(1))
    assert cmd[0] == "uvicorn"
    assert "--proxy-headers" in cmd
    assert cmd[cmd.index("--forwarded-allow-ips") + 1] == "*"


def test_https_forwarded_proto_yields_https_redirects():
    from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
    from starlette.applications import Starlette
    from starlette.responses import PlainTextResponse
    from starlette.routing import Route
    from starlette.testclient import TestClient

    app = Starlette(routes=[Route("/items/", lambda r: PlainTextResponse("ok"))])
    client = TestClient(ProxyHeadersMiddleware(app, trusted_hosts="*"))
    resp = client.get("/items", headers={"x-forwarded-proto": "https"}, follow_redirects=False)
    assert resp.status_code == 307
    assert resp.headers["location"].startswith("https://")
