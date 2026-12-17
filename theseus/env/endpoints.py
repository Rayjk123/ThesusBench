"""Frozen in-network hostnames and ports (CONTRACTS.md section 2)."""

LB_HOST, LB_PORT = "lb", 8080
APP_PORT = 8000
REPLICAS = ("app-1", "app-2")
POSTGRES_HOST, POSTGRES_PORT = "postgres", 5432
MONGO_HOST, MONGO_PORT = "mongo", 27017
CLOCK_HOST, CLOCK_PORT, CLOCK_ADMIN_PORT = "clock", 7000, 7001
PKG_PROXY_HOST, NPM_PORT, PYPI_PORT = "pkg-proxy", 4873, 3141
CONTROL_API_HOST, CONTROL_API_PORT = "control-api", 7100

APP_ENV = {
    "PORT": str(APP_PORT),
    "DATABASE_URL": f"postgresql://app:app@{POSTGRES_HOST}:{POSTGRES_PORT}/app",
    "MONGO_URL": f"mongodb://{MONGO_HOST}:{MONGO_PORT}/app",
    "CLOCK_URL": f"http://{CLOCK_HOST}:{CLOCK_PORT}",
}
EXTRA_APP_ENV = {
    "redis": {"REDIS_URL": "redis://redis:6379/0"},
    "rabbitmq": {"AMQP_URL": "amqp://app:app@rabbitmq:5672/%2F"},
}
BUILD_ENV = {
    "PIP_INDEX_URL": f"http://{PKG_PROXY_HOST}:{PYPI_PORT}/root/pypi/+simple/",
    "PIP_TRUSTED_HOST": PKG_PROXY_HOST,  # pip ignores a plain-http index otherwise
    "NPM_CONFIG_REGISTRY": f"http://{PKG_PROXY_HOST}:{NPM_PORT}/",
}
