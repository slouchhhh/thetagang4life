"""Makes sure the GUI loads and runs an analysis without crashing (no browser needed)."""
from streamlit.testing.v1 import AppTest


def test_gui_runs_demo():
    at = AppTest.from_file("../app.py", default_timeout=60).run()
    at.button[0].click().run()
    assert not at.exception
    assert any(m.label.startswith("Profit chance") for m in at.metric)
