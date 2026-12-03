from theseus.data.ledger import message_records


def write(client, stage, rng):
    return message_records(client, stage, rng, n=8, edited=2, deleted=1)
