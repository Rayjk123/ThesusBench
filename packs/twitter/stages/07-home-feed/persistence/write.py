"""Record the stage's message writes for later rollouts."""

from theseus.data.ledger import message_records


def write(client, stage, rng):
    return message_records(client, stage, rng, n=20, edited=4, deleted=3)
