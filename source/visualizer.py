import os
import plotly.graph_objects as go
from models import ClockNode


def _segments_cross(seg1, seg2) -> bool:
    """Проверяет, пересекаются ли ортогональные отрезки строго во внутренних точках."""
    (x1, y1), (x2, y2) = seg1
    (x3, y3), (x4, y4) = seg2
    if x1 == x2 and y3 == y4:
        vx, vy1, vy2 = x1, min(y1, y2), max(y1, y2)
        hy, hx1, hx2 = y3, min(x3, x4), max(x3, x4)
        return hx1 < vx < hx2 and vy1 < hy < vy2
    if y1 == y2 and x3 == x4:
        hy, hx1, hx2 = y1, min(x1, x2), max(x1, x2)
        vx, vy1, vy2 = x3, min(y3, y4), max(y3, y4)
        return hx1 < vx < hx2 and vy1 < hy < vy2
    return False


def _route_edge(x1: float, y1: float, x2: float, y2: float, incoming_seg=None):
    """
    Выбирает L-маршрут (H-V или V-H) так, чтобы не пересекать входящий провод
    родителя и не образовывать «колец» (петель) у буферов.
    """
    if x1 == x2 or y1 == y2:
        return [(x1, y1), (x2, y2)]

    hv_pts = [(x1, y1), (x2, y1), (x2, y2)]
    vh_pts = [(x1, y1), (x1, y2), (x2, y2)]

    if incoming_seg is None:
        return hv_pts

    hv_segs = [(hv_pts[0], hv_pts[1]), (hv_pts[1], hv_pts[2])]
    vh_segs = [(vh_pts[0], vh_pts[1]), (vh_pts[1], vh_pts[2])]

    hv_cross = any(_segments_cross(s, incoming_seg) for s in hv_segs)
    vh_cross = any(_segments_cross(s, incoming_seg) for s in vh_segs)

    if hv_cross and not vh_cross:
        return vh_pts
    if vh_cross and not hv_cross:
        return hv_pts

    (ix1, iy1), (ix2, iy2) = incoming_seg
    if ix1 == ix2 and iy1 != iy2:
        return vh_pts

    return hv_pts


class CTSVisualizer:
    """Модуль интерактивной HTML-отрисовки топологии сгенерированного дерева синхронизации."""

    def __init__(self, chip_width: float, chip_height: float):
        self.chip_width = chip_width
        self.chip_height = chip_height

    def plot_tree(
        self,
        root: ClockNode,
        save_path: str = "data/clock_tree.html",
        delays: dict | None = None,
    ):
        """
        Строит двумерный интерактивный график дерева синхронизации (с Манхэттенской
        трассировкой проводов) и сохраняет его в автономный HTML-файл.
        """
        fig = go.Figure()

        # 1. Границы кристалла
        fig.add_shape(
            type="rect",
            x0=0,
            y0=0,
            x1=self.chip_width,
            y1=self.chip_height,
            line=dict(color="black", width=1.5, dash="dash"),
            fillcolor="rgba(250, 250, 252, 0.5)",
            layer="below",
        )

        # Разделяем провода по направлению (слоям металлизации) и наличию snaking:
        # горизонтальные сегменты — нечётные металлы (M1, M3, ...),
        # вертикальные сегменты — чётные металлы (M2, M4, ...).
        horiz_x, horiz_y = [], []
        vert_x, vert_y = [], []
        snaked_horiz_x, snaked_horiz_y = [], []
        snaked_vert_x, snaked_vert_y = [], []
        via_x, via_y = [], []

        sources, buffers, branches, sinks = [], [], [], []

        def traverse(node: ClockNode, incoming_seg=None):
            if node.node_type == "source":
                sources.append(node)
            elif node.node_type == "buffer":
                buffers.append(node)
            elif node.node_type == "branch":
                branches.append(node)
            elif node.node_type == "sink":
                sinks.append(node)

            for child in node.children:
                manhattan = abs(child.x - node.x) + abs(child.y - node.y)
                wire_len = getattr(child, "wire_length_to_parent", manhattan)
                is_snaked = wire_len > manhattan + 1e-6

                pts = _route_edge(node.x, node.y, child.x, child.y, incoming_seg)

                # Если L-маршрут имеет излом (переход между горизонтальным и вертикальным слоями),
                # фиксируем точку переходного отверстия (via)
                if len(pts) == 3:
                    via_x.append(pts[1][0])
                    via_y.append(pts[1][1])

                for i in range(len(pts) - 1):
                    (x1, y1), (x2, y2) = pts[i], pts[i + 1]
                    is_horiz = (y1 == y2 and x1 != x2)
                    seg_x = [x1, x2, None]
                    seg_y = [y1, y2, None]

                    if is_snaked:
                        if is_horiz:
                            snaked_horiz_x.extend(seg_x)
                            snaked_horiz_y.extend(seg_y)
                        else:
                            snaked_vert_x.extend(seg_x)
                            snaked_vert_y.extend(seg_y)
                    else:
                        if is_horiz:
                            horiz_x.extend(seg_x)
                            horiz_y.extend(seg_y)
                        else:
                            vert_x.extend(seg_x)
                            vert_y.extend(seg_y)

                last_seg = (pts[-2], pts[-1]) if len(pts) >= 2 else None
                traverse(child, last_seg)

        traverse(root)

        # 2. Отрисовка обычных проводов по слоям металлизации
        if horiz_x:
            fig.add_trace(
                go.Scatter(
                    x=horiz_x,
                    y=horiz_y,
                    mode="lines",
                    line=dict(color="rgba(30, 136, 229, 0.75)", width=1.8),
                    hoverinfo="skip",
                    name="Горизонтальные трассы (нечётные слои: M1/M3)",
                )
            )

        if vert_x:
            fig.add_trace(
                go.Scatter(
                    x=vert_x,
                    y=vert_y,
                    mode="lines",
                    line=dict(color="rgba(117, 117, 117, 0.75)", width=1.8),
                    hoverinfo="skip",
                    name="Вертикальные трассы (чётные слои: M2/M4)",
                )
            )

        # 3. Отрисовка удлинённых проводов (Wire Snaking) по слоям
        if snaked_horiz_x:
            fig.add_trace(
                go.Scatter(
                    x=snaked_horiz_x,
                    y=snaked_horiz_y,
                    mode="lines",
                    line=dict(color="rgba(229, 57, 53, 0.9)", width=2.2, dash="dot"),
                    hoverinfo="skip",
                    name="Snaking — горизонталь (нечётные слои: M1/M3)",
                )
            )

        if snaked_vert_x:
            fig.add_trace(
                go.Scatter(
                    x=snaked_vert_x,
                    y=snaked_vert_y,
                    mode="lines",
                    line=dict(color="rgba(251, 140, 0, 0.9)", width=2.2, dash="dot"),
                    hoverinfo="skip",
                    name="Snaking — вертикаль (чётные слои: M2/M4)",
                )
            )

        # 3б. Точки смены слоя металлизации (Via) на изломах трасс
        if via_x:
            fig.add_trace(
                go.Scatter(
                    x=via_x,
                    y=via_y,
                    mode="markers",
                    marker=dict(size=4, color="black", symbol="circle-open"),
                    hoverinfo="skip",
                    name="Переходные отверстия (Via: нечёт. ↔ чёт. слой)",
                )
            )

        def make_hover(n: ClockNode) -> str:
            info = [
                f"<b>{n.id}</b> ({n.node_type})",
                f"Координаты: ({n.x}, {n.y})",
            ]
            b_type = getattr(n, "buffer_type", None) or getattr(n, "buffer_ref", None)
            if b_type:
                b_name = getattr(b_type, "id", getattr(b_type, "name", b_type))
                info.append(f"Тип буфера: {b_name}")
            if delays and n.id in delays:
                info.append(f"Задержка: <b>{delays[n.id]:.4f} нс</b>")
            w_len = getattr(n, "wire_length_to_parent", 0.0)
            if w_len > 0:
                info.append(f"Длина провода от родителя: {w_len:.2f}")
            return "<br>".join(info)

        total_nodes = len(sources) + len(buffers) + len(branches) + len(sinks)
        show_labels = total_nodes <= 150

        # 4. Sinks (Терминалы)
        if sinks:
            has_delays = bool(delays) and any(s.id in delays for s in sinks)
            marker_style = dict(size=7, symbol="square", line=dict(width=0.5, color="darkblue"))

            if has_delays:
                sink_delays = [delays.get(s.id, 0.0) for s in sinks]
                marker_style.update(
                    color=sink_delays,
                    colorscale="Viridis",
                    showscale=True,
                    colorbar=dict(title="Задержка (нс)", x=1.02),
                )
            else:
                marker_style["color"] = "blue"

            fig.add_trace(
                go.Scatter(
                    x=[s.x for s in sinks],
                    y=[s.y for s in sinks],
                    mode="markers+text" if show_labels else "markers",
                    text=[s.id for s in sinks] if show_labels else None,
                    textposition="bottom left",
                    textfont=dict(size=8, color="darkblue"),
                    marker=marker_style,
                    hovertext=[make_hover(s) for s in sinks],
                    hoverinfo="text",
                    name=f"Sinks (Терминалы: {len(sinks)})",
                )
            )

        # 5. Branch-узлы
        if branches:
            fig.add_trace(
                go.Scatter(
                    x=[b.x for b in branches],
                    y=[b.y for b in branches],
                    mode="markers+text" if show_labels else "markers",
                    text=[b.id for b in branches] if show_labels else None,
                    textposition="top right",
                    textfont=dict(size=8, color="olive"),
                    marker=dict(size=8, color="olive", symbol="diamond"),
                    hovertext=[make_hover(b) for b in branches],
                    hoverinfo="text",
                    name=f"Branch (Ветвления: {len(branches)})",
                )
            )

        # 6. Buffers (Буферы)
        if buffers:
            fig.add_trace(
                go.Scatter(
                    x=[b.x for b in buffers],
                    y=[b.y for b in buffers],
                    mode="markers+text" if show_labels else "markers",
                    text=[b.id for b in buffers] if show_labels else None,
                    textposition="top right",
                    textfont=dict(size=9, color="darkgreen"),
                    marker=dict(size=10, color="green", symbol="triangle-up"),
                    hovertext=[make_hover(b) for b in buffers],
                    hoverinfo="text",
                    name=f"Buffers (Буферы: {len(buffers)})",
                )
            )

        # 7. Clock Source (Корень)
        if sources:
            fig.add_trace(
                go.Scatter(
                    x=[src.x for src in sources],
                    y=[src.y for src in sources],
                    mode="markers+text",
                    text=[src.id for src in sources],
                    textposition="top center",
                    textfont=dict(size=12, color="red"),
                    marker=dict(size=13, color="red", symbol="circle"),
                    hovertext=[make_hover(src) for src in sources],
                    hoverinfo="text",
                    name="Clock Source (Корень)",
                )
            )

        fig.update_layout(
            title=dict(
                text=(
                    "<b>Визуализация дерева синхронизации (Clock Tree Topology)</b><br>"
                    "<span style='font-size:12px;color:gray'>"
                    "Слои металлизации: горизонтальные сегменты — нечётные металлы (M1/M3), "
                    "вертикальные — чётные (M2/M4)"
                    "</span>"
                ),
                x=0.5,
                font=dict(size=16),
            ),
            xaxis=dict(
                title="Координата X (нечётные слои металла: M1, M3)",
                range=[-50, self.chip_width + 50],
                showgrid=True,
                gridcolor="rgba(200, 200, 200, 0.5)",
                gridwidth=1,
                zeroline=False,
            ),
            yaxis=dict(
                title="Координата Y (чётные слои металла: M2, M4)",
                range=[-50, self.chip_height + 50],
                scaleanchor="x",
                scaleratio=1,
                showgrid=True,
                gridcolor="rgba(200, 200, 200, 0.5)",
                gridwidth=1,
                zeroline=False,
            ),
            template="plotly_white",
            hovermode="closest",
            legend=dict(
                yanchor="top",
                y=0.99,
                xanchor="left",
                x=0.01,
                bgcolor="rgba(255, 255, 255, 0.85)",
                bordercolor="lightgray",
                borderwidth=1,
            ),
        )

        if save_path.endswith(".png"):
            save_path = save_path[:-4] + ".html"

        os.makedirs(os.path.dirname(os.path.abspath(save_path)), exist_ok=True)
        fig.write_html(save_path, include_plotlyjs="cdn")
        print(f"-> Интерактивный график топологии дерева успешно сохранен по пути: {save_path}")
