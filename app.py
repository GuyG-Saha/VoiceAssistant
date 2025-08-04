from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse, FileResponse, PlainTextResponse
from openai import OpenAI
import logging
from dotenv import load_dotenv
import os
import io
import httpx
import uuid
import json
from fastapi import WebSocket, WebSocketDisconnect
from google import genai
from google.genai.types import (
    GenerationConfig,
    # LiveConnectConfig, # Not directly used in this client-side connect, but good to know
    SpeechConfig,
    VoiceConfig,
    PrebuiltVoiceConfig,
    HarmBlockThreshold,
    HarmCategory,
    Part,
    Content
)
from consts.prompts import SYSTEM_PROMPT
from consts.consts import VONAGE_VOICE_JWT
from pydub import AudioSegment

load_dotenv()

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

app = FastAPI()

gemini_client = genai.Client(api_key=os.getenv("GEMINI_API_KEY"))
GEMINI_LIVE_MODEL = "gemini-2.5-flash-preview-native-audio-dialog"

# https://f53f44bb0f8c.ngrok-free.app
NGROK_ID = 'f53f44bb0f8c'
BASE_URL = f"https://{NGROK_ID}.ngrok-free.app"
WEBSOCKET_ENDPOINT = f"wss://{BASE_URL.replace('https://', '')}/vonage-ws"

call_registry = {}
gemini_session_pool = {}


@app.get("/")
def root():
    return {"message": "Proxibit Voice Assistant Ready"}


@app.get("/answer")
async def answer(uuid: str, conversation_uuid: str):
    call_registry[conversation_uuid] = uuid
    print(f"Received inbound call webhook for UUID: {uuid}, Conversation UUID: {conversation_uuid}")
    print(f"Vonage WebSocket URI will be: {WEBSOCKET_ENDPOINT}")
    ncco_actions = [
        {
            "action": "talk",
            "text": "Welcome to Proxibit crypto investments! How can I help you?",
            "language": "en-GB",
            "bargeIn": False
        },
        {
            "action": "connect",
            "endpoint": [
                {
                    "type": "websocket",
                    "uri": WEBSOCKET_ENDPOINT,
                    # Vonage's common WebSocket audio formats are:
                    # "audio/l16;rate=16000" (16-bit PCM, 16kHz)
                    # "audio/l16;rate=8000" (16-bit PCM, 8kHz)
                    # Gemini Live API input requires: Raw 16 bit PCM audio at 16kHz little-endian.
                    # So, "audio/l16;rate=16000" is the ideal choice here.
                    "content_type": "audio/l16;rate=16000",
                    "headers": {
                        "call_uuid": uuid,  # Pass call info to your WebSocket handler
                        "conversation_uuid": conversation_uuid
                    }
                }
            ],
        }
    ]
    return JSONResponse(ncco_actions)


# --- Core WebSocket Endpoint for Live Conversation ---

@app.websocket("/vonage-ws")
async def websocket_endpoint(websocket: WebSocket):
    await websocket.accept()
    logger.info("Vonage WebSocket connection established.")
    try:
        vonage_initial_message = await websocket.receive_json()
        conversation_uuid = vonage_initial_message.get("conversation_uuid")
        call_uuid = call_registry[conversation_uuid]
        logger.info(f"Vonage Initial Message - Call UUID: {call_uuid}, Conversation UUID: {conversation_uuid}")
    except Exception as e:
        logger.error(f"Failed to receive initial Vonage JSON message: {e}")
        await websocket.close()
        return

    gemini_live_session = None
    try:
        # Define your system instruction
        system_instruction_text = (
            "You are Proxibit AI, a friendly and helpful virtual assistant. "
            "You answer questions in a concise and clear manner. "
            "Speak in Hebrew unless the user explicitly switches to another language. "
            "Your goal is to provide excellent customer service."
        )

        # --- CRITICAL CHANGE HERE: Corrected system_instruction format ---
        live_connect_config = genai.types.LiveConnectConfig(
            response_modalities=["AUDIO", "TEXT"],
            speech_config=genai.types.SpeechConfig(
                # voice_config=genai.types.VoiceConfig(prebuilt_voice_config=genai.types.PrebuiltVoiceConfig(voice_name="he-IL-Wavenet-A")),
            ),
            # System instruction needs to be a Content object directly
            system_instruction="You are Proxibit AI a friendly and helpful virtual assistant",
        )
        # --- THIS IS THE CRITICAL AND CORRECT PART FOR LIVE API CONNECTION ---
        # Use 'async with' to ensure the session is properly managed and closed.
        async with gemini_client.aio.live.connect(
                model=GEMINI_LIVE_MODEL,  # Pass the model name directly
                config=live_connect_config
        ) as gemini_live_session:  # The session object is assigned here
            logger.info(f"Gemini Live API session started for call {call_uuid}.")

            # --- Bidirectional Audio Streaming Loop ---
            while True:
                # 1. Receive audio from Vonage
                vonage_message = await websocket.receive_bytes()

                if not vonage_message:
                    logger.info(f"Vonage WebSocket disconnected for call {call_uuid}.")
                    break

                # 2. Send Vonage audio to Gemini Live
                # Use send_realtime_input for continuous audio streaming
                await gemini_live_session.send_realtime_input(
                    audio=genai.types.Blob(data=vonage_message, mime_type="audio/pcm;rate=16000")
                )

                # 3. Receive responses from Gemini Live
                # Iterate over the messages received from the Gemini Live session
                async for chunk in gemini_live_session.receive():
                    if chunk.audio:
                        gemini_audio_data = chunk.audio.audio_chunks[0].data

                        # --- Audio Resampling (remains the same) ---
                        try:
                            audio_segment = AudioSegment.from_file(
                                io.BytesIO(gemini_audio_data),
                                format="raw",
                                sample_width=2,
                                channels=1,
                                frame_rate=24000
                            )
                            resampled_audio_segment = audio_segment.set_frame_rate(16000)
                            vonage_output_audio = resampled_audio_segment.export(
                                format="raw",
                                codec="pcm_s16le"
                            ).read()
                            await websocket.send_bytes(vonage_output_audio)
                        except Exception as audio_err:
                            logger.error(f"Error processing/resampling Gemini audio: {audio_err}", exc_info=True)
                            pass  # Handle gracefully

                    if chunk.text:
                        logger.info(f"Gemini (Text): {chunk.text}")  # For debugging/logging

    except WebSocketDisconnect:
        logger.info(f"Vonage WebSocket disconnected gracefully for call {call_uuid}.")
    except Exception as e:
        logger.error(f"Error during WebSocket communication for call {call_uuid}: {e}", exc_info=True)
    finally:
        logger.info(f"Cleanup for call {call_uuid}.")
        # The 'async with' statement handles closing gemini_live_session
        # We only need to ensure the Vonage websocket is closed if it's still open
        if websocket.scope["state"] == "CONNECTED":
            await websocket.close()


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
