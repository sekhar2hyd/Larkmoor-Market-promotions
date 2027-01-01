"""Small web API in front of the Tuesday Review Agent."""

import logging
import os
import time
import uuid
from collections import OrderedDict, deque

from dotenv import load_dotenv

load_dotenv()

from fastapi import FastAPI, HTTPException, Request
from fastapi.middleware.cors import CORSMiddleware
from google.adk.runners import Runner
from google.adk.sessions import InMemorySessionService
from google.genai import types
from pydantic import BaseModel, Field

from review_agent.agent import root_agent

APP = "larkmoor"
USER = "web"
CONFIRM = "adk_request_confirmation"
MAX_SESSIONS = 200
PER_MINUTE = 15
PER_DAY = 500

log = logging.getLogger("review-agent")
sessions = InMemorySessionService()
runner = Runner(app_name=APP, agent=root_agent, session_service=sessions)
pending = OrderedDict()  # session_id -> confirmation waiting for an answer
recent = {}
today = {"day": None, "count": 0}

app = FastAPI(docs_url=None, redoc_url=None)
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        origin.strip()
        for origin in os.environ.get("ALLOWED_ORIGINS", "").split(",")
        if origin.strip()
    ],
    allow_origin_regex=os.environ.get("ALLOWED_ORIGIN_REGEX") or None,
    allow_methods=["POST"],
    allow_headers=["content-type"],
)


class Confirm(BaseModel):
    id: str
    approved: bool


class ChatRequest(BaseModel):
    session_id: str | None = None
    message: str | None = Field(default=None, max_length=1000)
    confirm: Confirm | None = None


def check_limits(request):
    now = time.time()
    day = int(now // 86400)
    if today["day"] != day:
        today.update(day=day, count=0)
        recent.clear()
    forwarded = request.headers.get("x-forwarded-for", "")
    caller = forwarded.split(",")[-1].strip() or request.client.host
    calls = recent.setdefault(caller, deque())
    while calls and now - calls[0] > 60:
        calls.popleft()
    if len(calls) >= PER_MINUTE or today["count"] >= PER_DAY:
        raise HTTPException(429, "Too many questions. Please try again later.")
    calls.append(now)
    today["count"] += 1


@app.get("/")
def health():
    return {"status": "ok"}


@app.post("/chat")
async def chat(body: ChatRequest, request: Request):
    check_limits(request)
    session_id = body.session_id
    if session_id and session_id not in pending:
        # The server restarted or the chat expired.
        raise HTTPException(410, "This chat has expired. Please start again.")
    if not session_id:
        if body.confirm:
            raise HTTPException(400, "Nothing to confirm.")
        session_id = uuid.uuid4().hex
        await sessions.create_session(
            app_name=APP, user_id=USER, session_id=session_id
        )
        pending[session_id] = None
        while len(pending) > MAX_SESSIONS:
            old, _ = pending.popitem(last=False)
            await sessions.delete_session(
                app_name=APP, user_id=USER, session_id=old
            )
    pending.move_to_end(session_id)

    waiting = pending[session_id]
    if body.confirm:
        if not waiting or waiting["id"] != body.confirm.id:
            raise HTTPException(409, "That confirmation is no longer valid.")
        pending[session_id] = None
        part = types.Part(
            function_response=types.FunctionResponse(
                id=waiting["id"],
                name=CONFIRM,
                response={"confirmed": body.confirm.approved},
            )
        )
    else:
        if waiting:
            raise HTTPException(409, "Please confirm or cancel first.")
        if not (body.message or "").strip():
            raise HTTPException(400, "Please type a question.")
        part = types.Part(text=body.message.strip())

    reply, saved, failed = [], False, False
    try:
        async for event in runner.run_async(
            user_id=USER,
            session_id=session_id,
            new_message=types.Content(role="user", parts=[part]),
        ):
            for call in event.get_function_calls():
                if call.name == CONFIRM:
                    details = (call.args or {}).get("toolConfirmation") or {}
                    pending[session_id] = {
                        "id": call.id,
                        "summary": details.get("hint", "Save this decision?"),
                    }
            for result in event.get_function_responses():
                if (
                    result.name == "record_decision"
                    and (result.response or {}).get("status") == "saved"
                ):
                    saved = True
            if event.error_code:
                failed = True
                log.error("Model error %s: %s", event.error_code, event.error_message)
            if event.is_final_response() and event.content and not event.partial:
                reply += [
                    p.text
                    for p in event.content.parts or []
                    if p.text and not p.thought
                ]
    except Exception:
        failed = True
        log.exception("Agent run failed")

    text = "\n".join(reply).strip()
    if pending[session_id]:
        text = "Please confirm this decision:"
    elif saved and not text:
        text = "Saved to the decision log."
    elif failed or not text:
        text = "Sorry, I couldn't answer that just now. Please try again."
    return {
        "session_id": session_id,
        "reply": text,
        "pending": pending[session_id],
        "saved": saved,
    }
