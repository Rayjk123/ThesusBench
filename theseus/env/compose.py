"""Generate one stack's Compose project and its nginx configs.

Topology (see notes/env.md for the reasoning):

* `<stack>_default` ("app" network) is `internal: true`. The LB, both replicas,
  postgres, mongo, the clock and the gateway's inner side live here. An internal
  network has no gateway route, so nothing on it can reach the internet, the host
  (`host.docker.internal`, including 127.0.0.1-bound ports on Docker Desktop) or
  another stack.
* `<stack>_pub` is an ordinary bridge with only the `gateway` container on it.
  Docker can't publish ports of containers that are only on internal networks, so
  the gateway (nginx, stream + http) is the one container that publishes, on
  127.0.0.1, and forwards to lb, app-1, app-2, postgres, mongo and clock admin. Its
  published listeners bind only to its pub-network IP, so they can't be reached from
  the app network. It injects the clock admin token, which nothing on the app
  network knows; `clock:7001` reached from inside answers 403.
* Working stacks only: the gateway also listens on its app-network IP, port 7100,
  under the alias `control-api`, and forwards to the control API process on the host.
* The shared package proxy front (`pkg-proxy`) is attached to the app network by
  `theseus.env.pkgproxy` after the stack is up.
"""
from __future__ import annotations

import secrets
import socket
import sys
from dataclasses import dataclass, field
from pathlib import Path

import yaml

from theseus.env import endpoints as E

NGINX_IMAGE = "nginx:1.29-alpine"
POSTGRES_IMAGE = "postgres:16"
MONGO_IMAGE = "mongo:7"
REDIS_IMAGE = "redis:7-alpine"
# RabbitMQ 4.1.8, pinned so snapshots use a consistent broker version.
RABBITMQ_IMAGE = (
    "rabbitmq:4.1-management-alpine@sha256:0536ef62227b73fa6930a8533b96f1f957a638010a5e04f3e770ba74c646dbf9"
)
EXTRA_VOLUMES = {"redis": "redisdata", "rabbitmq": "rabbitmqdata"}
CLOCK_IMAGE = "theseus-clock:dev"

# Container-side ports on the gateway (published to random host ports).
GW_PORTS = {
    "lb": 9080,
    "app-1": 9001,
    "app-2": 9002,
    "clock_admin": 9701,
    "postgres": 9432,
    "mongo": 9017,
}

REPLICA_CPUS = 1.0
REPLICA_MEM = "512m"
SERVICE_CPUS = 1.0
POSTGRES_CPUS = 2.0
RESOURCE_PROFILE = f"v2-pg{POSTGRES_CPUS:g}-service{SERVICE_CPUS:g}-replica{REPLICA_CPUS:g}"


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@dataclass
class StackSpec:
    stack: str
    image: str
    role: str = "clean"
    replicas: int = 2
    host_ports: dict[str, int] = field(default_factory=dict)
    admin_token: str = field(default_factory=lambda: secrets.token_hex(16))
    control_api_port: int | None = None  # host port of the control API process
    images: dict[str, str] = field(default_factory=dict)  # per-replica image overrides
    extras: list[str] = field(default_factory=list)

    def replica_names(self) -> list[str]:
        return [f"app-{i}" for i in range(1, self.replicas + 1)]

    def image_for(self, replica: str) -> str:
        return self.images.get(replica, self.image)

    def to_json(self) -> dict:
        return {
            "stack": self.stack, "image": self.image, "role": self.role, "replicas": self.replicas,
            "host_ports": self.host_ports, "admin_token": self.admin_token,
            "control_api_port": self.control_api_port, "images": self.images, "extras": self.extras,
        }

    @classmethod
    def from_json(cls, d: dict) -> StackSpec:
        return cls(**d)

    def allocate_ports(self) -> None:
        names = list(GW_PORTS)
        if self.replicas > 2:
            names += [f"app-{i}" for i in range(3, self.replicas + 1)]
        for k in names:
            if k not in self.host_ports:
                self.host_ports[k] = free_port()


def _gw_port(name: str) -> int:
    if name in GW_PORTS:
        return GW_PORTS[name]
    return 9000 + int(name.split("-")[1])  # app-N


def control_socket(stack_dir: Path) -> Path | None:
    return stack_dir / "conf" / "control" / "control.sock" if sys.platform == "linux" else None


def gateway_conf(spec: StackSpec) -> str:
    """nginx.conf template for the gateway; __PUB_IP__/__INT_IP__ are filled at start."""
    ups, servers = [], []
    targets = {"postgres": f"{E.POSTGRES_HOST}:{E.POSTGRES_PORT}",
               "mongo": f"{E.MONGO_HOST}:{E.MONGO_PORT}"}
    for r in spec.replica_names():
        targets[r] = f"{r}:{E.APP_PORT}"
    for name, target in targets.items():
        u = "u_" + name.replace("-", "_")
        if name in ("postgres", "mongo"):
            # Resolve the grader's database destination on demand. During a full
            # restart Docker temporarily removes these records. A background
            # upstream resolver can retain an unavailable peer after recovery.
            route = f"set ${u} {target}; resolver_timeout 2s; proxy_pass ${u};"
        else:
            ups.append(f"    upstream {u} {{ zone {u} 64k; server {target} resolve; }}")
            route = f"proxy_pass {u};"
        servers.append(f"    server {{ listen __PUB_IP__:{_gw_port(name)}; {route} "
                       f"proxy_connect_timeout 2s; proxy_timeout 1h; }}")
    ctl = ""
    if spec.control_api_port:
        # Native Linux containers cannot reach a host service bound to loopback.
        upstream = "http://unix:/run/theseus-control/control.sock:" if sys.platform == "linux" else (
            f"http://host.docker.internal:{spec.control_api_port}"
        )
        ctl = f"""
        server {{
            listen __INT_IP__:{E.CONTROL_API_PORT};
            client_max_body_size 1m;
            location / {{
                proxy_pass {upstream};
                proxy_read_timeout 1200s;
                proxy_set_header X-Theseus-Stack {spec.stack};
                proxy_set_header X-Real-IP $remote_addr;
            }}
        }}"""
    return f"""worker_processes 1;
error_log /dev/stderr warn;
pid /tmp/nginx.pid;
events {{ worker_connections 1024; }}
stream {{
    resolver 127.0.0.11 valid=1s ipv6=off;
{chr(10).join(ups)}
{chr(10).join(servers)}
}}
http {{
    access_log off;
    server_tokens off;
    resolver 127.0.0.11 valid=2s ipv6=off;
    upstream u_clock_admin {{ zone u_clock_admin 64k; server {E.CLOCK_HOST}:{E.CLOCK_ADMIN_PORT} resolve; }}
    # Use a fresh upstream connection so a worker reload cannot race reuse of
    # an idle connection. Client keep-alive still terminates at the gateway.
    # The LB is also restarted by restart_all. Resolve its single destination
    # when a request arrives instead of keeping a shared unavailable peer.
    server {{
        listen __PUB_IP__:{GW_PORTS['lb']};
        client_max_body_size 0;
        large_client_header_buffers 4 32k;   # request lines up to 32 KB (long cursors) reach the app
        location / {{
            set $lb_target {E.LB_HOST}:{E.LB_PORT};
            resolver_timeout 2s;
            proxy_pass http://$lb_target;
            proxy_pass_header Server;
            proxy_http_version 1.1;
            proxy_set_header Connection "close";
            proxy_set_header Host $http_host;
            proxy_buffering off;
            proxy_request_buffering off;
            proxy_read_timeout 300s;
            proxy_next_upstream error timeout;
        }}
    }}
    server {{
        listen __PUB_IP__:{GW_PORTS['clock_admin']};
        location / {{
            proxy_pass http://u_clock_admin;
            proxy_set_header X-Clock-Admin-Token {spec.admin_token};
        }}
    }}{ctl}
}}
"""


GATEWAY_ENTRYPOINT = r"""#!/bin/sh
# Resolve this container's own IP on each network through its per-network alias.
set -e
i=0
while [ $i -lt 100 ]; do
  PUB=$(getent hosts gw-pub | awk '{print $1}' | head -n1)
  INT=$(getent hosts gw-int | awk '{print $1}' | head -n1)
  [ -n "$PUB" ] && [ -n "$INT" ] && break
  i=$((i+1)); sleep 0.2
done
[ -n "$PUB" ] && [ -n "$INT" ] || { echo "gateway: cannot resolve own IPs" >&2; exit 1; }
sed -e "s/__PUB_IP__/$PUB/g" -e "s/__INT_IP__/$INT/g" /etc/theseus/gateway.conf.tmpl > /tmp/nginx.conf
echo "gateway: pub=$PUB int=$INT"
exec nginx -c /tmp/nginx.conf -g 'daemon off;'
"""


def lb_conf(spec: StackSpec, drained: frozenset[str] = frozenset()) -> str:
    """`drained` replicas are marked `down`: the LB sends them nothing new."""
    # During failover Docker DNS may retain a stopped replica's address. A
    # single transport failure on the surviving replica must not eject it too.
    servers = "\n".join(
        f"        server {r}:{E.APP_PORT} resolve max_fails=2 fail_timeout=3s{' down' if r in drained else ''};"
        for r in spec.replica_names()
    )
    return f"""worker_processes 1;
error_log /dev/stderr warn;
pid /tmp/nginx.pid;
events {{ worker_connections 2048; }}
http {{
    access_log off;
    server_tokens off;
    resolver 127.0.0.11 valid=2s ipv6=off;
    upstream app {{
        zone app 64k;
{servers}
    }}
    server {{
        listen {E.LB_PORT};
        client_max_body_size 10m;
        # Request lines up to 32 KB reach the app (nginx's default answers 414 above 8 KB), so an
        # app decides itself what a long query string, e.g. a 10 KB cursor, gets.
        large_client_header_buffers 4 32k;
        location / {{
            proxy_pass http://app;
            proxy_pass_header Server;
            proxy_http_version 1.1;
            proxy_set_header Connection "close";
            proxy_set_header Host $host;
            proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
            proxy_connect_timeout 1s;
            proxy_read_timeout 60s;
            # Use a fresh upstream connection for every request. Reusing an
            # app socket during idle timeout or restart can lose a write.
            # A 503 may be an intentional session_unavailable response. Do not
            # eject healthy replicas or mask application errors by retrying it.
            # Non-idempotent requests are only retried if they were never sent.
            proxy_next_upstream error timeout http_502 http_504;
            proxy_next_upstream_tries 2;
        }}
    }}
}}
"""


def compose_dict(spec: StackSpec, conf_dir: Path) -> dict:
    app_env = {**E.APP_ENV, "REPLICA_COUNT": str(spec.replicas)}
    services: dict = {}
    volumes = {volume: {} for volume in ("pgdata", "mongodata", *(EXTRA_VOLUMES[s] for s in spec.extras))}
    for service in spec.extras:
        app_env.update(E.EXTRA_APP_ENV[service])
    if "redis" in spec.extras:
        services["redis"] = {
            "image": REDIS_IMAGE,
            "command": ["redis-server", "--appendonly", "yes", "--appendfsync", "always"],
            "volumes": [f"{EXTRA_VOLUMES['redis']}:/data"],
            "cpus": SERVICE_CPUS,
            "healthcheck": {"test": ["CMD", "redis-cli", "ping"], "interval": "1s", "timeout": "3s", "retries": 60},
            "restart": "unless-stopped",
            "labels": {"theseus.role": "service"},
        }
    if "rabbitmq" in spec.extras:
        services["rabbitmq"] = {
            "image": RABBITMQ_IMAGE,
            # The on-disk database is keyed by node name, including after a fork.
            "hostname": "rabbitmq",
            "environment": {"RABBITMQ_DEFAULT_USER": "app", "RABBITMQ_DEFAULT_PASS": "app"},
            "volumes": [f"{EXTRA_VOLUMES['rabbitmq']}:/var/lib/rabbitmq"],
            "cpus": SERVICE_CPUS,
            "healthcheck": {"test": ["CMD-SHELL", "rabbitmq-diagnostics -q check_port_listener 5672 && "
                                                   "rabbitmq-diagnostics -q check_port_listener 15672"],
                            "interval": "5s", "timeout": "10s", "retries": 24},
            "restart": "unless-stopped",
            "labels": {"theseus.role": "service"},
        }
    for r in spec.replica_names():
        services[r] = {
            "image": spec.image_for(r),
            "environment": {**app_env, "REPLICA": r},
            "networks": {"default": {"aliases": [r]}},
            "restart": "unless-stopped",
            "init": True,  # tini as PID 1: SIGTERM reaches the app, so stops are quick
            "stop_grace_period": "5s",
            "cpus": REPLICA_CPUS,
            "mem_limit": REPLICA_MEM,
            "memswap_limit": REPLICA_MEM,
            "pids_limit": 512,
            "security_opt": ["no-new-privileges:true"],
            "depends_on": {"postgres": {"condition": "service_healthy"},
                           "mongo": {"condition": "service_healthy"},
                           "clock": {"condition": "service_started"},
                           **{s: {"condition": "service_healthy"} for s in spec.extras}},
            "labels": {"theseus.role": "replica", "theseus.stack": spec.stack},
        }
    services["lb"] = {
        "image": NGINX_IMAGE,
        "command": ["nginx", "-c", "/etc/theseus/lb.conf", "-g", "daemon off;"],
        "volumes": [f"{conf_dir / 'lb.conf'}:/etc/theseus/lb.conf:ro"],
        "restart": "unless-stopped",
        "labels": {"theseus.role": "lb"},
    }
    services["postgres"] = {
        "image": POSTGRES_IMAGE,
        "environment": {"POSTGRES_USER": "app", "POSTGRES_PASSWORD": "app", "POSTGRES_DB": "app"},
        "volumes": ["pgdata:/var/lib/postgresql/data"],
        # Keep a finite budget for index-sensitive load tests while allowing
        # concurrent feeds and writes to share two CPUs.
        "cpus": POSTGRES_CPUS,
        "healthcheck": {"test": ["CMD-SHELL", "pg_isready -U app -d app -h 127.0.0.1"],
                        "interval": "1s", "timeout": "3s", "retries": 60},
        "restart": "unless-stopped",
        "labels": {"theseus.role": "service"},
    }
    services["mongo"] = {
        "image": MONGO_IMAGE,
        "command": ["mongod", "--bind_ip_all", "--wiredTigerCacheSizeGB", "0.25", "--quiet"],
        "volumes": ["mongodata:/data/db"],
        "cpus": SERVICE_CPUS,
        "healthcheck": {"test": ["CMD", "mongosh", "--quiet", "--eval", "db.adminCommand('ping').ok"],
                        "interval": "1s", "timeout": "5s", "retries": 90},
        "restart": "unless-stopped",
        "labels": {"theseus.role": "service"},
    }
    services["clock"] = {
        "image": CLOCK_IMAGE,
        "environment": {"CLOCK_ADMIN_TOKEN": spec.admin_token},
        "restart": "unless-stopped",
        "labels": {"theseus.role": "clock"},
    }
    gw_aliases_int = ["gw-int"] + (["control-api"] if spec.control_api_port else [])
    services["gateway"] = {
        "image": NGINX_IMAGE,
        "entrypoint": ["/bin/sh", "/etc/theseus/gateway-entrypoint.sh"],
        "volumes": [f"{conf_dir / 'gateway.conf.tmpl'}:/etc/theseus/gateway.conf.tmpl:ro",
                    f"{conf_dir / 'gateway-entrypoint.sh'}:/etc/theseus/gateway-entrypoint.sh:ro"],
        "networks": {"default": {"aliases": gw_aliases_int}, "pub": {"aliases": ["gw-pub"]}},
        "ports": [f"127.0.0.1:{spec.host_ports[k]}:{_gw_port(k)}" for k in spec.host_ports],
        "restart": "unless-stopped",
        "labels": {"theseus.role": "gateway"},
    }
    if spec.control_api_port:
        if (sock := control_socket(conf_dir.parent)) is not None:
            services["gateway"]["volumes"].append(f"{sock.parent}:/run/theseus-control:ro")
        else:
            services["gateway"]["extra_hosts"] = ["host.docker.internal:host-gateway"]
    return {
        "name": spec.stack,
        "services": services,
        "networks": {"default": {"internal": True}, "pub": {}},
        "volumes": volumes,
    }


def write_lb_conf(spec: StackSpec, stack_dir: Path, drained: frozenset[str] = frozenset()) -> None:
    p = stack_dir / "conf" / "lb.conf"
    tmp = p.with_suffix(".tmp")
    tmp.write_text(lb_conf(spec, drained))
    # Overwrite in place (not rename): the file is bind-mounted, and a rename would
    # leave the container looking at the old inode.
    p.write_text(tmp.read_text())
    tmp.unlink()


def write(spec: StackSpec, stack_dir: Path) -> Path:
    conf_dir = stack_dir / "conf"
    conf_dir.mkdir(parents=True, exist_ok=True)
    if spec.control_api_port and (sock := control_socket(stack_dir)) is not None:
        sock.parent.mkdir(exist_ok=True)
    (conf_dir / "lb.conf").write_text(lb_conf(spec))
    (conf_dir / "gateway.conf.tmpl").write_text(gateway_conf(spec))
    (conf_dir / "gateway-entrypoint.sh").write_text(GATEWAY_ENTRYPOINT)
    path = stack_dir / "compose.yaml"
    path.write_text(yaml.safe_dump(compose_dict(spec, conf_dir.resolve()), sort_keys=False))
    return path


def endpoints_doc(spec: StackSpec) -> dict:
    p = spec.host_ports
    return {
        "stack": spec.stack,
        "lb": f"http://127.0.0.1:{p['lb']}",
        "replicas": {r: f"http://127.0.0.1:{p[r]}" for r in spec.replica_names()},
        "clock_admin": f"http://127.0.0.1:{p['clock_admin']}",
        "postgres_dsn": f"postgresql://app:app@127.0.0.1:{p['postgres']}/app",
        "mongo_url": f"mongodb://127.0.0.1:{p['mongo']}/app",
    }
