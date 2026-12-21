import json
import math
import os
from typing import Dict, Any, Tuple, List, Optional
from models import ClockSource, Sink, BufferType, WireModel


def round_to_grid(coord: float, grid_size: float) -> float:
    """Округляет координату до ближайшего шага сетки grid_size"""
    if grid_size <= 0:
        return coord
    return round(coord / grid_size) * grid_size


ALLOWED_TREE = {
    "algorithm": ("median_partition",),
    "partition_criterion": ("balanced_capacitance", "balanced_count", "balanced_delay"),
    "partition_axis": ("auto", "x", "y", "alternate"),
    "median_type": ("geometric_median", "centroid", "manhattan_median", "bbox_center"),
    "buffer_selection": ("size_by_load", "uniform", "min_delay"),
}
MEDIAN_ALIASES = {"geometric_center": "bbox_center"}
OBJECTIVES = ("min_skew", "min_delay", "min_power")

DESIGN_KEYS = ("chip_width", "chip_height", "grid_size", "snap_terminals_to_grid")

DESIGN_DEFAULTS: Dict[str, Any] = {
    "snap_terminals_to_grid": True,
}

TREE_DEFAULTS: Dict[str, Any] = {
    "algorithm": "median_partition",
    "max_fanout": 4,
    "min_sinks_for_partition": 2,
    "max_depth": 10,
    "partition_criterion": "balanced_capacitance",
    "partition_axis": "auto",
    "median_type": "geometric_median",
    "buffer_insertion": True,
    "buffer_selection": "size_by_load",
    "min_buffer_input_cap": 0.0,
    "snaking_allowed": True,
    "wire_snaking_limit": 0.2,
    "obstacle_aware": False,
    "load_per_drive_strength": 15.0,
}

OPT_DEFAULTS: Dict[str, Any] = {
    "objective": "min_skew",
    "secondary_objective": None,
    "max_iterations": 20,
    "convergence_tol": 1e-4,
    "skew_target": 0.05,
    "power_weight": 0.1,
    "delay_weight": 0.9,
}


class CTSParser:
    """Класс для загрузки и валидации входных данных CTS проекта"""

    def __init__(self, filepath: str):
        self.filepath = filepath
        self.grid_size = 1.0
        self.chip_width = 0.0
        self.chip_height = 0.0
        self.snap_terminals = True

        self.clock_source: ClockSource = None
        self.sinks: List[Sink] = []
        self.buffers: Dict[str, BufferType] = {}
        self.wire_model: WireModel = None
        self.tree_params: Dict[str, Any] = {}
        self.optimization_params: Dict[str, Any] = {}
        self.warnings: List[str] = []
        self.errors: List[str] = []

    def _add_error(self, msg: str):
        self.errors.append(msg)

    def _on_grid(self, value: float) -> bool:
        if self.grid_size <= 0:
            return True
        r = value % self.grid_size
        return math.isclose(r, 0.0, abs_tol=1e-6) or math.isclose(r, self.grid_size, abs_tol=1e-6)

    def _number(self, section: str, data: dict, key: str, default=None, minimum=None,
                strict_min: bool = False, integer: bool = False, fallback=0.0):
        if key not in data:
            if default is None:
                self._add_error(f"{section}.{key}: обязательный параметр отсутствует.")
                return int(fallback) if integer else float(fallback)
            value = default
        else:
            value = data[key]

        if isinstance(value, bool) or not isinstance(value, (int, float)):
            self._add_error(f"{section}.{key}: ожидалось число, получено {value!r}.")
            return int(fallback) if integer else float(fallback)

        if integer:
            if int(value) != value:
                self._add_error(f"{section}.{key}: ожидалось целое число, получено {value!r}.")
                return int(fallback)
            value = int(value)
        else:
            value = float(value)

        if minimum is not None:
            if (value <= minimum) if strict_min else (value < minimum):
                sign = ">" if strict_min else ">="
                self._add_error(f"{section}.{key}: значение {value} должно быть {sign} {minimum}.")
                return int(fallback) if integer else float(fallback)
        return value

    def _flag(self, section: str, data: dict, key: str, default: bool) -> bool:
        value = data.get(key, default)
        if not isinstance(value, bool):
            self._add_error(f"{section}.{key}: ожидалось true/false, получено {value!r}.")
            return default
        return value

    def _choice(self, section: str, data: dict, key: str, default: str, allowed: tuple,
                aliases: Optional[dict] = None) -> str:
        value = data.get(key, default)
        if not isinstance(value, str):
            self._add_error(f"{section}.{key}: ожидалась строка, получено {value!r}.")
            return default
        value = value.strip().lower()
        if aliases:
            value = aliases.get(value, value)
        if value not in allowed:
            self._add_error(
                f"{section}.{key}: недопустимое значение '{value}'. Допустимо: {', '.join(allowed)}."
            )
            return default
        return value

    def parse(self) -> Tuple[ClockSource, list, dict, WireModel, Dict[str, Any], Dict[str, Any]]:
        """
        Основной метод парсинга.
        Собирает ВСЕ ошибки валидации JSON и только в конце выбрасывает ValueError,
        если найдена хотя бы одна ошибка.
        """
        if not os.path.exists(self.filepath):
            raise FileNotFoundError(f"Входной файл конфигурации не найден: {self.filepath}")

        try:
            with open(self.filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)
        except json.JSONDecodeError as e:
            raise ValueError(f"Ошибка синтаксиса JSON: {e}")

        if not isinstance(data, dict):
            raise ValueError("Корневой элемент JSON должен быть объектом (словарём).")

        self.warnings = []
        self.errors = []

        for section in ("clock_source", "sinks", "wire_model"):
            if section not in data:
                self._add_error(f"Во входном файле нет обязательной секции '{section}'.")

        # 1. design
        design = data.get("design", {})
        if not isinstance(design, dict):
            self._add_error("Секция 'design' должна быть объектом.")
            design = {}
        for key in design:
            if key not in DESIGN_KEYS:
                self.warnings.append(f"design.{key}: неизвестный параметр, игнорируется.")

        self.grid_size = self._number("design", design, "grid_size", 1.0, minimum=0, strict_min=True, fallback=1.0)
        self.chip_width = self._number("design", design, "chip_width", 2000.0, minimum=0, strict_min=True, fallback=2000.0)
        self.chip_height = self._number("design", design, "chip_height", 2000.0, minimum=0, strict_min=True, fallback=2000.0)
        self.snap_terminals = self._flag("design", design, "snap_terminals_to_grid",
                                         DESIGN_DEFAULTS["snap_terminals_to_grid"])

        # 2. clock_source
        seen_ids = set()
        seen_pins = set()
        occupied: Dict[Tuple[float, float], str] = {}

        src = data.get("clock_source")
        if isinstance(src, dict):
            for key in ("id", "x", "y", "pin_id"):
                if key not in src:
                    self._add_error(f"clock_source.{key}: обязательный параметр отсутствует.")
            if src.get("fixed", True) is not True:
                self.warnings.append(
                    "clock_source.fixed=false заменено на true: по ТЗ источник такта не перемещается."
                )
            src_id = str(src.get("id", "clock_source"))
            seen_ids.add(src_id)

            src_pin = str(src.get("pin_id", ""))
            if "pin_id" in src and src_pin:
                seen_pins.add(src_pin)

            has_coords = ("x" in src and "y" in src)
            src_x = self._number("clock_source", src, "x", fallback=0.0)
            src_y = self._number("clock_source", src, "y", fallback=0.0)
            if has_coords:
                if self.snap_terminals:
                    src_x = self._snap_terminal("clock_source", src_id, "x", src_x)
                    src_y = self._snap_terminal("clock_source", src_id, "y", src_y)
                else:
                    if not (self._on_grid(src_x) and self._on_grid(src_y)):
                        self._add_error(
                            f"clock_source '{src_id}': координаты ({src_x}, {src_y}) не кратны шагу сетки "
                            f"({self.grid_size}) при snap_terminals_to_grid=false."
                        )
                self.validate_bounds(src_x, src_y, src_id)
                occupied[(round(src_x, 6), round(src_y, 6))] = f"clock_source '{src_id}'"

            self.clock_source = ClockSource(
                id=src_id,
                x=src_x,
                y=src_y,
                pin_id=src_pin,
                input_capacitance=self._number("clock_source", src, "input_capacitance", 0.0, minimum=0, fallback=0.0),
                fixed=True,
            )
        elif "clock_source" in data:
            self._add_error("Секция 'clock_source' должна быть объектом.")

        # 3. sinks
        self.sinks = []
        raw_sinks = data.get("sinks")
        if isinstance(raw_sinks, list):
            if not raw_sinks:
                self._add_error("Список sinks пуст: дерево синхронизации строить не для чего.")
            for i, sd in enumerate(raw_sinks):
                if not isinstance(sd, dict):
                    self._add_error(f"sinks[{i}]: элемент должен быть объектом.")
                    continue
                for key in ("id", "x", "y", "pin_id", "capacitance", "required_arrival_time"):
                    if key not in sd:
                        self._add_error(f"sinks[{i}].{key}: обязательный параметр отсутствует.")
                sid = str(sd.get("id", f"sinks[{i}]"))
                if "id" in sd:
                    if sid in seen_ids:
                        self._add_error(f"Повторяющийся идентификатор '{sid}' (sinks[{i}]).")
                    seen_ids.add(sid)

                spin = str(sd.get("pin_id", ""))
                if "pin_id" in sd and spin:
                    if spin in seen_pins:
                        self._add_error(f"Повторяющийся pin_id '{spin}' у sink '{sid}' (sinks[{i}]).")
                    seen_pins.add(spin)

                if sd.get("fixed", True) is not True:
                    self.warnings.append(
                        f"sink {sid!r}: fixed=false заменено на true: по ТЗ sink'и не перемещаются."
                    )

                has_coords = ("x" in sd and "y" in sd)
                sk_x = self._number(f"sinks[{i}]", sd, "x", fallback=0.0)
                sk_y = self._number(f"sinks[{i}]", sd, "y", fallback=0.0)
                if has_coords:
                    if self.snap_terminals:
                        sk_x = self._snap_terminal("sink", sid, "x", sk_x)
                        sk_y = self._snap_terminal("sink", sid, "y", sk_y)
                        pos_key = (round(sk_x, 6), round(sk_y, 6))
                        if pos_key in occupied:
                            res = self._nearest_free_node(sid, sk_x, sk_y, set(occupied.keys()))
                            if res is not None:
                                sk_x, sk_y = res
                        occupied[(round(sk_x, 6), round(sk_y, 6))] = f"sink '{sid}'"
                    else:
                        if not (self._on_grid(sk_x) and self._on_grid(sk_y)):
                            self._add_error(
                                f"sink '{sid}' (sinks[{i}]): координаты ({sk_x}, {sk_y}) не кратны шагу сетки "
                                f"({self.grid_size}) при snap_terminals_to_grid=false."
                            )
                        pos_key = (round(sk_x, 6), round(sk_y, 6))
                        if pos_key in occupied:
                            self._add_error(
                                f"Совпадение координат терминалов в точке ({sk_x}, {sk_y}): "
                                f"{occupied[pos_key]} и sink '{sid}' (sinks[{i}])."
                            )
                        else:
                            occupied[pos_key] = f"sink '{sid}'"

                    self.validate_bounds(sk_x, sk_y, sid)

                sink = Sink(
                    id=sid,
                    x=sk_x,
                    y=sk_y,
                    pin_id=spin,
                    capacitance=self._number(f"sinks[{i}]", sd, "capacitance", minimum=0, fallback=0.0),
                    required_arrival_time=self._number(f"sinks[{i}]", sd, "required_arrival_time", minimum=0, fallback=0.0),
                    fixed=True,
                )
                self.sinks.append(sink)
        elif "sinks" in data:
            self._add_error("Секция 'sinks' должна быть списком.")

        # 4. buffers
        self.buffers = {}
        seen_buf_ids = set()
        raw_buffers = data.get("buffers", [])
        if not isinstance(raw_buffers, list):
            self._add_error("Секция 'buffers' должна быть списком.")
            raw_buffers = []
        for i, bd in enumerate(raw_buffers):
            if not isinstance(bd, dict):
                self._add_error(f"buffers[{i}]: элемент должен быть объектом.")
                continue
            for key in ("id", "type", "input_capacitance", "output_resistance",
                        "intrinsic_delay", "drive_strength"):
                if key not in bd:
                    self._add_error(f"buffers[{i}].{key}: обязательный параметр отсутствует.")
            bid = str(bd.get("id", f"buffers[{i}]"))
            if "id" in bd:
                if bid in seen_buf_ids:
                    self._add_error(f"Повторяющийся идентификатор буфера '{bid}' (buffers[{i}]).")
                seen_buf_ids.add(bid)
            buf = BufferType(
                id=bid,
                type=self._choice(f"buffers[{i}]", bd, "type", "standard", ("standard", "mid", "large")),
                input_capacitance=self._number(f"buffers[{i}]", bd, "input_capacitance", minimum=0, fallback=0.0),
                output_resistance=self._number(f"buffers[{i}]", bd, "output_resistance", minimum=0, fallback=0.0),
                intrinsic_delay=self._number(f"buffers[{i}]", bd, "intrinsic_delay", minimum=0, fallback=0.0),
                drive_strength=self._number(f"buffers[{i}]", bd, "drive_strength", minimum=0, strict_min=True, fallback=1.0),
                available=self._flag(f"buffers[{i}]", bd, "available", True),
            )
            if buf.available:
                self.buffers[buf.id] = buf

        # 5. wire_model
        wm = data.get("wire_model")
        if isinstance(wm, dict):
            self.wire_model = WireModel(
                unit_capacitance=self._number("wire_model", wm, "unit_capacitance", minimum=0, fallback=0.0),
                unit_resistance=self._number("wire_model", wm, "unit_resistance", minimum=0, fallback=0.0),
                unit_length=self._number("wire_model", wm, "unit_length", minimum=0, strict_min=True, fallback=1.0),
                model=self._choice("wire_model", wm, "model", "elmore", ("elmore", "linear")),
                linear_delay_per_um=self._number("wire_model", wm, "linear_delay_per_um", 0.001, minimum=0, fallback=0.001),
            )
        elif "wire_model" in data:
            self._add_error("Секция 'wire_model' должна быть объектом.")

        # 6. tree_params и optimization
        raw_tp = data.get("tree_params", {})
        if not isinstance(raw_tp, dict):
            self._add_error("Секция 'tree_params' должна быть объектом.")
            raw_tp = {}
        self.tree_params = self._normalize_tree_params(raw_tp)

        raw_op = data.get("optimization", {})
        if not isinstance(raw_op, dict):
            self._add_error("Секция 'optimization' должна быть объектом.")
            raw_op = {}
        self.optimization_params = self._normalize_opt_params(raw_op)

        # 7. Перекрёстные проверки
        tp = self.tree_params
        if tp["buffer_insertion"]:
            eligible = [b for b in self.buffers.values()
                        if b.input_capacitance >= tp["min_buffer_input_cap"]]
            if not eligible:
                self._add_error(
                    "buffer_insertion = true, но нет доступных буферов с input_capacitance >= "
                    f"min_buffer_input_cap ({tp['min_buffer_input_cap']})."
                )
        capacity = tp["max_fanout"] ** (tp["max_depth"] - 1)
        if len(self.sinks) > capacity:
            self._add_error(
                f"Дерево глубины {tp['max_depth']} с fanout {tp['max_fanout']} вмещает не более "
                f"{capacity} sink'ов, во входном файле их {len(self.sinks)}. "
                "Увеличьте max_depth или max_fanout."
            )

        if self.errors:
            raise ValueError("\n".join(self.errors))

        return (self.clock_source, self.sinks, self.buffers, self.wire_model,
                self.tree_params, self.optimization_params)

    def _normalize_tree_params(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        sec = "tree_params"
        for key in raw:
            if key not in TREE_DEFAULTS:
                self.warnings.append(f"tree_params.{key}: неизвестный параметр, игнорируется.")

        tp: Dict[str, Any] = {}
        tp["algorithm"] = self._choice(sec, raw, "algorithm", TREE_DEFAULTS["algorithm"],
                                       ALLOWED_TREE["algorithm"])
        tp["max_fanout"] = self._number(sec, raw, "max_fanout", TREE_DEFAULTS["max_fanout"],
                                        minimum=2, integer=True, fallback=TREE_DEFAULTS["max_fanout"])
        tp["min_sinks_for_partition"] = self._number(sec, raw, "min_sinks_for_partition",
                                                     TREE_DEFAULTS["min_sinks_for_partition"],
                                                     minimum=2, integer=True,
                                                     fallback=TREE_DEFAULTS["min_sinks_for_partition"])
        tp["max_depth"] = self._number(sec, raw, "max_depth", TREE_DEFAULTS["max_depth"],
                                       minimum=2, integer=True, fallback=TREE_DEFAULTS["max_depth"])
        tp["partition_criterion"] = self._choice(sec, raw, "partition_criterion",
                                                 TREE_DEFAULTS["partition_criterion"],
                                                 ALLOWED_TREE["partition_criterion"])
        tp["partition_axis"] = self._choice(sec, raw, "partition_axis", TREE_DEFAULTS["partition_axis"],
                                            ALLOWED_TREE["partition_axis"])
        tp["median_type"] = self._choice(sec, raw, "median_type", TREE_DEFAULTS["median_type"],
                                         ALLOWED_TREE["median_type"], MEDIAN_ALIASES)
        tp["buffer_insertion"] = self._flag(sec, raw, "buffer_insertion", TREE_DEFAULTS["buffer_insertion"])
        tp["buffer_selection"] = self._choice(sec, raw, "buffer_selection", TREE_DEFAULTS["buffer_selection"],
                                              ALLOWED_TREE["buffer_selection"])
        tp["min_buffer_input_cap"] = self._number(sec, raw, "min_buffer_input_cap",
                                                  TREE_DEFAULTS["min_buffer_input_cap"], minimum=0, fallback=0.0)
        tp["snaking_allowed"] = self._flag(sec, raw, "snaking_allowed", TREE_DEFAULTS["snaking_allowed"])
        tp["wire_snaking_limit"] = self._number(sec, raw, "wire_snaking_limit",
                                                TREE_DEFAULTS["wire_snaking_limit"], minimum=0, fallback=0.2)
        tp["obstacle_aware"] = self._flag(sec, raw, "obstacle_aware", TREE_DEFAULTS["obstacle_aware"])
        tp["load_per_drive_strength"] = self._number(sec, raw, "load_per_drive_strength",
                                                     TREE_DEFAULTS["load_per_drive_strength"],
                                                     minimum=0, strict_min=True, fallback=15.0)

        if tp["obstacle_aware"]:
            self.warnings.append(
                "tree_params.obstacle_aware = true, но во входном формате нет описания препятствий: "
                "параметр принят, на построение дерева не влияет."
            )
        return tp

    def _normalize_opt_params(self, raw: Dict[str, Any]) -> Dict[str, Any]:
        sec = "optimization"
        for key in raw:
            if key not in OPT_DEFAULTS:
                self.warnings.append(f"optimization.{key}: неизвестный параметр, игнорируется.")

        op: Dict[str, Any] = {}
        op["objective"] = self._choice(sec, raw, "objective", OPT_DEFAULTS["objective"], OBJECTIVES)

        secondary = raw.get("secondary_objective", None)
        if secondary in (None, "", "none", "None"):
            op["secondary_objective"] = None
        else:
            op["secondary_objective"] = self._choice(sec, raw, "secondary_objective", "", OBJECTIVES)
            if op["secondary_objective"] == op["objective"]:
                self.warnings.append(
                    "optimization.secondary_objective совпадает с objective, вторичная цель игнорируется."
                )
                op["secondary_objective"] = None

        op["max_iterations"] = self._number(sec, raw, "max_iterations", OPT_DEFAULTS["max_iterations"],
                                            minimum=0, integer=True, fallback=20)
        op["convergence_tol"] = self._number(sec, raw, "convergence_tol",
                                             OPT_DEFAULTS["convergence_tol"], minimum=0, fallback=1e-4)
        op["skew_target"] = self._number(sec, raw, "skew_target", OPT_DEFAULTS["skew_target"], minimum=0, fallback=0.05)
        op["power_weight"] = self._number(sec, raw, "power_weight", OPT_DEFAULTS["power_weight"], minimum=0, fallback=0.1)
        op["delay_weight"] = self._number(sec, raw, "delay_weight", OPT_DEFAULTS["delay_weight"], minimum=0, fallback=0.9)
        if op["power_weight"] == 0 and op["delay_weight"] == 0:
            self._add_error("optimization: power_weight и delay_weight не могут быть одновременно равны 0.")
        return op

    def validate_bounds(self, x: float, y: float, entity_id: str):
        """Проверяет, что объект не вышел за границы кристалла"""
        if not (0 <= x <= self.chip_width) or not (0 <= y <= self.chip_height):
            self._add_error(
                f"Элемент '{entity_id}' находится вне границ кристалла! "
                f"Координаты: ({x}, {y}), Размер кристалла: {self.chip_width}x{self.chip_height}"
            )

    def _nearest_free_node(self, sink_id: str, x: float, y: float, occupied: set):
        g = self.grid_size
        max_ix = int(self.chip_width // g)
        max_iy = int(self.chip_height // g)
        ix0, iy0 = int(round(x / g)), int(round(y / g))
        best = None
        r = 1
        while r <= max(max_ix, max_iy) + 1:
            if best is not None and r > best[0]:
                break
            for dx in range(-r, r + 1):
                for dy in range(-r, r + 1):
                    if max(abs(dx), abs(dy)) != r:
                        continue
                    ix, iy = ix0 + dx, iy0 + dy
                    if not (0 <= ix <= max_ix and 0 <= iy <= max_iy):
                        continue
                    if (round(float(ix * g), 6), round(float(iy * g), 6)) in occupied:
                        continue
                    cand = (abs(dx) + abs(dy), ix, iy)
                    if best is None or cand < best:
                        best = cand
            r += 1
        if best is None:
            self._add_error(
                f"Для sink {sink_id!r} не нашлось свободного узла сетки: все узлы кристалла заняты."
            )
            return None
        nx, ny = float(best[1] * g), float(best[2] * g)
        self.warnings.append(
            f"sink {sink_id!r}: после привязки к сетке координаты ({x}, {y}) совпали с другим терминалом, "
            f"перенесён в ближайший свободный узел ({nx}, {ny})."
        )
        return nx, ny

    def _snap_terminal(self, what: str, entity_id: str, axis: str, value: float) -> float:
        g = self.grid_size
        if g <= 0:
            return value
        limit = self.chip_width if axis == "x" else self.chip_height
        snapped = min(max(round(value / g) * g, 0.0), limit)
        if abs(snapped - value) > 1e-9:
            self.warnings.append(
                f"{what} {entity_id!r}: координата {axis}={value} не кратна сетке ({g}), "
                f"округлена до {snapped}."
            )
        return float(snapped)
