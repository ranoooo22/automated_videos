"""Run ONCE on your own computer to get the YouTube refresh token.

    pip install google-auth-oauthlib
    python scripts/auth_setup.py path/to/client_secret.json

A browser opens; log in with the Google account that owns the channel and
choose the channel. The script prints three values to store as GitHub
repository secrets: YT_CLIENT_ID, YT_CLIENT_SECRET, YT_REFRESH_TOKEN.

Important: the OAuth consent screen must be set to "In production", not
"Testing". In Testing mode the refresh token expires after 7 days.
"""
import json
import sys

from google_auth_oauthlib.flow import InstalledAppFlow

SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube"]

if len(sys.argv) != 2:
    sys.exit(__doc__)
path = sys.argv[1]
flow = InstalledAppFlow.from_client_secrets_file(path, SCOPES)
creds = flow.run_local_server(port=0, prompt="consent", access_type="offline")
info = json.load(open(path))
info = info.get("installed") or info.get("web")
print("\nStore these as GitHub repository secrets (Settings > Secrets and variables > Actions):\n")
print("YT_CLIENT_ID     =", info["client_id"])
print("YT_CLIENT_SECRET =", info["client_secret"])
print("YT_REFRESH_TOKEN =", creds.refresh_token)
print("\nDo not paste these anywhere else, and do not commit client_secret.json.")
