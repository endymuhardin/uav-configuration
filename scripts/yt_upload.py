#!/usr/bin/env -S uv run --script
# /// script
# requires-python = ">=3.11"
# dependencies = ["google-api-python-client>=2.100", "google-auth>=2.20", "google-auth-oauthlib>=1.0"]
# ///
"""Upload videos to a YouTube channel with the YouTube Data API v3 (OAuth desktop client)."""

import argparse
import os
import sys
from pathlib import Path

from google.auth.exceptions import GoogleAuthError
from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.errors import HttpError
from googleapiclient.http import MediaFileUpload

# upload: videos.insert; force-ssl: read the channel and its uploads, add the video to a playlist.
SCOPES = ["https://www.googleapis.com/auth/youtube.upload", "https://www.googleapis.com/auth/youtube.force-ssl"]
CHUNK_BYTES = 16 * 1024 * 1024
EXIT_TITLE_EXISTS = 4  # not an error for a rerun: the caller decides


class YtError(Exception):
    pass


def load_credentials(token: Path) -> Credentials:
    if not token.is_file():
        raise YtError(f"token not found: {token}; run the auth command first")
    # Scopes are the ones stored in the token. The refreshed access token is kept in memory only,
    # the file is never rewritten.
    creds = Credentials.from_authorized_user_file(str(token))
    if not creds.valid:
        if not creds.refresh_token:
            raise YtError(f"{token}: expired and has no refresh token; delete it and run auth again")
        try:
            creds.refresh(Request())
        except GoogleAuthError as e:
            raise YtError(f"{token}: refresh failed ({e}); delete it and run auth again") from e
    return creds


def my_channel(yt) -> dict:
    items = yt.channels().list(part="snippet,contentDetails", mine=True).execute().get("items", [])
    if len(items) != 1:
        raise YtError(f"the login owns {len(items)} channels, expected 1")
    return items[0]


def require_channel(yt, handle: str) -> dict:
    channel = my_channel(yt)
    actual = channel["snippet"].get("customUrl", "")
    if actual.lower() != handle.lower():
        raise YtError(f"the token belongs to {channel['snippet']['title']} ({actual}), not {handle}")
    return channel


def existing_titles(yt, channel: dict) -> dict[str, str]:
    uploads = channel["contentDetails"]["relatedPlaylists"]["uploads"]
    titles, page = {}, None
    while True:
        r = yt.playlistItems().list(part="snippet", playlistId=uploads, maxResults=50, pageToken=page).execute()
        for item in r.get("items", []):
            titles[item["snippet"]["title"]] = item["snippet"]["resourceId"]["videoId"]
        page = r.get("nextPageToken")
        if not page:
            return titles


def cmd_auth(args) -> None:
    client, token = Path(args.client_secret), Path(args.token)
    if not client.is_file():
        raise YtError(f"client secret not found: {client}")
    if token.exists():
        raise YtError(f"token already exists: {token}")
    if not token.parent.is_dir():
        raise YtError(f"token directory does not exist: {token.parent}")
    flow = InstalledAppFlow.from_client_secrets_file(str(client), SCOPES)
    creds = flow.run_local_server(port=0, prompt="consent", authorization_prompt_message=
                                  "Open this URL and choose the channel to upload to:\n{url}")
    fd = os.open(token, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(creds.to_json())
    channel = my_channel(build("youtube", "v3", credentials=creds, cache_discovery=False))
    print(f"token  {token}: {channel['snippet']['title']} ({channel['snippet'].get('customUrl')}), {channel['id']}")


def cmd_whoami(args) -> None:
    yt = build("youtube", "v3", credentials=load_credentials(Path(args.token)), cache_discovery=False)
    channel = my_channel(yt)
    print(f"{channel['snippet']['title']} ({channel['snippet'].get('customUrl')}), {channel['id']}")


def cmd_upload(args) -> None:
    video, description_file = Path(args.file), Path(args.description_file)
    if not video.is_file():
        raise YtError(f"video not found: {video}")
    if not description_file.is_file():
        raise YtError(f"description file not found: {description_file}")
    creds = load_credentials(Path(args.token))
    yt = build("youtube", "v3", credentials=creds, cache_discovery=False)
    channel = require_channel(yt, args.channel_handle)
    needed = "https://www.googleapis.com/auth/youtube.force-ssl"
    if needed not in (creds.scopes or []):
        raise YtError(f"{args.token} lacks the scope {needed} (needed to add to a playlist); delete it and run auth again")
    playlist = yt.playlists().list(part="snippet", id=args.playlist_id).execute().get("items", [])
    if len(playlist) != 1 or playlist[0]["snippet"]["channelId"] != channel["id"]:
        raise YtError(f"playlist {args.playlist_id} is not a playlist of {args.channel_handle}")
    titles = existing_titles(yt, channel)
    if args.title in titles:
        print(f"exists {args.title!r}: https://youtu.be/{titles[args.title]}", file=sys.stderr)
        sys.exit(EXIT_TITLE_EXISTS)
    body = {
        "snippet": {"title": args.title, "description": description_file.read_text(encoding="utf-8"),
                    "categoryId": args.category_id},
        "status": {"privacyStatus": args.privacy, "selfDeclaredMadeForKids": args.made_for_kids == "yes"},
    }
    media = MediaFileUpload(str(video), mimetype="video/mp4", chunksize=CHUNK_BYTES, resumable=True)
    request = yt.videos().insert(part="snippet,status", body=body, media_body=media)
    print(f"upload {video.name} -> {channel['snippet']['title']} / {playlist[0]['snippet']['title']}: "
          f"{args.title!r} ({args.privacy})", flush=True)
    response, last = None, -1
    while response is None:
        status, response = request.next_chunk(num_retries=5)
        if status and int(status.progress() * 10) != last:
            last = int(status.progress() * 10)
            print(f"upload {last * 10}%", flush=True)
    yt.playlistItems().insert(part="snippet", body={"snippet": {
        "playlistId": args.playlist_id, "resourceId": {"kind": "youtube#video", "videoId": response["id"]}}}).execute()
    print(f"done   https://youtu.be/{response['id']} in playlist {playlist[0]['snippet']['title']!r}")


def main() -> None:
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="command", required=True)

    a = sub.add_parser("auth", help="log in through the browser and store a token for one channel")
    a.add_argument("--client-secret", required=True, help="OAuth client JSON (type Desktop) from Google Cloud Console")
    a.add_argument("--token", required=True, help="token file to create, must not exist")
    a.set_defaults(func=cmd_auth)

    w = sub.add_parser("whoami", help="show the channel a token belongs to")
    w.add_argument("--token", required=True)
    w.set_defaults(func=cmd_whoami)

    u = sub.add_parser("upload", help="upload one video")
    u.add_argument("--token", required=True)
    u.add_argument("--channel-handle", required=True, help="e.g. @simeutfpv; the upload is refused for any other channel")
    u.add_argument("--file", required=True)
    u.add_argument("--title", required=True, help="exit code 4, nothing uploaded, when the channel already has a video with this title")
    u.add_argument("--description-file", required=True, help="text file with the video description")
    u.add_argument("--playlist-id", required=True, help="playlist of the channel the video is added to")
    u.add_argument("--privacy", required=True, choices=("private", "unlisted", "public"))
    u.add_argument("--category-id", required=True, help="YouTube category id, e.g. 2 = Autos & Vehicles")
    u.add_argument("--made-for-kids", required=True, choices=("yes", "no"))
    u.set_defaults(func=cmd_upload)

    args = p.parse_args()
    try:
        args.func(args)
    except YtError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        sys.exit(1)
    except HttpError as e:
        print(f"ERROR: YouTube API: {e}", file=sys.stderr)
        sys.exit(1)


if __name__ == "__main__":
    main()
