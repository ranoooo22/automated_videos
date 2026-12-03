"""YouTube upload via the Data API v3 (free quota: 10,000 units/day, one upload ~1,600).

Plan C: uploads are always private. Unaudited API projects are locked to
private anyway; you flip the video to public yourself in YouTube Studio.
"""
from __future__ import annotations

import logging
import os
from pathlib import Path

log = logging.getLogger(__name__)
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube"]


def _client():
    from google.oauth2.credentials import Credentials
    from googleapiclient.discovery import build

    missing = [k for k in ("YT_CLIENT_ID", "YT_CLIENT_SECRET", "YT_REFRESH_TOKEN") if not os.environ.get(k)]
    if missing:
        raise RuntimeError(f"Missing YouTube credentials: {', '.join(missing)} (run scripts/auth_setup.py)")
    creds = Credentials(
        None,
        refresh_token=os.environ["YT_REFRESH_TOKEN"],
        client_id=os.environ["YT_CLIENT_ID"],
        client_secret=os.environ["YT_CLIENT_SECRET"],
        token_uri="https://oauth2.googleapis.com/token",
        scopes=SCOPES,
    )
    return build("youtube", "v3", credentials=creds, cache_discovery=False)


def upload(video: Path, thumb: Path | None, title: str, description: str, tags: list[str], cfg: dict) -> str:
    from googleapiclient.http import MediaFileUpload

    u = cfg["upload"]
    yt = _client()
    body = {
        "snippet": {
            "title": title[:100],
            "description": description[:4900],
            "tags": tags[:30],
            "categoryId": u["category_id"],
            "defaultLanguage": cfg["channel"]["language"],
            "defaultAudioLanguage": cfg["channel"]["language"],
        },
        "status": {"privacyStatus": u["privacy"], "selfDeclaredMadeForKids": u["made_for_kids"]},
    }
    req = yt.videos().insert(part="snippet,status", body=body,
                             media_body=MediaFileUpload(str(video), chunksize=8 << 20, resumable=True, mimetype="video/mp4"))
    resp = None
    while resp is None:
        status, resp = req.next_chunk()
        if status:
            log.info("upload %d%%", int(status.progress() * 100))
    vid = resp["id"]
    log.info("uploaded https://youtu.be/%s", vid)
    if thumb and thumb.exists():
        try:
            yt.thumbnails().set(videoId=vid, media_body=MediaFileUpload(str(thumb), mimetype="image/jpeg")).execute()
        except Exception as e:  # needs a phone-verified channel
            log.warning("thumbnail upload failed (is the channel phone-verified?): %s", e)
    return vid
