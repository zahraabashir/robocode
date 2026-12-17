from typing import List, Dict, Tuple
from nagini_contracts.contracts import *


def first(x: int) -> int:
    Ensures(Result() == x)
    q = [x]  # type: List[int]
    return q[0]
