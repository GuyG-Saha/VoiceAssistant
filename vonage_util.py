import os
import base64
from dotenv import load_dotenv

load_dotenv()


api_key = "278dddf4"
api_secret = os.getenv("VONAGE_PRIVATE_KEY")
auth_str = f"{api_key}:{api_secret}"
auth_bytes = auth_str.encode("ascii")
auth_b64 = base64.b64encode(auth_bytes).decode("ascii")
headers = {"Authorization": f"Bearer {auth_b64}"}
