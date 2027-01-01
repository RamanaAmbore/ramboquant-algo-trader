"""#108: one pair of API ports. The unit files are the source; nginx, the CLI and the docs follow them."""
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]


def _read(rel: str) -> str:
    return (ROOT / rel).read_text(encoding="utf-8")


def _unit_port(unit: str) -> str:
    return re.search(r"--port[ =](\d+)", _read(f"webhook/{unit}")).group(1)


PROD, DEV = _unit_port("ramboq_api.service"), _unit_port("ramboq_dev_api.service")


@pytest.mark.parametrize("site,port", [("ramboq.com", PROD), ("dev.ramboq.com", DEV)])
def test_nginx_proxies_to_the_unit_port(site, port):
    ports = set(re.findall(r"proxy_pass http://127\.0\.0\.1:(\d+)", _read(f"etc/nginx/sites-available/{site}")))
    assert ports - {"9001"} == {port}  # 9001 is the deploy webhook listener


def test_persistence_cli_uses_the_unit_ports():
    src = _read("scripts/persistence_mode.py")
    assert re.search(rf"_API_PORT_PROD = {PROD}\b", src)
    assert re.search(rf"_API_PORT_DEV\s+= {DEV}\b", src)


@pytest.mark.parametrize("rel", ["README.md", "docs/DESIGN_GUIDE.md", "docs/deployment.md",
                                 "webhook/deploy.sh", "webhook/initial_deploy.sh",
                                 "scripts/persistence_mode.py"])
def test_no_file_names_the_retired_ports(rel):
    # CLAUDE.md's deployment table is changed only with the admin's approval, so it is not listed.
    assert not re.findall(r"\b850[23]\b", _read(rel)), f"{rel}: the API listens on {PROD}/{DEV}"
