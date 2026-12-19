from unittest.mock import Mock

import pytest

from theseus.grader import plaintext
from theseus.grader.fixtures import DbReadonly

psycopg = pytest.importorskip("psycopg")
pymongo = pytest.importorskip("pymongo")


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(plaintext, "time", Mock())
    endpoints = {"postgres_dsn": "pg", "mongo_url": "mongo"}
    connection = DbReadonly(endpoints, wait_for_restart=True)
    yield connection
    connection.close()


def test_postgres_retries_startup_once_and_reuses_readonly_connection(db, monkeypatch):
    conn = Mock()
    connect = Mock(side_effect=[psycopg.OperationalError("database system is starting up"), conn])
    monkeypatch.setattr(psycopg, "connect", connect)
    assert db.postgres is db.postgres is conn
    assert conn.read_only is True
    assert connect.call_count == 2
    connect.assert_called_with("pg", connect_timeout=5)

    conn.execute.side_effect = psycopg.OperationalError("connection reset")
    with pytest.raises(psycopg.OperationalError, match="connection reset"):
        plaintext.search_everywhere("password", db, None, {"postgres_dsn": "pg"})
    conn.execute.assert_called_once()
    assert connect.call_count == 2


@pytest.mark.parametrize("reason, attempts", [("connection refused", 3), ("password authentication failed", 1)])
def test_postgres_failure_propagates(db, monkeypatch, reason, attempts):
    connect = Mock(side_effect=psycopg.OperationalError(reason))
    monkeypatch.setattr(psycopg, "connect", connect)
    with pytest.raises(psycopg.OperationalError, match=reason):
        _ = db.postgres
    assert connect.call_count == attempts


@pytest.fixture
def mongo(monkeypatch):
    client = Mock()
    monkeypatch.setattr(pymongo, "MongoClient", Mock(return_value=client))
    return client


def test_mongo_pings_before_first_scan_only(db, mongo):
    ping = mongo.admin.command
    ping.side_effect = [pymongo.errors.ServerSelectionTimeoutError("connection closed"), {"ok": 1}]
    database = mongo.get_default_database.return_value
    database.list_collection_names.side_effect = pymongo.errors.AutoReconnect("connection reset")
    with pytest.raises(pymongo.errors.AutoReconnect, match="connection reset"):
        plaintext.search_everywhere("password", db, None, {"mongo_url": "mongo"})
    assert db.mongo is database
    assert ping.call_count == 2
    ping.assert_called_with("ping")
    database.list_collection_names.assert_called_once()


@pytest.mark.parametrize("error, attempts", [
    (pymongo.errors.ServerSelectionTimeoutError("connection closed"), 3),
    (pymongo.errors.OperationFailure("authentication failed", code=18), 1),
])
def test_mongo_failure_propagates_and_closes_client(db, mongo, error, attempts):
    mongo.admin.command.side_effect = error
    with pytest.raises(type(error)) as raised:
        _ = db.mongo
    assert raised.value is error
    assert mongo.admin.command.call_count == attempts
    mongo.close.assert_called_once()
    mongo.get_default_database.assert_not_called()
