"""Update only the web process on the Timeweb host with a separately managed MCP listener."""
from pathlib import Path
import hashlib
import json
import subprocess

COMPOSE = ("docker", "compose", "-f", "docker-compose.yml")
READER = "flow-lite-reader-zs"


def output(*args):
    return subprocess.check_output(args, stdin=subprocess.DEVNULL, text=True, timeout=240).strip()


def require(ok):
    if not ok:
        raise SystemExit("Expected the existing healthy MCP, PostgreSQL and HTTPS topology. Review before release.")


def container(name):
    data = json.loads(output("docker", "inspect", name))[0]
    require(data["State"]["Running"] and data["State"].get("Health", {}).get("Status", "healthy") == "healthy")
    return data


def snapshot():
    proxy = container(output(*COMPOSE, "ps", "-q", "nginx"))
    db = container(output(*COMPOSE, "ps", "-q", "db"))
    reader = container(READER)
    for name, service in (("flow-lite-reader-edge", proxy), ("flow-lite-reader-db", db)):
        require(all(name in c["NetworkSettings"]["Networks"] for c in (service, reader)))
    nginx = ("docker", "exec", proxy["Id"])
    config = json.loads(output(*COMPOSE, "config", "--format", "json"))["services"]
    require(output("docker", "image", "inspect", "--format", "{{.Id}}", config["nginx"]["image"]) == proxy["Image"])
    require(hashlib.sha256(Path("nginx-timeweb/default.conf").read_bytes()).hexdigest()
            == output(*nginx, "sha256sum", "/etc/nginx/conf.d/default.conf").split()[0])
    output(*nginx, "nginx", "-t")
    return (proxy["Id"], db["Id"], reader["Id"], output(*nginx, "sha256sum", "/etc/nginx/conf.d/flow-lite.conf"))


def deploy():
    before = snapshot()
    output(*COMPOSE, "up", "-d", "--no-deps", "--no-build", "--pull", "never",
           "--force-recreate", "--wait", "--wait-timeout", "180", "web")
    # Re-resolve the new web address without removing the private virtual host.
    require(snapshot() == before)
    output("docker", "exec", before[0], "nginx", "-s", "reload")
    print("Web updated. PostgreSQL, Nginx, MCP reader and private listener preserved.")


if __name__ == "__main__":
    deploy()
