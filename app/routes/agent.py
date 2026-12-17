from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile, status
from pydantic import BaseModel

from agent.graph import run_leave_chat
from core.auth import AuthContext, get_auth_context
from tools.speech import transcribe_audio

router = APIRouter()


class ChatRequest(BaseModel):
    session_id: str
    message: str


class ChatResponse(BaseModel):
    session_id: str
    user_id: str
    reply: str


class SpeechResponse(BaseModel):
    session_id: str
    user_id: str
    text: str
    reply: str


@router.post("/chat", response_model=ChatResponse)
def chat(body: ChatRequest, auth: AuthContext = Depends(get_auth_context)):
    try:
        reply = run_leave_chat(
            session_id=body.session_id,
            user_id=auth.user_id,
            token=auth.token,
            message=body.message,
            input_mode="chat",
        )
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    return ChatResponse(
        session_id=body.session_id,
        user_id=auth.user_id,
        reply=reply,
    )


@router.post("/stt", response_model=SpeechResponse)
def speech_to_text(
    session_id: str = Form(...),
    file: UploadFile = File(...),
    auth: AuthContext = Depends(get_auth_context),
):
    content = file.file.read()
    if not content:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Audio file is empty",
        )

    try:
        text = transcribe_audio(file.filename or "audio.webm", content, file.content_type)
        reply = run_leave_chat(
            session_id=session_id,
            user_id=auth.user_id,
            token=auth.token,
            message=text,
            input_mode="voice",
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc))
    except PermissionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))

    return SpeechResponse(
        session_id=session_id,
        user_id=auth.user_id,
        text=text,
        reply=reply,
    )