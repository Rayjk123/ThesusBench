"""Stage-dependent service configuration and production data lifecycle."""

import json
import shutil

import pytest

from theseus.env import api, compose, dockercli, stack
from theseus.env.endpoints import EXTRA_APP_ENV
from theseus.orchestrator.infra import harness_infra

from .conftest import new_stack_name


@pytest.mark.parametrize("extras", [(), ("redis",), ("redis", "rabbitmq")])
def test_optional_service_configuration(tmp_path, extras):
    spec = compose.StackSpec("test-optional-services", "sample:v1", extras=list(extras))
    assert compose.StackSpec.from_json(spec.to_json()).extras == list(extras)
    compose_doc = compose.compose_dict(spec, tmp_path)
    docs = harness_infra(extras)
    assert "REPLICA_COUNT" in docs
    assert compose_doc["services"]["app-1"]["environment"]["REPLICA_COUNT"] == "2"
    for service, env in EXTRA_APP_ENV.items():
        enabled = service in extras
        assert (service in compose_doc["services"]) == enabled
        assert (compose.EXTRA_VOLUMES[service] in compose_doc["volumes"]) == enabled
        for replica in spec.replica_names():
            app = compose_doc["services"][replica]
            if enabled:
                assert app["depends_on"][service] == {"condition": "service_healthy"}
            else:
                assert service not in app["depends_on"]
            for key, value in env.items():
                assert app["environment"].get(key) == (value if enabled else None)
                assert (key in docs) == enabled
        if enabled:
            assert "ports" not in compose_doc["services"][service]


def test_missing_snapshot_archive_is_rejected_before_stop(monkeypatch, tmp_path):
    monkeypatch.setenv("THESEUS_RUNS_DIR", str(tmp_path))
    spec = compose.StackSpec("test-corrupt-snapshot", "sample:v1", extras=["redis"])
    stack.save_spec(spec)
    src = stack.snapshot_dir(spec.stack, "broken")
    src.mkdir(parents=True)
    (src / "meta.json").write_text(json.dumps({"volumes": ["pgdata", "mongodata", "redisdata"]}))
    (src / "pgdata.tgz").touch()
    (src / "mongodata.tgz").touch()

    def unexpected_docker(*args, **kwargs):
        pytest.fail("incomplete snapshots must be caught before stopping anything")

    monkeypatch.setattr(stack, "dc", unexpected_docker)
    with pytest.raises(FileNotFoundError, match="redisdata.tgz"):
        api.restore(spec.stack, "broken")


def _redis(name, *args):
    return dockercli.run(["exec", dockercli.container_name(name, "redis"), "redis-cli", *args]).stdout.strip()


def _rabbit(name, method, path, payload=None):
    script = """
import base64
import sys
from urllib.request import Request, urlopen

method, path, payload = sys.argv[1:]
auth = base64.b64encode(b"app:app").decode()
request = Request(
    f"http://rabbitmq:15672/api/{path}", method=method,
    headers={"Authorization": f"Basic {auth}", "Content-Type": "application/json"},
    data=payload.encode() if payload else None,
)
with urlopen(request, timeout=5) as response:
    print(response.read().decode())
"""
    output = dockercli.run([
        "exec", dockercli.container_name(name, "clock"), "python", "-c", script, method,
        path, "" if payload is None else json.dumps(payload),
    ]).stdout.strip()
    return json.loads(output) if output else None


def _publish(name, queue, message):
    assert _rabbit(name, "POST", "exchanges/%2F/amq.default/publish", {
        "properties": {"delivery_mode": 2}, "routing_key": queue, "payload": message,
        "payload_encoding": "string",
    }) == {"routed": True}


def _messages(name, queue):
    messages = _rabbit(name, "POST", f"queues/%2F/{queue}/get", {
        "count": 10, "ackmode": "ack_requeue_true", "encoding": "auto",
    })
    return [item["payload"] for item in messages]


@pytest.mark.docker
def test_live_optional_services_and_snapshots(hello_images):
    name = new_stack_name("optional")
    try:
        api.up(name, hello_images["v1"], "production")
        app = dockercli.container_name(name, "app-1")
        old_id = dockercli.inspect(app)["Id"]
        api.snapshot(name, "legacy-db-only")

        api.ensure_extras(name, ("redis", "rabbitmq"))
        assert dockercli.inspect(app)["Id"] == old_id
        assert api.rolling_deploy(name, hello_images["v2"])
        env = dockercli.inspect(app)["Config"]["Env"]
        assert f"REDIS_URL={EXTRA_APP_ENV['redis']['REDIS_URL']}" in env
        assert f"AMQP_URL={EXTRA_APP_ENV['rabbitmq']['AMQP_URL']}" in env

        assert _redis(name, "SET", "saved", "yes") == "OK"
        queue = "theseus-snapshot-probe"
        _rabbit(name, "PUT", f"queues/%2F/{queue}", {"durable": True})
        _publish(name, queue, "before")
        api.stop_service(name, "rabbitmq")
        assert not dockercli.inspect(dockercli.container_name(name, "rabbitmq"))["State"]["Running"]
        api.start_service(name, "rabbitmq")
        assert _messages(name, queue) == ["before"]

        backup = api.snapshot(name, "extras")
        assert {"redisdata", "rabbitmqdata"} <= set(json.loads((backup / "meta.json").read_text())["volumes"])
        assert _redis(name, "SET", "later", "yes") == "OK"
        _publish(name, queue, "after")
        api.restore(name, "extras")
        assert _redis(name, "GET", "saved") == "yes"
        assert _redis(name, "EXISTS", "later") == "0"
        assert _messages(name, queue) == ["before"]

        api.restore(name, "legacy-db-only")
        assert _redis(name, "DBSIZE") == "0"
        assert _rabbit(name, "GET", "queues/%2F") == []
    finally:
        api.down(name)
        shutil.rmtree(stack.stack_dir(name), ignore_errors=True)


@pytest.mark.parametrize("service", ["app-1", "rabbitmq"])
@pytest.mark.parametrize("states", [(None,), (False,), (True, None), (True, True), (True, False)])
def test_outage_requires_running_then_stopped(monkeypatch, tmp_path, service, states):
    monkeypatch.setenv("THESEUS_RUNS_DIR", str(tmp_path))
    name = "test-fault-state"
    stack.save_spec(compose.StackSpec(name, "sample:v1", extras=["rabbitmq"]))
    observed = iter(states)
    commands = []

    def inspect(container):
        assert container == dockercli.container_name(name, service)
        state = next(observed)
        return None if state is None else {"State": {"Running": state}}

    monkeypatch.setattr(dockercli, "inspect", inspect)
    monkeypatch.setattr(dockercli, "run", lambda *args, **kw: commands.append(args))
    monkeypatch.setattr(stack, "dc", lambda *args, **kw: commands.append(args))
    stop = api.kill_replica if service == "app-1" else api.stop_service
    if states == (True, False):
        stop(name, service)
    else:
        with pytest.raises(RuntimeError, match="could not confirm running"):
            stop(name, service)
    assert len(commands) == int(states[0] is True)


def test_application_503_does_not_eject_replicas_during_redis_outage():
    conf = compose.lb_conf(compose.StackSpec("test-session-outage", "sample:v1", extras=["redis"]))
    directive = next(line for line in conf.splitlines() if "proxy_next_upstream " in line)
    assert "http_503" not in directive
    assert "error timeout" in directive
