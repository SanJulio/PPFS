"""
Every inline <script> on the rendered Home page must parse. pytest never runs
the page's JS, so an unescaped quote in a template string literal would ship
silently and take the whole script block down. Uses `node --check` (CI installs
Node); skipped when node isn't on PATH.
"""
import os
import re
import shutil
import subprocess
import tempfile

import pytest

from tests.audit_clock import frozen_today
from tests.test_audit_money_oracles import TODAY, _seed_s1, _seed_s4, make_user  # noqa: F401

NODE = shutil.which("node")
INLINE = re.compile(r"<script(?![^>]*\bsrc=)(?![^>]*application/json)[^>]*>(.*?)</script>", re.S)


@pytest.mark.skipif(NODE is None, reason="node not installed")
@pytest.mark.parametrize("mode,seed", [("manual", _seed_s1), ("automatic", _seed_s4)])
def test_home_inline_scripts_parse(app, db_conn, make_user, mode, seed):
    uid, c = make_user(cycle_mode=mode)
    seed(db_conn, uid)
    with frozen_today(TODAY), app.app_context():
        html = c.get("/").get_data(as_text=True)
    blocks = INLINE.findall(html)
    assert len(blocks) >= 5
    bad = []
    for i, js in enumerate(blocks):
        fd, path = tempfile.mkstemp(suffix=".js")
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(js)
        try:
            r = subprocess.run([NODE, "--check", path], capture_output=True, text=True)
        finally:
            os.unlink(path)
        if r.returncode:
            bad.append((i, r.stderr.strip()[:300]))
    assert not bad, bad
