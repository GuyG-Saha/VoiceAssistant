import jwt
import time
import os

from dotenv import load_dotenv
from pathlib import Path


load_dotenv()


def generate_vonage_jwt():
    application_id = "163704c3-e778-4a9d-bbc9-e4ca2673c8a2"
    # Load private key from file
    filepath = Path(r"C:\Users\guyg\Downloads\privatek.key")
    with open(filepath, 'r') as key_file:
        private_key = key_file.read()
    payload = {
        "application_id": application_id,
        "iat": int(time.time()),
        "exp": int(time.time()) + 3600
    }
    return jwt.encode(payload, private_key, algorithm="RS256")
