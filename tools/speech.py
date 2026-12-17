from openai import OpenAI

from core.config import settings


def transcribe_audio(filename: str, content: bytes, content_type: str | None) -> str:
    client = OpenAI(api_key=settings.OPENAI_API_KEY)
    result = client.audio.transcriptions.create(
        model="whisper-1",
        file=(filename or "audio.webm", content, content_type or "application/octet-stream"),
    )
    text = (result.text or "").strip()
    if not text:
        raise ValueError("No speech detected in the audio")
    return text