"""Carry both pending and cancelled work across subsequent deployments."""


def write(client, stage, rng):
    records = []
    for state in ("pending", "cancelled"):
        result = client.post("/schedules", json={"body": f"Ledger {state}", "publish_at": "2099-01-01T00:00:00.000Z"})
        result.raise_for_status()
        if state == "cancelled":
            result = client.delete(result.headers["Location"])
            result.raise_for_status()
        schedule = result.json()
        assert schedule["status"] == state
        records.append({"key": f"s{stage}-{state}", "stage": stage, "kind": "schedule",
                        "id": schedule["id"], "token": client.ledger_user["token"], "schedule": schedule})
    return records
