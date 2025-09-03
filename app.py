import asyncio
import logging
import os
import dotenv
import resampy
import numpy as np
from google import genai
from google.genai import types
from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel
from pydub import AudioSegment

dotenv.load_dotenv()

# --- Configuration (Set these variables) ---
# Your Gemini API key, passed from your main application's environment
GEMINI_API_KEY = os.getenv("GEMINI_API_KEY")
client = genai.Client(
    http_options={"api_version": "v1beta"},
    api_key=GEMINI_API_KEY,
)

# Use the appropriate model for live streaming
GEMINI_LIVE_MODEL = "gemini-2.5-flash-live-preview"

# The public-facing endpoint for your WebSocket server
WEBSOCKET_ENDPOINT = "wss://f53f44bb0f8c.ngrok-free.app/vonage-ws"

# --- Global State and Logging ---
app = FastAPI()
call_registry = {}  # Store call UUIDs
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


# --- Helper Functions ---
def resample_vonage_audio(audio_bytes: bytes) -> bytes:
    """
    Resamples 8kHz 16-bit mono PCM audio from Vonage to 16kHz for Gemini.
    Returns the resampled audio as bytes.
    """
    # Convert bytes to a numpy array of signed 16-bit integers
    audio_np = np.frombuffer(audio_bytes, dtype=np.int16)

    # Resample the audio using resampy, which is non-blocking
    resampled_np = resampy.resample(audio_np, 8000, 16000)

    # Convert the resampled numpy array back to bytes
    resampled_bytes = resampled_np.astype(np.int16).tobytes()
    return resampled_bytes


def convert_gemini_audio(audio_bytes: bytes) -> bytes:
    """
    Resamples 24kHz 16-bit mono PCM audio from Gemini to 8kHz for Vonage.
    """
    audio_np = np.frombuffer(audio_bytes, dtype=np.int16)
    resampled_np = resampy.resample(audio_np, 24000, 8000)
    return resampled_np.astype(np.int16).tobytes()


# --- FastAPI Endpoints ---

@app.get("/answer")
async def answer(uuid: str, conversation_uuid: str):
    """
    Initial webhook for a Vonage inbound call.
    Returns the NCCO (Call Control Object) to connect the call to our WebSocket.
    """
    call_registry[conversation_uuid] = uuid
    logger.info(f"Received inbound call webhook for UUID: {uuid}, Conversation UUID: {conversation_uuid}")
    logger.info(f"Vonage WebSocket URI will be: {WEBSOCKET_ENDPOINT}")

    ncco_actions = [
        {
            "action": "talk",
            "text": "Welcome to Proxibit crypto investments! How can I help you?",
            "language": "en-GB",
            "bargeIn": False
        },
        {
            "action": "connect",
            "from": "Vonage",
            "endpoint": [
                {
                    "type": "websocket",
                    "uri": WEBSOCKET_ENDPOINT,
                    "content_type": "audio/l16;rate=8000",
                    "headers": {
                        "call_uuid": uuid,
                        "conversation_uuid": conversation_uuid
                    }
                }
            ],
        }
    ]
    return JSONResponse(ncco_actions)


@app.websocket("/vonage-ws")
async def websocket_endpoint(websocket: WebSocket):
    """
    Core WebSocket Endpoint for the live conversation with Gemini Live API.
    Handles the bidirectional audio streaming.
    """
    await websocket.accept()
    logger.info("Vonage WebSocket connection established.")

    try:
        # Get call metadata from the initial message
        vonage_initial_message = await websocket.receive_json()
        conversation_uuid = vonage_initial_message.get("conversation_uuid")
        call_uuid = vonage_initial_message.get("call_uuid")
        logger.info(f"Vonage Initial Message - Call UUID: {call_uuid}, Conversation UUID: {conversation_uuid}")
    except Exception as e:
        logger.error(f"Failed to receive initial Vonage JSON message: {e}")
        await websocket.close()
        return

    # Create a queue to buffer audio from Vonage before sending to Gemini
    audio_queue = asyncio.Queue()

    # --- Asynchronous tasks for concurrent processing ---
    async def vonage_to_queue():
        """Listens for Vonage audio and puts it in the queue."""
        try:
            while True:
                vonage_message = await websocket.receive_bytes()
                await audio_queue.put(vonage_message)
                if not vonage_message:
                    # Signal the end of the stream
                    logger.info(f"Vonage WebSocket disconnected for call {call_uuid}.")
                    break
        except WebSocketDisconnect:
            logger.info(f"Vonage WebSocket disconnected gracefully for call {call_uuid}.")
        except Exception as e:
            logger.error(f"Error receiving from Vonage WebSocket: {e}", exc_info=True)
        finally:
            await audio_queue.put(None)  # Signal consumer to exit

    async def gemini_stream_processor():
        """Sends audio from the queue to Gemini and streams back the response."""
        try:
            # Define your system instruction as a Content object
            system_instruction = genai.types.Content(
                parts=[genai.types.Part(text="You are Proxibit AI a friendly and helpful virtual assistant")]
            )

            # Configuration for the Gemini Live session
            live_connect_config = genai.types.LiveConnectConfig(
                response_modalities=["AUDIO"],
                speech_config=genai.types.SpeechConfig(
                    voice_config=genai.types.VoiceConfig(
                        prebuilt_voice_config=genai.types.PrebuiltVoiceConfig(
                            voice_name="Aoede",
                        )
                    )
                ),
                system_instruction=system_instruction
            )

            # Use 'async with' to ensure the session is properly managed and closed.
            async with genai.aio.live.connect(
                    model=GEMINI_LIVE_MODEL,
                    config=live_connect_config
            ) as gemini_live_session:
                logger.info(f"Gemini Live API session started for call {call_uuid}.")

                while True:
                    # Wait for audio from the queue (non-blocking)
                    vonage_audio_bytes = await audio_queue.get()
                    if vonage_audio_bytes is None:
                        logger.info("Audio queue consumer exiting.")
                        break

                    # Resample Vonage's 8kHz audio to Gemini's 16kHz requirement
                    resampled_audio = resample_vonage_audio(vonage_audio_bytes)

                    # Send resampled audio to Gemini
                    await gemini_live_session.send_realtime_input(
                        audio=genai.types.Blob(data=resampled_audio, mime_type="audio/pcm;rate=16000")
                    )

                    # Now, process Gemini's responses as they come back
                    async for chunk in gemini_live_session.receive():
                        if chunk.audio:
                            for audio_chunk in chunk.audio.audio_chunks:
                                gemini_audio_data = audio_chunk.data

                                # Convert Gemini's 24kHz audio back to 8kHz for Vonage
                                vonage_output_audio = convert_gemini_audio(gemini_audio_data)

                                # Send the audio chunk back to the Vonage WebSocket
                                await websocket.send_bytes(vonage_output_audio)

        except Exception as e:
            logger.error(f"Error in Gemini stream processor for call {call_uuid}: {e}", exc_info=True)
            # Ensure the Vonage WebSocket is closed on error
            if websocket.scope["state"] == "CONNECTED":
                await websocket.close()
        finally:
            logger.info("Gemini stream processor task finished.")

    # Start both tasks and wait for them to complete
    producer_task = asyncio.create_task(vonage_to_queue())
    consumer_task = asyncio.create_task(gemini_stream_processor())
    await asyncio.gather(producer_task, consumer_task)

    logger.info(f"All tasks for call {call_uuid} completed.")
