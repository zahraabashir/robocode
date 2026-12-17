d: dict = {(0, 0): (0, 0)}
d[(1, 0)] = (0, 0)
assert (1, 0) in d
assert (2, 0) not in d
assert d[(1, 0)] == (0, 0)
