w: int = nondet_int()
__ESBMC_assume(0 <= w and w < 512)
c: int = nondet_int()
__ESBMC_assume(0 <= c and c < 9)
assert ((w >> c) & 1) == 0
