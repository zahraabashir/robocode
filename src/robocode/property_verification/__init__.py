"""Check the property catalogue (docs/property-catalogue.md) on recorded runs.

Step 2 of the property-verification work: reference search programs and deliberately
broken copies are run on many small problems, every catalogue property is evaluated
at every loop checkpoint (strength 1, "on recorded runs"), and the outcome is
compared with what the catalogue predicts.

Modules:

- ``recorder``: snapshots of a function's locals at every test of its search loop;
- ``grid`` and ``plane``: the world models the programs search in;
- ``worklist`` and ``tree``: mappings to the abstract vocabulary and the checks;
- ``worklist_programs`` and ``tree_programs``: references and mutants;
- ``validate``: runs everything and writes the pass/fail report.
"""
