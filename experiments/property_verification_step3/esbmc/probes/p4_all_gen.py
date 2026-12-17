xs: list[int] = [1, 2, 3]
assert all(x > 0 for x in xs)
assert any(x == 2 for x in xs)
