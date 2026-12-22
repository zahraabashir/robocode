"""RRT-Connect test policy for KinDER Motion2D with zero internal passages."""

import math
import random

import numpy as np


class GeneratedApproach:
    """Plan a planar route once, then issue native five-component controls."""

    def __init__(self, action_space, observation_space, primitives):
        self.path = []
        self.target = None
        self.rng = random.Random(0)

    @staticmethod
    def _steer(nodes, target):
        parent = min(range(len(nodes)), key=lambda i: math.dist(nodes[i], target))
        near = nodes[parent]
        distance = math.dist(near, target)
        fraction = min(1.0, 0.125 / distance) if distance else 1.0
        point = tuple(a + (b - a) * fraction for a, b in zip(near, target))
        return parent, point, fraction == 1.0

    @staticmethod
    def _inside(point):
        # The planning region is convex and the chosen instances have no inner walls.
        return all(0.06 <= coordinate <= 2.44 for coordinate in point)

    @staticmethod
    def _route(trees):
        halves = []
        for nodes, parents in trees:
            index = len(nodes) - 1
            path = []
            while index >= 0:
                path.append(nodes[index])
                index = parents[index]
            halves.append(path)
        return halves[0][::-1] + halves[1][1:]

    def _connect(self, start, goal):
        trees = [([start], [-1]), ([goal], [-1])]
        for turn in range(2000):
            active, other = trees[turn % 2], trees[1 - turn % 2]
            if turn == 0:
                # A horizontal first step has endpoints representable by the simulator.
                sample = (self.rng.uniform(1.25, 2.2), start[1])
            else:
                sample = (self.rng.uniform(0, 2.5), self.rng.uniform(0, 2.5))
            parent, tip, _ = self._steer(active[0], sample)
            if not self._inside(tip):
                continue
            active[0].append(tip)
            active[1].append(parent)
            for _ in range(5):
                parent, point, reached = self._steer(other[0], tip)
                if not self._inside(point):
                    break
                other[0].append(point)
                other[1].append(parent)
                if reached:
                    return self._route(trees)
        return []

    @staticmethod
    def _position(state):
        robot = state.get_object_from_name("robot")
        return tuple(float(state.get(robot, key)) for key in ("x", "y"))

    def reset(self, state, info):
        """Aim the policy at the center of the target region in the observation."""
        region = state.get_object_from_name("target_region")
        self.target = tuple(
            float(state.get(region, axis)) + float(state.get(region, size)) / 2
            for axis, size in (("x", "width"), ("y", "height"))
        )
        self.path = self._connect(self._position(state), self.target)

    def get_action(self, state):
        """Track the waypoints using translations of the robot base."""
        position = self._position(state)
        while self.path and math.dist(self.path[0], position) < 1e-7:
            self.path.pop(0)
        target = self.path[0] if self.path else self.target
        dx, dy = (max(-0.035, min(0.035, b - a)) for a, b in zip(position, target))
        return np.array([dx, dy, 0.0, 0.0, 0.0], dtype=np.float32)
