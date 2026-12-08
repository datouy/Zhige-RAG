from __future__ import annotations

import re
from pathlib import Path


ROOT = Path(__file__).resolve().parent.parent


def test_frontend_state_layer_covers_all_mutable_chat_app_fields():
    app = (ROOT / "ui" / "web" / "js" / "app.js").read_text(encoding="utf-8")
    state = (ROOT / "ui" / "web" / "js" / "state.js").read_text(encoding="utf-8")
    fields = set(re.findall(r"this\.([A-Za-z_][A-Za-z0-9_]*)", app))
    methods = set(
        re.findall(
            r"^\s{4}(?:async\s+)?([A-Za-z_][A-Za-z0-9_]*)\s*\(",
            app,
            flags=re.MULTILINE,
        )
    )
    defaults = set(
        re.findall(
            r"^\s{4}([A-Za-z_][A-Za-z0-9_]*):",
            state,
            flags=re.MULTILINE,
        )
    )
    assert fields - methods - {"appState"} <= defaults


def test_frontend_state_script_loads_before_application():
    html = (ROOT / "ui" / "web" / "index.html").read_text(encoding="utf-8")
    assert html.index('/js/state.js') < html.index('/js/app.js')
