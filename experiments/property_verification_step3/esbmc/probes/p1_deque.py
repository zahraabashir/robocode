from collections import deque
q = deque([1])
q.append(2)
x: int = q.popleft()
assert x == 1
assert len(q) == 1
