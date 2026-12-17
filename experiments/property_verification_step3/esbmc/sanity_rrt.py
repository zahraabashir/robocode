"""Run the generated RRT files in CPython with random values for the unknowns (drawn
inside the assumed ranges): the reference must never fail; each mutant should fail."""
import random, sys
class Reject(Exception): pass
def assume(c):
    if not c: raise Reject
for name in sys.argv[1:]:
    code = compile(open(name).read(), name, "exec")
    rng = random.Random(0)
    ran = fails = 0
    while ran < 3000:
        vals = iter([rng.randint(0, 12), rng.randint(0, 12), rng.randint(1, 3)]
                    + [rng.randint(0, 12) for _ in range(4)])
        def nondet(vals=vals):
            v = next(vals, None)
            return rng.randint(0, 12) if v is None else v
        try:
            exec(code, {"nondet_int": nondet, "__ESBMC_assume": assume}); ran += 1
        except Reject:
            continue
        except AssertionError:
            ran += 1; fails += 1
    print(f"{name:30s} runs={ran} assertion failures={fails}", flush=True)
