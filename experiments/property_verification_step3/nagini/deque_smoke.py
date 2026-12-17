from collections import deque
from nagini_contracts.contracts import *


def first(x: int) -> int:
    q = deque([x])
    return q.popleft()
