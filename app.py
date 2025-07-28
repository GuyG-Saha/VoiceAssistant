from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, FileResponse, PlainTextResponse
from openai import OpenAI
from dotenv import load_dotenv
import os
import httpx
import uuid
import json
from consts.prompts import SYSTEM_PROMPT
from consts.consts import VONAGE_VOICE_JWT

load_dotenv()

app = FastAPI()
client = OpenAI(api_key=os.getenv("OPENAI_API_KEY"))

# https://ee780445efb9.ngrok-free.app
NGROK_ID = 'ee780445efb9'
BASE_URL = f"https://{NGROK_ID}.ngrok-free.app"

call_registry = {}


@app.get("/")
def root():
    return {"message": "Proxibit Voice Assistant Ready"}


@app.get("/test", response_class=PlainTextResponse)
async def test_prompt(question: str):
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question}
    ]
    try:
        response = client.chat.completions.create(
            model="gpt-3.5-turbo",
            messages=messages,
            temperature=0.4,
            max_tokens=300
        )
        return response.choices[0].message.content.strip()
    except Exception as e:
        return f"Error: {e}"


@app.get("/test/speak")
async def speak(question: str):
    messages = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": question}
    ]
    try:
        chat_response = client.chat.completions.create(
            model="gpt-3.5-turbo",
            messages=messages,
            temperature=0.4,
            max_tokens=300
        )
        reply_text = chat_response.choices[0].message.content.strip()
        tts_response = client.audio.speech.create(
            model="tts-1",
            voice="shimmer",
            input=reply_text
        )
        with open("reply.mp3", "wb") as f:
            f.write(tts_response.content)

        return FileResponse("reply.mp3", media_type="audio/mpeg")
    except Exception as e:
        return PlainTextResponse(f"TTS Error: {e}", status_code=500)


@app.get("/answer")
async def answer(uuid: str, conversation_uuid: str):
    call_registry[conversation_uuid] = uuid
    return JSONResponse([
        {
            "action": "talk",
            "text": "Welcome to Proxibit! How can I help you?"
        },
        {
            "action": "record",
            "eventUrl": [f"{BASE_URL}/recording"],
            "endOnSilence": 3,
            "beepStart": True
        },
        {
            "action": "talk",
            "text": "One moment please while I process your answer..."
        }
    ])


@app.post("/recording")
async def recording(request: Request):
    try:
        raw_body = await request.body()
        body = raw_body.decode('utf-8', errors='ignore')
        print(f"Raw body (utf-8): {body}")
        if len(raw_body) == 0:
            return JSONResponse(
                content=[{"action": "talk", "text": "No input"}],
                status_code=400
            )
        json_body = json.loads(raw_body)
        recording_url = json_body["recording_url"]
        print(f"URL: {recording_url}")
        # Step 1: Download recording
        filename = f"recording_{uuid.uuid4().hex}.mp3"
        headers = {
            "Authorization": f"Bearer {VONAGE_VOICE_JWT}",
            "Accept": "audio/mpeg, audio/wav, audio/*, */*"
        }
        async with httpx.AsyncClient() as aclient:
            response = await aclient.get(recording_url, headers=headers)
            if response.status_code == 401:
                print(f"401 Response body: {response.text}")

            response.raise_for_status()
            content_type = response.headers.get("Content-Type", "")
            if not content_type.startswith("audio/"):
                raise ValueError(f"Invalid content-type: {content_type}")
            with open(filename, "wb") as f:
                f.write(response.content)

        # Step 2: Transcribe with Whisper
        with open(filename, "rb") as f:
            transcript = client.audio.transcriptions.create(model="whisper-1", file=f, response_format='text')
            print(transcript)

        user_text = transcript
        # Step 3: GPT response
        messages = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": user_text}
        ]
        chat_response = client.chat.completions.create(
            model="gpt-3.5-turbo",
            messages=messages,
            temperature=0.4,
            max_tokens=300
        )
        reply = chat_response.choices[0].message.content.strip()
        print(reply)
        # Step 4: Text-to-Speech
        tts = client.audio.speech.create(
            model="tts-1",
            voice="nova",
            input=reply
        )
        reply_filename = f"reply_{uuid.uuid4().hex}.mp3"
        with open(reply_filename, "wb") as f:
            f.write(tts.content)

        # Step 5: Return NCCO to play the response
        ncco = [
            {
                "action": "stream",
                "streamUrl": [f"{request.base_url}audio/{reply_filename}"]
            },
            {
                "action": "talk",
                "text": "Thank you for calling. Goodbye."
            }
        ]
        conversation_uuid = json_body["conversation_uuid"]
        call_uuid = call_registry.get(json_body["conversation_uuid"])
        if not call_uuid:
            raise ValueError(f"No call UUID found for conversation {conversation_uuid}")
        # Step 6: Transfer
        async with httpx.AsyncClient() as aclient:
            response = await aclient.patch(
                f"https://api.nexmo.com/v1/calls/{call_uuid}",
                headers={
                    "Authorization": f"Bearer {VONAGE_VOICE_JWT}",
                    "Content-Type": "application/json"
                },
                json={
                    "action": "transfer",
                    "destination": {
                        "type": "ncco",
                        "ncco": ncco
                    }
                }
            )
            print(response)
            if response.status_code != 200:
                print("❌ Transfer failed:", response.status_code, response.text)
            else:
                print("✅ Call transferred successfully")
    except Exception as e:
        print(f"{str(e)}")
        return JSONResponse(
            content=[{"action": "talk", "text": f"שגיאה פנימית: {e}"}],
            status_code=500
    )

# Serve audio files
from fastapi.staticfiles import StaticFiles

os.makedirs("audio", exist_ok=True)
app.mount("/audio", StaticFiles(directory="."), name="audio")


@app.get("/reply.mp3")
async def serve_reply():
    return FileResponse("reply.mp3", media_type="audio/mpeg")
