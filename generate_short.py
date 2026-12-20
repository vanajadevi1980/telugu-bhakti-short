import asyncio
import base64
import datetime as dt
import io
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Optional

import edge_tts
import gspread
import requests
from google import genai
from google.genai import types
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
CF_MODEL = "@cf/black-forest-labs/flux-1-schnell"

W, H = 1080, 1920
FPS = 30
XFADE = 0.5          # seconds of cross-dissolve between scenes
LINE_PAD = 0.35      # small pause after every spoken line
FINAL_TAIL = 0.8     # extra time at the very end

IMAGE_STYLE = (
    "traditional Indian devotional painting, rich saturated colors, golden temple lighting, "
    "highly detailed, cinematic, vertical composition, main subject centered, "
    "no text, no letters, no watermark"
)

TELUGU_NUMS = {
    1: "ఒకటి", 2: "రెండు", 3: "మూడు", 4: "నాలుగు", 5: "ఐదు", 6: "ఆరు",
    7: "ఏడు", 8: "ఎనిమిది", 9: "తొమ్మిది", 10: "పది", 11: "పదకొండు", 12: "పన్నెండు",
}


def parse_int(text, default=None):
    m = re.search(r"\d+", str(text or ""))
    return int(m.group()) if m else default


def part_word(n: int) -> str:
    return TELUGU_NUMS.get(n, str(n))


def outro_scene(deity: str, part_no: int) -> dict:
    """Spoken at the end of every episode except the last one of a series."""
    return {
        "te": f"ఇది భాగం {part_word(part_no)}. తర్వాతి భాగం కోసం ఇప్పుడే సబ్స్క్రైబ్ చేయండి!",
        "image": f"serene glowing portrait of {deity} with a divine aura, hands raised in blessing, peaceful temple background",
    }


def find_total_parts(wb, values, col, series_id: str, series_title: str) -> Optional[int]:
    """Total planned parts of this series: Story Series Master first, else the highest Part_No in the schedule."""
    try:
        for tab in wb.worksheets():
            if "story series master" not in tab.title.lower():
                continue
            rows = tab.get_all_values()
            for r_i, hdr in enumerate(rows):
                hdr = [h.strip() for h in hdr]
                if "Series_ID" in hdr and "Total_Parts_Planned" in hdr:
                    id_i = hdr.index("Series_ID")
                    tot_i = hdr.index("Total_Parts_Planned")
                    title_i = hdr.index("Series_Title") if "Series_Title" in hdr else None
                    for row in rows[r_i + 1:]:
                        if len(row) <= max(id_i, tot_i):
                            continue
                        same = (series_id and row[id_i].strip() == series_id) or (
                            not series_id and title_i is not None and len(row) > title_i
                            and row[title_i].strip().lower() == series_title.strip().lower()
                        )
                        if same:
                            total = parse_int(row[tot_i])
                            if total:
                                return total
    except Exception as exc:
        print(f"WARNING: could not read Story Series Master ({exc}).")

    # Fallback: highest Part_No among schedule rows of the same series.
    part_c = col.get("Part_No")
    key_c = col.get("Series_ID") if series_id else col.get("Series_Title")
    key_val = series_id or series_title
    if part_c and key_c:
        nums = [
            parse_int(r[part_c - 1])
            for r in values
            if len(r) >= max(part_c, key_c) and r[key_c - 1].strip() == key_val
        ]
        nums = [n for n in nums if n]
        if nums:
            return max(nums)
    return None


# --------------------------------------------------------------------------- #
# Google helpers
# --------------------------------------------------------------------------- #
def get_sa_credentials(scopes: list[str]):
    info = json.loads(os.environ["GOOGLE_SERVICE_ACCOUNT_JSON"])
    return service_account.Credentials.from_service_account_info(info, scopes=scopes)


# --------------------------------------------------------------------------- #
# Scene planning (one spoken Telugu line + one image prompt per scene)
# --------------------------------------------------------------------------- #
def fallback_scenes(text: str, deity: str) -> list[dict]:
    parts = [p.strip() for p in re.split(r"(?<=[.!?\u0964])\s+", text) if p.strip()]
    if not parts:
        parts = [text.strip()]
    parts = parts[:8]
    return [
        {"te": p, "image": f"{deity}, sacred mythological scene {i + 1}"}
        for i, p in enumerate(parts)
    ]


def plan_scenes(gemini_client: genai.Client, ep_id, series_title, part_no, deity, hook_te, summary) -> list[dict]:
    prompt = (
        "You are writing a 35-45 second Telugu YouTube Short about a Hindu mythology story.\n"
        f"Episode: {ep_id} | Series: {series_title} (Part {part_no}) | Deity: {deity}\n"
        f"3-second hook (Telugu): {hook_te}\n"
        f"Story summary: {summary}\n\n"
        "Split the narration into 6 to 8 short spoken lines (each 6-14 Telugu words). "
        "The first line must be the hook. For every line also write an English image prompt that "
        "shows a DIFFERENT visual scene matching that exact line (describe characters, place, mood, light; "
        "never include text or captions in the image).\n"
        'Return ONLY a JSON array like [{"te": "...", "image": "..."}] with no markdown.'
    )
    fallback_text = f"{hook_te} {summary}".strip()
    try:
        resp = gemini_client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        raw = (resp.text or "").strip()
        raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
        data = json.loads(raw)
        scenes = []
        for item in data:
            te = str(item.get("te", "")).strip()
            img = str(item.get("image", "")).strip()
            if te:
                scenes.append({"te": te, "image": img or f"{deity}, sacred mythological scene"})
        if len(scenes) >= 3:
            return scenes[:10]
        raise ValueError("too few scenes returned")
    except Exception as exc:
        print(f"WARNING: scene planning failed ({exc}); splitting the sheet text instead.")
        return fallback_scenes(fallback_text, deity)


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

            series_title = get_field("Series_Title", "\u0c2a\u0c41\u0c30\u0c3e\u0c23 \u0c30\u0c39\u0c38\u0c4d\u0c2f\u0c02")
            part_no = get_field("Part_No", "1")
            deity = get_field("Deity", "Hindu Mythology")
            hook_te = get_field("Hook_3sec_Telugu")
            summary = get_field("Story_Summary")
            music_tag = get_field("Music_Tag", "vishnu_epic")
            voice = get_field("Voice_ID", "te-IN-MohanNeural")

            scenes = plan_scenes(gemini_client, ep_id, series_title, part_no, deity, hook_te, summary)
            if not scenes:
                raise RuntimeError(f"No narration available for {ep_id}.")

            part_num = parse_int(part_no, 1)
            series_id = get_field("Series_ID")
            total_parts = find_total_parts(wb, values, col, series_id, series_title)
            is_last = bool(total_parts) and part_num >= total_parts
            print(f"Part {part_num} of {total_parts or '?'} -> {'last part, no outro' if is_last else 'adding next-part outro'}")
            if not is_last:
                scenes.append(outro_scene(deity, part_num))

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
                "scenes": scenes,
                "part_num": part_num,
                "is_last": is_last,
                "narration": " ".join(s["te"] for s in scenes),
                "music_tag": music_tag,
                "voice": voice,
            }

    raise RuntimeError("No Pending/Queued rows found in Episodes Schedule.")


# --------------------------------------------------------------------------- #
# Music
# --------------------------------------------------------------------------- #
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


# --------------------------------------------------------------------------- #
# Images (Cloudflare Workers AI)
# --------------------------------------------------------------------------- #
def save_vertical(raw: bytes, out_path: Path) -> None:
    """Centre-crop to 9:16 and resize to 1080x1920."""
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    w, h = img.size
    target = W / H
    if w / h > target:
        new_w = int(h * target)
        left = (w - new_w) // 2
        img = img.crop((left, 0, left + new_w, h))
    else:
        new_h = int(w / target)
        top = (h - new_h) // 2
        img = img.crop((0, top, w, top + new_h))
    img = img.resize((W, H), Image.LANCZOS)
    img.save(out_path, "JPEG", quality=94)


def cloudflare_image(prompt: str, out_path: Path) -> bool:
    account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not account or not token:
        print("WARNING: CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN not set.")
        return False

    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{CF_MODEL}"
    headers = {"Authorization": f"Bearer {token}"}
    for attempt in range(3):
        try:
            r = requests.post(url, headers=headers, json={"prompt": prompt[:1800]}, timeout=120)
            if r.status_code == 429:
                print("WARNING: Cloudflare rate limit / daily quota reached.")
                time.sleep(5 * (attempt + 1))
                continue
            r.raise_for_status()
            if "json" in r.headers.get("content-type", ""):
                data = r.json()
                payload = data.get("result", data)
                raw = base64.b64decode(payload["image"])
            else:
                raw = r.content
            save_vertical(raw, out_path)
            return True
        except Exception as exc:
            print(f"WARNING: Cloudflare image attempt {attempt + 1} failed: {exc}")
            time.sleep(3 * (attempt + 1))
    return False


def placeholder_image(out_path: Path) -> None:
    img = Image.new("RGB", (W, H), (24, 14, 8))
    draw = ImageDraw.Draw(img)
    draw.ellipse((140, 420, 940, 1220), outline=(255, 185, 65), width=8)
    img.save(out_path, "JPEG", quality=90)


DEITY_PROMPTS = {
    "lord narasimha": "fierce lion-headed human avatar emerging from shattered stone pillar at twilight, glowing amber mane, intense eyes, dramatic embers",
    "lord vishnu": "celestial blue-skinned preserver, four arms with conch shankha, sudarshana chakra, mace, lotus, golden crown, yellow silk",
    "lord vishnu & shiva": "harihara dual cosmic deity, right half ascetic shiva with crescent moon and trishula, left half vishnu with golden crown and conch, ksheera sagar",
    "lord shiva": "ascetic adiyogi rudra, ash-smeared skin, matted hair, crescent moon, third eye, damaru, trishula, himalayan twilight",
    "lord krishna": "youthful dark-blue cowherd in tribhanga pose, peacock feather crown, playing bamboo bansuri flute, golden hour glow",
    "lord venkateswara": "tirumala standing deity in samabhanga pose, dark granite radiance, ornate namam tilaka, layered garlands, camphor lamp light",
    "lord brahma": "four-headed creator, four arms with vedas, kamandalu, rosary, lotus, saffron robes, hamsa swan aura",
    "goddess lakshmi": "radiant golden goddess on blooming lotus, abhaya and varada mudras, gentle gold coins, temple sanctum light",
    "goddess saraswati": "serene white-robed goddess of wisdom with saraswati veena, sacred manuscript, mala, luminous pearl glow",
    "goddess parvati": "graceful divine mother, lotus motif, emerald and gold silk, warm oil-lamp sanctum lighting",
    "goddess durga": "multi-armed warrior goddess riding roaring lion, trishula, chakra, sword, crimson-gold aura",
    "goddess kali": "fierce cosmic time deity in deep indigo-obsidian tones, hibiscus garland, dramatic twilight rim light",
    "lord ganesha": "elephant-headed deity, broken tusk, modak, abhaya mudra, vermilion tilaka, carved stone mandapam",
    "lord hanuman": "mighty vanara devotee with golden gada mace, sindoor mark, glowing saffron aura, mountain peaks",
    "lord rama": "noble prince archer with bow and arrows, serene dharma aura, warm dawn lighting",
    "lord murugan": "commander deity with vel spear and peacock, gold and crimson temple glow",
    "lord surya": "radiant solar deity with golden halo and seven-horse chariot across dawn sky",
    "lord kubera": "guardian of wealth with treasure pot, rich amber lighting",
}


def build_image_prompt(scene_image: str, deity: str) -> str:
    key = (deity or "").strip().lower()
    base = DEITY_PROMPTS.get(key, f"sacred Hindu deity {deity}, ornate temple iconography")
    return f"{scene_image}. {base}. {IMAGE_STYLE}"


def make_scene_images(scenes: list[dict], deity: str, tmp_dir: Path) -> list[Path]:
    paths: list[Path] = []
    last_good: Optional[Path] = None
    for i, scene in enumerate(scenes):
        out = tmp_dir / f"scene_{i:02d}.jpg"
        prompt = build_image_prompt(scene["image"], deity)
        print(f"Scene {i + 1}/{len(scenes)}: generating image...")
        if cloudflare_image(prompt, out):
            last_good = out
        elif last_good is not None:
            shutil.copy(last_good, out)  # reuse the previous picture rather than fail
        else:
            placeholder_image(out)
        paths.append(out)
    return paths


# --------------------------------------------------------------------------- #
# Voice (one clip per line, so each image matches its line)
# --------------------------------------------------------------------------- #
async def synthesize_voices(scenes: list[dict], voice: str, tmp_dir: Path) -> list[Path]:
    paths = []
    for i, scene in enumerate(scenes):
        out = tmp_dir / f"voice_{i:02d}.mp3"
        await edge_tts.Communicate(text=scene["te"], voice=voice).save(str(out))
        paths.append(out)
    return paths


def probe_duration(path: Path) -> float:
    probe = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True, text=True, check=True,
    )
    return float(probe.stdout.strip())


# --------------------------------------------------------------------------- #
# Video
# --------------------------------------------------------------------------- #
def motion_expr(i: int, n: int) -> str:
    """Alternate slow zoom-in, pan right, zoom-out, pan left for every scene."""
    kind = i % 4
    centre_y = "y='ih/2-(ih/zoom/2)'"
    if kind == 0:   # zoom in
        return f"z='1+0.14*on/{n}':x='iw/2-(iw/zoom/2)':{centre_y}"
    if kind == 1:   # pan right
        return f"z='1.14':x='(iw-iw/zoom)*on/{n}':{centre_y}"
    if kind == 2:   # zoom out
        return f"z='1.14-0.14*on/{n}':x='iw/2-(iw/zoom/2)':{centre_y}"
    return f"z='1.14':x='(iw-iw/zoom)*(1-on/{n})':{centre_y}"  # pan left


def build_video(image_paths: list[Path], voice_paths: list[Path], bgm_path: Optional[Path], out_mp4: Path) -> None:
    n = len(image_paths)
    line_durs = [probe_duration(v) + LINE_PAD for v in voice_paths]
    line_durs[-1] += FINAL_TAIL
    total = sum(line_durs)

    cmd = ["ffmpeg", "-y"]
    for img in image_paths:
        cmd += ["-i", str(img)]
    for v in voice_paths:
        cmd += ["-i", str(v)]
    if bgm_path is not None:
        cmd += ["-stream_loop", "-1", "-i", str(bgm_path)]
    bgm_idx = 2 * n

    filters: list[str] = []

    # One moving clip per image. Every clip except the last runs XFADE seconds longer,
    # so the dissolve into the next scene happens at the start of the next spoken line.
    for i in range(n):
        clip_len = line_durs[i] + (XFADE if i < n - 1 else 0.0)
        frames = max(2, round(clip_len * FPS))
        filters.append(
            f"[{i}:v]scale={W * 2}:{H * 2}:flags=lanczos,setsar=1,"
            f"zoompan={motion_expr(i, frames)}:d={frames}:s={W}x{H}:fps={FPS},"
            f"format=yuv420p,setsar=1,settb=AVTB[v{i}]"
        )

    if n == 1:
        filters.append("[v0]null[v]")
    else:
        acc = "v0"
        elapsed = 0.0
        for i in range(1, n):
            elapsed += line_durs[i - 1]
            out_label = "v" if i == n - 1 else f"x{i}"
            filters.append(
                f"[{acc}][v{i}]xfade=transition=fade:duration={XFADE}:offset={elapsed:.3f}[{out_label}]"
            )
            acc = out_label

    # Voice: pad each line to its slot, join, pitch lift, loudness, stereo 48 kHz.
    for i in range(n):
        filters.append(
            f"[{n + i}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=mono,"
            f"apad=whole_dur={line_durs[i]:.3f}[l{i}]"
        )
    joined = "".join(f"[l{i}]" for i in range(n))
    voice_prep = (
        f"{joined}concat=n={n}:v=0:a=1,"
        "asetrate=48000*1.02,atempo=1/1.02,aresample=48000,"
        "loudnorm=I=-16:TP=-1.5:LRA=11,aresample=48000,"
        "aformat=sample_fmts=fltp:channel_layouts=stereo"
    )

    if bgm_path is not None:
        filters.append(f"{voice_prep},asplit=2[voice1][voice2]")
        filters.append(
            f"[{bgm_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume=0.28[bgm]"
        )
        filters.append("[bgm][voice1]sidechaincompress=threshold=0.08:ratio=6:attack=20:release=250[ducked]")
        filters.append(
            "[voice2][ducked]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
            "alimiter=limit=0.95[a]"
        )
    else:
        filters.append(f"{voice_prep}[a]")

    cmd += [
        "-filter_complex", ";".join(filters),
        "-map", "[v]",
        "-map", "[a]",
        "-t", f"{total:.2f}",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "21", "-pix_fmt", "yuv420p",
        "-c:a", "aac", "-b:a", "192k",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


# --------------------------------------------------------------------------- #
# YouTube
# --------------------------------------------------------------------------- #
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
            "privacyStatus": "public",
            "selfDeclaredMadeForKids": False,
        },
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
    response = youtube.videos().insert(part="snippet,status", body=body, media_body=media).execute()
    return response["id"]


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def main() -> None:
    gemini_client = genai.Client(api_key=os.environ["GEMINI_API_KEY"])
    sheet_id = os.environ["GOOGLE_SHEET_ID"]
    folder_id = os.environ["BHAKTI_MUSIC_FOLDER_ID"]

    ep = pick_episode_from_sheet(sheet_id, gemini_client)
    scenes = ep["scenes"]
    print(f"{ep['episode_id']}: {len(scenes)} scenes")

    with tempfile.TemporaryDirectory() as tmp:
        tmp_dir = Path(tmp)
        out_mp4 = tmp_dir / "short.mp4"

        voice_paths = asyncio.run(synthesize_voices(scenes, ep["voice"], tmp_dir))
        image_paths = make_scene_images(scenes, ep["deity"], tmp_dir)

        bgm_path: Optional[Path]
        try:
            bgm_path = download_bgm(folder_id, ep["music_tag"], tmp_dir / "bgm")
        except Exception as exc:  # never let missing music stop the upload
            print(f"WARNING: background music unavailable ({exc}); continuing with voice only.")
            bgm_path = None

        build_video(image_paths, voice_paths, bgm_path, out_mp4)

        base_title = ep["hook_te"] or ep["title"]
        if ep["is_last"]:
            yt_title = f"{base_title[:90]} #Shorts"
            part_line = ""
        else:
            suffix = f" | భాగం {ep['part_num']} #Shorts"
            yt_title = f"{base_title[:100 - len(suffix)]}{suffix}"
            part_line = f"భాగం {ep['part_num']} - తర్వాతి భాగం కోసం సబ్స్క్రైబ్ చేయండి!\n\n"
        yt_desc = f"{part_line}{ep['narration']}\n\n#TeluguBhakti #Puranas #Shorts"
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
