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
from PIL import Image, ImageDraw, ImageEnhance, ImageFilter

try:
    import deities  # detailed iconography of the main gods (deities.py)
except ImportError:  # the pipeline still works without it, just with less accurate pictures
    deities = None

try:
    import instagram  # posts each Short to Instagram as a Reel (instagram.py)
except ImportError:
    instagram = None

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
CF_STEPS = int(os.environ.get("CF_STEPS", "4"))   # 4 is what FLUX schnell is built for; each extra step costs more of the free daily quota (max 8)

W, H = 1080, 1920
FPS = 30
XFADE = 0.5          # seconds of cross-dissolve between scenes
LINE_PAD = 0.35      # small pause after every spoken line
FINAL_TAIL = 0.8     # extra time at the very end
TARGET_MIN, TARGET_AIM, TARGET_MAX = 44.0, 47.0, 52.0   # wanted length of the finished Short, in seconds

LATIN = re.compile(r"[A-Za-z0-9]")          # English letters / digits: the Telugu voice reads these in English
TELUGU_CHARS = re.compile(r"[\u0C00-\u0C7F]")

IMAGE_STYLE = (
    "ultra detailed traditional Indian devotional painting, intricate gold jewellery and ornaments, ornate temple architecture, "
    "rich saturated colors, glowing golden volumetric light, expressive faces and eyes, sharp focus, cinematic depth, masterpiece, "
    "fully and modestly dressed in traditional clothing, main subject large and centered, no text, no letters, no watermark"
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


def _json_from(resp) -> object:
    raw = (resp.text or "").strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.M).strip()
    return json.loads(raw)


GEMINI_WAITS = [10, 20, 40, 60, 90]   # seconds to wait after each failed attempt (about 3.5 minutes in all)


def _fallback_models(gemini_client: genai.Client) -> list[str]:
    """Other Flash models to try when the main one says 'high demand'. Override with GEMINI_FALLBACK_MODELS=a,b."""
    extra = [m.strip() for m in os.environ.get("GEMINI_FALLBACK_MODELS", "").split(",") if m.strip()]
    if extra:
        return extra
    try:
        names = []
        for m in gemini_client.models.list():
            n = (getattr(m, "name", "") or "").replace("models/", "")
            actions = getattr(m, "supported_actions", None) or []
            skip = ("image", "tts", "live", "audio", "embed", "native", "robotics", "exp", "vision", "computer")
            if "flash" in n and n != GEMINI_MODEL and not any(s in n for s in skip) and (not actions or "generateContent" in actions):
                names.append(n)
        names.sort(key=lambda n: ("latest" not in n, "lite" in n, n))
        return names[:3]
    except Exception as exc:
        print(f"WARNING: could not list other Gemini models: {str(exc)[:120]}")
        return []


def gemini_json(gemini_client: genai.Client, prompt: str):
    """Ask Gemini for JSON. 'High demand' (503) spikes can last minutes, so wait between attempts and rotate models."""
    models = [GEMINI_MODEL]
    last: Optional[Exception] = None
    for attempt in range(len(GEMINI_WAITS) + 1):
        if attempt == 2:
            models += _fallback_models(gemini_client)
        model = GEMINI_MODEL if attempt < 2 else models[attempt % len(models)]
        try:
            resp = gemini_client.models.generate_content(
                model=model,
                contents=prompt,
                config=types.GenerateContentConfig(response_mime_type="application/json"),
            )
            return _json_from(resp)
        except Exception as exc:
            last = exc
            print(f"WARNING: Gemini ({model}) attempt {attempt + 1} failed: {str(exc)[:160]}")
            if attempt < len(GEMINI_WAITS):
                time.sleep(GEMINI_WAITS[attempt])
    raise last


def ensure_telugu(gemini_client: genai.Client, scenes: list[dict]) -> list[dict]:
    """The Telugu voice reads English letters and digits with an English accent, so none may reach it."""
    for _ in range(2):
        bad = [i for i, s in enumerate(scenes) if LATIN.search(s["te"])]
        if not bad:
            return scenes
        print(f"WARNING: {len(bad)} narration line(s) contain English letters or digits; asking Gemini to rewrite them in Telugu script.")
        prompt = (
            "Rewrite each Telugu line below using ONLY Telugu script. Transliterate every English word or name into Telugu letters "
            "and write every number as Telugu words. Keep the meaning and length. "
            "Return ONLY a JSON array of strings, same order and same count.\n"
            + json.dumps([scenes[i]["te"] for i in bad], ensure_ascii=False)
        )
        fixed = gemini_json(gemini_client, prompt)
        if isinstance(fixed, list) and len(fixed) == len(bad):
            for i, text in zip(bad, fixed):
                scenes[i]["te"] = str(text).strip()
    if any(LATIN.search(s["te"]) for s in scenes):
        raise RuntimeError("Narration still contains English letters or digits after rewriting; not posting.")
    return scenes


def plan_scenes(gemini_client: genai.Client, ep_id, series_title, part_no, deity, hook_te, summary) -> list[dict]:
    icon_text = deities.context_for(f"{deity} {series_title} {hook_te} {summary}") if deities else ""
    icon_block = (
        "\nSacred appearance reference. Whenever one of these figures appears in an image prompt, describe their look "
        "fully and exactly as below (the image AI knows nothing else), and never put a god in a scene where they are not part of that line:\n"
        f"{icon_text}\n"
    ) if icon_text else ""
    prompt = (
        "You are writing a 45-50 second Telugu YouTube Short about a Hindu mythology story.\n"
        f"Episode: {ep_id} | Series: {series_title} (Part {part_no}) | Deity: {deity}\n"
        f"3-second hook (Telugu): {hook_te}\n"
        f"Story summary: {summary}\n"
        f"{icon_block}\n"
        "Split the narration into 8 to 10 spoken lines of 9-14 Telugu words each (about 100-115 words in total, "
        "so that it takes 45-50 seconds to speak). IMPORTANT: every Telugu line (\"te\") must be written ONLY in Telugu script: "
        "transliterate every name and English word into Telugu letters, write every number as Telugu words, and never use "
        "Latin letters or digits in \"te\". "
        "The first line must be the hook. For every line also write an English image prompt of 55-80 words that "
        "shows a DIFFERENT scene matching that exact line. Every prompt must state: who is in the scene and their exact "
        "appearance (age, face, skin tone, hair, clothing colours, jewellery), their pose and facial expression, the setting "
        "and background details, the lighting and dominant colours, and the camera framing (close-up, medium or wide shot, "
        "subject centred). Give every non-divine character ONE fixed appearance (age, clothes colours, hair) and repeat it "
        "identically in every prompt where that character appears. Avoid blood, gore and violent close-ups; show conflict "
        "through dramatic poses, light and emotion. Never include text or captions in the image.\n"
        "Also: characters must be LARGE in the frame with faces clearly visible (never tiny figures far away); "
        "the FIRST image must be a dramatic close-up that grabs attention; vary the shot type and setting from image to image "
        "(close-up, medium, wide, low angle, aerial) and never repeat the same composition twice in a row; "
        "describe places concretely (for example Mount Mandara is a huge rocky forested mountain, not a temple).\n"
        "Every figure must be fully and modestly dressed in traditional clothing (dhoti, saree, upper cloth) and shown standing or "
        "seated upright; never nude, and no revealing or wide-legged poses.\n"
        'Return ONLY a JSON array like [{"te": "...", "image": "..."}] with no markdown.'
    )
    last_error: Optional[Exception] = None
    for attempt in range(2):
        try:
            data = gemini_json(gemini_client, prompt)
            scenes = []
            for item in data:
                te = str(item.get("te", "")).strip()
                img = str(item.get("image", "")).strip()
                if te:
                    scenes.append({"te": te, "image": img or f"{deity}, sacred mythological scene"})
            if len(scenes) < 5:
                raise ValueError("too few scenes returned")
            return ensure_telugu(gemini_client, scenes[:12])
        except Exception as exc:
            last_error = exc
            print(f"WARNING: scene planning attempt {attempt + 1} failed: {exc}")
            time.sleep(3)

    # Last resort: the sheet's own text, but only if it is already Telugu (English text would be read in English).
    fallback_text = f"{hook_te} {summary}".strip()
    if TELUGU_CHARS.search(fallback_text) and not LATIN.search(fallback_text):
        print("WARNING: using the Telugu text from the sheet instead.")
        return fallback_scenes(fallback_text, deity)
    raise RuntimeError(f"Could not plan Telugu narration ({last_error}); stopping so an English-sounding video is not posted.")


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
                "series_title": series_title,
                "summary": summary,
                "last_scheduled": latest_scheduled_ist(values, col),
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
def _cover(img: Image.Image, w: int, h: int) -> Image.Image:
    scale = max(w / img.width, h / img.height)
    img = img.resize((max(w, round(img.width * scale)), max(h, round(img.height * scale))), Image.LANCZOS)
    left = (img.width - w) // 2
    top = (img.height - h) // 2
    return img.crop((left, top, left + w, top + h))


def save_vertical(raw: bytes, out_path: Path) -> None:
    """Make a 1080x1920 frame without throwing most of the picture away.

    FLUX returns roughly square pictures. Cropping those to 9:16 removes about 45% of the scene (people get cut in half),
    so the picture is trimmed only to 4:5 and shown at full width; the rest of the frame is a darkened, blurred
    extension of the same picture."""
    img = Image.open(io.BytesIO(raw)).convert("RGB")
    if img.width / img.height <= (W / H) * 1.15:      # already (nearly) vertical
        final = _cover(img, W, H)
    else:
        fg_h = round(W * 5 / 4)                        # 1350 px tall
        fg = _cover(img, W, fg_h)
        final = ImageEnhance.Brightness(_cover(img, W, H).filter(ImageFilter.GaussianBlur(40))).enhance(0.5)
        mask = Image.new("L", (W, fg_h), 255)
        draw = ImageDraw.Draw(mask)
        fade = 80
        for y in range(fade):                          # soft top and bottom edges
            a = int(255 * y / fade)
            draw.line((0, y, W, y), fill=a)
            draw.line((0, fg_h - 1 - y, W, fg_h - 1 - y), fill=a)
        final.paste(fg, (0, (H - fg_h) // 2), mask)
    final = final.filter(ImageFilter.UnsharpMask(radius=2, percent=70, threshold=3))
    final.save(out_path, "JPEG", quality=95)


CF_STATE = {"disabled": False, "logged": False, "failed_pictures": 0}


def _log_cloudflare_error(r) -> None:
    if not CF_STATE["logged"]:
        CF_STATE["logged"] = True
        print(f"Cloudflare answered HTTP {r.status_code}: {r.text[:500]}")


def cloudflare_image(prompt: str, out_path: Path) -> bool:
    """One picture from Cloudflare Workers AI. After a quota or permission error it stops trying for the rest of the run."""
    if CF_STATE["disabled"]:
        return False
    account = os.environ.get("CLOUDFLARE_ACCOUNT_ID", "").strip()
    token = os.environ.get("CLOUDFLARE_API_TOKEN", "").strip()
    if not account or not token:
        print("WARNING: CLOUDFLARE_ACCOUNT_ID / CLOUDFLARE_API_TOKEN not set.")
        CF_STATE["disabled"] = True
        return False

    url = f"https://api.cloudflare.com/client/v4/accounts/{account}/ai/run/{CF_MODEL}"
    headers = {"Authorization": f"Bearer {token}"}
    for attempt in range(3):
        try:
            r = requests.post(url, headers=headers, json={"prompt": prompt[:2040], "steps": CF_STEPS}, timeout=120)
            if r.status_code >= 400:
                _log_cloudflare_error(r)
                body = r.text.lower()
                if "allocation" in body or "neurons" in body or "daily" in body:
                    CF_STATE["disabled"] = True
                    print("Cloudflare's free daily allowance is used up (it resets at 00:00 UTC = 05:30 IST). Using the backup image source.")
                    return False
                if r.status_code in (401, 403):
                    CF_STATE["disabled"] = True
                    print("Cloudflare rejected the API token (check its Workers AI permission). Using the backup image source.")
                    return False
                if r.status_code == 429:
                    # Not the daily allowance: usually a short-term limit or "capacity temporarily exceeded". Wait and retry.
                    time.sleep(10 * (attempt + 1))
                    if attempt == 2:
                        CF_STATE["failed_pictures"] += 1
                        print(f"Cloudflare is busy (429); this picture comes from the backup source. ({CF_STATE['failed_pictures']}/3)")
                        if CF_STATE["failed_pictures"] >= 3:
                            CF_STATE["disabled"] = True
                            print("Cloudflare keeps refusing; using the backup source for the rest of this video.")
                    continue
                if r.status_code < 500:      # a problem with this prompt; retrying will not help
                    return False
                time.sleep(3 * (attempt + 1))
                continue
            if "json" in r.headers.get("content-type", ""):
                data = r.json()
                payload = data.get("result", data)
                raw = base64.b64decode(payload["image"])
            else:
                raw = r.content
            save_vertical(raw, out_path)
            CF_STATE["failed_pictures"] = 0
            return True
        except Exception as exc:
            print(f"WARNING: Cloudflare image attempt {attempt + 1} failed: {exc}")
            time.sleep(3 * (attempt + 1))
    return False


def backup_image(prompt: str, out_path: Path) -> bool:
    """Free fallback picture (Pollinations, no key needed) used when Cloudflare cannot make one. Quality is lower."""
    try:
        url = (
            "https://image.pollinations.ai/prompt/" + requests.utils.quote(prompt[:1200])
            + f"?width=1024&height=1024&model=flux&nologo=true&seed={random.randint(1, 999999)}"
        )
        r = requests.get(url, timeout=120)
        if r.status_code != 200 or "image" not in r.headers.get("content-type", ""):
            print(f"WARNING: backup image source answered HTTP {r.status_code}: {r.text[:200]!r}")
            return False
        save_vertical(r.content, out_path)
        return True
    except Exception as exc:
        print(f"WARNING: backup image source failed: {exc}")
        return False


def placeholder_image(out_path: Path) -> None:
    img = Image.new("RGB", (W, H), (24, 14, 8))
    draw = ImageDraw.Draw(img)
    draw.ellipse((140, 420, 940, 1220), outline=(255, 185, 65), width=8)
    img.save(out_path, "JPEG", quality=90)


def make_scene_images(scenes: list[dict], deity: str, tmp_dir: Path) -> list[Path]:
    paths: list[Path] = []
    last_good: Optional[Path] = None
    counts = {"cloudflare": 0, "backup": 0, "reused": 0}
    for i, scene in enumerate(scenes):
        out = tmp_dir / f"scene_{i:02d}.jpg"
        scene_text = scene["image"][:550].rstrip(" ,.")
        extras = ""
        if deities:
            extras = deities.extras_for(scene_text, limit=4, budget=2000 - len(scene_text) - len(IMAGE_STYLE) - 20)
        prompt = f"{scene_text}. {extras} {IMAGE_STYLE}".replace("  ", " ")
        print(f"Scene {i + 1}/{len(scenes)}: generating image...")
        if cloudflare_image(prompt, out):
            counts["cloudflare"] += 1
            last_good = out
        elif os.environ.get("ALLOW_BACKUP_IMAGES", "false").strip().lower() != "false" and backup_image(prompt, out):
            counts["backup"] += 1
            last_good = out
        elif last_good is not None:
            shutil.copy(last_good, out)  # reuse the previous picture rather than fail
            counts["reused"] += 1
        else:
            placeholder_image(out)
            counts["reused"] += 1
        paths.append(out)
    made = counts["cloudflare"] + counts["backup"]
    print(f"Pictures: {counts['cloudflare']} from Cloudflare, {counts['backup']} from the backup source, {counts['reused']} reused or placeholder")
    if counts["reused"] > 1 or made < len(scenes) - 1:
        raise RuntimeError(
            f"Only {made} of {len(scenes)} pictures were generated; stopping before upload so a poor video is not posted. "
            "Check the Cloudflare lines above (usage at dash.cloudflare.com -> AI -> Workers AI)."
        )
    return paths


# --------------------------------------------------------------------------- #
# Voice (one clip per line, so each image matches its line)
# --------------------------------------------------------------------------- #
async def synthesize_voices(scenes: list[dict], voice: str, tmp_dir: Path, rate_pct: int = 0) -> list[Path]:
    rate = f"{rate_pct:+d}%"
    paths = []
    for i, scene in enumerate(scenes):
        out = tmp_dir / f"voice_{i:02d}.mp3"
        await edge_tts.Communicate(text=scene["te"], voice=voice, rate=rate).save(str(out))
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


def fit_voices(scenes: list[dict], voice: str, tmp_dir: Path) -> tuple[list[Path], float]:
    """Speak every line, then adjust speed and pauses so the Short lasts about 44-52 seconds."""
    n = len(scenes)
    paths = asyncio.run(synthesize_voices(scenes, voice, tmp_dir, 0))
    speech = sum(probe_duration(p) for p in paths)
    pad = LINE_PAD
    total = speech + n * pad + FINAL_TAIL
    print(f"Speech {speech:.1f}s -> video about {total:.1f}s at normal speed")
    rate = 0
    if total < TARGET_MIN or total > TARGET_MAX:
        aim_speech = TARGET_AIM - n * pad - FINAL_TAIL
        rate = max(-12, min(15, round((speech / aim_speech - 1) * 100)))
        if rate != 0:
            paths = asyncio.run(synthesize_voices(scenes, voice, tmp_dir, rate))
            speech = sum(probe_duration(p) for p in paths)
            total = speech + n * pad + FINAL_TAIL
    if total < TARGET_MIN:  # still short: more breathing room between lines
        pad = min(1.0, max(LINE_PAD, (TARGET_AIM - speech - FINAL_TAIL) / n))
        total = speech + n * pad + FINAL_TAIL
    print(f"Voice speed {rate:+d}%, pause {pad:.2f}s -> video about {total:.1f}s")
    if total < 38 or total > 58:
        print("WARNING: the video is outside the wanted 44-52 second range; the story text may need to be longer or shorter.")
    return paths, pad


# --------------------------------------------------------------------------- #
# Video
# --------------------------------------------------------------------------- #
def prepare_font_dir(tmp_dir: Path) -> Optional[Path]:
    """Folder holding one Noto Sans Telugu font (it also covers English letters and digits)."""
    roots = [Path("/usr/share/fonts"), Path("/usr/local/share/fonts"), Path.home() / ".fonts",
             Path.home() / ".local/share/fonts", Path(tempfile.gettempdir()) / "fonts"]
    found = [p for r in roots if r.exists() for p in r.rglob("*")
             if p.suffix.lower() in (".ttf", ".otf") and "notosanstelugu" in p.name.lower().replace("_", "").replace(" ", "")
             and "ui" not in p.name.lower()]
    found.sort(key=lambda p: ("bold" not in p.name.lower(), "variable" in p.name.lower() or "[" in p.name, len(p.name)))
    fonts = tmp_dir / "fonts"
    fonts.mkdir(exist_ok=True)
    if found:
        shutil.copy(found[0], fonts / "NotoSansTelugu.ttf")
        return fonts
    try:
        url = "https://raw.githubusercontent.com/google/fonts/main/ofl/notosanstelugu/NotoSansTelugu%5Bwdth%2Cwght%5D.ttf"
        r = requests.get(url, timeout=60)
        r.raise_for_status()
        (fonts / "NotoSansTelugu.ttf").write_bytes(r.content)
        return fonts
    except Exception as exc:
        print(f"WARNING: no Telugu font found and the download failed ({exc}); the on-screen title is skipped.")
        return None


def overlay_filter(overlay: dict) -> Optional[str]:
    """ffmpeg filter that keeps the series name and part number on screen for the whole Short.

    ffmpeg's drawtext does not shape Telugu conjunct letters correctly, but its subtitle renderer (libass) does,
    so the text is written as a small .ass subtitle that lasts the whole video."""
    tmp_dir: Path = overlay["dir"]
    fonts = prepare_font_dir(tmp_dir)
    if fonts is None:
        return None
    series = " ".join(str(overlay.get("series", "")).split())
    part_text = f"భాగం {overlay['part']}"

    def block_height(text: str, size: int) -> int:
        chars_per_line = max(8, int(920 / (size * 0.62)))
        lines = max(1, -(-len(text) // chars_per_line))
        return int(lines * size * 1.3) + 44

    series_size = 68 if len(series) <= 20 else 58 if len(series) <= 32 else 50 if len(series) <= 44 else 42
    series_y = 200                                    # below the Shorts top bar
    part_size = 108
    part_y = series_y + (block_height(series, series_size) if series else 0) + 16

    header = (
        "[Script Info]\nScriptType: v4.00+\nPlayResX: 1080\nPlayResY: 1920\nWrapStyle: 0\nScaledBorderAndShadow: yes\n\n"
        "[V4+ Styles]\n"
        "Format: Name, Fontname, Fontsize, PrimaryColour, SecondaryColour, OutlineColour, BackColour, Bold, Italic, Underline, "
        "StrikeOut, ScaleX, ScaleY, Spacing, Angle, BorderStyle, Outline, Shadow, Alignment, MarginL, MarginR, MarginV, Encoding\n"
        f"Style: Series,Noto Sans Telugu,{series_size},&H00FFFFFF,&H00FFFFFF,&H80100808,&H00000000,-1,0,0,0,100,100,0,0,3,18,0,8,80,80,{series_y},1\n"
        f"Style: Part,Noto Sans Telugu,{part_size},&H006BD3FF,&H006BD3FF,&H80100808,&H00000000,-1,0,0,0,100,100,0,0,3,18,0,8,80,80,{part_y},1\n\n"
        "[Events]\nFormat: Layer, Start, End, Style, Name, MarginL, MarginR, MarginV, Effect, Text\n"
    )
    events = []
    if series:
        events.append(f"Dialogue: 0,0:00:00.00,1:00:00.00,Series,,0,0,0,,{series}")
    events.append(f"Dialogue: 0,0:00:00.00,1:00:00.00,Part,,0,0,0,,{part_text}")
    ass_path = tmp_dir / "overlay.ass"
    ass_path.write_text(header + "\n".join(events) + "\n", encoding="utf-8")
    return f"ass=filename={ass_path}:fontsdir={fonts}"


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


def build_video(image_paths: list[Path], voice_paths: list[Path], bgm_path: Optional[Path], out_mp4: Path,
                pad: float = LINE_PAD, overlay: Optional[dict] = None, bgm_volume: float = 0.18) -> None:
    n = len(image_paths)
    line_durs = [probe_duration(v) + pad for v in voice_paths]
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

    video_label = "[v]"
    if overlay:
        overlay_f = overlay_filter(overlay)
        if overlay_f:
            filters.append(f"[v]{overlay_f}[vt]")
            video_label = "[vt]"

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
            f"[{bgm_idx}:a]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,volume={bgm_volume:.3f}[bgm]"
        )
        filters.append("[bgm][voice1]sidechaincompress=threshold=0.04:ratio=8:attack=15:release=280[ducked]")
        filters.append(
            "[voice2][ducked]amix=inputs=2:duration=first:dropout_transition=2:normalize=0,"
            "alimiter=limit=0.95[a]"
        )
    else:
        filters.append(f"{voice_prep}[a]")

    cmd += [
        "-filter_complex", ";".join(filters),
        "-map", video_label,
        "-map", "[a]",
        "-t", f"{total:.2f}",
        "-c:v", "libx264", "-profile:v", "high", "-level", "4.0",
        "-preset", "veryfast", "-crf", "24", "-maxrate", "2200k", "-bufsize", "4400k",
        "-g", "60", "-keyint_min", "60", "-sc_threshold", "0",
        "-pix_fmt", "yuv420p",
        "-color_range", "tv", "-colorspace", "bt709", "-color_primaries", "bt709", "-color_trc", "bt709",
        "-c:a", "aac", "-b:a", "128k", "-ar", "48000", "-ac", "2",
        "-movflags", "+faststart",
        str(out_mp4),
    ]
    subprocess.run(cmd, check=True)


# --------------------------------------------------------------------------- #
# YouTube
# --------------------------------------------------------------------------- #
IST = dt.timezone(dt.timedelta(hours=5, minutes=30))
PUBLISH_SLOTS = os.environ.get("PUBLISH_SLOTS", "06:00,12:30,19:00")       # IST times at which Shorts go public
SCHEDULE_PUBLISH = os.environ.get("SCHEDULE_PUBLISH", "true").strip().lower() != "false"
_STAMP = re.compile(r"(\d{4}-\d{2}-\d{2}) (\d{2}:\d{2}) IST")


def latest_scheduled_ist(values, col) -> Optional[dt.datetime]:
    """Latest go-live time already recorded in the sheet's Posted_Date column."""
    c = col.get("Posted_Date")
    if not c:
        return None
    now = dt.datetime.now(IST)
    best = None
    for row in values:
        if len(row) < c:
            continue
        m = _STAMP.search(row[c - 1])
        if not m:
            continue
        when = dt.datetime.strptime(f"{m.group(1)} {m.group(2)}", "%Y-%m-%d %H:%M").replace(tzinfo=IST)
        if when > now + dt.timedelta(days=4):      # ignore typos far in the future
            continue
        if best is None or when > best:
            best = when
    return best


def next_publish_time(now: dt.datetime, last: Optional[dt.datetime]) -> dt.datetime:
    """The next free go-live slot: after now + 20 minutes and after the last slot already used."""
    earliest = now + dt.timedelta(minutes=20)
    if last is not None and last + dt.timedelta(minutes=1) > earliest:
        earliest = last + dt.timedelta(minutes=1)
    slots = sorted(tuple(int(x) for x in s.strip().split(":")) for s in PUBLISH_SLOTS.split(",") if s.strip())
    start = earliest.astimezone(IST).date()
    for d in range(10):
        day = start + dt.timedelta(days=d)
        for h, m in slots:
            cand = dt.datetime(day.year, day.month, day.day, h, m, tzinfo=IST)
            if cand >= earliest:
                return cand
    return earliest


def compose_title(telugu_hook: str, series_te: str, deity_en: str, part: int, is_last: bool) -> str:
    """Telugu-first title with English deity name, part marker, and #Shorts (<= 100 chars)."""
    tail = " #Shorts"
    part_tag = "" if is_last else f" | భాగం {part}"
    deity_part = f" ({deity_en})" if deity_en else ""
    te_main = " ".join((telugu_hook or series_te).split()).strip(" |-,.")

    fixed_len = len(deity_part) + len(part_tag) + len(tail)
    max_te = max(16, 100 - fixed_len)
    if len(te_main) > max_te:
        te_main = te_main[:max_te].rsplit(" ", 1)[0].strip(" |-,.") or te_main[:max_te]

    title = f"{te_main}{deity_part}{part_tag}{tail}"
    if len(title) > 100 and deity_part:
        short_deity = f" {deity_en.split()[0]}"
        max_te = max(16, 100 - len(short_deity) - len(part_tag) - len(tail))
        te_main = te_main[:max_te].rsplit(" ", 1)[0].strip(" |-,.") or te_main[:max_te]
        title = f"{te_main}{short_deity}{part_tag}{tail}"
    return title[:100]


def build_metadata(gemini_client: genai.Client, ep: dict) -> dict:
    """Telugu-first title and description with English deity in title and English translation at the end."""
    skip = {"lord", "goddess", "sri", "and", "the"}
    deity_words = [w for w in re.findall(r"[A-Za-z]+", ep["deity"]) if w.lower() not in skip]
    deity_en = " & ".join(dict.fromkeys(deity_words[:2]))

    series = ep["series_title"]
    part = ep["part_num"]
    hook_te = (ep.get("hook_te") or "").strip()
    summary = (ep.get("summary") or "").strip()

    te_lead = ""
    en_translation = ""
    en_tags: list[str] = []

    prompt = (
        "You are writing metadata for a Telugu-language Hindu mythology YouTube Short.\n"
        f"Series: {series} | Part {part} | Deity: {ep['deity']}\n"
        f"Telugu hook: {hook_te}\n"
        f"Story summary: {summary}\n"
        f"Telugu narration: {ep['narration']}\n"
        'Return ONLY JSON: {"te_lead": "...", "en_translation": "...", "tags": ["..."]}. '
        "te_lead: 1-2 short Telugu sentences introducing the mystery/story (Telugu script only). "
        "en_translation: natural English translation of the Telugu story/narration (3-5 sentences, mentioning it is narrated in Telugu). "
        "tags: 8 short English search keywords."
    )
    try:
        resp = gemini_client.models.generate_content(
            model=GEMINI_MODEL,
            contents=prompt,
            config=types.GenerateContentConfig(response_mime_type="application/json"),
        )
        data = _json_from(resp)
        te_lead = " ".join(str(data.get("te_lead", "")).split())
        en_translation = " ".join(str(data.get("en_translation", "")).split())
        en_tags = [str(x).strip() for x in (data.get("tags") or []) if str(x).strip()][:10]
    except Exception as exc:
        print(f"WARNING: metadata generation from Gemini failed ({str(exc)[:100]}); using fallbacks.")

    if not te_lead:
        te_lead = hook_te or f"{series} - భాగం {part}"
    if not en_translation or TELUGU_CHARS.search(en_translation):
        base_en = summary if (summary and not TELUGU_CHARS.search(summary)) else f"Devotional story from the Puranas: {series}."
        en_translation = f"{base_en} (Narrated in Telugu.)"

    title = compose_title(hook_te, series, deity_en, part, ep["is_last"])
    hashtags = ["#Shorts", "#TeluguBhakti"] + [f"#{w}" for w in deity_words[:2]] + ["#HinduMythology", "#Puranas", "#TeluguStories"]

    lines = [te_lead, "", "తెలుగు కథనం:", ep["narration"], ""]
    if not ep["is_last"]:
        lines += [f"భాగం {part} - తర్వాతి భాగం కోసం సబ్స్క్రైబ్ చేయండి!", ""]
    lines += ["English Translation:", en_translation]
    if not ep["is_last"]:
        lines += [f"Part {part} of \"{series}\". Subscribe for the next part."]
    lines += ["", " ".join(hashtags)]
    description = "\n".join(lines)[:4900]

    base_tags = [
        "Telugu Shorts", "Telugu Bhakti", "Bhakti Shorts", "Hindu Mythology", "Puranas",
        "Telugu Stories", "Telugu Devotional", "తెలుగు భక్తి", "పురాణ కథలు", "భక్తి కథలు",
    ]
    tags, seen, size = [], set(), 0
    for tag in en_tags + deity_words + [series] + base_tags:
        key = tag.lower()
        if key in seen or len(tag) > 60:
            continue
        if size + len(tag) + 3 > 450:
            break
        seen.add(key)
        tags.append(tag)
        size += len(tag) + 3

    return {"title": title, "description": description, "tags": tags,
            "en_title": deity_en or series, "en_desc": en_translation, "hashtags": hashtags}


def upload_to_youtube(video_path: Path, title: str, description: str,
                      tags: Optional[list] = None, publish_at: Optional[str] = None) -> str:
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
    status = {"selfDeclaredMadeForKids": False}
    if publish_at:                       # uploaded now, goes public by itself at the exact time
        status.update({"privacyStatus": "private", "publishAt": publish_at})
    else:
        status["privacyStatus"] = "public"
    body = {
        "snippet": {
            "title": title[:100],
            "description": description,
            "tags": tags or ["Telugu Shorts", "Telugu Bhakti", "Puranas", "Hindu Mythology"],
            "categoryId": "22",
            "defaultLanguage": "te",
            "defaultAudioLanguage": "te",
        },
        "status": status,
    }
    media = MediaFileUpload(str(video_path), mimetype="video/mp4", resumable=True)
    response = youtube.videos().insert(part="snippet,status", body=body, media_body=media).execute()
    return response["id"]


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #
def sheet_write(ws, row: int, col: int, value: str) -> None:
    for attempt in range(4):
        try:
            ws.update_cell(row, col, value)
            return
        except Exception as exc:
            print(f"WARNING: sheet write failed (attempt {attempt + 1}): {exc}")
            time.sleep(3 * (attempt + 1))
    print(f"ERROR: could not write {value!r} to row {row}. Set it by hand, or this episode will post again.")


def save_for_review(image_paths, out_mp4, scenes) -> None:
    """If REVIEW_DIR is set, keep the pictures, prompts and video so they can be downloaded from the workflow run."""
    folder = os.environ.get("REVIEW_DIR", "").strip()
    if not folder:
        return
    dest = Path(folder)
    dest.mkdir(parents=True, exist_ok=True)
    for i, img in enumerate(image_paths, 1):
        shutil.copy(img, dest / f"scene_{i:02d}.jpg")
    shutil.copy(out_mp4, dest / "short.mp4")
    (dest / "scenes.json").write_text(json.dumps(scenes, ensure_ascii=False, indent=2), encoding="utf-8")



def get_bgm_volume(ws, music_tag: str, default: float = 0.18) -> float:
    """Read per-track BGM_Volume from Music Library Map via gspread and clamp safely."""
    try:
        music_ws = ws.spreadsheet.worksheet("Music Library Map")
        rows = music_ws.get("B6:F25")
        for row in rows:
            if row and str(row[0]).strip() == music_tag and len(row) >= 5 and str(row[4]).strip():
                return max(0.05, min(0.50, float(str(row[4]).strip())))
    except Exception:
        pass
    return default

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

        if any(LATIN.search(s["te"]) for s in scenes):
            raise RuntimeError("Narration contains English letters or digits; not posting a video that would be read in English.")
        voice_paths, pad = fit_voices(scenes, ep["voice"], tmp_dir)
        image_paths = make_scene_images(scenes, ep["deity"], tmp_dir)

        bgm_volume = get_bgm_volume(ep["ws"], ep["music_tag"])
        bgm_path: Optional[Path]
        try:
            bgm_path = download_bgm(folder_id, ep["music_tag"], tmp_dir / "bgm")
        except Exception as exc:  # never let missing music stop the upload
            print(f"WARNING: background music unavailable ({exc}); continuing with voice only.")
            bgm_path = None

        build_video(
            image_paths, voice_paths, bgm_path, out_mp4, pad=pad,
            overlay={"series": ep["series_title"], "part": ep["part_num"], "dir": tmp_dir},
            bgm_volume=bgm_volume,
        )
        save_for_review(image_paths, out_mp4, scenes)

        Path("output").mkdir(exist_ok=True)
        shutil.copy(out_mp4, "output/short.mp4")  # the workflow saves this file so you can download and review it
        if os.environ.get("DRY_RUN", "").strip().lower() == "true":
            print("DRY RUN: video saved to output/short.mp4; skipping the YouTube upload and the Sheet update.")
            return

        meta = build_metadata(gemini_client, ep)
        publish_ist = None
        publish_at = None
        if SCHEDULE_PUBLISH:
            publish_ist = next_publish_time(dt.datetime.now(IST), ep["last_scheduled"])
            publish_at = publish_ist.astimezone(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.000Z")
            print(f"Title: {meta['title']}")
            print(f"Scheduled to go public at {publish_ist:%Y-%m-%d %H:%M} IST")
        video_id = upload_to_youtube(out_mp4, meta["title"], meta["description"], meta["tags"], publish_at)
        if instagram is not None and instagram.configured():
            try:
                instagram.queue_reel(
                    ep["ws"].spreadsheet, ep["episode_id"], out_mp4, instagram.build_caption(ep, meta),
                    publish_ist or dt.datetime.now(IST),
                )
            except Exception as exc:
                print(f"WARNING: Instagram step failed ({str(exc)[:200]}). The YouTube upload is not affected.")

    yt_url = f"https://youtube.com/shorts/{video_id}"
    ist_now = (publish_ist or dt.datetime.now(IST)).strftime("%Y-%m-%d %H:%M IST")

    ws = ep["ws"]
    row_idx = ep["row_idx"]
    sheet_write(ws, row_idx, ep["status_col"], "Posted")
    if ep["posted_date_col"]:
        sheet_write(ws, row_idx, ep["posted_date_col"], ist_now)
    if ep["yt_url_col"]:
        sheet_write(ws, row_idx, ep["yt_url_col"], yt_url)

    print(f"Published {ep['episode_id']}: {yt_url}")


if __name__ == "__main__":
    main()
