from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.serialization import load_pem_private_key
import os
import jwt
import json
import base64
import time
from dotenv import load_dotenv

from util.auth_utils import generate_vonage_jwt


load_dotenv()

def extract_public_key():
    # Get your private key (same way as in your JWT code)
    private_key_text = os.getenv("VONAGE_PRIVATE_KEY")
    # Fix newlines if needed
    private_key_text = private_key_text.replace('\\n', '\n')
    # Load the private key
    private_key = load_pem_private_key(private_key_text.encode(), password=None)
    # Extract public key
    public_key = private_key.public_key()
    # Convert to PEM format
    public_pem = public_key.public_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PublicFormat.SubjectPublicKeyInfo
    )
    print("Your public key:")
    print(public_pem.decode())


def debug_jwt():
    token = generate_vonage_jwt()
    print("Generated JWT:")
    print(token)
    print()
    parts = token.split('.')
    header = json.loads(base64.urlsafe_b64decode(parts[0] + '=='))
    print("Header:", header)
    payload = json.loads(base64.urlsafe_b64decode(parts[1] + '=='))
    print("Payload:", payload)
    required_claims = ['application_id', 'iat', 'exp']
    for claim in required_claims:
        if claim not in payload:
            print(f"Missing required claim: {claim}")
    current_time = int(time.time())
    print(f"Current time: {current_time}")
    print(f"Token iat: {payload.get('iat')}")
    print(f"Token exp: {payload.get('exp')}")


def debug_key_env_var_formats():
    private_key_text = os.getenv("VONAGE_PRIVATE_KEY")
    private_key_text = private_key_text.replace('\\n', '\n')
    print("Private key first line:", repr(private_key_text.split('\n')[0]))
    print("Private key last line:", repr(private_key_text.split('\n')[-1]))
    print("Private key length:", len(private_key_text))
    print("Contains \\r characters:", '\\r' in repr(private_key_text))
    # Try cleaning the key more aggressively
    cleaned_key = private_key_text.strip()
    cleaned_key = cleaned_key.replace('\\r\\n', '\n')
    cleaned_key = cleaned_key.replace('\\r', '\n')
    # Test with cleaned key
    payload = {
        "application_id": "163704c3-e778-4a9d-bbc9-e4ca2673c8a2",
        "iat": int(time.time()),
        "exp": int(time.time()) + 3600
    }
    try:
        token_cleaned = jwt.encode(payload, cleaned_key, algorithm="RS256")
        print("Token with cleaned key generated successfully")
        return token_cleaned
    except Exception as e:
        print("Error with cleaned key:", e)


if __name__ == "__main__":
    debug_key_env_var_formats()
