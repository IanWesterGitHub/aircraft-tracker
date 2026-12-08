"""
Posting to X via OAuth 1.0a. Kept separate from main.py so test_post.py
can use it without needing a watchlist configured.
"""

import os
import requests

import config


def x_credentials_present() -> bool:
    return all([config.X_API_KEY, config.X_API_SECRET,
                config.X_ACCESS_TOKEN, config.X_ACCESS_TOKEN_SECRET])


def post_to_x(text: str, media_path: str = None):
    from requests_oauthlib import OAuth1

    auth = OAuth1(config.X_API_KEY, config.X_API_SECRET,
                  config.X_ACCESS_TOKEN, config.X_ACCESS_TOKEN_SECRET)

    media_id = None
    if media_path and os.path.exists(media_path):
        with open(media_path, "rb") as f:
            media_response = requests.post(
                "https://upload.twitter.com/1.1/media/upload.json",
                auth=auth,
                files={"media": f},
                timeout=30,
            )
        media_response.raise_for_status()
        media_id = media_response.json().get("media_id_string")

    payload = {"text": text}
    if media_id:
        payload["media"] = {"media_ids": [media_id]}

    response = requests.post(
        "https://api.x.com/2/tweets",
        auth=auth,
        json=payload,
        timeout=30,
    )
    response.raise_for_status()
    return response.json()
