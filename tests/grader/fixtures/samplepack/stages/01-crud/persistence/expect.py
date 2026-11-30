from theseus.grader.interfaces import Expect


def expect(record):
    if record.get("kind") != "message":
        return None
    if record.get("deleted"):
        return Expect(path=f"/messages/{record['id']}", status=404)
    return Expect(path=f"/messages/{record['id']}", status=200,
                  body_subset={"id": record["id"], "body": record["body"]})
