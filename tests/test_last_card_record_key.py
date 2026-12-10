"""The card finds its Smart Records by the same key the stop keeps them under, even when the stop read
the card after its quotes and dashes were evened out (last-card.js _recKey == stop_plugins.card_key)."""
import json
import shutil
import subprocess
from pathlib import Path

import pytest

from engine import stop_plugins as sp

JS = Path(__file__).resolve().parents[1] / "src" / "web" / "static" / "js" / "last-card.js"

CARDS = [
    {"title": "Don’t lose renewals", "headline": "Acme’s terms — sent", "what_was_done": "Sent  them."},
    {"title": "Plain", "headline": "Nothing special.", "what_was_done": ""},
    {"title": "“Quoted”", "headline": "A b – c"},
]


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
@pytest.mark.parametrize("card", CARDS)
def test_the_card_and_the_stop_agree_on_the_key(card):
    script = ("global.window=global; global.document={addEventListener(){},querySelectorAll(){return []},readyState:'complete',"
              "documentElement:{getAttribute(){return null}}}; global.requestAnimationFrame=()=>0;"
              "try{require(%s)}catch(e){}; process.stdout.write(JSON.stringify(window.VNLastCard.recKey(%s)))"
              % (json.dumps(str(JS)), json.dumps(card)))
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30)
    assert json.loads(out.stdout) == sp.card_key(card), out.stderr[-400:]
