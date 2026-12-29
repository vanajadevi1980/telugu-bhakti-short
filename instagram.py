"""Post each finished Short to Instagram as a Reel (free Instagram Graph API; no web hosting needed).

Two stages, so the Reel goes live at the same time as the YouTube Short:
  1) generate_short.py uploads the video to Instagram right after the YouTube upload and writes a row
     into the "Instagram Queue" tab of the Google Sheet (a container stays valid for 24 hours).
  2) `python instagram.py` (workflow "Instagram Reels Publisher") publishes every queued Reel whose time has come.

Needs two GitHub secrets: INSTAGRAM_ACCESS_TOKEN (a Facebook Page token) and INSTAGRAM_USER_ID.
Without them everything here is skipped and YouTube works exactly as before.
"""
import datetime as dt
import json
import os
import re
import subprocess
import tempfile
import sys
import time
from pathlib import Path
from typing import Optional

import requests

API = os.environ.get("META_API_VERSION", "v25.0")
GRAPH = f"https://graph.facebook.com/{API}"
RUPLOAD = f"https://rupload.facebook.com/ig-api-upload/{API}"
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
QUEUE_TAB = "Instagram Queue"
QUEUE_HEADERS = ["Episode_ID", "Container_ID", "Publish_At_IST", "Status", "Media_ID", "Created_IST", "Note"]
_STAMP = re.compile(r"(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) IST")


def configured() -> bool:
    return bool(os.environ.get("INSTAGRAM_ACCESS_TOKEN", "").strip() and os.environ.get("INSTAGRAM_USER_ID", "").strip())


def _token() -> str:
    return os.environ["INSTAGRAM_ACCESS_TOKEN"].strip()


def _uid() -> str:
    return os.environ["INSTAGRAM_USER_ID"].strip()


def _scrub(text: str) -> str:
    tok = os.environ.get("INSTAGRAM_ACCESS_TOKEN", "").strip()
    return text.replace(tok, "***") if tok else text


def _check(r, what: str) -> dict:
    try:
        data = r.json()
    except Exception:
        data = {}
    if r.status_code >= 400 or (isinstance(data, dict) and "error" in data):
        err = data.get("error", {}) if isinstance(data, dict) else {}
        msg = err.get("message") or r.text[:300]
        raise RuntimeError(_scrub(f"{what} failed: HTTP {r.status_code}: {msg}"))
    return data


def _fmt(when: dt.datetime) -> str:
    return when.astimezone(IST).strftime("%Y-%m-%d %H:%M IST")


def _parse(stamp: str) -> Optional[dt.datetime]:
    m = _STAMP.search(stamp or "")
    if not m:
        return None
    return dt.datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M").replace(tzinfo=IST)


# ----------------------------------------------------------------------------- caption
def build_caption(ep: dict, meta: dict) -> str:
    """English first, Telugu second. Always contains the word 'Short' (and #Short / #Shorts)."""
    en_title = meta.get("en_title") or ep["series_title"]
    lines = [f"{en_title} | Telugu Bhakti Short \U0001F64F", ""]
    if meta.get("en_desc"):
        lines += [meta["en_desc"], ""]
    if not ep["is_last"]:
        n = ep["part_num"]
        lines += [f"Part {n} | భాగం {n} - follow for the next part! | తర్వాతి భాగం కోసం ఫాలో అవ్వండి!", ""]
    narration = ep["narration"].strip()
    if len(narration) > 500:
        narration = narration[:500].rsplit(" ", 1)[0] + "…"
    lines += ["తెలుగు కథనం:", narration, ""]
    tags = ["#Short", "#Shorts"]
    for h in list(meta.get("hashtags", [])) + ["#Reels", "#TeluguReels", "#Bhakti"]:
        if h.lower() not in [x.lower() for x in tags]:
            tags.append(h)
    return ("\n".join(lines) + " ".join(tags[:30]))[:2200]


# ----------------------------------------------------------------------------- Meta API
def _transcode_ig_fallback(src: Path, dst: Path) -> Path:
    """Create a compact 720p Reels-safe MP4 fallback when rupload rejects the full-size file."""
    subprocess.run([
        "ffmpeg", "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-vf", "scale=720:1280:flags=lanczos,setsar=1",
        "-c:v", "libx264", "-profile:v", "high", "-level", "4.0",
        "-preset", "veryfast", "-crf", "25", "-maxrate", "1400k", "-bufsize", "2800k",
        "-g", "60", "-keyint_min", "60", "-sc_threshold", "0",
        "-pix_fmt", "yuv420p",
        "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        str(dst),
    ], check=True)
    return dst


def _upload_once(video_path: Path, caption: str) -> str:
    r = requests.post(
        f"{GRAPH}/{_uid()}/media",
        data={
            "media_type": "REELS",
            "upload_type": "resumable",
            "caption": caption,
            "share_to_feed": "true",
            "access_token": _token(),
        },
        timeout=60,
    )
    data = _check(r, "Creating the Instagram container")
    cid = data["id"]
    uri = data.get("uri") or f"{RUPLOAD}/{cid}"
    file_size = Path(video_path).stat().st_size
    with open(video_path, "rb") as fh:
        up = requests.post(
            uri,
            headers={
                "Authorization": f"OAuth {_token()}",
                "offset": "0",
                "file_size": str(file_size),
            },
            data=fh,
            timeout=900,
        )
    try:
        res = _check(up, "Uploading the video to Instagram")
    except RuntimeError as exc:
        body = _scrub(up.text[:400]) if hasattr(up, "text") else ""
        raise RuntimeError(f"{exc} (uri={uri}, size={file_size}, body={body})") from exc
    if isinstance(res, dict) and res.get("success") is False:
        raise RuntimeError(f"Uploading the video to Instagram failed: {res} (uri={uri}, size={file_size})")
    return cid


def create_reel_container(video_path: Path, caption: str) -> str:
    """Create a Reel container and upload with fresh-container retries and a 720p fallback."""
    last_exc: Optional[Exception] = None
    with tempfile.TemporaryDirectory() as tmp:
        fallback_mp4 = Path(tmp) / "ig_720p.mp4"
        for attempt in (1, 2, 3):
            target = video_path
            if attempt == 3:
                try:
                    print("Instagram retry 3: transcoding compact 720p fallback MP4...")
                    target = _transcode_ig_fallback(video_path, fallback_mp4)
                except Exception as enc_exc:
                    print(f"WARNING: 720p fallback transcode failed ({enc_exc}); retrying original file.")
                    target = video_path
            try:
                return _upload_once(target, caption)
            except Exception as exc:
                last_exc = exc
                print(f"WARNING: Instagram upload attempt {attempt}/3 failed: {_scrub(str(exc))[:300]}")
                if attempt < 3:
                    time.sleep(8 * attempt)
    raise RuntimeError(f"Instagram upload failed after 3 attempts: {last_exc}")


def container_status(cid: str) -> tuple[str, str]:
    r = requests.get(
        f"{GRAPH}/{cid}",
        params={"fields": "status_code,status", "access_token": _token()},
        timeout=60,
    )
    info = _check(r, "Reading the container status")
    return str(info.get("status_code", "UNKNOWN")), str(info.get("status", ""))


def wait_until_ready(cid: str, timeout: int = 480) -> None:
    deadline = time.time() + timeout
    while True:
        state, detail = container_status(cid)
        if state == "FINISHED":
            return
        if state in ("ERROR", "EXPIRED"):
            raise RuntimeError(f"Instagram could not process the video (status={state}, detail={detail}).")
        if time.time() > deadline:
            raise RuntimeError(f"Instagram is still processing the video after {timeout}s (status={state}, detail={detail}).")
        time.sleep(10)


def publish(cid: str) -> str:
    r = requests.post(f"{GRAPH}/{_uid()}/media_publish", data={"creation_id": cid, "access_token": _token()}, timeout=90)
    return str(_check(r, "Publishing the Reel")["id"])


def permalink(media_id: str) -> str:
    try:
        r = requests.get(f"{GRAPH}/{media_id}", params={"fields": "permalink", "access_token": _token()}, timeout=60)
        return str(_check(r, "Reading the Reel link").get("permalink", ""))
    except Exception:
        return ""


# ----------------------------------------------------------------------------- queue in the Google Sheet
def _queue_ws(wb):
    try:
        return wb.worksheet(QUEUE_TAB)
    except Exception as exc:
        if "WorksheetNotFound" not in type(exc).__name__:
            raise
    ws = wb.add_worksheet(title=QUEUE_TAB, rows=500, cols=len(QUEUE_HEADERS))
    ws.append_row(QUEUE_HEADERS)
    return ws


def queue_reel(wb, episode_id: str, video_path: Path, caption: str, publish_ist: dt.datetime,
               now: Optional[dt.datetime] = None) -> str:
    """Stage 1: upload the video to Instagram now; publish it at publish_ist (immediately if that is about now)."""
    now = now or dt.datetime.now(IST)
    cid = create_reel_container(video_path, caption)
    wait_until_ready(cid)
    when = min(publish_ist, now + dt.timedelta(hours=20))      # a container only lives 24 hours
    ws = _queue_ws(wb)
    if when <= now + dt.timedelta(minutes=2):
        media_id = publish(cid)
        ws.append_row([episode_id, cid, _fmt(now), "Published", media_id, _fmt(now), permalink(media_id)])
        print(f"Instagram Reel published now: {permalink(media_id) or media_id}")
        return "published"
    ws.append_row([episode_id, cid, _fmt(when), "Queued", "", _fmt(now), ""])
    print(f"Instagram Reel uploaded; it will be published at {_fmt(when)}")
    return "queued"


def publish_due(wb, now: Optional[dt.datetime] = None) -> int:
    """Stage 2: publish every queued Reel whose time has come."""
    now = now or dt.datetime.now(IST)
    ws = _queue_ws(wb)
    rows = ws.get_all_values()
    published = 0
    for i, row in enumerate(rows[1:], start=2):
        row = list(row) + [""] * (len(QUEUE_HEADERS) - len(row))
        episode, cid, when_s, status, _, created_s, _ = row[:7]
        if status != "Queued":
            continue
        when = _parse(when_s)
        if when is None or when > now:
            continue
        created = _parse(created_s) or now
        too_old = now - created > dt.timedelta(hours=23)
        try:
            state, detail = container_status(cid)
            if state != "FINISHED":
                raise RuntimeError(f"the video is {state} ({detail})")
            media_id = publish(cid)
            ws.update_cell(i, 4, "Published")
            ws.update_cell(i, 5, media_id)
            ws.update_cell(i, 7, permalink(media_id))
            print(f"Published {episode}: {permalink(media_id) or media_id}")
            published += 1
        except Exception as exc:
            note = _scrub(str(exc))[:200]
            print(f"WARNING: could not publish {episode} yet: {note}")
            if too_old or "EXPIRED" in note or "ERROR" in note:
                ws.update_cell(i, 4, "Failed")
            ws.update_cell(i, 7, note)
    return published


def _workbook():
    import gspread
    from google.oauth2 import service_account
    info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    creds = service_account.Credentials.from_service_account_info(
        info, scopes=["https://www.googleapis.com/auth/spreadsheets", "https://www.googleapis.com/auth/drive.readonly"])
    return gspread.authorize(creds).open_by_key(os.environ["GOOGLE_SHEET_ID"])


if __name__ == "__main__":
    if not configured():
        print("Instagram is not set up (INSTAGRAM_ACCESS_TOKEN / INSTAGRAM_USER_ID missing); nothing to do.")
        sys.exit(0)
    n = publish_due(_workbook())
    print(f"Done: {n} Reel(s) published.")
