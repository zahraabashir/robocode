"""Tiny BFS: exact built-in integer pairs; start and target lie in a 2x2 grid."""


class GeneratedApproach:
    def search(self, start, target):
        root, goal = start, target
        todo = [root]
        pred, dist = {root: None}, {root: 0}

        def free(c):
            return 0 <= c[0] < 2 and 0 <= c[1] < 2

        while todo:
            cur = todo.pop(0)
            if cur == goal:
                break
            for dx, dy in ((1, 0), (-1, 0), (0, 1), (0, -1)):
                nxt = (cur[0] + dx, cur[1] + dy)
                if free(nxt) and nxt not in pred:
                    pred[nxt] = cur
                    dist[nxt] = dist[cur] + 1
                    todo.append(nxt)
        return pred, dist
