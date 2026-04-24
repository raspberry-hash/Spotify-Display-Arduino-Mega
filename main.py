import spotipy
from spotipy.oauth2 import SpotifyOAuth
import serial
import time
import requests
from PIL import Image, ImageFilter
from io import BytesIO
import re

# ── CONFIG ────────────────────────────────────────────────────
CLIENT_ID     = ''
CLIENT_SECRET = ''
REDIRECT_URI  = 'http://127.0.0.1:8888/callback'
SERIAL_PORT   = 'COM4'
BAUD_RATE     = 115200
# Change this line:
ART_SIZE = 200

# ── Spotify ───────────────────────────────────────────────────
sp = spotipy.Spotify(auth_manager=SpotifyOAuth(
    client_id=CLIENT_ID,
    client_secret=CLIENT_SECRET,
    redirect_uri=REDIRECT_URI,
    scope="user-read-currently-playing"
))

ser = serial.Serial(SERIAL_PORT, BAUD_RATE, timeout=5)
time.sleep(2)

# ── Image with improved quality ──────────────────────────────────
# ── Image with MAXIMUM quality ──────────────────────────────────
from PIL import Image, ImageEnhance, ImageFilter
import io

def rgb565(r, g, b):
    return ((r & 0xF8) << 8) | ((g & 0xFC) << 3) | (b >> 3)

def get_art_data(url):
    """Maximum quality album art - professional grade"""
    resp = requests.get(url, timeout=5)
    img = Image.open(BytesIO(resp.content)).convert('RGB')
    
    # STEP 1: Resize to 200x200 first (better than scaling 100x100)
    # Then downsample to 100x100 with anti-aliasing
    img_big = img.resize((200, 200), Image.Resampling.LANCZOS)
    img = img_big.resize((ART_SIZE, ART_SIZE), Image.Resampling.LANCZOS)
    
    # STEP 2: Apply smart sharpening (only edges, not noise)
    img = img.filter(ImageFilter.UnsharpMask(radius=0.8, percent=80, threshold=1))
    
    # STEP 3: Enhance color vibrance
    enhancer = ImageEnhance.Color(img)
    img = enhancer.enhance(1.2)
    
    # STEP 4: Boost contrast and brightness
    enhancer = ImageEnhance.Contrast(img)
    img = enhancer.enhance(1.15)
    enhancer = ImageEnhance.Brightness(img)
    img = enhancer.enhance(1.05)
    
    # STEP 5: Add minimal dithering to prevent banding
    out = []
    for y in range(ART_SIZE):
        for x in range(ART_SIZE):
            r, g, b = img.getpixel((x, y))
            
            # Floyd-Steinberg dithering simulation
            if x > 0 and y > 0:
                r = min(255, max(0, r + (hash((x, y)) % 5 - 2)))
                g = min(255, max(0, g + (hash((x+100, y)) % 5 - 2)))
                b = min(255, max(0, b + (hash((x+200, y)) % 5 - 2)))
            
            c = rgb565(r, g, b)
            out.append((c >> 8) & 0xFF)
            out.append(c & 0xFF)
    return bytes(out)

def send_image_with_handshake(data):
    row_bytes = ART_SIZE * 2
    
    ser.reset_input_buffer()
    ready = ser.read(1)
    if ready != b'R':
        return False

    for row in range(ART_SIZE):
        chunk = data[row * row_bytes : (row + 1) * row_bytes]
        ser.write(chunk)
        ack = ser.read(1)
        if ack != b'K':
            ser.reset_input_buffer()
            return False
    return True

def clean(s, n=80):
    return s.replace('|', '-').replace('\n', ' ').replace('\r', '').strip()[:n]

# ── lrclib.net ────────────────────────────────────────────────
LRCLIB_HEADERS = {'User-Agent': 'SpotifyDisplay/1.0'}

def fetch_lrclib(title, artist, album, duration_s):
    try:
        r = requests.get('https://lrclib.net/api/get', params={
            'track_name': title,
            'artist_name': artist,
            'album_name': album,
            'duration': duration_s,
        }, timeout=6, headers=LRCLIB_HEADERS)
        if r.status_code == 200:
            return _parse_response(r.json())
    except:
        pass

    try:
        r = requests.get('https://lrclib.net/api/search', params={
            'track_name': title,
            'artist_name': artist,
        }, timeout=6, headers=LRCLIB_HEADERS)
        if r.status_code == 200 and r.json():
            return _parse_response(r.json()[0])
    except:
        pass

    return None, []

def _parse_response(data):
    synced = _parse_lrc(data.get('syncedLyrics') or '')
    plain = []
    if not synced:
        raw = data.get('plainLyrics') or ''
        plain = [l.strip() for l in raw.splitlines() if l.strip()]
    return synced, plain

def _parse_lrc(lrc):
    if not lrc:
        return None
    pat = re.compile(r'\[(\d+):(\d+)[\.:](\d+)\](.*)')
    out = []
    for m in pat.finditer(lrc):
        mins, secs, cents, text = m.groups()
        ms = (int(mins) * 60 + int(secs)) * 1000 + int(cents) * 10
        if text.strip():
            out.append((ms, text.strip()))
    out.sort(key=lambda x: x[0])
    return out if out else None

def lines_synced(synced, progress_ms):
    if not synced:
        return '', ''
    idx = 0
    for i, (ms, _) in enumerate(synced):
        if ms <= progress_ms:
            idx = i
        else:
            break
    l1 = synced[idx][1]
    l2 = synced[idx + 1][1] if idx + 1 < len(synced) else ''
    return l1, l2

def lines_estimated(plain, progress_ms, duration_ms):
    if not plain or not duration_ms:
        return '', ''
    idx = max(0, min(int((progress_ms / duration_ms) * len(plain)), len(plain) - 1))
    return plain[idx], plain[idx + 1] if idx + 1 < len(plain) else ''

# ── State ─────────────────────────────────────────────────────
last_id = None
synced_lyrics = None
plain_lyrics = []
last_lyric1 = ''
last_lyric2 = ''

print("Spotify Display Running")

while True:
    try:
        track = sp.current_user_playing_track()

        if track and track['item']:
            meta = track['item']
            curr_id = meta['id']
            progress_ms = track['progress_ms']
            duration_ms = meta['duration_ms']
            progress = int((progress_ms / duration_ms) * 100)
            is_playing = track['is_playing']
            song_changed = (curr_id != last_id)

            title = clean(meta['name'], 55)
            artist = clean(meta['artists'][0]['name'], 45)
            album = clean(meta['album']['name'], 45)

            if song_changed:
                print(f"▶ {title} — {artist}")
                synced_lyrics = None
                plain_lyrics = []
                last_lyric1 = ''
                last_lyric2 = ''

                synced_lyrics, plain_lyrics = fetch_lrclib(
                    meta['name'],
                    meta['artists'][0]['name'],
                    meta['album']['name'],
                    duration_ms // 1000
                )

            if synced_lyrics:
                lyric1, lyric2 = lines_synced(synced_lyrics, progress_ms)
            elif plain_lyrics:
                lyric1, lyric2 = lines_estimated(plain_lyrics, progress_ms, duration_ms)
            else:
                lyric1, lyric2 = '', ''

            lyric1 = clean(lyric1, 80)
            lyric2 = clean(lyric2, 80)
            lyric_changed = (lyric1 != last_lyric1 or lyric2 != last_lyric2)
            last_lyric1, last_lyric2 = lyric1, lyric2

            img_flag = 1 if song_changed else 0
            lyr_flag = 1 if lyric_changed else 0
            play_flag = 1 if is_playing else 0

            msg = (f"DATA|{title}|{artist}|{album}|{progress}"
                   f"|{img_flag}|{lyr_flag}|{play_flag}|{lyric1}||{lyric2}\n")
            ser.write(msg.encode('utf-8'))

            if song_changed:
                raw = get_art_data(meta['album']['images'][0]['url'])
                send_image_with_handshake(raw)
                last_id = curr_id

        else:
            ser.write(b"IDLE\n")
            last_id = None
            synced_lyrics = None
            plain_lyrics = []
            last_lyric1 = ''
            last_lyric2 = ''

    except Exception as e:
        print(f"Error: {e}")

    time.sleep(1)
