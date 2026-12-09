"""Render an empty public map for offline Streaming integration checks."""
from pathlib import Path
from jinja2 import Environment, FileSystemLoader


import sys
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from core.streaming_catalog import read


def render():
    templates = Path(__file__).resolve().parents[2] / "publisher" / "templates"
    env = Environment(loader=FileSystemLoader(templates), autoescape=True)
    return env.get_template("map.html").render(
        featured_streams=read(None)[1], grouped={}, stream_labels={}, stream_counts={}, chart_table={}, all_signals=[],
        markers=[], intel_links=[], graph=dict(nodes=[], edges=[]), case_actor_map={},
        span={}, charts=dict(pages=[], total=0),
    )


if __name__ == "__main__":
    import sys
    sys.stdout.buffer.write(render().encode("utf-8"))
