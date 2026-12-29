"""Chat-handler integration: paused task -> next message resumes or cancels it.

Uses the real ``_handle_chat`` (DB, task lock, streaming) with the browser
replaced by the offline  site from test_resilient_agent.
"""
from __future__ import annotations

import asyncio
import os
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

_tmp = tempfile.mkdtemp()
os.environ.setdefault("BROWZY_DATA_DIR", _tmp)

from browzy.backend import backend as b  # noqa: E402
from browzy.backend.database import init_db  # noqa: E402
from browzy.backend.resilient_agent import ResilientAgent, peek_pending, store_pending  # noqa: E402
from test_resilient_agent import PLAN, TASK, ZEPTO, FakeSite  # noqa: E402


class Capture:
    def __init__(self):
        self.msgs = []


async def _drive(site: FakeSite, session: str, text: str):
    sent = []

    async def send_personal(ws, payload):
        sent.append(payload)

    async def emit(tool, label):
        sent.append({"type": "action", "label": label})

    async def home(platform, query):
        return ZEPTO

    def factory(websocket, session_id, model, thinking_model):
        return ResilientAgent(site, emit=emit, llm=None, parse=b.parse_instruction,
                              home=home, human_wait=0.05, human_poll=0.0)

    b._make_resilient_agent = factory
    b.manager.send_personal = send_personal
    await b._handle_chat(object(), {"type": "chat", "text": text, "session_id": session})
    return "".join(m["data"] for m in sent if m.get("type") == "token"), sent


def test_location_question_then_user_reply_resumes_the_same_task():
    init_db()
    site = FakeSite(catalog=["gta6 standard edition"], needs_location=True)
    session = "s-loc"
    agent = ResilientAgent(
        site, emit=lambda *a: asyncio.sleep(0), llm=None, parse=b.parse_instruction,
        home=lambda p, q: asyncio.sleep(0, ZEPTO), human_wait=0.05, human_poll=0.0)
    res = asyncio.run(agent.run(TASK, PLAN))
    assert res.status == "ask" and res.pending.kind == "location"
    store_pending(session, res.pending)

    answer, sent = asyncio.run(_drive(site, session, "400001"))
    assert "buy now" in answer.lower() and "stopped" in answer.lower(), answer
    assert site.typed == ["400001"]
    assert peek_pending(session) is None  # consumed


def test_cancel_drops_the_paused_task():
    init_db()
    site = FakeSite(catalog=[], needs_location=True)
    session = "s-cancel"
    agent = ResilientAgent(
        site, emit=lambda *a: asyncio.sleep(0), llm=None, parse=b.parse_instruction,
        home=lambda p, q: asyncio.sleep(0, ZEPTO), human_wait=0.05, human_poll=0.0)
    res = asyncio.run(agent.run(TASK, PLAN))
    store_pending(session, res.pending)
    answer, _ = asyncio.run(_drive(site, session, "cancel that"))
    assert "dropped" in answer.lower()
    assert peek_pending(session) is None


def test_site_switch_reply_is_guidance_not_a_new_task():
    site = FakeSite(catalog=[])
    agent = ResilientAgent(
        site, emit=lambda *a: asyncio.sleep(0), llm=None, parse=b.parse_instruction,
        home=lambda p, q: asyncio.sleep(0, ZEPTO), human_wait=0.05, human_poll=0.0)
    res = asyncio.run(agent.run(TASK, PLAN))
    assert res.status == "ask" and res.pending.kind == "no_results"
    assert not b._is_new_task(res.pending, "try flipkart instead")
    assert not b._is_new_task(res.pending, "search playstation controller")
    assert b._is_new_task(res.pending, "open youtube and play lofi")
    agent._apply_guidance(res.pending, "search playstation controller")
    assert res.pending.contract.site == "zepto"
    assert res.pending.contract.query == "playstation controller"
    res.pending.contract.query = "gta 6"
    agent._apply_guidance(res.pending, "try flipkart instead")
    assert res.pending.contract.site == "flipkart" and res.pending.contract.query == "gta 6"
    assert res.pending.searched is False


if __name__ == "__main__":
    bad = 0
    for n, f in sorted(globals().items()):
        if n.startswith("test_"):
            try:
                f(); print("PASS", n)
            except Exception as e:  # noqa: BLE001
                bad += 1
                import traceback; traceback.print_exc(); print("FAIL", n, repr(e))
    sys.exit(1 if bad else 0)
