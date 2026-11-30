"""Pack loader (task G1): pack.yaml, tickets, OpenAPI slicing, retires.yaml, mutants.

Public API::

    pack = load_pack("packs/twitter")
    pack.stage(3)                 # Stage
    pack.render_ticket(3)         # str
    pack.openapi(3)               # dict, sliced and stripped (CONTRACTS.md section 6)
    pack.retired_ids(ids, upto=5) # ids retired by any retires.yaml in stages <= 5
    pack.mutants()                # list[Mutant]
    pack.validate()               # list[str] of problems (empty when the pack is sound)
"""
from theseus.packloader.loader import (
    Mutant,
    Pack,
    PackError,
    Retires,
    Stage,
    load_pack,
)
from theseus.packloader.openapi import dangling_refs, slice_openapi
from theseus.packloader.retires import compile_glob, glob_match

__all__ = [
    "Mutant",
    "Pack",
    "PackError",
    "Retires",
    "Stage",
    "compile_glob",
    "dangling_refs",
    "glob_match",
    "load_pack",
    "slice_openapi",
]
