import os
import plotly.graph_objects as go
from models import ClockNode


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

        # 1. Границы кристалла (пунктирный прямоугольник, как в оригинале)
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

        # Списки для проводов (обычных и удлинённых snaking)
        wire_x, wire_y = [], []
        snaked_x, snaked_y = [], []

        # Списки узлов по категориям
        sources, buffers, branches, sinks = [], [], [], []

        def traverse(node: ClockNode):
            if node.node_type == "source":
                sources.append(node)
            elif node.node_type == "buffer":
                buffers.append(node)
            elif node.node_type == "branch":
                branches.append(node)
            elif node.node_type == "sink":
                sinks.append(node)

            for child in node.children:
                # Проверяем, было ли применено удлинение провода (wire snaking)
                manhattan = abs(child.x - node.x) + abs(child.y - node.y)
                wire_len = getattr(child, "wire_length_to_parent", manhattan)
                is_snaked = wire_len > manhattan + 1e-6

                # Манхэттенский провод: сначала по X, затем по Y
                seg_x = [node.x, child.x, child.x, None]
                seg_y = [node.y, node.y, child.y, None]

                if is_snaked:
                    snaked_x.extend(seg_x)
                    snaked_y.extend(seg_y)
                else:
                    wire_x.extend(seg_x)
                    wire_y.extend(seg_y)

                traverse(child)

        traverse(root)

        # 2. Отрисовка обычных Манхэттенских проводов
        if wire_x:
            fig.add_trace(
                go.Scatter(
                    x=wire_x,
                    y=wire_y,
                    mode="lines",
                    line=dict(color="rgba(128, 128, 128, 0.6)", width=1.5),
                    hoverinfo="skip",
                    name="Провода (Manhattan)",
                )
            )

        # 3. Отрисовка удлинённых проводов (Wire Snaking) — если они есть
        if snaked_x:
            fig.add_trace(
                go.Scatter(
                    x=snaked_x,
                    y=snaked_y,
                    mode="lines",
                    line=dict(color="rgba(229, 57, 53, 0.85)", width=2, dash="dot"),
                    hoverinfo="skip",
                    name="Провода (Wire Snaking)",
                )
            )

        # Формирование текста всплывающей подсказки при наведении
        def make_hover(n: ClockNode) -> str:
            info = [
                f"<b>{n.id}</b> ({n.node_type})",
                f"Координаты: ({n.x}, {n.y})",
            ]
            b_type = getattr(n, "buffer_type", None)
            if b_type:
                b_name = getattr(b_type, "name", b_type)
                info.append(f"Тип буфера: {b_name}")
            if delays and n.id in delays:
                info.append(f"Задержка: <b>{delays[n.id]:.4f} нс</b>")
            w_len = getattr(n, "wire_length_to_parent", 0.0)
            if w_len > 0:
                info.append(f"Длина провода от родителя: {w_len:.2f}")
            return "<br>".join(info)

        # Показываем постоянные текстовые подписи на графике только если узлов не слишком много,
        # чтобы не загромождать test_hard / test_stress (при наведении подписи есть всегда)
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

        # 5. Branch-узлы (точки ветвления без буфера, если есть)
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

        # Настройка осей и макета (эквивалент plt.xlim(-50, width + 50) и aspect='equal')
        fig.update_layout(
            title=dict(
                text="<b>Визуализация дерева синхронизации (Clock Tree Topology)</b>",
                x=0.5,
                font=dict(size=16),
            ),
            xaxis=dict(
                title="Координата X",
                range=[-50, self.chip_width + 50],
                showgrid=True,
                gridcolor="rgba(200, 200, 200, 0.5)",
                gridwidth=1,
                zeroline=False,
            ),
            yaxis=dict(
                title="Координата Y",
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
        # include_plotlyjs="cdn" делает HTML лёгким; замените на True для открытия без интернета
        fig.write_html(save_path, include_plotlyjs="cdn")
        print(f"-> Интерактивный график топологии дерева успешно сохранен по пути: {save_path}")
