"""Static checks on the DDEV Hub nginx site configuration (T03).

The ddev-router terminates TLS and joins the web container over plain HTTP, so
nginx must forward the router's ``X-Forwarded-Proto`` instead of overwriting it
with ``$scheme``. These assertions read the real file from the repository.
"""

from __future__ import annotations

import re
from pathlib import Path

NGINX_CONF = Path(__file__).resolve().parents[2] / ".ddev" / "nginx_full" / "nginx-site.conf"
MAP_BLOCK = re.compile(r"^\s*map\s+\$http_x_forwarded_proto\s+\$hub_fwd_proto\s*\{", re.MULTILINE)
PROXY_PROTO = re.compile(r"proxy_set_header\s+X-Forwarded-Proto\s+(\S+)\s*;")


def _conf() -> str:
    return NGINX_CONF.read_text(encoding="utf-8")


def test_map_block_exists_outside_server() -> None:
    conf = _conf()

    match = MAP_BLOCK.search(conf)
    assert match is not None
    assert conf.index("server {") > match.start()


def test_every_proxy_location_forwards_the_router_proto() -> None:
    values = PROXY_PROTO.findall(_conf())

    assert len(values) == 4
    assert set(values) == {"$hub_fwd_proto"}


def test_no_scheme_override_remains() -> None:
    assert "proxy_set_header X-Forwarded-Proto $scheme;" not in _conf()
