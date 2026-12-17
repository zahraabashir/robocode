def f(a: int) -> list[int] | None:
    if a > 0:
        return [a]
    return None

r = f(nondet_int())
assert r is None or r[0] > 0
