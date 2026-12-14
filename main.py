import io
import os
import time
import base64
import tempfile
import threading
import av
import requests
import numpy as np
import imageio.v3 as iio
from PIL import Image, ImageDraw
import flet as ft

# ================= TELEGRAM CONFIG (EDIT THESE) =================
#TELEGRAM_BOT_TOKEN = "YOUR_BOT_TOKEN_HERE"
#TELEGRAM_CHAT_ID = "YOUR_CHAT_ID_HERE"
TELEGRAM_BOT_TOKEN = "8978835833:AAHxt8m9tU0XjRdjcprzYlN5P2tnCAL04RI"
TELEGRAM_CHAT_ID = "9036934916"
RECORD_DURATION_SEC = 10
# ================================================================

def iter_video_frames(source: str):
    """Yields RGB numpy frames from RTSP (auto TCP/UDP), HTTP MJPEG, or local webcams."""
    source = source.strip()

    if source.lower().startswith("rtsp://"):
        source = "rtsp://" + source[7:]
    elif source.lower().startswith("http://"):
        source = "http://" + source[7:]
    elif source.lower().startswith("https://"):
        source = "https://" + source[8:]

    # 1. Local Webcam / Camo Virtual Camera index ('0', '1', etc.)
    if source.isdigit():
        for frame in iio.imiter(f"<video{source}>"):
            yield frame
        return

    # 2. RTSP Stream: Try UDP first (standard for iPhone apps), fallback to TCP
    if source.startswith("rtsp://"):
        container = None
        for transport in ("udp", "tcp"):
            try:
                container = av.open(
                    source,
                    options={
                        "rtsp_transport": transport,
                        "analyzeduration": "2000000",
                        "probesize": "2000000",
                    },
                    timeout=15.0,
                )
                break
            except Exception:
                container = None
        if container is None:
            raise ConnectionError(f"Could not negotiate RTSP stream (UDP/TCP) at {source}")
    else:
        # 3. HTTP MJPEG Stream
        container = av.open(source, timeout=15.0)

    try:
        for frame in container.decode(video=0):
            yield frame.to_ndarray(format="rgb24")
    finally:
        container.close()



def main(page: ft.Page):
    page.title = "iPhone Cam Posture & Region Guard"
    page.theme_mode = ft.ThemeMode.DARK
    page.padding = 16
    page.scroll = ft.ScrollMode.AUTO

    is_monitoring = False
    is_recording = False
    reference_arrays = []

    # Pre-filled with your exact iPhone RTSP URL
    stream_url_input = ft.TextField(
        label="iPhone Camera Stream URL (RTSP / HTTP / Camo Index)",
        value="rtsp://aditya:Aditya12@192.168.29.234:8554/live",
        hint_text="e.g. rtsp://192.168.29.234:8554/live"
    )

    # ROI Sliders (Percentage of frame: 0 to 100)
    roi_left = ft.Slider(min=0, max=90, value=20, divisions=18, label="Left: {value}%")
    roi_right = ft.Slider(min=10, max=100, value=80, divisions=18, label="Right: {value}%")
    roi_top = ft.Slider(min=0, max=90, value=10, divisions=18, label="Top (Sit Zone): {value}%")
    roi_bottom = ft.Slider(min=10, max=100, value=60, divisions=18, label="Bottom: {value}%")

    sensitivity_slider = ft.Slider(
        min=10, max=60, value=25, divisions=10,
        label="Change Threshold: {value}%"
    )

    status_text = ft.Text("Status: Setup Required", size=16, weight=ft.FontWeight.BOLD, color=ft.Colors.AMBER)
    ref_count_text = ft.Text("Reference 'Sleeping/Normal' Images Loaded: 0", size=14, color=ft.Colors.CYAN)
    preview_image = ft.Image(width=320, height=200, fit=ft.ImageFit.CONTAIN, visible=False)
    log_column = ft.Column(spacing=4)

    def add_log(msg: str):
        ts = time.strftime("%H:%M:%S")
        log_column.controls.insert(0, ft.Text(f"[{ts}] {msg}", size=12))
        if len(log_column.controls) > 12:
            log_column.controls.pop()
        page.update()

    def extract_roi_gray(pil_img: Image.Image) -> np.ndarray:
        w, h = pil_img.size
        x1 = int(w * (roi_left.value / 100.0))
        x2 = int(w * (roi_right.value / 100.0))
        y1 = int(h * (roi_top.value / 100.0))
        y2 = int(h * (roi_bottom.value / 100.0))

        if x2 <= x1:
            x2 = min(w, x1 + 10)
        if y2 <= y1:
            y2 = min(h, y1 + 10)

        cropped = pil_img.crop((x1, y1, x2, y2)).resize((120, 120)).convert("L")
        return np.asarray(cropped, dtype=np.float32)

    def draw_roi_preview(pil_img: Image.Image):
        preview = pil_img.copy().resize((320, 200))
        draw = ImageDraw.Draw(preview)
        w, h = preview.size
        x1 = int(w * (roi_left.value / 100.0))
        x2 = int(w * (roi_right.value / 100.0))
        y1 = int(h * (roi_top.value / 100.0))
        y2 = int(h * (roi_bottom.value / 100.0))
        draw.rectangle([x1, y1, x2, y2], outline="red", width=3)

        buf = io.BytesIO()
        preview.save(buf, format="JPEG")
        preview_image.src_base64 = base64.b64encode(buf.getvalue()).decode("utf-8")
        preview_image.visible = True
        page.update()

    def on_files_picked(e: ft.FilePickerResultEvent):
        if not e.files:
            return
        for f in e.files:
            try:
                img = Image.open(f.path)
                roi_arr = extract_roi_gray(img)
                reference_arrays.append(roi_arr)
                draw_roi_preview(img)
            except Exception as ex:
                add_log(f"Error loading {f.name}: {ex}")
        ref_count_text.value = f"Reference 'Sleeping/Normal' Images Loaded: {len(reference_arrays)}"
        add_log(f"Added {len(e.files)} reference image(s).")

    file_picker = ft.FilePicker(on_result=on_files_picked)
    page.overlay.append(file_picker)

    def capture_live_baseline(e):
        url = stream_url_input.value.strip()
        add_log(f"Connecting to {url}...")
        try:
            frame = next(iter_video_frames(url))
            img = Image.fromarray(frame)
            reference_arrays.append(extract_roi_gray(img))
            draw_roi_preview(img)
            ref_count_text.value = f"Reference 'Sleeping/Normal' Images Loaded: {len(reference_arrays)}"
            add_log("Live baseline captured! Red box shows monitored Sitting Zone.")
        except Exception as ex:
            add_log(f"Failed to grab iPhone frame: {ex}")

    def send_telegram_alert(video_path: str):
        try:
            api_url = f"https://telegram.org{TELEGRAM_BOT_TOKEN}/sendVideo"
            api_url = f"https://telegram.org{TELEGRAM_BOT_TOKEN}/sendVideo"

            with open(video_path, "rb") as vid:
                requests.post(
                    api_url,
                    data={
                        "chat_id": TELEGRAM_CHAT_ID,
                        "caption": "🚨 Alert: Target person is sitting up / not in sleeping position!"
                    },
                    files={"video": vid},
                    timeout=30
                )
            add_log("Telegram notification + 10s video sent!")
        except Exception as ex:
            add_log(f"Telegram send error: {ex}")

    def record_and_notify(url: str):
        nonlocal is_recording
        if is_recording:
            return
        is_recording = True
        add_log("SITTING / POSTURE CHANGE DETECTED! Recording 10s clip...")

        temp_mp4 = os.path.join(tempfile.gettempdir(), "posture_alert.mp4")
        frames = []
        start_t = time.time()

        try:
            for frame in iter_video_frames(url):
                frames.append(frame)
                if time.time() - start_t >= RECORD_DURATION_SEC:
                    break
            if frames:
                iio.imwrite(temp_mp4, frames, fps=12)
                send_telegram_alert(temp_mp4)
        except Exception as ex:
            add_log(f"Recording error: {ex}")
        finally:
            is_recording = False

    def monitor_loop():
        url = stream_url_input.value.strip()
        upright_streak = 0

        while is_monitoring:
            try:
                for frame in iter_video_frames(url):
                    if not is_monitoring:
                        break
                    if is_recording:
                        continue

                    pil_frame = Image.fromarray(frame)
                    curr_roi = extract_roi_gray(pil_frame)

                    diffs = []
                    for ref in reference_arrays:
                        pixel_diff = np.abs(curr_roi - ref)
                        pct_changed = (np.sum(pixel_diff > 35) / curr_roi.size) * 100.0
                        diffs.append(pct_changed)

                    min_diff_pct = min(diffs) if diffs else 0

                    if min_diff_pct > sensitivity_slider.value:
                        upright_streak += 1
                        if upright_streak >= 3:
                            upright_streak = 0
                            record_and_notify(url)
                            break
                    else:
                        upright_streak = 0

                    time.sleep(0.5)
            except Exception as ex:
                add_log(f"Reconnecting to iPhone camera... ({ex})")
                time.sleep(3)

    def start_guard(e):
        nonlocal is_monitoring
        if not reference_arrays:
            add_log("⚠️ Please upload at least 1 'Sleeping/Normal' reference photo or capture a live baseline first!")
            return
        if is_monitoring:
            return
        is_monitoring = True
        status_text.value = "Status: MONITORING ACTIVE (Keep screen open)"
        status_text.color = ft.Colors.GREEN_400
        add_log("Started monitoring iPhone camera stream...")
        page.update()
        threading.Thread(target=monitor_loop, daemon=True).start()

    def stop_guard(e):
        nonlocal is_monitoring
        is_monitoring = False
        status_text.value = "Status: Stopped"
        status_text.color = ft.Colors.RED_400
        add_log("Monitoring stopped.")
        page.update()

    page.add(
        ft.Text("iPhone Camera Posture Guard", size=22, weight=ft.FontWeight.BOLD),
        status_text,
        stream_url_input,
        ft.Divider(),
        ft.Text("1. Define Sitting / Upright Target Region (ROI):", weight=ft.FontWeight.W_600),
        ft.Text("Top %", size=12), roi_top,
        ft.Text("Bottom %", size=12), roi_bottom,
        ft.Text("Left %", size=12), roi_left,
        ft.Text("Right %", size=12), roi_right,
        ft.Text("Posture Change Sensitivity (%)", size=12), sensitivity_slider,
        preview_image,
        ft.Divider(),
        ft.Text("2. Add 'Sleeping / Normal' Reference Images:", weight=ft.FontWeight.W_600),
        ref_count_text,
        ft.Row([
            ft.ElevatedButton("Upload Reference Photos",
icon=ft.Icons.UPLOAD_FILE,
on_click=lambda _: file_picker.pick_files(allow_multiple=True, file_type=ft.FilePickerFileType.IMAGE)
),
ft.ElevatedButton(
"Grab Live Baseline",
icon=ft.Icons.CAMERA_ALT,
on_click=capture_live_baseline
),
], wrap=True),
ft.Divider(),
ft.Row([
ft.ElevatedButton("Start Guard", icon=ft.Icons.PLAY_ARROW, bgcolor=ft.Colors.GREEN_700, color=ft.Colors.WHITE, on_click=start_guard),
ft.ElevatedButton("Stop", icon=ft.Icons.STOP, bgcolor=ft.Colors.RED_700, color=ft.Colors.WHITE, on_click=stop_guard),
]),
ft.Divider(),
ft.Text("Activity Logs:", weight=ft.FontWeight.W_600),
log_column
)
ft.app(target=main)