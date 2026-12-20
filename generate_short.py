import asyncio
import datetime as dt
import io
import json
import os
import random
import subprocess
import tempfile
from pathlib import Path
from typing import Optional

import edge_tts
import gspread
import requests
from google import genai
from google.auth.transport.requests import Request
from google.oauth2 import service_account
from google.oauth2.credentials import Credentials
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload
from PIL import Image, ImageDraw

DRIVE_SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]
SHEETS_SCOPES = [
    "https://www.googleapis.com/auth/spreadsheets",
    "https://www.googleapis.com/auth/drive.readonly",
]
YT_SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]

MUSIC_TAG_FILES = {
    "narasimha_intense": "narasimha_ambient.mp3",
    "vishnu_epic": "vishnu_ocean_ambient.mp3",
    "shiva_rudram": "shiva_damaru_ambient.mp3",
    "krishna_flute": "krishna_bansuri_calm.mp3",
    "venkateswara_veena": "venkateswara_veena_calm.mp3",
}

GEMINI_MODEL = "gemini-3.5-flash-lite"


def get_sa_credentials(scopes: list[str]):
    info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    return service_account.Credentials.from_service_account_info(info, scopes=scopes)


def pick_episode_from_sheet(sheet_id: str, gemini_client: genai.Client):
    creds = get_sa_credentials(SHEETS_SCOPES)
    gc = gspread.authorize(creds)
    wb = gc.open_by_key(sheet_id)

    ws = None
    for candidate in wb.worksheets():
        if "episodes schedule" in candidate.title.lower():
            ws = candidate
            break
    if ws is None:
        ws = wb.sheet1

    values = ws.get_all_values()
    header_row_idx = None
    headers = []
    for i, row in enumerate(values, start=1):
        if "Episode_ID" in row and "Status" in row:
            header_row_idx = i
            headers = row
            break
    if header_row_idx is None:
        raise RuntimeError("Could not find 'Episodes Schedule' header row with Episode_ID and Status.")

    col = {name.strip(): idx + 1 for idx, name in enumerate(headers) if name.strip()}
    status_col = col["Status"]
    posted_date_col = col.get("Posted_Date")
    yt_url_col = col.get("YouTube_URL")

    for row_idx in range(header_row_idx + 1, len(values) + 1):
        row = values[row_idx - 1]
        ep_id = row[col["Episode_ID"] - 1].strip() if col.get("Episode_ID") else ""
        status = row[status_col - 1].strip().lower() if len(row) >= status_col else ""
        if ep_id and status in ("", "pending", "queued"):

            def get_field(key: str, default: str = "") -> str:
                c = col.get(key)
                if not c or len(row) < c:
                    return default
                return row[c - 1].strip()

            series_title = get_field("Series_Title", "పురాణ రహస్యం")
            part_no = get_field("Part_No", "1")
            deity = get_field("Deity", "Hindu Mythology")
            hook_te = get_field("Hook_3sec_Telugu")
            summary = get_field("Story_Summary")
            music_tag = get_field("Music_Tag", "vishnu_epic")
            voice = get_field("Voice_ID", "te-IN-MohanNeural")

            prompt = (
                "Write a concise 35-45 second Telugu narration for a YouTube Short based on this episode.\n"
                f"Episode: {ep_id} | Series: {series_title} (Part {part_no}) | Deity: {deity}\n"
                f"3-second hook: {hook_te}\n"
                f"Summary: {summary}\n"
                "Return ONLY the spoken Telugu narration starting with the hook, no markdown or headings."
            )
            fallback_text = f"{hook_te} {summary}".strip()
            try:
                resp = gemini_client.models.generate_content(model=GEMINI_MODEL, contents=prompt)
                narration = (resp.text or fallback_text).strip()
            except Exception as exc:  # fall back to sheet text if Gemini fails
                print(f"WARNING: Gemini narration failed ({exc}); using sheet text instead.")
                narration = fallback_text
            if not narration:
                raise RuntimeError(f"No narration text available for {ep_id}.")

            return {
                "ws": ws,
                "row_idx": row_idx,
                "status_col": status_col,
                "posted_date_col": posted_date_col,
                "yt_url_col": yt_url_col,
                "episode_id": ep_id,
                "title": f"{series_title} - Part {part_no} ({ep_id})",
                "deity": deity,
                "hook_te": hook_te,
                "narration": narration,
                "music_tag": music_tag,
                "voice": voice,
            }

    raise RuntimeError("No Pending/Queued rows found in Episodes Schedule.")


def download_bgm(folder_id: str, music_tag: str, dest_base: Path) -> Path:
    creds = get_sa_credentials(DRIVE_SCOPES)
    drive = build("drive", "v3", credentials=creds)
    query = f"'{folder_id}' in parents and trashed = false"
    res = drive.files().list(
        q=query,
        fields="files(id, name, mimeType)",
        pageSize=50,
        supportsAllDrives=True,
        includeItemsFromAllDrives=True,
    ).execute()
    files = [
        f
        for f in res.get("files", [])
        if (f.get("mimeType") or "").startswith("audio/")
        or (f.get("name") or "").lower().endswith((".mp3", ".wav", ".m4a", ".ogg"))
    ]
    if not files:
        raise RuntimeError("No audio files found in Bhakti_Music Drive folder.")

    preferred_name = MUSIC_TAG_FILES.get(music_tag, "").lower()
    chosen = next((f for f in files if (f.get("name") or "").lower() == preferred_name), None)
    if chosen is None:
        chosen = random.choice(files)

    data = drive.files().get_media(fileId=chosen["id"], supportsAllDrives=True).execute()
    ext = Path(chosen["name"]).suffix or ".mp3"
    out = dest_base.with_suffix(ext)
    out.write_bytes(data)
    return out


def fetch_artwork(prompt: str, out_path: Path) -> None:
    encoded = requests.utils.quote(prompt)
    url = f"https://image.pollinations.ai/prompt/{encoded}?width=1080&height=1920&nologo=true"
    try:
        r = requests.get(url, timeout=45)
        r.raise_for_status()
        img = Image.open(io.BytesIO(r.content)).convert("RGB").resize((1080, 1920))
        img.save(out_path, "JPEG", quality=92)
        return
    except Exception as exc:
        print(f"WARNING: artwork download failed ({exc}); using fallback image.")
        img = Image.new("RGB", (1080, 1920), (24, 14, 8))
        draw = ImageDraw.Draw(img)
        draw.ellipse((140, 420, 940, 1220), outline=(255, 185, 65), width=8)
        img.save(out_path, "JPEG", quality=90)


async def synthesize_voice(text: str, voice: str, out_path: Path) -> None:
    communicate = edge_tts.Communicate(text=text, voice=voice)
    await communicate.save(str(out_path))


def build_video(image_path: Path, voice_path: Path, bgm_path: Optional[Path], out_mp4: Path) -> None:
    probe = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(voice_path),
        ],
        capture_output=True, text=True, check=True,
    )
    duration = max(10.0, float(probe.stdout.strip()) + 1.5)
    fps = 30
    frames = int(duration * fps)

    video_chain = (
        f"[0:v]scale=1280:2280,zoompan=z='min(zoom+0.0008,1.15)':"
        f"d={frames}:s=1080x1920:fps={fps},format=yuv420p[v];"
    )

    # Voice: slight pitch lift, loudness normalise, back to 48 kHz stereo.
    voice_prep = (
        "[1:a]aresample=48000,asetrate=48000*1.02,atempo=1/1.02,aresample=48000,"
        "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,"
        "aformat=sample_fmts=fltp:channel_layouts=stereo"
    )

    if bgm_path is not None:
        # A labelled stream can be used only once, so the voice is split in two:
        # one copy drives the sidechain (ducking), the other goes into the final mix.
        audio_chain = (
            f"{voice_prep},asplit=2[voice1][voice2];"
            "[2:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume=0.28[bgm];"
            "[bgm][voice1]sidechaincompress=threshold=0.08:ratio=6:attack=20:release=250[ducked];"
            "[voice2][ducked]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
            "alimiter=limit=0.95[a]"
        )
        inputs = [
            "-i", str(image_path),
            "-i", str(voice_path),
            "-stream_loop", "-1", "-i", str(bgm_path),
        ]
    else:
        audio_chain = f"{voice_prep}[a]"
        inputs = [
            "-i", str(image_path),
            "-i", str(voice_path),
        ]

    filter_complex = video_chain + audio_chain

    cmd = [
        "ffmpeg", "-y",
        *inputs,
        "-filter_complex", filter_complex,
        "-map", "[v]",
        "-map", "[a]",
        "-t", f"{duration:.2f}",
        "-c:v", "libx264", "-preset", "medium", "-crf", "23",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


def upload_to_youtube(video_path: Path, title: str, description: str) -> str:
    creds = Credentials(
        token=None,
        refresh_token=os.environ["YOUTUBE_REFRESH_TOKEN"],
        token_uri="https://oauth2.googleapis.com/token",
        client_id=os.environ["YOUTUBE_CLIENT_ID"],
        client_secret=os.environ["YOUTUBE_CLIENT_SECRET"],
        scopes=YT_SCOPES,
    )
    creds.refresh(Request())

    youtube = build("youtube", "v3", credentials=creds)
    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "tags": ["TeluguShorts", "Bhakti", "Puranas", "HinduMythology", "Shorts"],
            "categoryId": "22",
        },
        "status": {
            "privacyStatus": "private",
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
    response = youtube.videos().insert(part="snippet,status", body=body, media_body=media).execute()
    return response["id"]


def main() -> None:
    gemini_client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    sheet_id = os.environ["GOOGLE_SHEET_ID"]
    folder_id = os.environ["BHAKTI_MUSIC_FOLDER_ID"]

    ep = pick_episode_from_sheet(sheet_id, gemini_client)

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        voice_path = tmp_dir / "voice.mp3"
        img_path = tmp_dir / "art.jpg"
        bgm_base = tmp_dir / "bgm"
        out_mp4 = tmp_dir / "short.mp4"

        asyncio.run(synthesize_voice(ep["narration"], ep["voice"], voice_path))

        bgm_path: Optional[Path]
        try:
            bgm_path = download_bgm(folder_id, ep["music_tag"], bgm_base)
        except Exception as exc:  # never let missing music stop the upload
            print(f"WARNING: background music unavailable ({exc}); continuing with voice only.")
            bgm_path = None

        fetch_artwork(
            f"sacred Indian Hindu mythology oil painting, dramatic temple lighting, {ep['deity']}, {ep['title']}",
            img_path,
        )
        build_video(img_path, voice_path, bgm_path, out_mp4)

        yt_title = f"{ep['hook_te'] or ep['title']} #Shorts"
        yt_desc = f"{ep['narration']}\n\n#TeluguBhakti #Puranas #Shorts"
        video_id = upload_to_youtube(out_mp4, yt_title, yt_desc)

    yt_url = f"https://youtube.com/shorts/{video_id}"
    ist_now = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).strftime("%Y-%m-%d %H:%M IST")

    ws = ep["ws"]
    row_idx = ep["row_idx"]
    ws.update_cell(row_idx, ep["status_col"], "Posted")
    if ep["posted_date_col"]:
        ws.update_cell(row_idx, ep["posted_date_col"], ist_now)
    if ep["yt_url_col"]:
        ws.update_cell(row_idx, ep["yt_url_col"], yt_url)

    print(f"Published {ep['episode_id']}: {yt_url}")


if __name__ == "__main__":
    main()
