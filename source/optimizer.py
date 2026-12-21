import math
from typing import Dict, Any, Tuple, List, Optional
from models import ClockNode, WireModel, BufferType
from delay_calc import DelayCalculator, OHM_FF_TO_NS

_EPS = 1e-12


class CTSOptimizer:
    """
    Постоптимизация дерева синхронизации.
    Сводит разброс задержек (skew) максимально близко к 0.
    """

    def __init__(
        self,
        wire_model: WireModel,
        opt_params: Dict[str, Any],
        tree_params: Optional[Dict[str, Any]] = None,
        candidate_buffers: Optional[List[BufferType]] = None,
    ):
        tree_params = tree_params or {}
        self.wire_model = wire_model
        self.params = opt_params

        self.objective = opt_params.get("objective", "min_skew")
        self.secondary = opt_params.get("secondary_objective")
        self.max_iterations = int(opt_params.get("max_iterations", 20))
        self.convergence_tol = float(opt_params.get("convergence_tol", 1e-6))
        self.skew_target = float(opt_params.get("skew_target", 0.05))
        self.power_weight = float(opt_params.get("power_weight", 0.1))
        self.delay_weight = float(opt_params.get("delay_weight", 0.9))

        self.snaking_allowed = bool(tree_params.get("snaking_allowed", True))
        self.snake_limit = float(tree_params.get("wire_snaking_limit", 0.2))
        self.max_fanout = int(tree_params.get("max_fanout", 4))

        objectives = [o for o in (self.objective, self.secondary) if o]
        delay_objs = [o for o in objectives if o in ("min_skew", "min_delay")]
        self.delay_metric: Optional[str] = delay_objs[0] if delay_objs else None
        self.delay_metric2: Optional[str] = delay_objs[1] if len(delay_objs) > 1 else None
        self.use_power = "min_power" in objectives
        self.skew_is_goal = "min_skew" in objectives

        if tree_params.get("buffer_selection", "size_by_load") == "uniform":
            self.candidates: List[BufferType] = []
        else:
            self.candidates = sorted(candidate_buffers or [], key=lambda b: (b.drive_strength, b.id))

        self.calc = DelayCalculator(wire_model)

        self._nodes: List[ClockNode] = []
        self._buffer_nodes: List[ClockNode] = []
        self._ref_d = 1.0
        self._ref_d2 = 1.0
        self._ref_p = 1.0
        self.last_delays: Dict[str, float] = {}

        self.initial: Dict[str, float] = {}
        self.final: Dict[str, float] = {}
        self.iterations = 0
        self.buffers_resized = 0
        self.edges_snaked = 0
        self.buffers_removed = 0
        self.target_met_before_opt = False

    # ------------------------------------------------------------ metrics/cost
    def _evaluate(self, root: ClockNode) -> Dict[str, float]:
        delays, skew = self.calc.calculate(root)
        self.last_delays = delays
        values = list(delays.values())
        return {
            "max_delay": max(values) if values else 0.0,
            "min_delay": min(values) if values else 0.0,
            "skew": skew,
            "power": self.calc.total_capacitance(root),
        }

    @staticmethod
    def _metric(name: Optional[str], m: Dict[str, float]) -> float:
        return m["max_delay"] if name == "min_delay" else m["skew"]

    def _delay_term(self, m: Dict[str, float]) -> float:
        return self._metric(self.delay_metric, m)

    def _cost(self, m: Dict[str, float]) -> float:
        d = self._delay_term(m) / self._ref_d if self.delay_metric else 0.0
        if self.delay_metric2:
            w1 = self.delay_weight / ((self.delay_weight + self.power_weight) or 1.0)
            d2 = self._metric(self.delay_metric2, m) / self._ref_d2
            return w1 * d + (1.0 - w1) * d2
        p = m["power"] / self._ref_p if self.use_power else 0.0
        if self.delay_metric and self.use_power:
            return self.delay_weight * d + self.power_weight * p
        return d + p

    def _convergence_value(self, m: Dict[str, float]) -> float:
        return m["skew"] if self.delay_metric == "min_skew" else self._cost(m)

    def _skew_goal_reached(self, m: Dict[str, float]) -> bool:
        return self.objective == "min_skew" and m["skew"] <= _EPS

    def _accept_snake(self, m: Dict[str, float], m2: Dict[str, float],
                      cost: float, c2: float) -> bool:
        """Принимает удлинение проводов при любом реальном снижении целевой функции."""
        if self.delay_metric == "min_skew":
            return c2 < cost - _EPS
        d_skew = m["skew"] - m2["skew"]
        d_delay = m2["max_delay"] - m["max_delay"]
        return d_skew > _EPS and d_delay <= d_skew

    # ---------------------------------------------------------------- optimize
    def optimize(self, root: ClockNode) -> Tuple[Dict[str, float], float]:
        """
        Возвращает (задержки sink'ов, итоговый skew).
        Всегда пытается свести skew максимально близко к 0.
        """
        m = self._evaluate(root)
        self.initial = dict(m)
        self.final = dict(m)
        if not self.last_delays or m["skew"] <= _EPS:
            return self.last_delays, m["skew"]

        self._collect_nodes(root)
        self._ref_d = m["skew"] if (self.delay_metric == "min_skew" and m["skew"] > _EPS) else (
            m["max_delay"] if self.delay_metric == "min_delay" and m["max_delay"] > _EPS else 1.0)
        self._ref_p = m["power"] if m["power"] > _EPS else 1.0
        if self.delay_metric2:
            v2 = self._metric(self.delay_metric2, m)
            self._ref_d2 = v2 if v2 > _EPS else 1.0

        cost = self._cost(m)
        for it in range(self.max_iterations):
            self.iterations = it + 1
            before = self._convergence_value(m)
            accepted = False

            # Ход 1: смена типов буферов
            if self.candidates and self._buffer_nodes:
                changed = self._resize_pass(root, cost)
                m = self._evaluate(root)
                cost = self._cost(m)
                if changed:
                    accepted = True
                    self.buffers_resized += changed

            # Ход 1б: удаление лишних буферов
            if self._buffer_nodes:
                removed = self._flatten_pass(root, cost)
                m = self._evaluate(root)
                cost = self._cost(m)
                if removed:
                    accepted = True
                    self.buffers_removed += removed

            # Ход 2: змеевик (wire snaking) — доводим skew до 0
            if self.snaking_allowed and self.skew_is_goal and m["skew"] > _EPS:
                moved = False
                for factor in (1.0, 0.5, 0.25, 0.1, 0.05):
                    snap = self._snapshot_snakes()
                    n = self._snake_pass(root, m["max_delay"], factor)
                    if n == 0:
                        break
                    m2 = self._evaluate(root)
                    c2 = self._cost(m2)
                    if self._accept_snake(m, m2, cost, c2):
                        m, cost = m2, c2
                        accepted = moved = True
                        self.edges_snaked += n
                        break
                    self._restore_snakes(snap)
                if not moved:
                    m = self._evaluate(root)
                    cost = self._cost(m)

            if self._skew_goal_reached(m):
                break
            if not accepted:
                break
            if abs(before - self._convergence_value(m)) < min(self.convergence_tol, 1e-7):
                break

        self.final = dict(m)
        return self.last_delays, m["skew"]

    # ---------------------------------------------------------------- helpers
    def _collect_nodes(self, root: ClockNode):
        self._nodes = []
        stack = [root]
        while stack:
            n = stack.pop()
            self._nodes.append(n)
            stack.extend(n.children)
        self._buffer_nodes = [n for n in self._nodes if n.node_type == "buffer" and n.buffer_ref]

    def _snapshot_snakes(self) -> List[Tuple[float, float]]:
        return [(n.snake_length, n.wire_length_to_parent) for n in self._nodes]

    def _restore_snakes(self, snap: List[Tuple[float, float]]):
        for n, (s_len, w_len) in zip(self._nodes, snap):
            n.snake_length = s_len
            n.wire_length_to_parent = w_len

    # ----------------------------------------------------------------- flatten
    def _flatten_pass(self, root: ClockNode, cost: float) -> int:
        def depth(n: ClockNode) -> int:
            d = 0
            while n.parent is not None:
                n, d = n.parent, d + 1
            return d

        removed = 0
        m_now = self._evaluate(root)
        for v in sorted(self._buffer_nodes, key=depth, reverse=True):
            p = v.parent
            if p is None or v not in p.children:
                continue
            if len(p.children) - 1 + len(v.children) > self.max_fanout:
                continue
            kids = list(v.children)
            old_children = list(p.children)
            old_snakes = [k.snake_length for k in kids]
            idx = old_children.index(v)
            p.children = old_children[:idx] + kids + old_children[idx + 1:]
            for k in kids:
                k.parent = p
                k.snake_length = 0.0
            m_new = self._evaluate(root)
            c_new = self._cost(m_new)
            skew_ok = (not self.skew_is_goal) or m_new["skew"] <= m_now["skew"] + _EPS
            if c_new < cost - _EPS and skew_ok:
                cost, m_now = c_new, m_new
                v.children, v.parent = [], None
                removed += 1
            else:
                p.children = old_children
                for k, sn in zip(kids, old_snakes):
                    k.parent, k.snake_length = v, sn
        if removed:
            self._collect_nodes(root)
        self._evaluate(root)
        return removed

    # ----------------------------------------------------------------- resizing
    def _resize_pass(self, root: ClockNode, cost: float) -> int:
        changed = 0
        for node in self._buffer_nodes:
            original = node.buffer_ref
            best_ref, best_cost = original, cost
            for cand in self.candidates:
                if cand.id == original.id:
                    continue
                node.buffer_ref = cand
                c = self._cost(self._evaluate(root))
                if c < best_cost - _EPS:
                    best_ref, best_cost = cand, c
            node.buffer_ref = best_ref
            if best_ref.id != original.id:
                changed += 1
                cost = best_cost
        return changed

    # ------------------------------------------------------------------ snaking
    def _subtree_max_delay(self, node: ClockNode, out: Dict[int, float]) -> float:
        if not node.children:
            out[id(node)] = node.delay_from_source
        else:
            out[id(node)] = max(self._subtree_max_delay(ch, out) for ch in node.children)
        return out[id(node)]

    def _snake_pass(self, root: ClockNode, target: float, factor: float) -> int:
        sub: Dict[int, float] = {}
        self._subtree_max_delay(root, sub)
        count = 0

        def visit(node: ClockNode, shift: float):
            nonlocal count
            if node.node_type == "buffer" and node.buffer_ref:
                r_drv = node.buffer_ref.output_resistance
            else:
                r_drv = 0.0
            for child in node.children:
                deficit = (target - (sub[id(child)] + shift)) * factor
                new_shift = shift
                if deficit > 1e-11:
                    gained = self._extend_edge(child, r_drv, deficit)
                    if gained > 0.0:
                        count += 1
                        new_shift += gained
                visit(child, new_shift)

        visit(root, 0.0)
        return count

    def _extend_edge(self, child: ClockNode, r_driver: float, deficit: float) -> float:
        length = child.wire_length_to_parent
        geometric = length - child.snake_length
        room = self.snake_limit * geometric - child.snake_length
        if room <= 1e-11:
            return 0.0

        r = self.wire_model.unit_resistance
        c = self.wire_model.unit_capacitance
        c_load = child.downstream_capacitance
        if self.wire_model.model.lower() == "elmore":
            a = 0.5 * r * c * OHM_FF_TO_NS
            b = OHM_FF_TO_NS * (r * (c * length + c_load) + r_driver * c)
        else:
            a = 0.0
            b = self.wire_model.linear_delay_per_um + OHM_FF_TO_NS * r_driver * c

        if a > 0.0:
            d_len = (-b + math.sqrt(b * b + 4.0 * a * deficit)) / (2.0 * a)
        elif b > 0.0:
            d_len = deficit / b
        else:
            return 0.0

        d_len = min(d_len, room)
        child.snake_length += d_len
        child.wire_length_to_parent += d_len
        return a * d_len * d_len + b * d_len
